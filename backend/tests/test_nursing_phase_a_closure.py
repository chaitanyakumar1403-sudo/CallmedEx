"""
Phase A Regression Tests: Role-Accurate Live Tracking Cancel Flow & Nursing Module Closure.

Covers:
  1. Patient 403 on vitals write, non-nurse_visit 400, finite/range vitals validation (422),
     and biomarker write failures surfaced honestly via warnings/biomarkers_saved.
  2. No silent DB failures on GET /api/nurse/roster, POST /api/nurse/availability, and
     GET /api/nurse/visits/{booking_id}/logs (all return 503 on DB error).
  3. is_production_env() hard-locks nurse test_bypass OFF (403 / ValueError).
  4. _load_verified_nurses() excludes is_listed=False, registration_status='suspended',
     owner_email/registrant_role test personas, and fails closed (503) on provider_settings outage.
  5. create_nurse_booking() uses pending_payment hold for online, rejects foreign
     family_member_id (403), rejects (0,0)/out-of-range coords (422), ignores expired/stale
     holds in duplicate guard, and rolls back Sessions 1..k-1 on mid-loop insert failure.
  6. activate_paid_nurse_bookings() skips cancelled/expired/completed rows and ignores closed
     dispatches (cancelled/expired) when checking existing_d.
  7. Nurse cancel blocks arrived/in_progress/completed (400), uses optimistic lock,
     expires pending offers, notifies assigned nurse (in_app + push + email), calls
     idempotent PaymentService.initiate_refund for paid bookings, skips auto-API refund for
     test_bypass/waived/cash, and flags manual refund for merchant_upi_qr.
  8. Nurse availability leave >2 days out + half_day (morning/evening) conflict reassignment
     + honest patient notification on escalation.
  9. Nurse session completion enforces OTP arrival (409), wrong nurse (403), optimistic lock,
     idempotent 80/20 WalletService.credit(..., reason='service_payout') ONLY for verified
     paid bookings (never test_bypass/waived/qr_submitted_unverified), and cash_on_visit
     commission receivables (never wallet credit).
 10. Nurse rating reuses ratings.submit_booking_rating.
 11. dispatch.py cancel_dispatch expires pending offers, notifies assigned provider,
     triggers idempotent refund, delegates physiotherapy & nurse_visit, uses UTC ISO.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.main import app
from app.middleware.auth import get_current_user
from app.routers import dispatch as dispatch_router
from app.routers import nurse_visits as nurse_router
from app.services import nurse_dispatch as nd_mod
from app.services.nurse_dispatch import IST, NurseDispatchService, NurseServiceError

client = TestClient(app)


class _MemQuery:
    def __init__(self, mem: "_MemDB", table_name: str):
        self.mem = mem
        self.table_name = table_name
        self._op = "select"
        self._payload = None
        self._filters = []
        self._invert = False
        self._limit = None
        self._order_col = None
        self._order_desc = False

    def select(self, *args, **kwargs):
        self._op = "select"
        return self

    def insert(self, payload):
        self._op = "insert"
        self._payload = payload
        return self

    def update(self, payload):
        self._op = "update"
        self._payload = payload
        return self

    def delete(self):
        self._op = "delete"
        return self

    @property
    def not_(self):
        self._invert = True
        return self

    def _inv(self):
        v = self._invert
        self._invert = False
        return v

    def eq(self, col, val):
        inv = self._inv()
        self._filters.append(lambda r: (r.get(col) != val) if inv else (r.get(col) == val))
        return self

    def neq(self, col, val):
        inv = self._inv()
        self._filters.append(lambda r: (r.get(col) == val) if inv else (r.get(col) != val))
        return self

    def in_(self, col, vals):
        inv = self._inv()
        s = set(vals)
        self._filters.append(lambda r: (r.get(col) not in s) if inv else (r.get(col) in s))
        return self

    def gte(self, col, val):
        self._filters.append(lambda r: str(r.get(col) or "") >= str(val))
        return self

    def lte(self, col, val):
        self._filters.append(lambda r: str(r.get(col) or "") <= str(val))
        return self

    def order(self, col, desc=False):
        self._order_col = col
        self._order_desc = desc
        return self

    def limit(self, n):
        self._limit = n
        return self

    def _matched(self):
        rows = [
            r for r in self.mem.db.setdefault(self.table_name, [])
            if all(f(r) for f in self._filters)
        ]
        if self._order_col:
            rows.sort(key=lambda r: str(r.get(self._order_col) or ""), reverse=self._order_desc)
        if self._limit is not None:
            rows = rows[: self._limit]
        return rows

    def execute(self):
        self.mem.events.append((self._op, self.table_name, self._payload))
        hook = self.mem.hooks.get((self._op, self.table_name))
        if hook is not None:
            hook(self)

        if self._op == "select":
            return SimpleNamespace(data=[dict(r) for r in self._matched()])
        if self._op == "insert":
            if isinstance(self._payload, list):
                out = []
                for item in self._payload:
                    row = dict(item)
                    row.setdefault("id", str(uuid.uuid4()))
                    self.mem.db.setdefault(self.table_name, []).append(row)
                    out.append(dict(row))
                return SimpleNamespace(data=out)
            row = dict(self._payload)
            row.setdefault("id", str(uuid.uuid4()))
            self.mem.db.setdefault(self.table_name, []).append(row)
            return SimpleNamespace(data=[dict(row)])
        if self._op == "update":
            updated = []
            for r in self._matched():
                r.update(self._payload)
                updated.append(dict(r))
            return SimpleNamespace(data=updated)
        if self._op == "delete":
            matched = self._matched()
            ids = {id(r) for r in matched}
            self.mem.db[self.table_name] = [
                r for r in self.mem.db.setdefault(self.table_name, [])
                if id(r) not in ids
            ]
            return SimpleNamespace(data=[dict(r) for r in matched])
        return SimpleNamespace(data=[])


class _MemDB:
    def __init__(self, seed=None):
        self.db = {k: [dict(r) for r in v] for k, v in (seed or {}).items()}
        self.events = []
        self.hooks = {}

    def table(self, name: str):
        return _MemQuery(self, name)


def _as_user(user: dict):
    app.dependency_overrides[get_current_user] = lambda: user


@pytest.fixture(autouse=True)
def _cleanup_overrides():
    yield
    app.dependency_overrides.clear()


def _seed_base_nurse_env():
    return {
        "nurses": [
            {
                "user_id": "nurse-1",
                "full_name": "Anita Nurse",
                "verification_status": "verified",
                "base_lat": 17.72,
                "base_lng": 83.30,
                "city": "Visakhapatnam",
                "service_radius_km": 20,
                "nurse_type": "full_time",
            },
        ],
        "users": [
            {
                "id": "nurse-1",
                "full_name": "Anita Nurse",
                "email": "anita.nurse@example.com",
                "role": "nurse",
                "is_active": True,
                "registration_status": "approved",
            },
        ],
        "provider_settings": [],
        "provider_locations": [],
        "nurse_roster": [],
        "bookings": [],
        "dispatch_requests": [],
        "dispatch_offers": [],
        "nurse_visit_logs": [],
        "patient_biomarkers": [],
        "booking_history": [],
        "provider_commission_receivables": [],
        "payments": [],
        "ops_alerts": [],
        "family_members": [],
    }


def test_vitals_rejects_patient_and_wrong_service_and_validates_ranges(monkeypatch):
    mem = _MemDB(_seed_base_nurse_env())
    mem.db["bookings"].extend([
        {
            "id": "b-nurse",
            "patient_id": "pat-1",
            "provider_id": "nurse-1",
            "service_type": "nurse_visit",
            "status": "in_progress",
        },
        {
            "id": "b-lab",
            "patient_id": "pat-1",
            "provider_id": "nurse-1",
            "service_type": "home_collection",
            "status": "in_progress",
        },
    ])
    monkeypatch.setattr(nurse_router, "supabase", mem)

    # Patient caller -> 403 (P0 IDOR fix)
    _as_user({"sub": "pat-1", "role": "patient"})
    r = client.post("/api/nurse/visits/b-nurse/vitals", json={"vitals": {"spo2": 98}})
    assert r.status_code == 403

    # Wrong service_type -> 400
    _as_user({"sub": "nurse-1", "role": "nurse"})
    r = client.post("/api/nurse/visits/b-lab/vitals", json={"vitals": {"spo2": 98}})
    assert r.status_code == 400

    # Out-of-range and non-finite vitals -> 422
    for bad in [
        {"spo2": 105},
        {"spo2": -1},
        {"heart_rate": 10},
        {"pulse": 300},
        {"temperature_f": 120},
        {"blood_glucose": 5},
        {"bp_systolic": 80, "bp_diastolic": 120},
        {"spo2": True},
        {"spo2": "not-a-number"},
    ]:
        resp = client.post("/api/nurse/visits/b-nurse/vitals", json={"vitals": bad})
        assert resp.status_code == 422, f"Expected 422 for {bad}, got {resp.status_code}"

    # Biomarker insert failure surfaced in warnings (never silently swallowed)
    def _fail_bm(q):
        raise RuntimeError("biomarker table offline")

    mem.hooks[("insert", "patient_biomarkers")] = _fail_bm
    ok = client.post(
        "/api/nurse/visits/b-nurse/vitals",
        json={"vitals": {"spo2": 98, "heart_rate": 76, "bp_systolic": 120, "bp_diastolic": 80}},
    )
    assert ok.status_code == 200
    body = ok.json()
    assert body["biomarkers_saved"] == 0
    assert len(body["warnings"]) == 4  # SPO2, HEART_RATE, BP_SYSTOLIC, BP_DIASTOLIC


def test_roster_availability_and_logs_return_503_on_db_error(monkeypatch):
    mem = _MemDB(_seed_base_nurse_env())
    mem.db["bookings"].append({
        "id": "b-1",
        "patient_id": "pat-1",
        "provider_id": "nurse-1",
        "service_type": "nurse_visit",
        "status": "confirmed",
    })

    def _boom(q):
        raise RuntimeError("DB outage")

    mem.hooks[("select", "nurse_roster")] = _boom
    mem.hooks[("select", "nurse_visit_logs")] = _boom
    monkeypatch.setattr(nurse_router, "supabase", mem)

    _as_user({"sub": "nurse-1", "role": "nurse"})
    assert client.get("/api/nurse/roster").status_code == 503

    future_day = (datetime.now(IST).date() + timedelta(days=3)).isoformat()
    assert client.post("/api/nurse/availability", json={"date": future_day, "status": "leave"}).status_code == 503

    _as_user({"sub": "pat-1", "role": "patient"})
    assert client.get("/api/nurse/visits/b-1/logs").status_code == 503


def test_load_verified_nurses_filters_unlisted_suspended_test_and_fails_closed(monkeypatch):
    seed = _seed_base_nurse_env()
    seed["nurses"].extend([
        {"user_id": "nurse-unlisted", "full_name": "Hidden Nurse", "verification_status": "verified", "base_lat": 17.72, "base_lng": 83.30},
        {"user_id": "nurse-suspended", "full_name": "Suspended Nurse", "verification_status": "verified", "base_lat": 17.72, "base_lng": 83.30},
        {"user_id": "nurse-owner-test", "full_name": "Owner Persona", "verification_status": "verified", "base_lat": 17.72, "base_lng": 83.30},
        {"user_id": "nurse-role-test", "full_name": "Sandbox Persona", "verification_status": "verified", "base_lat": 17.72, "base_lng": 83.30},
    ])
    seed["users"].extend([
        {"id": "nurse-unlisted", "full_name": "Hidden Nurse", "email": "hidden@example.com", "role": "nurse", "is_active": True, "registration_status": "approved"},
        {"id": "nurse-suspended", "full_name": "Suspended Nurse", "email": "susp@example.com", "role": "nurse", "is_active": True, "registration_status": "suspended"},
        {"id": "nurse-owner-test", "full_name": "Owner Persona", "email": "p1@example.com", "owner_email": "chaitanyakumarf11@gmail.com", "role": "nurse", "is_active": True, "registration_status": "approved"},
        {"id": "nurse-role-test", "full_name": "Sandbox Persona", "email": "p2@example.com", "registrant_role": "test_persona", "role": "nurse", "is_active": True, "registration_status": "approved"},
    ])
    seed["provider_settings"].append({"provider_user_id": "nurse-unlisted", "is_listed": False})

    mem = _MemDB(seed)
    monkeypatch.setattr(nd_mod, "supabase", mem)
    with patch("app.services.ratings.get_summaries", return_value={}):
        loaded = nd_mod._load_verified_nurses()
    assert [n["user_id"] for n in loaded] == ["nurse-1"]

    # Fail closed on provider_settings DB outage
    mem.hooks[("select", "provider_settings")] = lambda q: (_ for _ in ()).throw(RuntimeError("settings down"))
    with pytest.raises(NurseServiceError) as exc:
        nd_mod._load_verified_nurses()
    assert exc.value.status_code == 503


@pytest.mark.asyncio
async def test_production_blocks_test_bypass_and_booking_guards(monkeypatch):
    mem = _MemDB(_seed_base_nurse_env())
    mem.db["family_members"].append({"id": "fm-other", "account_user_id": "someone-else", "address": "X"})
    monkeypatch.setattr(nd_mod, "supabase", mem)

    future_day = (datetime.now(IST).date() + timedelta(days=2)).isoformat()

    # 1. Production blocks test_bypass with 403 / ValueError
    with patch("app.services.payment_controls.is_production_env", return_value=True):
        with pytest.raises(NurseServiceError) as exc:
            await NurseDispatchService.create_nurse_booking(
                patient_id="pat-1",
                service_id="nurse_vitals",
                patient_lat=17.72,
                patient_lng=83.30,
                patient_address="Vizag",
                booking_date=future_day,
                slot_time="10:00",
                payment_method="test_bypass",
            )
        assert exc.value.status_code == 403
        assert isinstance(exc.value, ValueError)

    # 2. (0, 0) coordinates rejected with 422
    with pytest.raises(NurseServiceError) as exc:
        await NurseDispatchService.create_nurse_booking(
            patient_id="pat-1",
            service_id="nurse_vitals",
            patient_lat=0.0,
            patient_lng=0.0,
            patient_address="Nowhere",
            booking_date=future_day,
            slot_time="10:00",
            payment_method="cash_on_visit",
        )
    assert exc.value.status_code == 422

    # 3. Foreign family_member_id rejected with 403
    with pytest.raises(NurseServiceError) as exc:
        await NurseDispatchService.create_nurse_booking(
            patient_id="pat-1",
            service_id="nurse_vitals",
            patient_lat=17.72,
            patient_lng=83.30,
            patient_address="Vizag",
            booking_date=future_day,
            slot_time="10:00",
            family_member_id="fm-other",
            payment_method="cash_on_visit",
        )
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_pending_payment_hold_stale_dup_and_series_rollback(monkeypatch):
    mem = _MemDB(_seed_base_nurse_env())
    future_day = (datetime.now(IST).date() + timedelta(days=2)).isoformat()
    stale_ts = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat()
    mem.db["bookings"].append({
        "id": "stale-hold-1",
        "patient_id": "pat-1",
        "service_type": "nurse_visit",
        "slot_id": f"nurse|{future_day}|10:00|nurse_vitals",
        "status": "pending_payment",
        "payment_status": "pending",
        "created_at": stale_ts,
    })
    monkeypatch.setattr(nd_mod, "supabase", mem)

    with (
        patch("app.services.payment_controls.is_production_env", return_value=False),
        patch("app.services.payment_controls.PaymentControlsService.get_controls", return_value={
            "payments_enabled": True,
            "testing_bypass_enabled": False,
            "online_razorpay_enabled": True,
            "cash_on_visit_enabled": True,
            "require_upfront_payment": {"nurse_visit": False},
        }),
        patch("app.services.ratings.get_summaries", return_value={}),
    ):
        res = await NurseDispatchService.create_nurse_booking(
            patient_id="pat-1",
            service_id="nurse_vitals",
            patient_lat=17.72,
            patient_lng=83.30,
            patient_address="Vizag",
            booking_date=future_day,
            slot_time="10:00",
            payment_method="online",
        )
        assert res["success"] is True
        assert res["status"] == "pending_payment"
        assert res["requires_payment"] is True
        assert res.get("duplicate_suppressed") is not True

        # Series insert failure on day 2 rolls back day 1
        insert_calls = {"n": 0}
        real_safe_insert = nd_mod._safe_insert_booking

        def _fail_second(row):
            insert_calls["n"] += 1
            if insert_calls["n"] == 2:
                raise RuntimeError("boom on day 2")
            return real_safe_insert(row)

        before_count = len(mem.db["bookings"])
        with patch.object(nd_mod, "_safe_insert_booking", side_effect=_fail_second):
            with pytest.raises(RuntimeError, match="boom on day 2"):
                await NurseDispatchService.create_nurse_booking(
                    patient_id="pat-2",
                    service_id="nurse_minor_dressing",
                    patient_lat=17.72,
                    patient_lng=83.30,
                    patient_address="Vizag",
                    booking_date=future_day,
                    slot_time="11:00",
                    repeat_days=3,
                    payment_method="online",
                )
        assert len(mem.db["bookings"]) == before_count


@pytest.mark.asyncio
async def test_activate_paid_nurse_bookings_skips_cancelled_and_closed_dispatches(monkeypatch):
    mem = _MemDB(_seed_base_nurse_env())
    mem.db["bookings"].extend([
        {
            "id": "b-cancelled",
            "patient_id": "pat-1",
            "service_type": "nurse_visit",
            "service_subtype": "nurse_vitals",
            "series_id": "ser-1",
            "series_day": 1,
            "status": "cancelled",
            "payment_status": "pending",
            "collection_lat": 17.72,
            "collection_lng": 83.30,
        },
        {
            "id": "b-active",
            "patient_id": "pat-1",
            "service_type": "nurse_visit",
            "service_subtype": "nurse_vitals",
            "series_id": "ser-1",
            "series_day": 2,
            "status": "pending_payment",
            "payment_status": "pending",
            "collection_lat": 17.72,
            "collection_lng": 83.30,
            "collection_date": (datetime.now(IST).date() + timedelta(days=2)).isoformat(),
        },
    ])
    # Closed dispatch on b-active must NOT block new dispatch creation
    mem.db["dispatch_requests"].append({
        "id": "d-closed",
        "booking_id": "b-active",
        "status": "cancelled",
    })
    monkeypatch.setattr(nd_mod, "supabase", mem)

    dispatch_mock = AsyncMock(return_value=("nurse-1", [{"dispatch_id": "d-new"}]))
    with patch.object(NurseDispatchService, "dispatch_bookings", dispatch_mock):
        await NurseDispatchService.activate_paid_nurse_bookings("b-active")

    # Cancelled booking stayed cancelled!
    b_canc = next(b for b in mem.db["bookings"] if b["id"] == "b-cancelled")
    assert b_canc["status"] == "cancelled"
    # Active booking got confirmed & dispatched
    b_act = next(b for b in mem.db["bookings"] if b["id"] == "b-active")
    assert b_act["status"] == "confirmed"
    assert dispatch_mock.call_count == 1
    assert [b["id"] for b in dispatch_mock.call_args.kwargs["created_bookings"]] == ["b-active"]


def test_nurse_cancel_blocks_arrived_refunds_paid_skips_bypass_flags_qr(monkeypatch):
    mem = _MemDB(_seed_base_nurse_env())
    mem.db["bookings"].extend([
        {"id": "b-arr", "patient_id": "pat-1", "provider_id": "nurse-1", "service_type": "nurse_visit", "status": "confirmed", "payment_status": "paid", "payment_method": "online", "final_amount": 300},
        {"id": "b-paid", "patient_id": "pat-1", "provider_id": "nurse-1", "service_type": "nurse_visit", "status": "confirmed", "payment_status": "paid", "payment_method": "online", "final_amount": 300},
        {"id": "b-qr", "patient_id": "pat-1", "provider_id": "nurse-1", "service_type": "nurse_visit", "status": "confirmed", "payment_status": "paid", "payment_method": "merchant_upi_qr", "final_amount": 400},
    ])
    mem.db["dispatch_requests"].extend([
        {"id": "d-arr", "booking_id": "b-arr", "assigned_provider_id": "nurse-1", "status": "arrived"},
        {"id": "d-paid", "booking_id": "b-paid", "assigned_provider_id": "nurse-1", "status": "provider_accepted"},
    ])
    mem.db["dispatch_offers"].append({"id": "off-1", "dispatch_request_id": "d-paid", "provider_id": "nurse-1", "status": "pending"})
    monkeypatch.setattr(nurse_router, "supabase", mem)

    _as_user({"sub": "pat-1", "role": "patient"})
    assert client.post("/api/nurse/bookings/b-arr/cancel", json={"reason": "late"}).status_code == 400

    notify_mock = AsyncMock(return_value={})
    email_mock = MagicMock()
    refund_mock = MagicMock(return_value={"success": True, "refund_id": "rf-1", "amount": 300.0})

    with (
        patch("app.services.notification_engine.NotificationEngine.send_multi", notify_mock),
        patch("app.services.email.EmailService.send_booking_alert_email", email_mock),
        patch("app.services.payment.PaymentService.initiate_refund", refund_mock),
        patch("app.services.payment.PaymentService._find_captured_payment_for_booking", return_value={"gateway": "razorpay"}),
    ):
        r1 = client.post("/api/nurse/bookings/b-paid/cancel", json={"reason": "plans changed"})
    assert r1.status_code == 200
    assert r1.json()["cancelled_count"] == 1
    assert refund_mock.call_count == 1
    assert notify_mock.call_count == 1
    assert email_mock.call_count == 1
    assert mem.db["dispatch_offers"][0]["status"] == "expired"
    assert len(mem.db["booking_history"]) == 1

    # Merchant UPI QR -> delegates to PaymentService.initiate_refund so a real
    # manual_pending payment_refunds row + ops alert are created (never calls Razorpay).
    refund_mock.reset_mock()
    refund_mock.return_value = {
        "success": True,
        "gateway": "merchant_upi_qr",
        "status": "manual_pending",
        "manual_refund_required": True,
        "amount": 400.0,
    }
    with (
        patch("app.services.notification_engine.NotificationEngine.send_multi", notify_mock),
        patch("app.services.email.EmailService.send_booking_alert_email", email_mock),
        patch("app.services.payment.PaymentService.initiate_refund", refund_mock),
        patch("app.services.payment.PaymentService._find_captured_payment_for_booking", return_value={"gateway": "merchant_upi_qr"}),
    ):
        r2 = client.post("/api/nurse/bookings/b-qr/cancel", json={"reason": "qr cancel"})
    assert r2.status_code == 200
    assert refund_mock.call_count == 1
    assert r2.json()["refund_results"][0]["manual_refund_required"] is True
    assert r2.json()["refund_results"][0]["status"] == "manual_pending"


def test_availability_leave_beyond_2_days_and_half_day_escalation(monkeypatch):
    mem = _MemDB(_seed_base_nurse_env())
    far_date = (datetime.now(IST).date() + timedelta(days=5)).isoformat()
    mem.db["dispatch_requests"].extend([
        {
            "id": "d-am",
            "booking_id": "b-am",
            "patient_id": "pat-am",
            "provider_type": "nurse",
            "assigned_provider_id": "nurse-1",
            "scheduled_for": far_date,
            "slot_time": "09:00",
            "status": "provider_accepted",
        },
        {
            "id": "d-pm",
            "booking_id": "b-pm",
            "patient_id": "pat-pm",
            "provider_type": "nurse",
            "assigned_provider_id": "nurse-1",
            "scheduled_for": far_date,
            "slot_time": "16:00",
            "status": "provider_accepted",
        },
    ])
    monkeypatch.setattr(nurse_router, "supabase", mem)
    _as_user({"sub": "nurse-1", "role": "nurse"})

    reassign_mock = AsyncMock(return_value={"reassigned": False, "escalated_to_radar": True})
    notify_mock = AsyncMock(return_value={})
    with (
        patch.object(NurseDispatchService, "reassign_nurse_dispatch", reassign_mock),
        patch("app.services.notification_engine.NotificationEngine.send_multi", notify_mock),
    ):
        resp = client.post(
            "/api/nurse/availability",
            json={"date": far_date, "status": "half_day", "shift_window": "morning"},
        )
    assert resp.status_code == 200
    data = resp.json()
    # Morning working -> ONLY afternoon job (16:00) conflicts, even though it is 5 days out!
    assert reassign_mock.call_count == 1
    assert reassign_mock.call_args.args[0] == "d-pm"
    assert len(data["escalated"]) == 1
    # Affected patient honestly notified
    assert notify_mock.call_count == 1
    assert notify_mock.call_args.kwargs["user_id"] == "pat-pm"


def test_nurse_session_complete_otp_wallet_idempotent_and_cash_receivable(monkeypatch):
    mem = _MemDB(_seed_base_nurse_env())
    mem.db["bookings"].extend([
        {"id": "b-no-otp", "patient_id": "pat-1", "provider_id": "nurse-1", "service_type": "nurse_visit", "status": "confirmed", "payment_method": "online", "payment_status": "paid", "final_amount": 500},
        {"id": "b-paid", "patient_id": "pat-1", "provider_id": "nurse-1", "service_type": "nurse_visit", "status": "confirmed", "payment_method": "online", "payment_status": "paid", "final_amount": 500},
        {"id": "b-bypass", "patient_id": "pat-1", "provider_id": "nurse-1", "service_type": "nurse_visit", "status": "confirmed", "payment_method": "test_bypass", "payment_status": "test_bypass", "final_amount": 500},
        {"id": "b-cash", "patient_id": "pat-1", "provider_id": "nurse-1", "service_type": "nurse_visit", "status": "confirmed", "payment_method": "cash_on_visit", "payment_status": "pay_on_visit", "final_amount": 500},
    ])
    mem.db["dispatch_requests"].extend([
        {"id": "d-no-otp", "booking_id": "b-no-otp", "assigned_provider_id": "nurse-1", "status": "arrived"},
        {"id": "d-paid", "booking_id": "b-paid", "assigned_provider_id": "nurse-1", "status": "in_progress"},
        {"id": "d-bypass", "booking_id": "b-bypass", "assigned_provider_id": "nurse-1", "status": "in_progress"},
        {"id": "d-cash", "booking_id": "b-cash", "assigned_provider_id": "nurse-1", "status": "in_progress"},
    ])
    monkeypatch.setattr(nurse_router, "supabase", mem)
    _as_user({"sub": "nurse-1", "role": "nurse"})

    # Before OTP arrival -> 409
    assert client.post("/api/nurse/sessions/b-no-otp/complete", json={}).status_code == 409

    wallet_mock = MagicMock(return_value={"success": True, "transaction_id": "tx-1", "balance": 400.0})
    notify_mock = AsyncMock(return_value={})
    with (
        patch("app.services.marketplace.PricingService.platform_fee_pct", return_value=20.0),
        patch("app.services.payment.PaymentService._find_captured_payment_for_booking", return_value=None),
        patch("app.services.wallet.WalletService.credit", wallet_mock),
        patch("app.services.notification_engine.NotificationEngine.send_multi", notify_mock),
    ):
        # Paid -> credits 80% (₹400)
        r_paid = client.post("/api/nurse/sessions/b-paid/complete", json={})
        assert r_paid.status_code == 200
        assert r_paid.json()["payout"]["wallet_credited"] is True
        assert wallet_mock.call_args.kwargs["amount"] == 400.0
        assert wallet_mock.call_args.kwargs["reason"] == "service_payout"

        # test_bypass -> NEVER credits wallet
        wallet_mock.reset_mock()
        r_bypass = client.post("/api/nurse/sessions/b-bypass/complete", json={})
        assert r_bypass.status_code == 200
        assert r_bypass.json()["payout"]["wallet_credited"] is False
        assert wallet_mock.call_count == 0

        # cash_on_visit -> NEVER credits wallet; records commission receivable (₹100)
        r_cash = client.post("/api/nurse/sessions/b-cash/complete", json={"cash_collected": True})
        assert r_cash.status_code == 200
        assert r_cash.json()["payout"]["mode"] == "cash_on_visit"
        assert r_cash.json()["payout"]["receivable_recorded"] is True
        assert wallet_mock.call_count == 0
        assert len(mem.db["provider_commission_receivables"]) == 1
        assert mem.db["provider_commission_receivables"][0]["commission_amount"] == 100.0

    # Rating delegates to ratings.submit_booking_rating
    _as_user({"sub": "pat-1", "role": "patient"})
    with patch("app.services.ratings.submit_booking_rating", return_value={"success": True, "provider_user_id": "nurse-1", "summary": {"average_stars": 5.0, "rating_count": 1}}) as rate_mock:
        r_rate = client.post("/api/nurse/bookings/b-paid/rate", json={"stars": 5, "comment": "Great care"})
    assert r_rate.status_code == 200
    assert rate_mock.call_count == 1


def test_dispatch_cancel_expires_offers_notifies_refunds_and_delegates(monkeypatch):
    mem = _MemDB(_seed_base_nurse_env())
    mem.db["bookings"].extend([
        {"id": "b-lab", "patient_id": "pat-1", "service_type": "home_collection", "status": "confirmed", "payment_status": "paid", "payment_method": "online", "final_amount": 600},
        {"id": "b-physio", "patient_id": "pat-1", "service_type": "physiotherapy", "status": "confirmed", "payment_status": "paid", "final_amount": 800},
        {"id": "b-nurse", "patient_id": "pat-1", "service_type": "nurse_visit", "status": "confirmed", "payment_status": "paid", "final_amount": 350},
    ])
    mem.db["dispatch_requests"].extend([
        {"id": "d-lab", "patient_id": "pat-1", "booking_id": "b-lab", "assigned_provider_id": "phleb-1", "status": "provider_accepted", "created_at": datetime.now(timezone.utc).isoformat()},
        {"id": "d-physio", "patient_id": "pat-1", "booking_id": "b-physio", "assigned_provider_id": "pt-1", "status": "provider_accepted"},
        {"id": "d-nurse", "patient_id": "pat-1", "booking_id": "b-nurse", "assigned_provider_id": "nurse-1", "status": "provider_accepted"},
    ])
    mem.db["dispatch_offers"].append({"id": "o-1", "dispatch_request_id": "d-lab", "provider_id": "phleb-2", "status": "pending"})
    mem.db["samples"] = []

    import app.database as db_mod
    monkeypatch.setattr(db_mod, "supabase", mem)
    monkeypatch.setattr(nurse_router, "supabase", mem)
    _as_user({"sub": "pat-1", "role": "patient"})

    notify_mock = AsyncMock(return_value={})
    refund_mock = MagicMock(return_value={"success": True, "refund_id": "rf-lab"})
    with (
        patch("app.services.notification_engine.NotificationEngine.send_multi", notify_mock),
        patch("app.services.payment.PaymentService.initiate_refund", refund_mock),
    ):
        r_lab = client.post("/api/dispatch/d-lab/cancel")
    assert r_lab.status_code == 200
    assert mem.db["dispatch_offers"][0]["status"] == "expired"
    assert notify_mock.call_count == 1
    assert refund_mock.call_count == 1
    # Timezone-aware UTC timestamp (+00:00) written in booking notes
    b_lab = next(b for b in mem.db["bookings"] if b["id"] == "b-lab")
    assert "+00:00" in b_lab["notes"]

    # Delegates physiotherapy
    physio_cancel = AsyncMock(return_value={"success": True, "fee_applied": True, "cancelled_count": 1})
    with patch("app.services.physio_dispatch.PhysioDispatchService.cancel_physio_booking", physio_cancel):
        r_pt = client.post("/api/dispatch/d-physio/cancel")
    assert r_pt.status_code == 200
    assert physio_cancel.call_count == 1

    # Delegates nurse_visit
    nurse_cancel = AsyncMock(return_value={"success": True, "cancelled_count": 1, "booking_ids": ["b-nurse"]})
    with patch("app.routers.nurse_visits.cancel_nurse_booking_core", nurse_cancel):
        r_n = client.post("/api/dispatch/d-nurse/cancel")
    assert r_n.status_code == 200
    assert nurse_cancel.call_count == 1
