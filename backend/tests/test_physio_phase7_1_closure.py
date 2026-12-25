"""
Phase 7.1 Closure Regression Tests — 3 Surgical Fixes:
  1. POST /api/payments/settlements/{id}/confirm-transfer (partial-series debit,
     processing-retry idempotency, fail-closed ledger lookup, non-settlable rejection,
     net credit reconciliation, pre-task21 fallback).
  2. GET /api/dispatch/my-tasks payment metadata enrichment (`payment_method`,
     `payment_status`, `payable_amount`) + OTP stripping + schema-drift fallback.
  3. DPDP-safe account deletion & retention anonymization in both `auth.py` and
     `admin.py` (protected records retained, provider hidden, safe delete ordering,
     fail-closed retention checks, missing-table tolerance).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.middleware.auth import get_current_user
from app.routers import admin as admin_router
from app.routers import auth as auth_router
from app.routers import dispatch as dispatch_router
from app.routers import payments as payments_router
from app.services import wallet as wallet_mod

client = TestClient(app)


class _MemQuery:
    def __init__(self, mem: "_MemDB", table_name: str):
        self.mem = mem
        self.table_name = table_name
        self._op = "select"
        self._select_cols = "*"
        self._payload = None
        self._filters = []
        self._limit = None
        self._order_col = None
        self._order_desc = False

    def select(self, cols="*", *args, **kwargs):
        self._op = "select"
        self._select_cols = cols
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
        self._filters.append(lambda r: r.get(col) == val)
        return self

    def neq(self, col, val):
        self._filters.append(lambda r: r.get(col) != val)
        return self

    def in_(self, col, vals):
        val_set = set(vals)
        self._filters.append(lambda r: r.get(col) in val_set)
        return self

    def or_(self, expr: str):
        parts = [p.strip() for p in expr.split(",") if ".eq." in p]
        conds = [tuple(p.split(".eq.", 1)) for p in parts]
        self._filters.append(lambda r: any(str(r.get(c)) == str(v) for c, v in conds))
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
        self.mem.events.append((self._op, self.table_name, self._select_cols, self._payload))
        hook = self.mem.hooks.get((self._op, self.table_name))
        if hook is not None:
            hook(self)

        if self._op == "select":
            return SimpleNamespace(data=[dict(r) for r in self._matched()])
        if self._op == "insert":
            row = dict(self._payload)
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
                r for r in self.mem.db.setdefault(self.table_name, []) if id(r) not in ids
            ]
            return SimpleNamespace(data=[dict(r) for r in matched])
        return SimpleNamespace(data=[])


class _MemAuthAdmin:
    def __init__(self, mem: "_MemDB"):
        self.mem = mem
        self.deleted_users: list[str] = []

    def delete_user(self, user_id: str):
        self.mem.events.append(("auth_delete", "auth.users", "", user_id))
        self.deleted_users.append(user_id)
        return SimpleNamespace(user=None)


class _MemDB:
    def __init__(self, seed: dict[str, list[dict]]):
        self.db = {k: [dict(r) for r in v] for k, v in seed.items()}
        self.events: list[tuple] = []
        self.hooks: dict[tuple[str, str], object] = {}
        self.auth = SimpleNamespace(admin=_MemAuthAdmin(self))

    def table(self, name: str):
        return _MemQuery(self, name)


@pytest.fixture(autouse=True)
def _restore_overrides():
    prev = dict(app.dependency_overrides)
    yield
    app.dependency_overrides.clear()
    app.dependency_overrides.update(prev)


def _as_user(user: dict):
    app.dependency_overrides[get_current_user] = lambda: user


# ═══════════════════════════════════════════════════════════════════════════
# BUG 1: confirm-transfer (partial series, processing retry, fail-closed)
# ═══════════════════════════════════════════════════════════════════════════

def test_confirm_transfer_partial_series_debits_credited_siblings(monkeypatch):
    mem = _MemDB({
        "bookings": [
            {"id": "bk-s1", "series_id": "ser-1", "status": "cancelled", "provider_id": "pt-1"},
            {"id": "bk-s2", "series_id": "ser-1", "status": "completed", "provider_id": "pt-1"},
            {"id": "bk-s3", "series_id": "ser-1", "status": "completed", "provider_id": "pt-1"},
        ],
        "payments": [
            {
                "id": "pay-ser-1",
                "booking_id": "bk-s1",
                "provider_id": "pt-1",
                "amount": 3000.0,
                "provider_payout": 2400.0,
                "wallet_credited": False,
                "gateway": "razorpay",
                "payment_method": "online",
                "status": "captured",
            }
        ],
        "settlements": [
            {
                "id": "stl-1",
                "payment_id": "pay-ser-1",
                "provider_id": "pt-1",
                "amount": 1600.0,
                "status": "pending_payout",
            }
        ],
        "provider_wallets": [
            {
                "provider_user_id": "pt-1",
                "balance": 1600.0,
                "lifetime_earned": 1600.0,
                "lifetime_paid": 0.0,
                "on_hold": False,
            }
        ],
        "wallet_transactions": [
            {
                "id": "wt-c2",
                "provider_user_id": "pt-1",
                "booking_id": "bk-s2",
                "direction": "credit",
                "reason": "service_payout",
                "amount": 800.0,
            },
            {
                "id": "wt-c3",
                "provider_user_id": "pt-1",
                "booking_id": "bk-s3",
                "direction": "credit",
                "reason": "service_payout",
                "amount": 800.0,
            },
        ],
        "payment_refunds": [],
    })
    monkeypatch.setattr(payments_router, "supabase", mem)
    monkeypatch.setattr(wallet_mod, "supabase", mem)
    _as_user({"sub": "admin-1", "role": "admin"})

    resp = client.post(
        "/api/payments/settlements/stl-1/confirm-transfer",
        json={"bank_reference": "UTR-PARTIAL-001"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "completed"
    assert body["wallet_debited"] is True
    assert body["amount"] == 1600.0

    debits = [t for t in mem.db["wallet_transactions"] if t["direction"] == "debit" and t["reason"] == "settlement"]
    assert len(debits) == 1
    assert debits[0]["amount"] == 1600.0
    assert debits[0]["booking_id"] == "bk-s2"  # anchored to credited sibling, NOT cancelled bk-s1
    assert debits[0]["settlement_id"] == "stl-1"
    assert "[settlement:stl-1]" in debits[0]["notes"]
    assert mem.db["provider_wallets"][0]["balance"] == 0.0
    # 1600 < 2400 full payout, so payment remains captured
    assert mem.db["payments"][0]["status"] == "captured"


def test_confirm_transfer_processing_retry_blocks_or_recovers_without_double_debit(monkeypatch):
    mem = _MemDB({
        "bookings": [{"id": "bk-1", "series_id": None, "status": "completed"}],
        "payments": [
            {
                "id": "pay-1",
                "booking_id": "bk-1",
                "provider_id": "pt-1",
                "amount": 1000.0,
                "provider_payout": 800.0,
                "wallet_credited": True,
                "gateway": "razorpay",
                "payment_method": "online",
                "status": "captured",
            }
        ],
        "settlements": [
            {
                "id": "stl-proc",
                "payment_id": "pay-1",
                "provider_id": "pt-1",
                "amount": 800.0,
                "status": "processing",
            }
        ],
        "provider_wallets": [{"provider_user_id": "pt-1", "balance": 800.0, "on_hold": False}],
        "wallet_transactions": [
            {
                "id": "wt-c1",
                "provider_user_id": "pt-1",
                "booking_id": "bk-1",
                "direction": "credit",
                "reason": "service_payout",
                "amount": 800.0,
            }
        ],
        "payment_refunds": [],
    })
    monkeypatch.setattr(payments_router, "supabase", mem)
    monkeypatch.setattr(wallet_mod, "supabase", mem)
    _as_user({"sub": "admin-1", "role": "admin"})

    # Case A: processing with NO matching debit -> 409, zero debit written
    r1 = client.post(
        "/api/payments/settlements/stl-proc/confirm-transfer",
        json={"bank_reference": "UTR-PROC-1"},
    )
    assert r1.status_code == 409
    assert not any(t["direction"] == "debit" for t in mem.db["wallet_transactions"])
    assert mem.db["settlements"][0]["status"] == "processing"

    # Case B: processing WITH existing debit matching [settlement:<id>] tag (pre-task21 DB)
    mem.db["wallet_transactions"].append({
        "id": "wt-d1",
        "provider_user_id": "pt-1",
        "booking_id": "bk-1",
        "direction": "debit",
        "reason": "settlement",
        "amount": 800.0,
        "notes": "Confirmed manual transfer UTR-PROC-1 for settlement stl-proc [settlement:stl-proc]",
    })
    r2 = client.post(
        "/api/payments/settlements/stl-proc/confirm-transfer",
        json={"bank_reference": "UTR-PROC-1"},
    )
    assert r2.status_code == 200, r2.text
    assert r2.json()["status"] == "completed"
    assert r2.json()["wallet_debited"] is False
    debits = [t for t in mem.db["wallet_transactions"] if t["direction"] == "debit" and t["reason"] == "settlement"]
    assert len(debits) == 1  # zero second debit
    assert mem.db["settlements"][0]["status"] == "completed"
    assert mem.db["payments"][0]["status"] == "settled"


def test_confirm_transfer_fails_closed_on_wallet_ledger_error(monkeypatch):
    mem = _MemDB({
        "bookings": [{"id": "bk-1", "series_id": None, "status": "completed"}],
        "payments": [
            {
                "id": "pay-1",
                "booking_id": "bk-1",
                "provider_id": "pt-1",
                "amount": 1000.0,
                "provider_payout": 800.0,
                "wallet_credited": False,
                "gateway": "razorpay",
                "payment_method": "online",
                "status": "captured",
            }
        ],
        "settlements": [
            {
                "id": "stl-err",
                "payment_id": "pay-1",
                "provider_id": "pt-1",
                "amount": 800.0,
                "status": "pending_payout",
            }
        ],
        "wallet_transactions": [],
        "payment_refunds": [],
    })

    def _boom(query):
        if "booking_id" in str(query._select_cols):
            raise RuntimeError("PostgREST timeout reading wallet_transactions")

    mem.hooks[("select", "wallet_transactions")] = _boom
    monkeypatch.setattr(payments_router, "supabase", mem)
    monkeypatch.setattr(wallet_mod, "supabase", mem)
    _as_user({"sub": "admin-1", "role": "admin"})

    resp = client.post(
        "/api/payments/settlements/stl-err/confirm-transfer",
        json={"bank_reference": "UTR-ERR-01"},
    )
    assert resp.status_code == 503
    assert mem.db["settlements"][0]["status"] == "pending_payout"


@pytest.mark.parametrize("gateway,method,order_id", [
    ("test_bypass", "test_bypass", "test_bypass_123"),
    ("waived", "online", "ord_1"),
    ("cash", "cash_on_visit", "ord_2"),
    ("razorpay", "online", "test_bypass_456"),
])
def test_confirm_transfer_rejects_non_settlable_payments(monkeypatch, gateway, method, order_id):
    mem = _MemDB({
        "payments": [
            {
                "id": "pay-bad",
                "booking_id": "bk-1",
                "provider_id": "pt-1",
                "amount": 500.0,
                "provider_payout": 400.0,
                "gateway": gateway,
                "payment_method": method,
                "razorpay_order_id": order_id,
                "status": "captured",
            }
        ],
        "settlements": [
            {
                "id": "stl-bad",
                "payment_id": "pay-bad",
                "provider_id": "pt-1",
                "amount": 400.0,
                "status": "pending_payout",
            }
        ],
        "wallet_transactions": [],
    })
    monkeypatch.setattr(payments_router, "supabase", mem)
    _as_user({"sub": "admin-1", "role": "admin"})

    resp = client.post(
        "/api/payments/settlements/stl-bad/confirm-transfer",
        json={"bank_reference": "UTR-BAD-01"},
    )
    assert resp.status_code == 409
    assert mem.db["settlements"][0]["status"] == "pending_payout"


def test_confirm_transfer_reconciles_net_available_after_clawback(monkeypatch):
    mem = _MemDB({
        "bookings": [
            {"id": "bk-1", "series_id": "ser-2", "status": "completed"},
            {"id": "bk-2", "series_id": "ser-2", "status": "completed"},
        ],
        "payments": [
            {
                "id": "pay-ser-2",
                "booking_id": "bk-1",
                "provider_id": "pt-1",
                "amount": 2000.0,
                "provider_payout": 1600.0,
                "wallet_credited": True,
                "gateway": "razorpay",
                "payment_method": "online",
                "status": "partially_refunded",
            }
        ],
        "settlements": [
            {
                "id": "stl-over",
                "payment_id": "pay-ser-2",
                "provider_id": "pt-1",
                "amount": 1600.0,
                "status": "pending_payout",
            }
        ],
        "provider_wallets": [{"provider_user_id": "pt-1", "balance": 800.0, "on_hold": False}],
        "wallet_transactions": [
            {"id": "w1", "provider_user_id": "pt-1", "booking_id": "bk-1", "direction": "credit", "reason": "service_payout", "amount": 800.0},
            {"id": "w2", "provider_user_id": "pt-1", "booking_id": "bk-2", "direction": "credit", "reason": "service_payout", "amount": 800.0},
            {"id": "w3", "provider_user_id": "pt-1", "booking_id": "bk-1", "direction": "debit", "reason": "refund_clawback", "amount": 800.0},
        ],
        "payment_refunds": [{"payment_id": "pay-ser-2", "booking_id": "bk-1", "amount": 1000.0, "status": "completed"}],
    })
    monkeypatch.setattr(payments_router, "supabase", mem)
    monkeypatch.setattr(wallet_mod, "supabase", mem)
    _as_user({"sub": "admin-1", "role": "admin"})

    resp = client.post(
        "/api/payments/settlements/stl-over/confirm-transfer",
        json={"bank_reference": "UTR-OVER-01"},
    )
    assert resp.status_code == 409
    assert "800.00" in resp.json()["detail"]
    assert mem.db["settlements"][0]["status"] == "pending_payout"
    assert mem.db["payments"][0]["status"] == "partially_refunded"

    # Adjusting settlement to exact net available (800.0) completes WITHOUT overwriting partially_refunded
    mem.db["settlements"][0]["amount"] = 800.0
    ok = client.post(
        "/api/payments/settlements/stl-over/confirm-transfer",
        json={"bank_reference": "UTR-EXACT-01"},
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["wallet_debited"] is True
    assert mem.db["payments"][0]["status"] == "partially_refunded"
    assert mem.db["provider_wallets"][0]["balance"] == 0.0


def test_wallet_debit_pre_task21_missing_settlement_id_column_fallback(monkeypatch):
    mem = _MemDB({
        "provider_wallets": [{"provider_user_id": "pt-1", "balance": 800.0, "on_hold": False}],
        "wallet_transactions": [
            {"id": "wt-c", "provider_user_id": "pt-1", "booking_id": "bk-1", "direction": "credit", "reason": "service_payout", "amount": 800.0}
        ],
    })

    def _reject_settlement_col(query):
        if query._op == "insert" and "settlement_id" in (query._payload or {}):
            raise RuntimeError("PGRST204: Could not find the 'settlement_id' column of 'wallet_transactions'")
        if query._op == "select" and "settlement_id" in str(query._select_cols):
            raise RuntimeError("42703: column wallet_transactions.settlement_id does not exist")

    mem.hooks[("insert", "wallet_transactions")] = _reject_settlement_col
    mem.hooks[("select", "wallet_transactions")] = _reject_settlement_col
    monkeypatch.setattr(wallet_mod, "supabase", mem)

    res1 = wallet_mod.WalletService.debit(
        provider_user_id="pt-1",
        amount=800.0,
        reason="settlement",
        booking_id="bk-1",
        settlement_id="stl-legacy",
        notes="Manual payout [settlement:stl-legacy]",
    )
    assert res1["success"] is True
    assert res1.get("duplicate") is not True

    res2 = wallet_mod.WalletService.debit(
        provider_user_id="pt-1",
        amount=800.0,
        reason="settlement",
        booking_id="bk-1",
        settlement_id="stl-legacy",
        notes="Manual payout [settlement:stl-legacy]",
    )
    assert res2["success"] is True
    assert res2["duplicate"] is True
    assert len([t for t in mem.db["wallet_transactions"] if t["direction"] == "debit"]) == 1


# ═══════════════════════════════════════════════════════════════════════════
# BUG 2: GET /api/dispatch/my-tasks payment metadata enrichment
# ═══════════════════════════════════════════════════════════════════════════

def test_dispatch_my_tasks_attaches_payment_meta_and_strips_otp(monkeypatch):
    future_ts = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    mem = _MemDB({
        "dispatch_requests": [
            {
                "id": "dr-cash",
                "assigned_provider_id": "pt-1",
                "booking_id": "bk-cash",
                "status": "in_progress",
                "patient_otp": "123456",
                "verification_otp": "654321",
                "scheduled_for": future_ts,
                "created_at": future_ts,
            },
            {
                "id": "dr-online",
                "assigned_provider_id": "pt-1",
                "booking_id": "bk-online",
                "status": "provider_accepted",
                "patient_otp": "999999",
                "scheduled_for": future_ts,
                "created_at": future_ts,
            },
            {
                "id": "dr-nobook",
                "assigned_provider_id": "pt-1",
                "booking_id": None,
                "status": "arrived",
                "scheduled_for": future_ts,
                "created_at": future_ts,
            },
        ],
        "bookings": [
            {
                "id": "bk-cash",
                "slot_start": future_ts,
                "slot_id": "|2026-12-24|14:00",
                "payment_method": "cash_on_visit",
                "payment_status": "pay_on_visit",
                "final_amount": 750.0,
                "total_price": 900.0,
            },
            {
                "id": "bk-online",
                "slot_start": future_ts,
                "slot_id": "|2026-12-24|16:00",
                "payment_method": "online",
                "payment_status": "paid",
                "final_amount": None,
                "total_price": 1000.0,
            },
        ],
    })
    monkeypatch.setattr(dispatch_router, "supabase", mem)
    monkeypatch.setattr(
        "app.services.dispatch_engine.expire_stale_active_dispatches",
        lambda rows, sb=None: (rows, 0),
    )
    _as_user({"sub": "pt-1", "role": "physiotherapist"})

    resp = client.get("/api/dispatch/my-tasks")
    assert resp.status_code == 200, resp.text
    tasks = {t["id"]: t for t in resp.json()["tasks"]}

    assert tasks["dr-cash"]["payment_method"] == "cash_on_visit"
    assert tasks["dr-cash"]["payment_status"] == "pay_on_visit"
    assert tasks["dr-cash"]["payable_amount"] == 750.0
    assert "patient_otp" not in tasks["dr-cash"]
    assert "verification_otp" not in tasks["dr-cash"]

    assert tasks["dr-online"]["payment_method"] == "online"
    assert tasks["dr-online"]["payment_status"] == "paid"
    assert tasks["dr-online"]["payable_amount"] == 1000.0  # fell back to total_price
    assert "patient_otp" not in tasks["dr-online"]

    assert "dr-nobook" in tasks
    assert tasks["dr-nobook"].get("payment_method") is None


def test_dispatch_my_tasks_survives_missing_final_amount_column(monkeypatch):
    future_ts = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    mem = _MemDB({
        "dispatch_requests": [
            {
                "id": "dr-1",
                "assigned_provider_id": "pt-1",
                "booking_id": "bk-1",
                "status": "in_progress",
                "scheduled_for": future_ts,
                "created_at": future_ts,
            }
        ],
        "bookings": [
            {
                "id": "bk-1",
                "payment_method": "cash_on_visit",
                "payment_status": "pay_on_visit",
                "total_price": 600.0,
            }
        ],
    })

    def _no_final_amount(query):
        if query._op == "select" and "final_amount" in str(query._select_cols):
            raise RuntimeError("42703: column bookings.final_amount does not exist")

    mem.hooks[("select", "bookings")] = _no_final_amount
    monkeypatch.setattr(dispatch_router, "supabase", mem)
    monkeypatch.setattr(
        "app.services.dispatch_engine.expire_stale_active_dispatches",
        lambda rows, sb=None: (rows, 0),
    )
    _as_user({"sub": "pt-1", "role": "physiotherapist"})

    resp = client.get("/api/dispatch/my-tasks")
    assert resp.status_code == 200, resp.text
    t = resp.json()["tasks"][0]
    assert t["payment_method"] == "cash_on_visit"
    assert t["payable_amount"] == 600.0


# ═══════════════════════════════════════════════════════════════════════════
# BUG 3: DPDP Account Deletion & Retention Anonymization (auth.py & admin.py)
# ═══════════════════════════════════════════════════════════════════════════

def _seed_protected_user(table_name: str, row: dict, role: str = "physiotherapist") -> _MemDB:
    data = {
        "users": [
            {
                "id": "u-ret",
                "full_name": "Dr. Real Name",
                "email": "real.provider@example.com",
                "mobile": "9876543210",
                "address": "123 Clinic St",
                "date_of_birth": "1990-01-01",
                "pincode": "500001",
                "password_hash": "secret-hash",
                "role": role,
                "is_active": True,
                "registration_status": "active",
            },
            {"id": "adm-1", "role": "admin", "managed_city": None},
        ],
        "bookings": [{"id": "bk-keep", "patient_id": "pat-x", "provider_id": "u-ret"}],
        "dispatch_requests": [{"id": "dr-keep", "patient_id": "pat-x", "assigned_provider_id": "u-ret"}],
        "audit_log": [{"id": "aud-keep", "actor_id": "u-ret", "action": "seed"}],
        "provider_settings": [
            {"provider_user_id": "u-ret", "is_listed": True, "home_service_enabled": True}
        ],
        "provider_locations": [{"user_id": "u-ret", "is_online": True}],
        "physiotherapists": [{"user_id": "u-ret", "is_online": True}],
        table_name: [row],
    }
    return _MemDB(data)


@pytest.mark.parametrize("table_name,row,role,expected_name", [
    ("physio_assessments", {"id": "pa-1", "patient_id": "pat-x", "physio_user_id": "u-ret"}, "physiotherapist", "Former Provider"),
    ("payment_refunds", {"id": "rf-1", "patient_id": "u-ret"}, "patient", "Deleted User"),
    ("provider_commission_receivables", {"id": "cr-1", "provider_user_id": "u-ret"}, "physiotherapist", "Former Provider"),
])
def test_self_delete_anonymizes_and_retains_protected_records(monkeypatch, table_name, row, role, expected_name):
    mem = _seed_protected_user(table_name, row, role=role)
    monkeypatch.setattr(auth_router, "supabase", mem)

    res = auth_router._execute_user_cascade_deletion(
        user_id="u-ret",
        email="real.provider@example.com",
        role=role,
        reason="DPDP erasure request",
    )
    assert res["success"] is True
    assert res["mode"] == "anonymized_retained"
    assert table_name in res["retained_tables"]

    u = next(u for u in mem.db["users"] if u["id"] == "u-ret")
    assert u["full_name"] == expected_name
    assert u["email"] == "deleted+u-ret@anonymized.callmedex.invalid"
    assert u["mobile"] is None
    assert u["address"] is None
    assert u["is_active"] is False
    assert u["registration_status"] == "deactivated"

    # Protected, clinical, booking, dispatch, and audit rows untouched!
    assert len(mem.db["bookings"]) == 1
    assert len(mem.db["dispatch_requests"]) == 1
    assert len(mem.db[table_name]) == 1
    assert any(a["id"] == "aud-keep" for a in mem.db["audit_log"])
    assert any(a["action"] == "user.anonymized_dpdp_retention" for a in mem.db["audit_log"])

    # Provider hidden & offline
    assert mem.db["provider_settings"][0]["is_listed"] is False
    assert mem.db["provider_settings"][0]["home_service_enabled"] is False
    assert mem.db["provider_locations"][0]["is_online"] is False
    assert mem.db["physiotherapists"][0]["is_online"] is False

    # Ordering: public.users anonymized BEFORE auth.admin.delete_user
    upd_idx = next(i for i, e in enumerate(mem.events) if e[0] == "update" and e[1] == "users")
    auth_idx = next(i for i, e in enumerate(mem.events) if e[0] == "auth_delete")
    assert upd_idx < auth_idx


def test_admin_delete_anonymizes_when_protected_records_exist(monkeypatch):
    mem = _seed_protected_user(
        "physio_assessments",
        {"id": "pa-1", "patient_id": "pat-x", "physio_user_id": "u-ret"},
        role="physiotherapist",
    )
    monkeypatch.setattr(admin_router, "supabase", mem)
    _as_user({"sub": "adm-1", "role": "admin"})

    resp = client.delete("/api/admin/users/u-ret")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["mode"] == "anonymized_retained"
    assert "physio_assessments" in body["retained_tables"]
    assert len(mem.db["bookings"]) == 1
    assert len(mem.db["physio_assessments"]) == 1
    assert mem.db["provider_settings"][0]["is_listed"] is False
    assert mem.db["provider_locations"][0]["is_online"] is False


def test_clean_delete_orders_users_before_auth_and_blocks_auth_on_failure(monkeypatch):
    # 1. Admin clean delete succeeds: cleans physio/dietitian/dentist + provider_settings + physio_roster,
    #    deletes public.users BEFORE auth.admin.delete_user
    mem_ok = _MemDB({
        "users": [
            {"id": "adm-1", "role": "admin", "managed_city": None},
            {"id": "u-clean", "role": "physiotherapist", "full_name": "Clean User"},
        ],
        "physiotherapists": [{"user_id": "u-clean"}],
        "dietitians": [{"user_id": "u-clean"}],
        "dentists": [{"user_id": "u-clean"}],
        "provider_settings": [{"provider_user_id": "u-clean"}],
        "physio_roster": [{"physio_user_id": "u-clean"}],
    })
    monkeypatch.setattr(admin_router, "supabase", mem_ok)
    _as_user({"sub": "adm-1", "role": "admin"})

    r_ok = client.delete("/api/admin/users/u-clean")
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["mode"] == "deleted"
    assert mem_ok.db["physiotherapists"] == []
    assert mem_ok.db["dietitians"] == []
    assert mem_ok.db["dentists"] == []
    assert mem_ok.db["provider_settings"] == []
    assert mem_ok.db["physio_roster"] == []
    user_del_idx = next(i for i, e in enumerate(mem_ok.events) if e[0] == "delete" and e[1] == "users")
    auth_del_idx = next(i for i, e in enumerate(mem_ok.events) if e[0] == "auth_delete")
    assert user_del_idx < auth_del_idx

    # 2. If public.users.delete() fails (FK violation), auth.admin.delete_user MUST NOT be called (admin + auth)
    mem_fail = _MemDB({
        "users": [
            {"id": "adm-1", "role": "admin", "managed_city": None},
            {"id": "u-fk", "role": "patient", "full_name": "FK User"},
        ],
    })

    def _fk_boom(query):
        raise RuntimeError("23503: update or delete on table 'users' violates foreign key constraint")

    mem_fail.hooks[("delete", "users")] = _fk_boom
    monkeypatch.setattr(admin_router, "supabase", mem_fail)
    monkeypatch.setattr(auth_router, "supabase", mem_fail)

    r_fail = client.delete("/api/admin/users/u-fk")
    assert r_fail.status_code == 500
    assert mem_fail.auth.admin.deleted_users == []

    with pytest.raises(RuntimeError, match="Failed to delete account record"):
        auth_router._execute_user_cascade_deletion(user_id="u-fk", email="fk@example.com", role="patient")
    assert mem_fail.auth.admin.deleted_users == []


def test_retention_check_db_error_fails_closed_and_missing_table_tolerated(monkeypatch):
    # 1. Real DB error -> 503, zero deletes, zero Auth deletion
    mem_err = _MemDB({
        "users": [
            {"id": "adm-1", "role": "admin", "managed_city": None},
            {"id": "u-x", "role": "patient", "full_name": "X"},
        ],
        "bookings": [{"id": "bk-1", "patient_id": "u-x"}],
    })

    def _conn_reset(query):
        raise RuntimeError("connection reset by peer")

    mem_err.hooks[("select", "physio_assessments")] = _conn_reset
    monkeypatch.setattr(admin_router, "supabase", mem_err)
    monkeypatch.setattr(auth_router, "supabase", mem_err)
    _as_user({"sub": "adm-1", "role": "admin"})

    resp = client.delete("/api/admin/users/u-x")
    assert resp.status_code == 503
    assert len(mem_err.db["bookings"]) == 1
    assert mem_err.auth.admin.deleted_users == []

    # Self-delete verify endpoint also converts RuntimeError to 503
    auth_router._deletion_otps["u-x"] = {
        "otp": "123456",
        "expires_at": datetime.now(timezone.utc) + timedelta(minutes=5),
        "attempts": 0,
        "email": "ux@example.com",
    }
    _as_user({"sub": "u-x", "role": "patient", "email": "ux@example.com"})
    sv = client.post("/api/auth/delete-account/verify", json={"otp": "123456"})
    assert sv.status_code == 503
    assert mem_err.auth.admin.deleted_users == []
    auth_router._deletion_otps.pop("u-x", None)

    # 2. Missing table (42P01 / PGRST205) on pre-task20 DB is tolerated cleanly
    mem_old = _MemDB({
        "users": [
            {"id": "adm-1", "role": "admin", "managed_city": None},
            {"id": "u-old", "role": "patient", "full_name": "Old Schema"},
        ],
    })

    def _missing_tbl(query):
        raise RuntimeError("PGRST205: Could not find the table 'public.provider_commission_receivables' in the schema cache")

    mem_old.hooks[("select", "provider_commission_receivables")] = _missing_tbl
    monkeypatch.setattr(admin_router, "supabase", mem_old)
    _as_user({"sub": "adm-1", "role": "admin"})

    r_old = client.delete("/api/admin/users/u-old")
    assert r_old.status_code == 200, r_old.text
    assert r_old.json()["mode"] == "deleted"
