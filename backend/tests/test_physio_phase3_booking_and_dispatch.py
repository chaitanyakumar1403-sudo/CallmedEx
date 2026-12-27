"""
Phase 3 Physiotherapist Rebuild — Booking, Coverage, Payment-Gated Dispatch,
Lifecycle, Roster & Physiotherapy Center Tests.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.models.schemas import BookingCreate, ServiceType
from app.routers import bookings as bk_router
from app.routers import dispatch as disp_router
from app.routers import physio as physio_router
from app.routers import provider_management as pm_router
from app.services import dispatch_engine as de_mod
from app.services import email as email_mod
from app.services import notification_engine as ne_mod
from app.services import payment_controls as pc_mod
from app.services import physio_dispatch as pd_mod
from app.workers.tasks import dispatch as worker_dispatch

IST = timezone(timedelta(hours=5, minutes=30))


class _MemQuery:
    def __init__(self, mem: "_MemDB", table_name: str):
        self.mem = mem
        self.table_name = table_name
        self._op = "select"
        self._payload = None
        self._filters = []
        self._negate = False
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

    def eq(self, col, val):
        neg = self._negate
        self._negate = False
        self._filters.append(lambda r: (r.get(col) != val) if neg else (r.get(col) == val))
        return self

    def neq(self, col, val):
        self._filters.append(lambda r: r.get(col) != val)
        return self

    def in_(self, col, vals):
        neg = self._negate
        self._negate = False
        val_set = set(vals)
        self._filters.append(lambda r: (r.get(col) not in val_set) if neg else (r.get(col) in val_set))
        return self

    def gte(self, col, val):
        self._filters.append(lambda r: str(r.get(col) or "") >= str(val))
        return self

    def lte(self, col, val):
        self._filters.append(lambda r: str(r.get(col) or "") <= str(val))
        return self

    def gt(self, col, val):
        self._filters.append(lambda r: str(r.get(col) or "") > str(val))
        return self

    def ilike(self, col, pattern):
        needle = str(pattern or "").replace("%", "").lower()
        self._filters.append(lambda r: needle in str(r.get(col) or "").lower())
        return self

    def or_(self, expr: str):
        parts = [p.strip() for p in expr.split(",") if ".eq." in p]
        conds = [tuple(p.split(".eq.", 1)) for p in parts]
        self._filters.append(lambda r: any(str(r.get(c)) == str(v) for c, v in conds))
        return self

    @property
    def not_(self):
        self._negate = True
        return self

    def order(self, col, desc=False):
        self._order_col = col
        self._order_desc = desc
        return self

    def limit(self, n):
        self._limit = n
        return self

    def _matched(self):
        rows = [r for r in self.mem.db.setdefault(self.table_name, []) if all(f(r) for f in self._filters)]
        if self._order_col:
            rows.sort(key=lambda r: str(r.get(self._order_col) or ""), reverse=self._order_desc)
        if self._limit is not None:
            rows = rows[: self._limit]
        return rows

    def execute(self):
        if self.mem.on_execute:
            override = self.mem.on_execute(self.table_name, self._op, self._payload)
            if override is not None:
                return override

        if self._op == "select":
            rows = [dict(r) for r in self._matched()]
            # Basic nested relation support for provider_directory / users joins
            if self.table_name == "organization_doctors":
                users_by_id = {u["id"]: u for u in self.mem.db.get("users", [])}
                for r in rows:
                    if r.get("doctor_user_id") in users_by_id:
                        r["users"] = dict(users_by_id[r["doctor_user_id"]])
            return SimpleNamespace(data=rows, count=len(rows))
        if self._op == "insert":
            items = self._payload if isinstance(self._payload, list) else [self._payload]
            inserted = []
            for item in items:
                row = dict(item)
                row.setdefault("id", str(uuid.uuid4()))
                self.mem.db.setdefault(self.table_name, []).append(row)
                inserted.append(dict(row))
            return SimpleNamespace(data=inserted, count=len(inserted))
        if self._op == "update":
            updated = []
            for r in self._matched():
                r.update(self._payload)
                updated.append(dict(r))
            return SimpleNamespace(data=updated, count=len(updated))
        if self._op == "delete":
            matched_ids = {id(r) for r in self._matched()}
            keep, removed = [], []
            for r in self.mem.db.setdefault(self.table_name, []):
                if id(r) in matched_ids:
                    removed.append(dict(r))
                else:
                    keep.append(r)
            self.mem.db[self.table_name] = keep
            return SimpleNamespace(data=removed, count=len(removed))
        return SimpleNamespace(data=[], count=0)


class _MemDB:
    def __init__(self, tables=None):
        self.db = {k: [dict(r) for r in v] for k, v in (tables or {}).items()}
        self.on_execute = None

    def table(self, name):
        return _MemQuery(self, name)


def _future_date(days=3):
    return (datetime.now(IST).date() + timedelta(days=days))


def _db_dow(d_obj):
    return (d_obj.weekday() + 1) % 7


def _wire_db(monkeypatch, db: _MemDB, controls: dict | None = None):
    for mod in (pd_mod, bk_router, de_mod, disp_router, worker_dispatch, pm_router):
        monkeypatch.setattr(mod, "supabase", db)
    sent_notifs = []
    sent_emails = []

    async def _fake_send_multi(**kwargs):
        sent_notifs.append(kwargs)
        return {"success": True}

    async def _fake_send(user_id, channel, title, body, data=None):
        sent_notifs.append({"user_id": user_id, "channels": [channel], "title": title, "body": body, "data": data or {}})
        return {"success": True}

    def _fake_booking_email(**kwargs):
        sent_emails.append(kwargs)

    def _fake_magic_email(**kwargs):
        sent_emails.append({"magic": True, **kwargs})

    async def _fake_push(**kwargs):
        return None

    monkeypatch.setattr(ne_mod.NotificationEngine, "send_multi", staticmethod(_fake_send_multi))
    monkeypatch.setattr(ne_mod.NotificationEngine, "send", staticmethod(_fake_send))
    monkeypatch.setattr(email_mod.EmailService, "send_booking_alert_email", staticmethod(_fake_booking_email))
    monkeypatch.setattr(email_mod.EmailService, "send_magic_dispatch_email_safe", staticmethod(_fake_magic_email))
    monkeypatch.setattr(de_mod.UniversalDispatchEngine, "_push_offer_to_candidate", staticmethod(_fake_push))

    if controls is None:
        controls = {
            "payments_enabled": True,
            "testing_bypass_enabled": True,
            "online_razorpay_enabled": True,
            "cash_on_visit_enabled": True,
            "require_upfront_payment": {"therapy": False},
            "platform_fee_percent": 20,
        }
    monkeypatch.setattr(pc_mod.PaymentControlsService, "get_controls", staticmethod(lambda: controls))
    return sent_notifs, sent_emails


def _base_seed():
    pat_id = "11111111-1111-1111-1111-111111111111"
    pt1_uid = "22222222-2222-2222-2222-222222222222"
    pt1_pid = "pt-prof-1"
    pt2_uid = "33333333-3333-3333-3333-333333333333"
    pt2_pid = "pt-prof-2"
    pt_far_uid = "44444444-4444-4444-4444-444444444444"
    pt_persona_uid = "55555555-5555-5555-5555-555555555555"
    pt_unlisted_uid = "66666666-6666-6666-6666-666666666666"
    pt_nocoord_uid = "77777777-7777-7777-7777-777777777777"

    return _MemDB({
        "users": [
            {"id": pat_id, "full_name": "Asha Patient", "email": "asha@example.com", "mobile": "9000000001", "role": "patient", "city": "Visakhapatnam", "district": "Visakhapatnam", "address": "12 MVP Colony", "is_active": True},
            {"id": pt1_uid, "full_name": "Kavya Physio", "email": "kavya@example.com", "mobile": "9999911111", "role": "physiotherapist", "city": "Visakhapatnam", "district": "Visakhapatnam", "address": "Beach Road Clinic", "is_active": True},
            {"id": pt2_uid, "full_name": "Rohan Physio", "email": "rohan@example.com", "mobile": "9999922222", "role": "physiotherapist", "city": "Visakhapatnam", "district": "Visakhapatnam", "address": "Gajuwaka Rehab", "is_active": True},
            {"id": pt_far_uid, "full_name": "Far Physio", "email": "far@example.com", "mobile": "9999933333", "role": "physiotherapist", "city": "Visakhapatnam", "district": "Visakhapatnam", "is_active": True},
            {"id": pt_persona_uid, "full_name": "Dr. Vikram Persona", "email": "physio.x@callmedex.internal", "mobile": "9999944444", "role": "physiotherapist", "registrant_role": "master_persona", "city": "Visakhapatnam", "district": "Visakhapatnam", "is_active": True},
            {"id": pt_unlisted_uid, "full_name": "Hidden Physio", "email": "hidden@example.com", "mobile": "9999955555", "role": "physiotherapist", "city": "Visakhapatnam", "district": "Visakhapatnam", "is_active": True},
            {"id": pt_nocoord_uid, "full_name": "NoCoord Physio", "email": "nocoord@example.com", "mobile": "9999966666", "role": "physiotherapist", "city": "Visakhapatnam", "district": "Visakhapatnam", "is_active": True},
        ],
        "physiotherapists": [
            {
                "id": pt1_pid, "user_id": pt1_uid, "verification_status": "verified",
                "available_for_online": True, "available_for_home_visit": True,
                "consultation_mode": "both", "is_online": True,
                "base_lat": 17.7300, "base_lng": 83.3200, "service_radius_km": 10.0,
                "home_visit_lead_minutes": 60, "max_daily_home_visits": 8,
                "consultation_fee": 500.0, "walkin_fee": 450.0, "home_visit_fee": 900.0,
                "clinic_center_name": "Kavya Ortho Rehab", "specializations": ["Orthopedic Rehab"],
                "physio_license_number": "PT-LIC-SECRET-1",
                "scope_of_services": [
                    {"id": "pt_home_session", "service_name": "Physiotherapy Home Care Session", "modality": "home", "custom_price": 950.0, "is_active": True},
                    {"id": "pt_tele_rehab", "service_name": "Tele-Rehab Video Consultation", "modality": "online", "custom_price": 420.0, "is_active": True},
                    {"id": "pt_spine_pain", "service_name": "Cervical / Lumbar Spine Protocol", "modality": "clinic", "custom_price": 600.0, "is_active": True},
                ],
            },
            {
                "id": pt2_pid, "user_id": pt2_uid, "verification_status": "verified",
                "available_for_online": True, "available_for_home_visit": True,
                "consultation_mode": "both", "is_online": True,
                "base_lat": 17.7350, "base_lng": 83.3250, "service_radius_km": 12.0,
                "home_visit_lead_minutes": 60, "max_daily_home_visits": 8,
                "consultation_fee": 400.0, "home_visit_fee": 850.0,
                "specializations": ["Neuro Rehab"], "scope_of_services": [],
            },
            {
                # Same district ("Visakhapatnam") but ~42 km away (outside 15 km radius!)
                "id": "pt-far", "user_id": pt_far_uid, "verification_status": "verified",
                "available_for_online": False, "available_for_home_visit": True,
                "consultation_mode": "home_visit", "is_online": True,
                "base_lat": 18.1000, "base_lng": 83.3200, "service_radius_km": 15.0,
                "consultation_fee": 500.0, "home_visit_fee": 800.0,
            },
            {
                "id": "pt-persona", "user_id": pt_persona_uid, "verification_status": "verified",
                "available_for_online": True, "available_for_home_visit": True,
                "consultation_mode": "both", "is_online": True,
                "base_lat": 17.7310, "base_lng": 83.3210, "service_radius_km": 15.0,
                "consultation_fee": 500.0, "home_visit_fee": 800.0,
            },
            {
                "id": "pt-unlisted", "user_id": pt_unlisted_uid, "verification_status": "verified",
                "available_for_online": True, "available_for_home_visit": True,
                "consultation_mode": "both", "is_online": True,
                "base_lat": 17.7320, "base_lng": 83.3220, "service_radius_km": 15.0,
                "consultation_fee": 500.0, "home_visit_fee": 800.0,
            },
            {
                "id": "pt-nocoord", "user_id": pt_nocoord_uid, "verification_status": "verified",
                "available_for_online": False, "available_for_home_visit": True,
                "consultation_mode": "home_visit", "is_online": False,
                "district": "Visakhapatnam", "city": "Visakhapatnam", "service_radius_km": 15.0,
                "consultation_fee": 500.0, "home_visit_fee": 800.0,
            },
        ],
        "provider_settings": [
            {"provider_user_id": pt1_uid, "is_listed": True},
            {"provider_user_id": pt2_uid, "is_listed": True},
            {"provider_user_id": pt_far_uid, "is_listed": True},
            {"provider_user_id": pt_persona_uid, "is_listed": True},
            {"provider_user_id": pt_unlisted_uid, "is_listed": False},
            {"provider_user_id": pt_nocoord_uid, "is_listed": True},
        ],
        "doctor_availability": [
            {"id": f"av-1-{dow}-h", "doctor_id": pt1_uid, "day_of_week": dow, "start_time": "09:00", "end_time": "17:00", "slot_duration_minutes": 60, "consultation_mode": "home_visit", "max_patients_per_slot": 1, "is_active": True}
            for dow in range(7)
        ] + [
            {"id": f"av-1-{dow}-o", "doctor_id": pt1_uid, "day_of_week": dow, "start_time": "09:00", "end_time": "17:00", "slot_duration_minutes": 60, "consultation_mode": "online", "max_patients_per_slot": 1, "is_active": True}
            for dow in range(7)
        ] + [
            {"id": f"av-1-{dow}-c", "doctor_id": pt1_uid, "day_of_week": dow, "start_time": "09:00", "end_time": "17:00", "slot_duration_minutes": 60, "consultation_mode": "in_person", "max_patients_per_slot": 2, "location_name": "Kavya Ortho Rehab", "location_address": "Beach Road Clinic", "is_active": True}
            for dow in range(7)
        ] + [
            {"id": f"av-2-{dow}-h", "doctor_id": pt2_uid, "day_of_week": dow, "start_time": "09:00", "end_time": "17:00", "slot_duration_minutes": 60, "consultation_mode": "home_visit", "max_patients_per_slot": 1, "is_active": True}
            for dow in range(7)
        ],
        "bookings": [],
        "dispatch_requests": [],
        "dispatch_offers": [],
        "consultations": [],
        "physio_roster": [],
        "physio_assessments": [],
        "physio_exercise_plans": [],
        "booking_history": [],
        "family_members": [
            {"id": "fm-own", "account_user_id": pat_id, "full_name": "Asha Mom", "relationship": "Mother", "address": "99 Lawson Bay", "city": "Visakhapatnam", "district": "Visakhapatnam", "lat": 17.734, "lng": 83.324},
            {"id": "fm-other", "account_user_id": "99999999-9999-9999-9999-999999999999", "full_name": "Stranger", "address": "1 Far Lane", "city": "Visakhapatnam", "district": "Visakhapatnam", "lat": 17.734, "lng": 83.324},
        ],
        "consultation_fees": [],
        "provider_locations": [],
        "doctor_blocked_dates": [],
        "notifications": [],
    })


# ── 1. Coverage Radar: zero PII, strict service_radius_km, 14-day dates ─────

@pytest.mark.asyncio
async def test_coverage_radar_zero_pii_and_strict_radius(monkeypatch):
    db = _base_seed()
    _wire_db(monkeypatch, db)
    target = _future_date(2).isoformat()

    res = await pd_mod.PhysioDispatchService.check_coverage_and_slots(
        lat=17.731, lng=83.321, target_date=target, mode="home_visit", district="Visakhapatnam",
    )
    assert res["success"] is True
    assert res["serviceable"] is True
    ids = {p["user_id"] for p in res["providers"]}
    assert "22222222-2222-2222-2222-222222222222" in ids  # Kavya within 10km
    assert "33333333-3333-3333-3333-333333333333" in ids  # Rohan within 12km
    assert "44444444-4444-4444-4444-444444444444" not in ids  # Far (~41km) strictly excluded!
    assert "55555555-5555-5555-5555-555555555555" not in ids  # Test persona excluded!
    assert "66666666-6666-6666-6666-666666666666" not in ids  # Unlisted excluded!

    # Zero PII before acceptance
    forbidden_keys = {"email", "mobile", "phone", "owner_email", "registrant_role", "current_lat", "current_lng", "base_lat", "base_lng", "lat", "lng", "physio_license_number"}
    for p in res["providers"]:
        assert forbidden_keys.isdisjoint(p.keys()), f"PII leaked in coverage radar: {forbidden_keys & p.keys()}"

    # 14-day IST availability horizon returned
    assert len(res["available_dates"]) == 14
    assert any(d["has_slots"] for d in res["available_dates"])

    # District fallback when coords omitted flags location_source="district"
    fb = await pd_mod.PhysioDispatchService.check_coverage_and_slots(
        lat=None, lng=None, target_date=target, mode="home_visit", district="Visakhapatnam",
    )
    assert fb["location_source"] == "district"
    assert "77777777-7777-7777-7777-777777777777" in {p["user_id"] for p in fb["providers"]}


# ── 2. All 3 modes, procedure pricing, payment-gated dispatch & idempotency ─

@pytest.mark.asyncio
async def test_online_home_inperson_and_payment_gated_dispatch(monkeypatch):
    db = _base_seed()
    notifs, emails = _wire_db(monkeypatch, db)
    target = _future_date(3).isoformat()
    pat_id = "11111111-1111-1111-1111-111111111111"
    pt1_uid = "22222222-2222-2222-2222-222222222222"

    # A. Home visit with online payment stays pending_payment, ZERO dispatch & ZERO provider alert!
    hv = await pd_mod.PhysioDispatchService.create_physio_booking(
        patient_id=pat_id,
        provider_id=pt1_uid,
        mode="home_visit",
        service_ids=["pt_home_session"],
        booking_date=target,
        slot_time="10:00",
        patient_lat=17.731,
        patient_lng=83.321,
        patient_address="12 MVP Colony",
        payment_method="online",
    )
    assert hv["status"] == "pending_payment"
    assert hv["requires_payment"] is True
    assert hv["unit_price"] == 950.0  # from scope_of_services custom_price
    assert hv["total_amount"] == 950.0
    assert len(db.db["dispatch_requests"]) == 0
    assert not any(n.get("user_id") == pt1_uid for n in notifs)

    # Activate payment twice -> idempotent (still exactly 1 dispatch + 1 offer!)
    act1 = await pd_mod.PhysioDispatchService.activate_paid_physio_bookings(hv["booking_id"])
    act2 = await pd_mod.PhysioDispatchService.activate_paid_physio_bookings(hv["booking_id"])
    assert act1["success"] is True and act1["activated_count"] == 1
    assert act2["success"] is True and act2.get("idempotent_noop") is True
    assert len(db.db["dispatch_requests"]) == 1
    assert len(db.db["dispatch_offers"]) == 1
    dr = db.db["dispatch_requests"][0]
    assert dr["is_direct"] is True
    assert dr["assignment_mode"] == "advance"

    # Verify zero doctor wording / /dashboard/doctor URLs
    pt_notifs = [n for n in notifs if n.get("user_id") == pt1_uid]
    assert pt_notifs, "Physiotherapist was not alerted after payment capture"
    for n in pt_notifs:
        assert "/dashboard/doctor" not in str(n.get("data", {}).get("action_url", ""))
        assert "/dashboard/physiotherapist" in str(n.get("data", {}).get("action_url", ""))
        assert "doctor" not in (n.get("title") or "").lower()

    # B. Online video session (test_bypass -> confirmed immediately, no dispatch)
    ov = await pd_mod.PhysioDispatchService.create_physio_booking(
        patient_id=pat_id,
        provider_id=pt1_uid,
        mode="online",
        service_ids=["pt_tele_rehab"],
        booking_date=target,
        slot_time="11:00",
        payment_method="test_bypass",
    )
    assert ov["status"] == "confirmed"
    assert ov["unit_price"] == 420.0
    assert len(db.db["dispatch_requests"]) == 1  # online did not create dispatch

    # C. In-person walk-in uses walkin_fee when service_ids omitted (450.0)
    ip = await pd_mod.PhysioDispatchService.create_physio_booking(
        patient_id=pat_id,
        provider_id=pt1_uid,
        mode="in_person",
        service_ids=[],
        booking_date=target,
        slot_time="12:00",
        payment_method="cash_on_visit",
    )
    assert ip["status"] == "confirmed"
    assert ip["unit_price"] == 450.0

    # D. Stale client quote (lower than server price) rejected with 409
    with pytest.raises(pd_mod.StalePriceError):
        await pd_mod.PhysioDispatchService.create_physio_booking(
            patient_id=pat_id,
            provider_id=pt1_uid,
            mode="online",
            service_ids=["pt_tele_rehab"],
            booking_date=target,
            slot_time="14:00",
            payment_method="test_bypass",
            quoted_total=100.0,
        )

    # E. Foreign family_member_id rejected with 403
    with pytest.raises(pd_mod.ForbiddenPhysioError):
        await pd_mod.PhysioDispatchService.create_physio_booking(
            patient_id=pat_id,
            provider_id=pt1_uid,
            mode="home_visit",
            service_ids=["pt_home_session"],
            booking_date=target,
            slot_time="15:00",
            family_member_id="fm-other",
            payment_method="cash_on_visit",
        )

    # F. require_upfront_payment.therapy=True blocks cash_on_visit when bypass is OFF
    monkeypatch.setattr(pc_mod.PaymentControlsService, "get_controls", staticmethod(lambda: {
        "payments_enabled": True,
        "testing_bypass_enabled": False,
        "online_razorpay_enabled": True,
        "cash_on_visit_enabled": True,
        "require_upfront_payment": {"therapy": True},
    }))
    with pytest.raises(pd_mod.ValidationRuleError):
        await pd_mod.PhysioDispatchService.create_physio_booking(
            patient_id=pat_id,
            provider_id=pt1_uid,
            mode="online",
            service_ids=["pt_tele_rehab"],
            booking_date=target,
            slot_time="16:00",
            payment_method="cash_on_visit",
        )


# ── 3. Multi-session series & rollback on partial insert failure ────────────

@pytest.mark.asyncio
async def test_series_booking_and_rollback_on_partial_failure(monkeypatch):
    db = _base_seed()
    _wire_db(monkeypatch, db)
    pat_id = "11111111-1111-1111-1111-111111111111"
    pt1_uid = "22222222-2222-2222-2222-222222222222"
    target = _future_date(2).isoformat()

    # Happy path: 3 alternate_days sessions
    res = await pd_mod.PhysioDispatchService.create_physio_booking(
        patient_id=pat_id,
        provider_id=pt1_uid,
        mode="home_visit",
        service_ids=["pt_home_session"],
        booking_date=target,
        slot_time="10:00",
        repeat_sessions=3,
        repeat_frequency="alternate_days",
        patient_lat=17.731,
        patient_lng=83.321,
        patient_address="12 MVP Colony",
        payment_method="test_bypass",
    )
    assert res["sessions_count"] == 3
    assert res["series_id"]
    assert res["total_amount"] == 2850.0  # 950 * 3
    assert res["package_summary"]["provider_share_amount"] == 2280.0
    assert len(db.db["bookings"]) == 3
    assert len(db.db["dispatch_requests"]) == 3

    # Rollback test: fail on 2nd booking insert -> zero orphan rows remain!
    db2 = _base_seed()
    _wire_db(monkeypatch, db2)
    insert_calls = {"n": 0}

    def _boom_on_second(table, op, payload):
        if table == "bookings" and op == "insert":
            insert_calls["n"] += 1
            if insert_calls["n"] == 2:
                raise RuntimeError("simulated DB failure mid-series")
        return None

    db2.on_execute = _boom_on_second
    with pytest.raises(pd_mod.PhysioServiceError) as exc:
        await pd_mod.PhysioDispatchService.create_physio_booking(
            patient_id=pat_id,
            provider_id=pt1_uid,
            mode="online",
            service_ids=["pt_tele_rehab"],
            booking_date=target,
            slot_time="11:00",
            repeat_sessions=3,
            repeat_frequency="daily",
            payment_method="test_bypass",
        )
    assert exc.value.status_code == 500
    assert len(db2.db["bookings"]) == 0, "Orphan partial series booking was NOT rolled back!"


# ── 4. Double-booking & max_patients_per_slot capacity guard ────────────────

@pytest.mark.asyncio
async def test_double_booking_and_seat_capacity_guard(monkeypatch):
    db = _base_seed()
    _wire_db(monkeypatch, db)
    target = _future_date(2).isoformat()
    pt1_uid = "22222222-2222-2222-2222-222222222222"

    # in_person has max_patients_per_slot=2 -> seats 1 and 2 succeed, 3rd gets 409!
    b1 = await pd_mod.PhysioDispatchService.create_physio_booking(
        patient_id="pat-a", provider_id=pt1_uid, mode="in_person",
        service_ids=["pt_spine_pain"], booking_date=target, slot_time="10:00", payment_method="test_bypass",
    )
    b2 = await pd_mod.PhysioDispatchService.create_physio_booking(
        patient_id="pat-b", provider_id=pt1_uid, mode="in_person",
        service_ids=["pt_spine_pain"], booking_date=target, slot_time="10:00", payment_method="test_bypass",
    )
    assert b1["success"] and b2["success"]
    seats = {r["slot_seat_index"] for r in db.db["bookings"]}
    assert seats == {1, 2}

    with pytest.raises(pd_mod.SlotConflictError):
        await pd_mod.PhysioDispatchService.create_physio_booking(
            patient_id="pat-c", provider_id=pt1_uid, mode="in_person",
            service_ids=["pt_spine_pain"], booking_date=target, slot_time="10:00", payment_method="test_bypass",
        )

    # Cancelling seat 1 frees it immediately!
    await pd_mod.PhysioDispatchService.cancel_physio_booking(
        booking_id=b1["booking_id"], actor_user_id="pat-a", actor_role="patient",
    )
    b3 = await pd_mod.PhysioDispatchService.create_physio_booking(
        patient_id="pat-c", provider_id=pt1_uid, mode="in_person",
        service_ids=["pt_spine_pain"], booking_date=target, slot_time="10:00", payment_method="test_bypass",
    )
    assert b3["success"] is True


# ── 5. Future direct dispatch survives sweep & never re-fans on decline ─────

@pytest.mark.asyncio
async def test_future_direct_dispatch_survives_sweep_and_never_refans(monkeypatch):
    db = _base_seed()
    _wire_db(monkeypatch, db)
    future_d = _future_date(3).isoformat()
    pt1_uid = "22222222-2222-2222-2222-222222222222"
    pat_id = "11111111-1111-1111-1111-111111111111"

    d_res = await de_mod.UniversalDispatchEngine.create_direct_dispatch(
        patient_id=pat_id,
        provider_id=pt1_uid,
        provider_type="physiotherapist",
        patient_lat=17.731,
        patient_lng=83.321,
        patient_address="12 MVP Colony",
        booking_id=str(uuid.uuid4()),
        service_subtype="pt_home_session",
        scheduled_for=future_d,
        slot_time="11:00",
    )
    assert d_res["success"] is True
    assert d_res["assignment_mode"] == "advance"
    assert d_res["is_direct"] is True

    # Expiry must be >= 60 minutes out (NOT 10 minutes!)
    exp_dt = datetime.fromisoformat(d_res["expires_at"].replace("Z", "+00:00"))
    assert (exp_dt - datetime.now(timezone.utc)).total_seconds() >= 3500

    # Pretend updated_at is 2 hours old -> sweep MUST skip future advance dispatch!
    db.db["dispatch_requests"][0]["updated_at"] = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    sweep = worker_dispatch.expire_stale_dispatches()
    assert sweep["expired"] == 0
    assert db.db["dispatch_requests"][0]["status"] == "provider_notified"

    # Re-fan-out on is_direct=True cancels cleanly instead of fanning to strangers
    # (Celery runs _try_re_fan_out synchronously outside an event loop).
    import asyncio
    await asyncio.to_thread(worker_dispatch._try_re_fan_out, d_res["dispatch_id"])
    assert db.db["dispatch_requests"][0]["status"] == "cancelled"
    assert len(db.db["dispatch_offers"]) == 1  # zero stranger offers created!


# ── 6. dispatch.py: /request service_type, GPS mirror & physio clinical-notes ─

@pytest.mark.asyncio
async def test_dispatch_request_gps_and_clinical_notes_for_physio(monkeypatch):
    db = _base_seed()
    _wire_db(monkeypatch, db)
    pat_id = "11111111-1111-1111-1111-111111111111"
    pt1_uid = "22222222-2222-2222-2222-222222222222"

    # 1. /api/dispatch/request writes valid service_type="physiotherapy"
    req = disp_router.UniversalDispatchRequest(
        provider_type="physiotherapist",
        service_subtype="pt_home_session",
        patient_lat=17.731,
        patient_lng=83.321,
        patient_address="12 MVP Colony",
        patient_address_details={"city": "Visakhapatnam"},
        notes="Knee rehab",
    )
    out = await disp_router.request_dispatch(req, {"sub": pat_id, "role": "patient"})
    assert out["success"] is True
    assert db.db["bookings"][0]["service_type"] == "physiotherapy"
    assert db.db["bookings"][0]["consultation_mode"] == "home_visit"

    # Booking insert failure must NEVER be swallowed (raises 500)
    def _fail_bookings(tbl, op, payload):
        if tbl == "bookings" and op == "insert":
            raise RuntimeError("disk full")
        return None
    db.on_execute = _fail_bookings
    with pytest.raises(HTTPException) as exc:
        await disp_router.request_dispatch(req, {"sub": pat_id, "role": "patient"})
    assert exc.value.status_code == 500
    db.on_execute = None

    # 2. toggle_online & update_location mirror into physiotherapists
    await de_mod.UniversalDispatchEngine.toggle_online(pt1_uid, "physiotherapist", True, lat=17.74, lng=83.33)
    await disp_router.update_location_simple(
        disp_router.SimpleLocationUpdate(lat=17.75, lng=83.34),
        {"sub": pt1_uid, "role": "physiotherapist"},
    )
    pt_row = next(r for r in db.db["physiotherapists"] if r["user_id"] == pt1_uid)
    assert pt_row["is_online"] is True
    assert pt_row["current_lat"] == 17.75 and pt_row["current_lng"] == 83.34

    # 3. clinical-notes allowed for assigned physiotherapist (denied to stranger)
    dr_id = "dr-physio-1"
    db.db["dispatch_requests"].append({
        "id": dr_id, "patient_id": pat_id, "assigned_provider_id": pt1_uid,
        "provider_type": "physiotherapist", "status": "in_progress", "notes": "Initial",
    })
    cn_req = disp_router.ClinicalNotesRequest(
        procedure_notes="Post-TKR mobilization completed",
        affected_region="Right Knee",
        rom_measured_deg=95.0,
        vas_pain_score=4,
        modalities_used=["TENS", "Cryotherapy"],
        exercise_notes="Heel slides 3x10",
    )
    cn_res = await disp_router.record_clinical_notes(dr_id, cn_req, {"sub": pt1_uid, "role": "physiotherapist"})
    assert cn_res["success"] is True
    saved_notes = db.db["dispatch_requests"][-1]["notes"]
    assert "PHYSIO NOTES" in saved_notes and "Right Knee" in saved_notes and "ROM: 95.0" in saved_notes and "VAS: 4/10" in saved_notes

    with pytest.raises(HTTPException) as f_exc:
        await disp_router.record_clinical_notes(dr_id, cn_req, {"sub": "33333333-3333-3333-3333-333333333333", "role": "physiotherapist"})
    assert f_exc.value.status_code == 403


# ── 7. Cancel tiers, reschedule, leave auto-reassign & auto_expire ──────────

@pytest.mark.asyncio
async def test_cancel_policy_tiers_reschedule_and_leave_handling(monkeypatch):
    db = _base_seed()
    _wire_db(monkeypatch, db)
    pat_id = "11111111-1111-1111-1111-111111111111"
    pt1_uid = "22222222-2222-2222-2222-222222222222"
    pt2_uid = "33333333-3333-3333-3333-333333333333"

    now_ist = datetime.now(IST)
    # >24h -> 0% fee
    b_free = {
        "id": "b-free", "patient_id": pat_id, "provider_id": pt1_uid, "service_type": "physiotherapy",
        "consultation_mode": "online", "status": "confirmed", "payment_status": "paid",
        "total_price": 1000.0, "slot_start": (now_ist + timedelta(hours=30)).isoformat(),
    }
    # 6h away -> 10% fee
    b_mid = {
        "id": "b-mid", "patient_id": pat_id, "provider_id": pt1_uid, "service_type": "physiotherapy",
        "consultation_mode": "online", "status": "confirmed", "payment_status": "paid",
        "total_price": 1000.0, "slot_start": (now_ist + timedelta(hours=6)).isoformat(),
    }
    # 1h away -> 20% fee
    b_late = {
        "id": "b-late", "patient_id": pat_id, "provider_id": pt1_uid, "service_type": "physiotherapy",
        "consultation_mode": "online", "status": "confirmed", "payment_status": "paid",
        "total_price": 1000.0, "slot_start": (now_ist + timedelta(hours=1)).isoformat(),
    }
    db.db["bookings"].extend([b_free, b_mid, b_late])
    db.db["consultations"].append({"id": "c-free", "booking_id": "b-free", "status": "waiting"})

    r1 = await pd_mod.PhysioDispatchService.cancel_physio_booking(booking_id="b-free", actor_user_id=pat_id, actor_role="patient")
    r2 = await pd_mod.PhysioDispatchService.cancel_physio_booking(booking_id="b-mid", actor_user_id=pat_id, actor_role="patient")
    r3 = await pd_mod.PhysioDispatchService.cancel_physio_booking(booking_id="b-late", actor_user_id=pat_id, actor_role="patient")
    assert r1["fee_amount"] == 0.0 and r1["refund_eligibility"]["refund_eligible_amount"] == 1000.0
    assert r2["fee_amount"] == 100.0 and r2["refund_eligibility"]["refund_eligible_amount"] == 900.0
    assert r3["fee_amount"] == 200.0 and r3["refund_eligibility"]["refund_eligible_amount"] == 800.0
    # Consultation cascaded to cancelled
    assert db.db["consultations"][0]["status"] == "cancelled"
    # Re-cancel is idempotent
    r1_dup = await pd_mod.PhysioDispatchService.cancel_physio_booking(booking_id="b-free", actor_user_id=pat_id, actor_role="patient")
    assert r1_dup["already_cancelled"] is True

    # Roster leave: auto-assigned dispatch reassigned to pt2; named booking cancelled (NOT silently swapped!)
    tmr = _future_date(1).isoformat()
    db.db["dispatch_requests"].append({
        "id": "dr-auto-tmr", "patient_id": pat_id, "booking_id": "b-auto",
        "provider_type": "physiotherapist", "assigned_provider_id": pt1_uid,
        "scheduled_for": tmr, "slot_time": "10:00", "is_direct": False,
        "assignment_mode": "advance", "status": "provider_accepted",
        "patient_lat": 17.731, "patient_lng": 83.321,
    })
    db.db["bookings"].append({
        "id": "b-named-tmr", "patient_id": pat_id, "provider_id": pt1_uid,
        "service_type": "physiotherapy", "consultation_mode": "home_visit",
        "status": "confirmed", "payment_status": "paid", "total_price": 950.0,
        "slot_start": f"{tmr}T11:00:00+05:30", "collection_date": tmr,
    })
    leave_res = await pd_mod.PhysioDispatchService.set_physio_availability(
        physio_user_id=pt1_uid, target_date_str=tmr, status="leave",
    )
    assert leave_res["reassigned"][0]["assigned_to"] == pt2_uid
    named_row = next(b for b in db.db["bookings"] if b["id"] == "b-named-tmr")
    assert named_row["status"] == "cancelled"  # never silently swapped!
    assert leave_res["named_bookings_cancelled"][0]["refund_eligibility"]["refund_eligible_amount"] == 950.0


@pytest.mark.asyncio
async def test_auto_expire_skips_active_consult_and_expires_old_pending_payment(monkeypatch):
    db = _base_seed()
    _wire_db(monkeypatch, db)
    yest = (datetime.now(IST).date() - timedelta(days=1)).isoformat()
    now_utc = datetime.now(timezone.utc)

    db.db["bookings"].extend([
        {
            "id": "b-active-consult", "patient_id": "p1", "provider_id": "pt1",
            "service_type": "physiotherapy", "consultation_mode": "online",
            "status": "confirmed", "slot_start": f"{yest}T10:00:00+05:30",
        },
        {
            "id": "b-unpaid-stale", "patient_id": "p1", "provider_id": "pt1",
            "service_type": "physiotherapy", "consultation_mode": "online",
            "status": "pending_payment", "payment_status": "pending",
            "created_at": (now_utc - timedelta(minutes=25)).isoformat(),
            "slot_start": f"{_future_date(2).isoformat()}T10:00:00+05:30",
        },
    ])
    db.db["consultations"].append({"id": "c-active", "booking_id": "b-active-consult", "status": "in_progress"})

    expired = bk_router.auto_expire_stale_bookings()
    assert expired == 1
    by_id = {b["id"]: b for b in db.db["bookings"]}
    assert by_id["b-active-consult"]["status"] == "confirmed"
    assert by_id["b-unpaid-stale"]["status"] == "expired"


# ── 8. Legacy /api/bookings guards & on-demand queue visibility ─────────────

@pytest.mark.asyncio
async def test_legacy_bookings_physio_guards_and_null_slot_queue(monkeypatch):
    db = _base_seed()
    notifs, _ = _wire_db(monkeypatch, db)
    pat_id = "11111111-1111-1111-1111-111111111111"
    pt1_uid = "22222222-2222-2222-2222-222222222222"
    target = _future_date(2).isoformat()

    # Reject pending placeholder slot for physiotherapy
    with pytest.raises(HTTPException) as exc1:
        await bk_router.create_booking(
            BookingCreate(
                provider_id=pt1_uid,
                provider_type="physiotherapist",
                service_type=ServiceType.PHYSIOTHERAPY,
                slot_id=f"{pt1_uid}|{target}|pending",
                preferred_date=target,
                consultation_mode="online",
                total_price=420.0,
            ),
            current_user={"sub": pat_id, "role": "patient"},
        )
    assert exc1.value.status_code == 422

    # Enforce service_radius_km on legacy home_visit
    with pytest.raises(HTTPException) as exc2:
        await bk_router.create_booking(
            BookingCreate(
                provider_id=pt1_uid,
                provider_type="physiotherapist",
                service_type=ServiceType.PHYSIOTHERAPY,
                slot_id=f"{pt1_uid}|{target}|10:00",
                consultation_mode="home_visit",
                collection_lat=18.2,
                collection_lng=83.32,
                collection_address="Too far",
                total_price=900.0,
            ),
            current_user={"sub": pat_id, "role": "patient"},
        )
    assert exc2.value.status_code == 422

    # Valid legacy online booking sends physio-accurate notification & URL
    ok = await bk_router.create_booking(
        BookingCreate(
            provider_id="pt-prof-1",  # profile id resolved to user_id!
            provider_type="physiotherapist",
            service_type=ServiceType.PHYSIOTHERAPY,
            slot_id=f"pt-prof-1|{target}|10:00",
            consultation_mode="online",
            selected_tests=["pt_tele_rehab"],
            total_price=420.0,
        ),
        current_user={"sub": pat_id, "role": "patient"},
    )
    assert ok.success is True
    assert ok.data["total_price"] == 420.0
    assert ok.data["provider_id"] == pt1_uid
    pt_notifs = [n for n in notifs if n.get("user_id") == pt1_uid]
    assert pt_notifs and pt_notifs[-1]["title"] == "New Physiotherapy Video Session"
    assert "/dashboard/physiotherapist/consult/" in pt_notifs[-1]["data"]["action_url"]

    # On-demand booking with slot_start=None appears in provider today queue
    db.db["bookings"].append({
        "id": "b-ondemand", "patient_id": pat_id, "provider_id": pt1_uid,
        "provider_type": "physiotherapist", "service_type": "physiotherapy",
        "consultation_mode": "home_visit", "status": "confirmed",
        "slot_start": None, "created_at": datetime.now(IST).isoformat(),
    })
    q = await bk_router.get_provider_today_bookings(
        timeframe="today", date=None, current_user={"sub": pt1_uid, "role": "physiotherapist"},
    )
    assert any(b["id"] == "b-ondemand" for b in q.data["bookings"])


# ── 9. Physiotherapy Center org member linking ──────────────────────────────

@pytest.mark.asyncio
async def test_physio_center_org_member_crud_and_branches(monkeypatch):
    db = _base_seed()
    _wire_db(monkeypatch, db)
    org_owner = "org-owner-1"
    org_id = "org-physio-1"
    pt1_uid = "22222222-2222-2222-2222-222222222222"
    pt_persona_uid = "55555555-5555-5555-5555-555555555555"

    db.db["users"].append({"id": org_owner, "full_name": "Vizag Physio Hub", "email": "hub@example.com", "role": "organization", "city": "Visakhapatnam", "address": "MVP Main Rd", "is_active": True})
    db.db["organizations"] = [{"id": org_id, "user_id": org_owner, "organization_name": "Vizag Physio Hub", "organization_type": "physiotherapy_center", "verification_status": "verified"}]
    db.db["organization_members"] = []
    db.db["organization_doctors"] = []
    db.db["provider_branches"] = []

    # Reject linking test persona
    with pytest.raises(HTTPException) as exc:
        await pm_router.org_add_member(
            pm_router.OrgMemberAdd(member_user_id=pt_persona_uid, member_role="physiotherapist"),
            current_user={"sub": org_owner, "role": "organization"},
        )
    assert exc.value.status_code == 422

    # Link verified physiotherapist
    added = await pm_router.org_add_member(
        pm_router.OrgMemberAdd(member_user_id=pt1_uid, member_role="physiotherapist", home_visit_fee=999.0),
        current_user={"sub": org_owner, "role": "organization"},
    )
    assert added["success"] is True
    assert added["member"]["member_role"] == "physiotherapist"

    listed = await pm_router.org_list_members(role="physiotherapist", current_user={"sub": org_owner, "role": "organization"})
    assert listed["count"] == 1

    # Linked branches now include the physiotherapy_center!
    branches = await pm_router.get_my_linked_branches(current_user={"sub": pt1_uid, "role": "physiotherapist"})
    assert any(b["organization_id"] == org_id for b in branches["branches"])

    # Soft-remove member
    removed = await pm_router.org_remove_member(pt1_uid, current_user={"sub": org_owner, "role": "organization"})
    assert removed["success"] is True
    listed_after = await pm_router.org_list_members(role="physiotherapist", current_user={"sub": org_owner, "role": "organization"})
    assert listed_after["count"] == 0


# ── 10. Reschedule, tracking OTP privacy, _fallback_find & series cancel ────

@pytest.mark.asyncio
async def test_reschedule_tracking_otp_privacy_fallback_find_and_series_cancel(monkeypatch):
    db = _base_seed()
    _wire_db(monkeypatch, db)
    pat_id = "11111111-1111-1111-1111-111111111111"
    pt1_uid = "22222222-2222-2222-2222-222222222222"
    d1 = _future_date(2).isoformat()
    d2 = _future_date(4).isoformat()

    # Create 2-session home_visit series
    res = await pd_mod.PhysioDispatchService.create_physio_booking(
        patient_id=pat_id, provider_id=pt1_uid, mode="home_visit",
        service_ids=["pt_home_session"], booking_date=d1, slot_time="10:00",
        repeat_sessions=2, repeat_frequency="alternate_days",
        patient_lat=17.731, patient_lng=83.321, patient_address="12 MVP Colony",
        payment_method="test_bypass",
    )
    b1_id = res["booking_id"]
    dr_id = res["dispatch_id"]
    # Stamp OTP on dispatch row to confirm patient sees it & provider does NOT
    for d in db.db["dispatch_requests"]:
        if d["id"] == dr_id:
            d["patient_otp"] = "482910"
            d["verification_otp"] = "hashed-secret"

    pat_track = await pd_mod.PhysioDispatchService.get_booking_tracking(
        booking_id=b1_id, actor_user_id=pat_id, actor_role="patient",
    )
    pt_track = await pd_mod.PhysioDispatchService.get_booking_tracking(
        booking_id=b1_id, actor_user_id=pt1_uid, actor_role="physiotherapist",
    )
    assert pat_track["dispatch"]["patient_otp"] == "482910"
    assert "verification_otp" not in pat_track["dispatch"]
    assert "patient_otp" not in pt_track["dispatch"]
    assert "verification_otp" not in pt_track["dispatch"]
    assert len(pat_track["series_sessions"]) == 2

    # Reschedule session 1 -> cancels old dispatch & creates new one
    rs = await pd_mod.PhysioDispatchService.reschedule_physio_booking(
        booking_id=b1_id, actor_user_id=pat_id, actor_role="patient",
        new_date=d2, new_slot_time="14:00", reason="Need afternoon slot",
    )
    assert rs["success"] is True
    old_dr = next(d for d in db.db["dispatch_requests"] if d["id"] == dr_id)
    assert old_dr["status"] == "cancelled"
    assert rs["dispatch"]["dispatch_id"] != dr_id

    # Series cancel cancels both remaining sessions
    sc = await pd_mod.PhysioDispatchService.cancel_physio_booking(
        booking_id=b1_id, actor_user_id=pat_id, actor_role="patient", cancel_series=True,
    )
    assert sc["cancelled_count"] == 2
    assert all(b["status"] == "cancelled" for b in db.db["bookings"])

    # _fallback_find supports physiotherapist
    fb = await de_mod.UniversalDispatchEngine._fallback_find("physiotherapist", 17.73, 83.32)
    fb_uids = {r["user_id"] for r in fb}
    assert pt1_uid in fb_uids

