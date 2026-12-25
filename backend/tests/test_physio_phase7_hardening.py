"""
Phase 7 Regression Suite — Production-Level Hardening & Financial/Safety Closure.

Tests all P0/P1 invariants with isolated in-memory Supabase doubles (zero external I/O):
1. Testing Mode hard-locked OFF in APP_ENV=production (403 even with stale DB flag),
   while remaining enabled in development and staging.
2. process_pending_settlements skips test_bypass/waived/cash, queues pending_payout
   (never completed or wallet-debited without transfer confirmation), and calculates
   net unrefunded completed payout for multi-session series.
3. PaymentService.create_order returns platform_fee & provider_payout and fails closed
   if DB payments insert errors.
4. initiate_refund fails closed on prior-refund read error, skips test_bypass/waived,
   triggers idempotent refund_clawback debit + OpsAlert for credited/settled payments,
   and refund.processed webhook flips payments.status="refunded" once full amount is completed.
5. complete_physio_session is idempotent under repeated/concurrent calls (single wallet credit)
   and records provider_commission_receivables on cash_on_visit without wallet credit.
6. POST /api/telemed/start blocks bookingless patient calls (402).
7. POST /api/bookings enforces require_upfront_payment["therapy"]; PATCH /status guards
   pending_payment -> confirmed/completed; PATCH /complete enforces doorstep OTP guard.
8. reschedule_physio_booking blocks en_route/arrived dispatches and past dates when unassigned.
9. get_booking_tracking redacts patient_address/lat/lng while dispatch is provider_notified.
10. sanitize_selected_scope raises ValueError on non-empty invalid scope.
11. get_pending_offers and get_my_tasks return 503 when supabase is None.
12. TelephonyService.provision_masked_session never fabricates a fake dialable number.
"""
from __future__ import annotations

import copy
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app.middleware.auth import get_current_user
from app.routers import bookings as bk_router
from app.routers import dispatch as dispatch_router
from app.routers import payments as payments_router
from app.routers import physio as physio_router
from app.routers import telemedicine as telemed_router
from app.services import payment as payment_mod
from app.services import payment_controls as pc_mod
from app.services import physio_dispatch as pd_mod
from app.services import wallet as wallet_mod
from app.services.payment import PaymentService
from app.services.payment_controls import PaymentControlsService
from app.services.physio_dispatch import (
    ForbiddenPhysioError,
    PhysioDispatchService,
    PhysioServiceError,
    ValidationRuleError,
    resolve_physio_price,
)
from app.services.scope_catalogs import sanitize_selected_scope
from app.services.telephony import TelephonyService
from app.workers.tasks import payments as payments_worker

IST = timezone(timedelta(hours=5, minutes=30))
client = TestClient(app)


# ─── In-memory Supabase Test Double ──────────────────────────────────────────

class _FakeTable:
    def __init__(self, db: _FakeDB, name: str):
        self.db = db
        self.name = name
        self._op = "select"
        self._payload = None
        self._filters = []
        self._limit = None
        self._order = None

    def select(self, *_a, **_kw):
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
        self._filters.append(("eq", col, val))
        return self

    def neq(self, col, val):
        self._filters.append(("neq", col, val))
        return self

    def in_(self, col, vals):
        self._filters.append(("in", col, set(vals or [])))
        return self

    def gte(self, col, val):
        self._filters.append(("gte", col, val))
        return self

    def lte(self, col, val):
        self._filters.append(("lte", col, val))
        return self

    def or_(self, expr: str):
        self._filters.append(("or", "", expr))
        return self

    def is_(self, col, val):
        self._filters.append(("is", col, val))
        return self

    def order(self, col, desc=False):
        self._order = (col, desc)
        return self

    def limit(self, n):
        self._limit = n
        return self

    @property
    def not_(self):
        return _NotProxy(self)

    def _matches(self, row: dict) -> bool:
        for op, col, val in self._filters:
            rv = row.get(col)
            if op == "eq" and rv != val:
                return False
            if op == "neq" and rv == val:
                return False
            if op == "in" and rv not in val:
                return False
            if op == "not_in" and rv in val:
                return False
            if op == "is":
                if val == "null" and rv is not None:
                    return False
                if val != "null" and rv != val:
                    return False
            if op == "gte":
                if rv is None or str(rv) < str(val):
                    return False
            if op == "lte":
                if rv is None or str(rv) > str(val):
                    return False
            if op == "or":
                clauses = [c.strip() for c in str(val).split(",") if c.strip()]
                ok_any = False
                for cl in clauses:
                    if ".eq." in cl:
                        c_col, c_val = cl.split(".eq.", 1)
                        if str(row.get(c_col)) == c_val:
                            ok_any = True
                            break
                if not ok_any:
                    return False
        return True

    def execute(self):
        if self.name in self.db.fail_tables.get(self._op, set()):
            raise RuntimeError(f"Simulated {self._op} failure on {self.name}")

        rows = self.db.tables.setdefault(self.name, [])
        if self._op == "insert":
            items = self._payload if isinstance(self._payload, list) else [self._payload]
            inserted = []
            for item in items:
                c = copy.deepcopy(item)
                if "id" not in c:
                    c["id"] = f"{self.name}-{len(rows) + 1}"
                rows.append(c)
                inserted.append(copy.deepcopy(c))
            return SimpleNamespace(data=inserted)

        if self._op == "update":
            updated = []
            for r in rows:
                if self._matches(r):
                    r.update(copy.deepcopy(self._payload))
                    updated.append(copy.deepcopy(r))
            return SimpleNamespace(data=updated)

        if self._op == "delete":
            kept = []
            removed = []
            for r in rows:
                if self._matches(r):
                    removed.append(copy.deepcopy(r))
                else:
                    kept.append(r)
            self.db.tables[self.name] = kept
            return SimpleNamespace(data=removed)

        matched = [copy.deepcopy(r) for r in rows if self._matches(r)]
        if self._order:
            col, desc = self._order
            matched.sort(key=lambda r: str(r.get(col) or ""), reverse=desc)
        if self._limit is not None:
            matched = matched[: self._limit]
        return SimpleNamespace(data=matched)


class _NotProxy:
    def __init__(self, tbl: _FakeTable):
        self._tbl = tbl

    def in_(self, col, vals):
        self._tbl._filters.append(("not_in", col, set(vals or [])))
        return self._tbl


class _FakeDB:
    def __init__(self, seed: dict | None = None):
        self.tables: dict[str, list[dict]] = copy.deepcopy(seed or {})
        self.fail_tables: dict[str, set[str]] = {}

    def table(self, name: str) -> _FakeTable:
        return _FakeTable(self, name)


def _future_date(days: int = 3) -> str:
    return (datetime.now(IST).date() + timedelta(days=days)).isoformat()


def _physio_seed() -> dict:
    pt_uid = "pt-user-1"
    pat_uid = "pat-user-1"
    return {
        "users": [
            {"id": pat_uid, "full_name": "Asha Patient", "email": "asha@example.com", "role": "patient", "city": "Visakhapatnam", "district": "Visakhapatnam", "is_active": True},
            {"id": pt_uid, "full_name": "Dr. Kavya Physio", "email": "kavya@example.com", "role": "physiotherapist", "city": "Visakhapatnam", "district": "Visakhapatnam", "is_active": True},
        ],
        "physiotherapists": [
            {
                "id": "pt-prof-1",
                "user_id": pt_uid,
                "verification_status": "verified",
                "available_for_online": True,
                "available_for_home_visit": True,
                "consultation_mode": "both",
                "is_online": True,
                "base_lat": 17.731,
                "base_lng": 83.321,
                "service_radius_km": 15.0,
                "home_visit_lead_minutes": 60,
                "max_daily_home_visits": 8,
                "consultation_fee": 450.0,
                "home_visit_fee": 900.0,
                "walkin_fee": 550.0,
                "scope_of_services": [
                    {"id": "pt_home_session", "service_name": "Physiotherapy Home Care Session", "modality": "home", "custom_price": 900.0, "is_active": True},
                    {"id": "pt_knee_rehab", "service_name": "Knee ACL Rehab Session", "modality": "hybrid", "custom_price": 1000.0, "is_active": True},
                    {"id": "pt_tele_rehab", "service_name": "Tele-Rehab Video Consultation", "modality": "online", "custom_price": 450.0, "is_active": True},
                ],
            }
        ],
        "provider_settings": [{"provider_user_id": pt_uid, "is_listed": True}],
        "doctor_availability": [
            {"id": f"av-h-{dow}", "doctor_id": pt_uid, "day_of_week": dow, "start_time": "08:00", "end_time": "18:00", "slot_duration_minutes": 60, "consultation_mode": "home_visit", "max_patients_per_slot": 1, "is_active": True}
            for dow in range(7)
        ] + [
            {"id": f"av-o-{dow}", "doctor_id": pt_uid, "day_of_week": dow, "start_time": "08:00", "end_time": "18:00", "slot_duration_minutes": 60, "consultation_mode": "online", "max_patients_per_slot": 1, "is_active": True}
            for dow in range(7)
        ],
        "bookings": [],
        "payments": [],
        "payment_refunds": [],
        "settlements": [],
        "wallet_transactions": [],
        "provider_wallets": [],
        "provider_commission_receivables": [],
        "dispatch_requests": [],
        "dispatch_offers": [],
        "consultations": [],
        "physio_roster": [],
        "platform_settings": [
            {
                "key": "payment_controls",
                "value": {
                    "payments_enabled": True,
                    "testing_bypass_enabled": True,  # stale DB flag!
                    "online_razorpay_enabled": True,
                    "cash_on_visit_enabled": True,
                    "platform_fee_percent": 20,
                    "require_upfront_payment": {"therapy": True, "consultation": False},
                },
            }
        ],
    }


@pytest.fixture(autouse=True)
def _cleanup_overrides():
    yield
    app.dependency_overrides.clear()


# ─── 1. Testing Mode hard-lock in production vs dev/staging ──────────────────

def test_production_hard_locks_testing_bypass_off(monkeypatch):
    db = _FakeDB(_physio_seed())
    monkeypatch.setattr(settings, "APP_ENV", "production")
    monkeypatch.setattr(pc_mod, "supabase", db)
    monkeypatch.setattr(payments_router, "supabase", db)
    monkeypatch.setattr(pd_mod, "supabase", db)

    # Even though platform_settings has testing_bypass_enabled=True in DB, production forces False
    controls = PaymentControlsService.get_controls()
    assert controls["testing_bypass_enabled"] is False

    # Updating testing_bypass_enabled=True in production raises PermissionError
    with pytest.raises(PermissionError):
        PaymentControlsService.update_controls({"testing_bypass_enabled": True}, admin_id="admin-1")

    # POST /api/payments/test-confirm returns 403 in production
    app.dependency_overrides[get_current_user] = lambda: {"sub": "pat-user-1", "role": "patient"}
    res = client.post("/api/payments/test-confirm", json={"booking_id": "bk-any"})
    assert res.status_code == 403


@pytest.mark.asyncio
async def test_prod_blocks_test_bypass_booking_while_staging_and_dev_allow(monkeypatch):
    db = _physio_seed()
    fake = _FakeDB(db)
    monkeypatch.setattr(pc_mod, "supabase", fake)
    monkeypatch.setattr(pd_mod, "supabase", fake)

    target = _future_date(2)
    monkeypatch.setattr(settings, "APP_ENV", "production")
    with pytest.raises(ForbiddenPhysioError):
        await PhysioDispatchService.create_physio_booking(
            patient_id="pat-user-1",
            mode="online",
            booking_date=target,
            slot_time="10:00",
            provider_id="pt-user-1",
            service_ids=["pt_tele_rehab"],
            payment_method="test_bypass",
        )

    for env in ("development", "staging"):
        monkeypatch.setattr(settings, "APP_ENV", env)
        with patch.object(pd_mod, "_send_booking_party_alerts", new=AsyncMock()):
            res = await PhysioDispatchService.create_physio_booking(
                patient_id="pat-user-1",
                mode="online",
                booking_date=_future_date(3 if env == "development" else 4),
                slot_time="10:00",
                provider_id="pt-user-1",
                service_ids=["pt_tele_rehab"],
                payment_method="test_bypass",
            )
        assert res["success"] is True
        assert res["payment_status"] == "test_bypass"
        assert res["requires_payment"] is False


# ─── 2. Settlements: exclude bypass/waived/cash, queue pending_payout, net series ─

def test_process_pending_settlements_hardening(monkeypatch):
    fake = _FakeDB({
        "bookings": [
            {"id": "s-1", "series_id": "ser-1", "status": "completed", "final_amount": 1000.0},
            {"id": "s-2", "series_id": "ser-1", "status": "completed", "final_amount": 1000.0},  # refunded!
            {"id": "s-3", "series_id": "ser-1", "status": "confirmed", "final_amount": 1000.0},  # not completed yet
        ],
        "payments": [
            {"id": "pay-bypass", "provider_id": "pt-1", "booking_id": "b-0", "amount": 500, "provider_payout": 400, "gateway": "test_bypass", "payment_method": "test_bypass", "razorpay_order_id": "test_bypass_123", "status": "captured"},
            {"id": "pay-waived", "provider_id": "pt-1", "booking_id": "b-1", "amount": 500, "provider_payout": 400, "gateway": "waived", "payment_method": "waived", "status": "captured"},
            {"id": "pay-cash", "provider_id": "pt-1", "booking_id": "b-2", "amount": 500, "provider_payout": 400, "gateway": "cash", "payment_method": "cash", "status": "captured"},
            {"id": "pay-series", "provider_id": "pt-1", "booking_id": "s-1", "amount": 3000, "provider_payout": 2400, "gateway": "razorpay", "payment_method": "online", "razorpay_order_id": "order_real_1", "status": "captured", "wallet_credited": True},
        ],
        "payment_refunds": [
            {"id": "ref-s2", "payment_id": "pay-series", "booking_id": "s-2", "amount": 1000.0, "status": "completed"},
        ],
        "settlements": [],
        "wallet_transactions": [],
        "provider_wallets": [{"provider_user_id": "pt-1", "balance": 800.0, "on_hold": False}],
    })
    monkeypatch.setattr(payments_worker, "supabase", fake)
    monkeypatch.setattr(wallet_mod, "supabase", fake)

    with patch("app.services.marketplace.PricingService.platform_fee_pct", return_value=20.0):
        out = payments_worker.process_pending_settlements.run()

    assert out["queued"] == 1
    assert out["settled"] == 0
    assert out["skipped"] == 3
    assert len(fake.tables["settlements"]) == 1
    s_row = fake.tables["settlements"][0]
    assert s_row["status"] == "pending_payout"
    # Only s-1 is completed & unrefunded (80% of 1000 = 800), NOT raw 2400!
    assert s_row["amount"] == 800.0
    # Payment NOT marked settled & wallet NOT debited yet!
    pay_series = [p for p in fake.tables["payments"] if p["id"] == "pay-series"][0]
    assert pay_series["status"] == "captured"
    assert len(fake.tables["wallet_transactions"]) == 0


# ─── 3. PaymentService.create_order split fields & fail-closed DB insert ─────

def test_create_order_returns_split_and_fails_on_db_insert_error(monkeypatch):
    fake = _FakeDB({"payments": []})
    monkeypatch.setattr(payment_mod, "supabase", fake)
    monkeypatch.setattr(settings, "APP_ENV", "development")
    monkeypatch.setattr(settings, "ENABLE_DEV_MOCK_PAYMENT", True)
    monkeypatch.setattr(settings, "RAZORPAY_KEY_ID", "")
    monkeypatch.setattr(settings, "RAZORPAY_KEY_SECRET", "")

    with patch("app.services.marketplace.PricingService.platform_fee_pct", return_value=20.0):
        order = PaymentService.create_order(amount=1000.0, booking_id="b-1", patient_id="p-1", provider_id="pt-1")
    assert order["platform_fee"] == 200.0
    assert order["provider_payout"] == 800.0
    assert len(fake.tables["payments"]) == 1

    # Fail closed if DB insert fails
    fake.fail_tables["insert"] = {"payments"}
    with patch("app.services.marketplace.PricingService.platform_fee_pct", return_value=20.0):
        with pytest.raises(RuntimeError, match="Failed to persist payment order"):
            PaymentService.create_order(amount=1000.0, booking_id="b-2", patient_id="p-1", provider_id="pt-1")


# ─── 4. initiate_refund fail-closed, clawback, and refund.processed webhook ───

def test_initiate_refund_fails_closed_skips_bypass_and_claws_back(monkeypatch):
    fake = _FakeDB({
        "bookings": [
            {"id": "b-bypass", "patient_id": "p-1", "service_type": "physiotherapy", "final_amount": 900.0, "total_price": 900.0},
            {"id": "b-paid", "patient_id": "p-1", "service_type": "consultation", "final_amount": 1000.0, "total_price": 1000.0},
        ],
        "payments": [
            {"id": "pay-b", "booking_id": "b-bypass", "patient_id": "p-1", "provider_id": "pt-1", "amount": 900.0, "gateway": "test_bypass", "status": "captured"},
            {"id": "pay-r", "booking_id": "b-paid", "patient_id": "p-1", "provider_id": "pt-1", "amount": 1000.0, "gateway": "razorpay", "razorpay_payment_id": "pay_rz_1", "status": "settled"},
        ],
        "payment_refunds": [],
        "wallet_transactions": [
            {"id": "wt-1", "provider_user_id": "pt-1", "booking_id": "b-paid", "direction": "credit", "reason": "service_payout", "amount": 800.0},
        ],
        "provider_wallets": [{"provider_user_id": "pt-1", "balance": 800.0}],
    })
    monkeypatch.setattr(payment_mod, "supabase", fake)
    monkeypatch.setattr(wallet_mod, "supabase", fake)

    # Skips test_bypass cleanly
    skip_res = PaymentService.initiate_refund(booking_id="b-bypass", reason="cancel")
    assert skip_res["success"] is True and skip_res["skipped"] is True

    # Fail closed if reading payment_refunds fails during prior-sum check
    fake_err = _FakeDB(copy.deepcopy(fake.tables))
    call_count = {"n": 0}
    orig_table = fake_err.table

    def _flaky_table(name):
        t = orig_table(name)
        if name == "payment_refunds":
            orig_exec = t.execute

            def _exec():
                call_count["n"] += 1
                if call_count["n"] == 2:
                    raise RuntimeError("DB timeout on sum")
                return orig_exec()

            t.execute = _exec
        return t

    fake_err.table = _flaky_table
    monkeypatch.setattr(payment_mod, "supabase", fake_err)
    fail_res = PaymentService.initiate_refund(booking_id="b-paid", reason="cancel")
    assert fail_res["success"] is False and fail_res["status"] == "failed"

    # Successful refund on settled+credited payment triggers idempotent clawback debit + OpsAlert
    monkeypatch.setattr(payment_mod, "supabase", fake)
    mock_rz = MagicMock()
    mock_rz.payment.refund.return_value = {"id": "rfnd_1", "status": "processing"}
    with patch.object(payment_mod, "_get_razorpay_client", return_value=mock_rz), \
         patch("app.services.ops_alerts.OpsAlertService.create_alert") as mock_alert, \
         patch("app.services.marketplace.PricingService.platform_fee_pct", return_value=20.0):
        ok_res = PaymentService.initiate_refund(booking_id="b-paid", reason="dispute")
    assert ok_res["success"] is True
    assert ok_res["clawback"]["success"] is True
    assert any(t["reason"] == "refund_clawback" and t["direction"] == "debit" for t in fake.tables["wallet_transactions"])
    mock_alert.assert_called_once()

    # refund.processed webhook flips payments.status -> refunded once completed sum covers total
    wh = PaymentService.handle_razorpay_webhook({
        "event": "refund.processed",
        "payload": {"refund": {"entity": {"id": "rfnd_1"}}},
    })
    assert wh["handled"] is True and wh["status"] == "completed"
    pay_r = [p for p in fake.tables["payments"] if p["id"] == "pay-r"][0]
    assert pay_r["status"] == "refunded"


# ─── 5. complete_physio_session idempotency & cash_on_visit receivable ──────

@pytest.mark.asyncio
async def test_complete_physio_session_idempotent_and_cash_receivable(monkeypatch):
    seed = _physio_seed()
    seed["bookings"] = [
        {"id": "bk-online", "patient_id": "pat-user-1", "provider_id": "pt-user-1", "service_type": "physiotherapy", "consultation_mode": "online", "status": "confirmed", "payment_method": "online", "payment_status": "paid", "final_amount": 500.0, "total_price": 500.0},
        {"id": "bk-cash", "patient_id": "pat-user-1", "provider_id": "pt-user-1", "service_type": "physiotherapy", "consultation_mode": "in_person", "status": "confirmed", "payment_method": "cash_on_visit", "payment_status": "pay_on_visit", "final_amount": 600.0, "total_price": 600.0},
    ]
    seed["payments"] = [
        {"id": "pay-onl", "booking_id": "bk-online", "patient_id": "pat-user-1", "provider_id": "pt-user-1", "amount": 500.0, "gateway": "razorpay", "status": "captured"},
    ]
    fake = _FakeDB(seed)
    monkeypatch.setattr(physio_router, "supabase", fake)
    monkeypatch.setattr(pd_mod, "supabase", fake)
    monkeypatch.setattr(payment_mod, "supabase", fake)
    monkeypatch.setattr(wallet_mod, "supabase", fake)

    caller = {"sub": "pt-user-1", "role": "physiotherapist"}
    with patch("app.services.notification_engine.NotificationEngine.send_multi", new=AsyncMock()), \
         patch("app.services.marketplace.PricingService.platform_fee_pct", return_value=20.0):
        r1 = await physio_router.complete_physio_session("bk-online", None, current_user=caller)
        r2 = await physio_router.complete_physio_session("bk-online", None, current_user=caller)
        rc = await physio_router.complete_physio_session("bk-cash", None, current_user=caller)

    assert r1["already_completed"] is False and r1["payout"]["wallet_credited"] is True
    assert r2["already_completed"] is True and r2["payout"]["duplicate"] is True
    credits = [t for t in fake.tables["wallet_transactions"] if t["booking_id"] == "bk-online" and t["reason"] == "service_payout"]
    assert len(credits) == 1 and credits[0]["amount"] == 400.0

    # cash_on_visit never credits wallet and creates a single receivable row
    assert rc["payout"]["wallet_credited"] is False
    assert rc["payout"]["receivable_recorded"] is True
    assert len(fake.tables["provider_commission_receivables"]) == 1
    assert fake.tables["provider_commission_receivables"][0]["commission_amount"] == 120.0


# ─── 6. Telemedicine blocks bookingless patient call ─────────────────────────

def test_telemed_start_blocks_bookingless_patient_call(monkeypatch):
    fake = _FakeDB(_physio_seed())
    monkeypatch.setattr(telemed_router, "supabase", fake)
    app.dependency_overrides[get_current_user] = lambda: {"sub": "pat-user-1", "role": "patient"}
    res = client.post("/api/telemed/start", json={"doctor_id": "pt-user-1", "consent_given": True})
    assert res.status_code == 402


# ─── 7. bookings.py upfront therapy check, pending_payment & OTP guards ──────

@pytest.mark.asyncio
async def test_bookings_physio_upfront_pending_payment_and_otp_guards(monkeypatch):
    fake = _FakeDB(_physio_seed())
    monkeypatch.setattr(bk_router, "supabase", fake)
    monkeypatch.setattr(pd_mod, "supabase", fake)
    monkeypatch.setattr(pc_mod, "supabase", fake)
    monkeypatch.setattr(settings, "APP_ENV", "production")

    from app.models.schemas import BookingCreate, BookingStatus, ServiceType

    target = _future_date(2)
    res = await bk_router.create_booking(
        BookingCreate(
            provider_id="pt-user-1",
            provider_type="physiotherapist",
            service_type=ServiceType.PHYSIOTHERAPY,
            slot_id=f"pt-user-1|{target}|10:00",
            consultation_mode="online",
            selected_tests=["pt_tele_rehab"],
            total_price=450.0,
        ),
        current_user={"sub": "pat-user-1", "role": "patient"},
    )
    assert res.success is True
    assert res.data["status"] == "pending_payment"
    assert res.data["requires_payment"] is True
    bid = res.data["booking_id"]

    # Non-admin cannot patch pending_payment -> confirmed or completed
    app.dependency_overrides[get_current_user] = lambda: {"sub": "pt-user-1", "role": "physiotherapist"}
    assert client.patch(f"/api/bookings/{bid}/status?status=confirmed").status_code == 403
    assert client.patch(f"/api/bookings/{bid}/status?status=completed").status_code == 409

    # PATCH /bookings/{id}/complete enforces doorstep OTP guard
    fake.tables["bookings"].append({
        "id": "bk-door", "patient_id": "pat-user-1", "provider_id": "pt-user-1",
        "service_type": "physiotherapy", "consultation_mode": "home_visit", "status": "confirmed",
    })
    fake.tables["dispatch_requests"].append({
        "id": "dr-door", "booking_id": "bk-door", "assigned_provider_id": "pt-user-1", "status": "arrived",
    })
    assert client.patch("/api/bookings/bk-door/complete").status_code == 409


# ─── 8 & 9. reschedule guards, address redaction, NOW+series, missing GPS ────

@pytest.mark.asyncio
async def test_physio_reschedule_redaction_and_validation_guards(monkeypatch):
    fake = _FakeDB(_physio_seed())
    monkeypatch.setattr(pd_mod, "supabase", fake)

    # Reject NOW with repeat_sessions > 1
    with pytest.raises(ValidationRuleError, match="NOW"):
        await PhysioDispatchService.create_physio_booking(
            patient_id="pat-user-1", mode="home_visit", booking_date=_future_date(0),
            slot_time="NOW", repeat_sessions=3, patient_lat=17.73, patient_lng=83.32,
        )

    # Reject home_visit without GPS coordinates
    with pytest.raises(ValidationRuleError, match="pin|GPS"):
        await PhysioDispatchService.create_physio_booking(
            patient_id="pat-user-1", mode="home_visit", booking_date=_future_date(2),
            slot_time="10:00", provider_id="pt-user-1", patient_address="No pin address",
        )

    # Reject ambiguous fuzzy substring token in resolve_physio_price
    with pytest.raises(ValidationRuleError):
        resolve_physio_price(
            provider_profile=fake.tables["physiotherapists"][0],
            provider_user_id="pt-user-1",
            mode="online",
            service_ids=["knee"],
        )

    # Reject reschedule when dispatch is en_route and reject past date when unassigned
    future_slot = f"{_future_date(2)}T10:00:00+05:30"
    fake.tables["bookings"].extend([
        {"id": "bk-enroute", "patient_id": "pat-user-1", "provider_id": "pt-user-1", "consultation_mode": "home_visit", "status": "confirmed", "slot_start": future_slot},
        {"id": "bk-unassigned", "patient_id": "pat-user-1", "provider_id": None, "consultation_mode": "home_visit", "status": "confirmed", "slot_start": future_slot},
    ])
    fake.tables["dispatch_requests"].append({
        "id": "dr-enroute", "booking_id": "bk-enroute", "assigned_provider_id": "pt-user-1",
        "status": "en_route", "patient_address": "123 Secret Street", "patient_lat": 17.73, "patient_lng": 83.32,
    })
    with pytest.raises(PhysioServiceError) as exc_er:
        await PhysioDispatchService.reschedule_physio_booking(
            booking_id="bk-enroute", actor_user_id="pat-user-1", actor_role="patient",
            new_date=_future_date(3), new_slot_time="11:00",
        )
    assert exc_er.value.status_code == 409

    with pytest.raises(ValidationRuleError, match="past"):
        await PhysioDispatchService.reschedule_physio_booking(
            booking_id="bk-unassigned", actor_user_id="pat-user-1", actor_role="patient",
            new_date=_future_date(-1), new_slot_time="11:00",
        )

    # Redact address/GPS when dispatch status == provider_notified
    fake.tables["bookings"].append({
        "id": "bk-unacc", "patient_id": "pat-user-1", "provider_id": "pt-user-1",
        "consultation_mode": "home_visit", "status": "confirmed", "slot_start": future_slot,
    })
    fake.tables["dispatch_requests"].append({
        "id": "dr-unacc", "booking_id": "bk-unacc", "assigned_provider_id": "pt-user-1",
        "status": "provider_notified", "patient_address": "Secret Flat 9", "patient_lat": 17.73, "patient_lng": 83.32,
    })
    tracked = await PhysioDispatchService.get_booking_tracking(
        booking_id="bk-unacc", actor_user_id="pt-user-1", actor_role="physiotherapist",
    )
    assert tracked["dispatch"]["address_redacted"] is True
    assert "patient_address" not in tracked["dispatch"]
    assert "patient_lat" not in tracked["dispatch"]
    assert "patient_lng" not in tracked["dispatch"]


# ─── 10. sanitize_selected_scope fails closed on invalid non-empty list ─────

def test_sanitize_selected_scope_rejects_invalid_non_empty_list():
    with pytest.raises(ValueError, match="no valid active items"):
        sanitize_selected_scope("physiotherapist", [{"not_a_service": True}])


# ─── 11. dispatch get_pending_offers / get_my_tasks return 503 on None DB ────

def test_dispatch_endpoints_return_503_when_supabase_none(monkeypatch):
    monkeypatch.setattr(dispatch_router, "supabase", None)
    app.dependency_overrides[get_current_user] = lambda: {"sub": "pt-user-1", "role": "physiotherapist"}
    assert client.get("/api/dispatch/offers/pending").status_code == 503
    assert client.get("/api/dispatch/my-tasks").status_code == 503


# ─── 12. TelephonyService never fabricates a fake dialable number ────────────

@pytest.mark.asyncio
async def test_telephony_never_fabricates_fake_number(monkeypatch):
    monkeypatch.setattr(settings, "EXOTEL_API_KEY", "", raising=False)
    monkeypatch.setattr(settings, "TWILIO_ACCOUNT_SID", "", raising=False)
    monkeypatch.setattr(settings, "TWILIO_AUTH_TOKEN", "", raising=False)

    monkeypatch.setattr(settings, "APP_ENV", "production")
    with pytest.raises(RuntimeError, match="unavailable|not configured"):
        await TelephonyService.provision_masked_session("b-1", "p-1", "pt-1")

    monkeypatch.setattr(settings, "APP_ENV", "development")
    dev_res = await TelephonyService.provision_masked_session("b-1", "p-1", "pt-1")
    assert dev_res["simulated"] is True
    assert dev_res["available"] is False
    assert dev_res["virtual_number"] is None
