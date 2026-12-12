"""Cashfree / PhonePe: webhook auth, server-side reconcile, capture-once."""
import base64
import hashlib
import hmac
from unittest.mock import patch

import pytest

from app.services import payment_gateways as pg
from tests.test_nurse_end_to_end import FakeSupabase, _seed_store


def _db(amount=500.0, method="cashfree"):
    seed = _seed_store()
    seed["payments"] = [{
        "id": "pay-1", "booking_id": None, "patient_id": "pat-1", "amount": amount,
        "status": "created", "payment_method": method, "receipt_number": "cmx_abc123",
    }]
    return FakeSupabase(seed)


def test_cashfree_webhook_signature():
    with patch.object(pg.settings, "CASHFREE_SECRET_KEY", "sek"):
        body, ts = b'{"a":1}', "1700000000"
        sig = base64.b64encode(hmac.new(b"sek", ts.encode() + body, hashlib.sha256).digest()).decode()
        assert pg.cashfree_webhook_valid(body, ts, sig)
        assert not pg.cashfree_webhook_valid(body + b" ", ts, sig)
        assert not pg.cashfree_webhook_valid(body, ts, None)


def test_phonepe_webhook_auth():
    with patch.object(pg.settings, "PHONEPE_WEBHOOK_USERNAME", "u"), \
         patch.object(pg.settings, "PHONEPE_WEBHOOK_PASSWORD", "p"):
        good = hashlib.sha256(b"u:p").hexdigest()
        assert pg.phonepe_webhook_valid(good)
        assert pg.phonepe_webhook_valid(f"SHA256 {good}")
        assert not pg.phonepe_webhook_valid("bad")
        assert not pg.phonepe_webhook_valid(None)


def test_reconcile_captures_once_and_rejects_others():
    db = _db()
    paid = {"paid": True, "failed": False, "amount": 500.0, "gateway_payment_id": "cf_1"}
    with patch.object(pg, "supabase", db), patch("app.services.payment.supabase", db), \
         patch.object(pg, "_fetch_status", return_value=paid), \
         patch.object(pg.PaymentService, "finalize_capture") as fin:
        # another patient cannot see it
        assert pg.reconcile("cmx_abc123", patient_id="someone-else")["status"] == "not_found"
        r1 = pg.reconcile("cmx_abc123", patient_id="pat-1")
        r2 = pg.reconcile("cmx_abc123")  # webhook arriving after
        assert r1["verified"] and r1["status"] == "captured"
        assert r2.get("duplicate") is True
        assert fin.call_count == 1


def test_reconcile_amount_mismatch_not_captured():
    db = _db(amount=500.0)
    with patch.object(pg, "supabase", db), \
         patch.object(pg, "_fetch_status", return_value={"paid": True, "failed": False, "amount": 1.0, "gateway_payment_id": None}):
        r = pg.reconcile("cmx_abc123", patient_id="pat-1")
        assert not r["verified"] and r["status"] == "amount_mismatch"
        assert db.store["payments"][0]["status"] == "created"


def test_gateways_off_by_default():
    from app.services.payment_controls import DEFAULT_PAYMENT_CONTROLS
    assert DEFAULT_PAYMENT_CONTROLS["cashfree_enabled"] is False
    assert DEFAULT_PAYMENT_CONTROLS["phonepe_enabled"] is False
