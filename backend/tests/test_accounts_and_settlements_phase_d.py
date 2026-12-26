"""Phase D Regression Tests — Dedicated Accounts Role, UPI QR Verification & Universal Settlements."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException

from app.models.schemas import UserRole, UserSignup
from app.routers import admin as admin_router
from app.routers import auth as auth_router
from app.routers import finance as finance_router
from app.routers import payments as payments_router
from app.services import audit as audit_mod
from app.services import notification_engine as notif_mod
from app.services import ops_alerts as ops_alerts_mod
from app.services import payout_accounts as payout_mod
from app.services import storage as storage_mod
from app.services import wallet as wallet_mod
from app.services import wallet_accrual as accrual_mod
from app.services.wallet import WalletService
from tests.test_nurse_end_to_end import FakeSupabase


def _seed_phase_d(fee_pct: float = 20.0):
    now = datetime.now(timezone.utc).isoformat()
    return {
        "platform_settings": [
            {"key": "default_platform_fee_pct", "value": {"percent": fee_pct}},
        ],
        "users": [
            {"id": "admin-1", "role": "admin", "full_name": "Super Admin", "email": "admin@callmedex.com", "mobile": "9999990001", "managed_city": None, "is_active": True},
            {"id": "sup-1", "role": "supervisor", "full_name": "City Supervisor", "email": "sup@callmedex.com", "mobile": "9999990002", "managed_city": "Visakhapatnam", "is_active": True},
            {"id": "acct-1", "role": "accounts", "full_name": "Finance Lead", "email": "finance@callmedex.com", "mobile": "9999990003", "is_active": True},
            {"id": "staff-1", "role": "staff", "full_name": "Clinic Front Desk", "email": "desk@clinic.com", "mobile": "9999990004", "is_active": True},
            {"id": "pat-1", "role": "patient", "full_name": "Asha Patient", "email": "asha@example.com", "mobile": "9876543210", "is_active": True},
            {"id": "doc-u1", "role": "doctor", "full_name": "Dr. Rao", "email": "rao@example.com", "city": "Visakhapatnam", "is_active": True},
            {"id": "nurse-u1", "role": "nurse", "full_name": "Nurse Kavya", "email": "kavya@example.com", "city": "Visakhapatnam", "is_active": True},
            {"id": "physio-u1", "role": "physiotherapist", "full_name": "PT Priya", "email": "priya@example.com", "city": "Visakhapatnam", "is_active": True},
            {"id": "phlebo-u1", "role": "phlebotomist", "full_name": "Ravi Phlebo", "email": "ravi@example.com", "city": "Visakhapatnam", "is_active": True},
            {"id": "diet-u1", "role": "dietitian", "full_name": "DT Meera", "email": "meera@example.com", "city": "Visakhapatnam", "is_active": True},
            {"id": "dent-u1", "role": "dentist", "full_name": "Dr. Teeth", "email": "dent@example.com", "city": "Visakhapatnam", "is_active": True},
            {"id": "pharm-u1", "role": "pharmacy", "full_name": "Apollo Meds", "email": "pharm@example.com", "city": "Visakhapatnam", "is_active": True},
            {"id": "org-u1", "role": "organization", "full_name": "Vizag Diagnostics", "email": "org@example.com", "city": "Visakhapatnam", "is_active": True},
            {"id": "test-doc-1", "role": "doctor", "full_name": "Test Persona Doc", "email": "devdoc@callmedex.internal", "registrant_role": "master_persona", "is_active": True},
        ],
        "bookings": [],
        "payments": [],
        "settlements": [],
        "provider_wallets": [],
        "wallet_transactions": [],
        "provider_commission_receivables": [],
        "provider_payout_accounts": [],
        "payment_refunds": [],
        "consultations": [],
        "ops_alerts": [],
        "notifications": [],
        "audit_log": [],
        "_now": now,
    }


def _patch_all(monkeypatch, db: FakeSupabase, enc_key: str | None = None):
    for mod in (
        finance_router,
        payments_router,
        admin_router,
        auth_router,
        audit_mod,
        ops_alerts_mod,
        notif_mod,
        payout_mod,
        wallet_mod,
        accrual_mod,
    ):
        monkeypatch.setattr(mod, "supabase", db, raising=False)
    monkeypatch.setattr(
        "app.services.marketplace.PricingService.platform_fee_pct",
        staticmethod(lambda: float(db.store["platform_settings"][0]["value"]["percent"])),
    )
    monkeypatch.setattr(
        storage_mod.StorageService,
        "signed_url",
        staticmethod(lambda path, expires=300, bucket="": f"https://signed.example/{bucket}/{path}?exp={expires}"),
    )
    if enc_key is not None:
        monkeypatch.setattr(payout_mod.settings, "PAYOUT_ENCRYPTION_KEY", enc_key, raising=False)


def _user(uid: str, role: str):
    return {"sub": uid, "role": role, "email": f"{uid}@test.com"}


def _seed_qr_payment(db: FakeSupabase, payment_id: str, booking_id: str, provider_id: str, amount: float = 500.0, booking_status: str = "completed", service_type: str = "video_consult", utr: str = "426112345678", proof_path: str = "pat-1/b1/abc.png"):
    now = datetime.now(timezone.utc).isoformat()
    db.store["bookings"].append({
        "id": booking_id,
        "booking_ref": booking_id.upper(),
        "patient_id": "pat-1",
        "provider_id": provider_id,
        "provider_type": "doctor",
        "service_type": service_type,
        "status": booking_status,
        "payment_status": "qr_submitted_unverified",
        "payment_method": "merchant_upi_qr",
        "final_amount": amount,
        "total_price": amount,
        "created_at": now,
        "updated_at": now,
    })
    db.store["payments"].append({
        "id": payment_id,
        "booking_id": booking_id,
        "patient_id": "pat-1",
        "provider_id": provider_id,
        "amount": amount,
        "platform_fee": round(amount * 0.2, 2),
        "provider_payout": round(amount * 0.8, 2),
        "gateway": "merchant_upi_qr",
        "payment_method": "merchant_upi_qr",
        "status": "verification_pending",
        "utr_number": utr,
        "payer_upi_id": "asha@okaxis",
        "payment_proof_url": proof_path,
        "submitted_at": now,
        "created_at": now,
        "updated_at": now,
    })


# ─── 1. Strict RBAC Isolation ───────────────────────────────────────────────

@pytest.mark.parametrize("role", ["staff", "patient", "doctor", "supervisor", "nurse", "pharmacy"])
def test_non_finance_roles_get_403_on_all_finance_endpoints(monkeypatch, role):
    db = FakeSupabase(_seed_phase_d())
    _patch_all(monkeypatch, db)
    caller = _user(f"u-{role}", role)

    calls = [
        lambda: finance_router.get_finance_overview(current_user=caller),
        lambda: finance_router.list_qr_verifications(current_user=caller),
        lambda: finance_router.approve_qr_verification("p1", current_user=caller),
        lambda: finance_router.reject_qr_verification("p1", finance_router.RejectQRRequest(reason="mismatch"), current_user=caller),
        lambda: finance_router.list_provider_balances(current_user=caller),
        lambda: finance_router.get_provider_payout_account_for_finance("doc-u1", reveal=True, current_user=caller),
        lambda: finance_router.list_finance_settlements(current_user=caller),
        lambda: finance_router.create_finance_settlement(
            finance_router.CreateSettlementRequest(provider_user_id="doc-u1", amount=100.0),
            current_user=caller,
        ),
        lambda: finance_router.finance_confirm_settlement_transfer(
            "s1",
            finance_router.ConfirmTransferRequest(bank_reference="NEFT123456"),
            current_user=caller,
        ),
        lambda: finance_router.list_commission_receivables(current_user=caller),
        lambda: finance_router.mark_commission_receivable_settled(
            "cr1",
            finance_router.MarkCommissionSettledRequest(payment_reference="UPI123456"),
            current_user=caller,
        ),
        lambda: finance_router.list_manual_refunds(current_user=caller),
        lambda: finance_router.complete_manual_refund(
            "ref1",
            finance_router.CompleteManualRefundRequest(refund_utr="REF123456"),
            current_user=caller,
        ),
        lambda: payments_router.get_merchant_qr_proof_signed_url("p1", current_user=caller),
    ]

    for fn in calls:
        with pytest.raises(HTTPException) as exc:
            asyncio.run(fn())
        assert exc.value.status_code == 403, f"Role {role} was not blocked with 403!"


def test_self_signup_as_accounts_blocked_with_403(monkeypatch):
    db = FakeSupabase(_seed_phase_d())
    _patch_all(monkeypatch, db)

    payload = UserSignup(
        full_name="Rogue Finance",
        email="rogue@example.com",
        mobile="9876500000",
        role=UserRole.ACCOUNTS,
        password="Password@123",
        confirm_password="Password@123",
    )
    with pytest.raises(HTTPException) as exc:
        asyncio.run(auth_router.signup(payload))
    assert exc.value.status_code == 403


def test_accounts_role_cannot_access_admin_only_actions(monkeypatch):
    db = FakeSupabase(_seed_phase_d())
    _patch_all(monkeypatch, db)
    acct_user = _user("acct-1", "accounts")

    with pytest.raises(HTTPException) as e1:
        asyncio.run(admin_router.delete_user("doc-u1", current_user=acct_user))
    assert e1.value.status_code == 403

    with pytest.raises(HTTPException) as e2:
        asyncio.run(admin_router.update_admin_payment_settings(admin_router.PaymentControlsUpdate(testing_bypass_enabled=True), current_user=acct_user))
    assert e2.value.status_code == 403

    with pytest.raises(HTTPException) as e3:
        asyncio.run(admin_router.create_accounts_staff(
            admin_router.AccountsStaffCreate(
                full_name="Second Acct",
                email="acct2@callmedex.com",
                mobile="9876543211",
                password="Password@123",
            ),
            current_user=acct_user,
        ))
    assert e3.value.status_code == 403


def test_super_admin_creates_accounts_staff_with_audit_log(monkeypatch):
    db = FakeSupabase(_seed_phase_d())
    _patch_all(monkeypatch, db)

    res = asyncio.run(admin_router.create_accounts_staff(
        admin_router.AccountsStaffCreate(
            full_name="Priya Accounts",
            email="priya.acct@callmedex.com",
            mobile="9876543219",
            password="Password@123",
        ),
        current_user=_user("admin-1", "admin"),
    ))
    assert res["success"] is True
    assert res["user"]["role"] == "accounts"
    created = [u for u in db.store["users"] if u["email"] == "priya.acct@callmedex.com"]
    assert len(created) == 1
    assert created[0]["password_hash"] != "Password@123"
    assert any(a["action"] == "admin.accounts_staff_created" for a in db.store["audit_log"])

    # Duplicate email returns 409
    with pytest.raises(HTTPException) as dup:
        asyncio.run(admin_router.create_accounts_staff(
            admin_router.AccountsStaffCreate(
                full_name="Dup",
                email="priya.acct@callmedex.com",
                mobile="9876543219",
                password="Password@123",
            ),
            current_user=_user("admin-1", "admin"),
        ))
    assert dup.value.status_code == 409


# ─── 2. QR Verification Approve (Optimistic Lock) & Reject ──────────────────

def test_approve_qr_optimistic_lock_credits_wallet_once(monkeypatch):
    db = FakeSupabase(_seed_phase_d(fee_pct=20.0))
    _patch_all(monkeypatch, db)
    _seed_qr_payment(db, "pay-qr-1", "bk-1", "doc-u1", amount=500.0, booking_status="completed")

    # Simulate concurrent double-approve by two accounts staffers
    async def run_concurrent():
        with patch.object(notif_mod.NotificationEngine, "send_multi", new=AsyncMock(return_value=[])):
            return await asyncio.gather(
                finance_router.approve_qr_verification("pay-qr-1", current_user=_user("acct-1", "accounts")),
                finance_router.approve_qr_verification("pay-qr-1", current_user=_user("admin-1", "admin")),
                return_exceptions=True,
            )

    results = asyncio.run(run_concurrent())
    successes = [r for r in results if isinstance(r, dict) and r.get("success")]
    conflicts = [r for r in results if isinstance(r, HTTPException) and r.status_code == 409]
    assert len(successes) == 1
    assert len(conflicts) == 1

    # Wallet credited EXACTLY ONCE (80% of 500 = 400)
    summary = WalletService.get_summary("doc-u1")
    assert summary["available_to_settle"] == 400.0
    credit_txns = [t for t in db.store["wallet_transactions"] if t["provider_user_id"] == "doc-u1" and t["direction"] == "credit"]
    assert len(credit_txns) == 1

    # Audit log recorded
    assert any(a["action"] == "finance.qr_payment_approved" for a in db.store["audit_log"])


def test_reject_qr_blocks_credit_and_raises_post_service_alert(monkeypatch):
    db = FakeSupabase(_seed_phase_d())
    _patch_all(monkeypatch, db)
    _seed_qr_payment(db, "pay-qr-rej", "bk-rej", "doc-u1", amount=600.0, booking_status="completed", utr="426199998888")

    with patch.object(notif_mod.NotificationEngine, "send_multi", new=AsyncMock(return_value=[])) as mock_notif:
        res = asyncio.run(finance_router.reject_qr_verification(
            "pay-qr-rej",
            finance_router.RejectQRRequest(reason="UTR not found in PNB bank statement"),
            current_user=_user("acct-1", "accounts"),
        ))

    assert res["status"] == "rejected"
    assert res["booking_payment_status"] == "payment_rejected"
    assert res["post_service_alert_created"] is True
    assert db.store["wallet_transactions"] == []
    assert any(a["alert_type"] == "qr_payment_rejected_post_service" for a in db.store["ops_alerts"])
    assert any(a["action"] == "finance.qr_payment_rejected" for a in db.store["audit_log"])
    mock_notif.assert_awaited()

    # Cannot approve a rejected payment afterwards
    with pytest.raises(HTTPException) as exc:
        asyncio.run(finance_router.approve_qr_verification("pay-qr-rej", current_user=_user("acct-1", "accounts")))
    assert exc.value.status_code == 409


# ─── 3. Payout Account Encryption, Masking & Audited Reveal ─────────────────

def test_payout_account_encryption_masking_and_reveal(monkeypatch):
    db = FakeSupabase(_seed_phase_d())
    # First without key: saving bank account number fails closed (503), UPI works!
    _patch_all(monkeypatch, db, enc_key="")

    with pytest.raises(HTTPException) as no_key_err:
        asyncio.run(payments_router.save_own_payout_account(
            payments_router.PayoutAccountUpdateRequest(
                payout_mode="bank_transfer",
                account_holder_name="Dr Rao",
                bank_name="SBI",
                account_number="123456789012",
                ifsc_code="SBIN0001234",
            ),
            current_user=_user("doc-u1", "doctor"),
        ))
    assert no_key_err.value.status_code == 503

    upi_saved = asyncio.run(payments_router.save_own_payout_account(
        payments_router.PayoutAccountUpdateRequest(
            payout_mode="upi",
            account_holder_name="Dr Rao",
            upi_vpa="drrao@sbi",
        ),
        current_user=_user("doc-u1", "doctor"),
    ))
    assert upi_saved["payout_account"]["upi_vpa"] == "drrao@sbi"

    # Now with Fernet key: encrypts account number, masks on read, logs reveal!
    key = Fernet.generate_key().decode("utf-8")
    _patch_all(monkeypatch, db, enc_key=key)

    bank_saved = asyncio.run(payments_router.save_own_payout_account(
        payments_router.PayoutAccountUpdateRequest(
            payout_mode="bank_transfer",
            account_holder_name="Dr Rao",
            bank_name="SBI",
            account_number="123456789012",
            ifsc_code="SBIN0001234",
        ),
        current_user=_user("doc-u1", "doctor"),
    ))
    assert bank_saved["payout_account"]["account_number_masked"] == "XXXXXXXX9012"
    assert "account_number" not in bank_saved["payout_account"]
    assert "account_number_enc" not in bank_saved["payout_account"]

    # Stored DB row must NOT contain raw plaintext account number
    stored_row = db.store["provider_payout_accounts"][0]
    assert stored_row["account_number_enc"] != "123456789012"
    assert "123456789012" not in str(db.store["audit_log"])

    # Accounts staff reveal returns decrypted number AND writes audit log without raw digits
    revealed = asyncio.run(finance_router.get_provider_payout_account_for_finance(
        "doc-u1",
        reveal=True,
        current_user=_user("acct-1", "accounts"),
    ))
    assert revealed["payout_account"]["account_number"] == "123456789012"
    assert any(a["action"] == "finance.payout_account_revealed" for a in db.store["audit_log"])
    assert "123456789012" not in str(db.store["audit_log"])


# ─── 4. Universal Settlements Across All Provider Roles ─────────────────────

@pytest.mark.parametrize("prov_id,prov_role", [
    ("doc-u1", "doctor"),
    ("nurse-u1", "nurse"),
    ("physio-u1", "physiotherapist"),
    ("org-u1", "organization"),
    ("pharm-u1", "pharmacy"),
])
def test_create_and_confirm_settlement_all_provider_roles(monkeypatch, prov_id, prov_role):
    db = FakeSupabase(_seed_phase_d())
    _patch_all(monkeypatch, db)
    acct = _user("acct-1", "accounts")

    # Credit provider wallet ₹800
    WalletService.credit(prov_id, 800.0, reason="service_payout", booking_id=f"bk-{prov_id}")

    # Create settlement batch ₹800
    created = asyncio.run(finance_router.create_finance_settlement(
        finance_router.CreateSettlementRequest(provider_user_id=prov_id, amount=800.0),
        current_user=acct,
    ))
    sid = created["settlement"]["id"]
    assert created["settlement"]["status"] == "pending_payout"

    # Over-balance / already queued create rejected (409)
    with pytest.raises(HTTPException) as over_err:
        asyncio.run(finance_router.create_finance_settlement(
            finance_router.CreateSettlementRequest(provider_user_id=prov_id, amount=1.0),
            current_user=acct,
        ))
    assert over_err.value.status_code == 409

    # Confirm bank transfer
    with patch.object(notif_mod.NotificationEngine, "send_multi", new=AsyncMock(return_value=[])) as mock_notif:
        done = asyncio.run(finance_router.finance_confirm_settlement_transfer(
            sid,
            finance_router.ConfirmTransferRequest(bank_reference=f"NEFT-{prov_role.upper()}-01"),
            current_user=acct,
        ))

    assert done["status"] == "completed"
    assert done["wallet_debited"] is True
    mock_notif.assert_awaited()

    # Provider wallet summary drops immediately to ₹0.00!
    ws = asyncio.run(payments_router.get_wallet_summary(current_user=_user(prov_id, prov_role)))
    assert ws["available_to_settle"] == 0.0
    assert ws["settled_amount"] == 800.0

    # Retrying confirm-transfer does NOT double-debit!
    with pytest.raises(HTTPException) as retry_err:
        asyncio.run(finance_router.finance_confirm_settlement_transfer(
            sid,
            finance_router.ConfirmTransferRequest(bank_reference="NEFT-DUP"),
            current_user=acct,
        ))
    assert retry_err.value.status_code == 409
    assert WalletService.get_summary(prov_id)["settled_amount"] == 800.0


def test_settlement_create_rejects_on_hold_and_zero_balance(monkeypatch):
    db = FakeSupabase(_seed_phase_d())
    _patch_all(monkeypatch, db)
    acct = _user("acct-1", "accounts")

    # Zero balance
    with pytest.raises(HTTPException) as zero_err:
        asyncio.run(finance_router.create_finance_settlement(
            finance_router.CreateSettlementRequest(provider_user_id="doc-u1", amount=100.0),
            current_user=acct,
        ))
    assert zero_err.value.status_code == 409

    # On hold
    WalletService.credit("nurse-u1", 500.0, reason="service_payout", booking_id="bk-hold")
    WalletService.set_hold("nurse-u1", True, reason="Missing selfie verification")
    with pytest.raises(HTTPException) as hold_err:
        asyncio.run(finance_router.create_finance_settlement(
            finance_router.CreateSettlementRequest(provider_user_id="nurse-u1", amount=200.0),
            current_user=acct,
        ))
    assert hold_err.value.status_code == 409


# ─── 5. Overview Exclusions, Commission Receivables & Manual Refunds ────────

def test_overview_excludes_test_bypass_and_personas(monkeypatch):
    db = FakeSupabase(_seed_phase_d())
    _patch_all(monkeypatch, db)

    WalletService.credit("doc-u1", 400.0, reason="service_payout", booking_id="bk-real")
    WalletService.credit("test-doc-1", 9999.0, reason="service_payout", booking_id="bk-test-p")
    db.store["payments"].append({
        "id": "pay-bypass",
        "booking_id": "bk-bypass",
        "gateway": "test_bypass",
        "payment_method": "test_bypass",
        "amount": 5000.0,
        "status": "verification_pending",
    })
    _seed_qr_payment(db, "pay-real-qr", "bk-real-qr", "nurse-u1", amount=1000.0, booking_status="confirmed")

    ov = asyncio.run(finance_router.get_finance_overview(current_user=_user("acct-1", "accounts")))
    assert ov["total_receivable_by_providers"] == 400.0
    assert ov["qr_pending_count"] == 1
    assert ov["qr_pending_amount"] == 1000.0

    # Test personas excluded from provider-balances by default, flagged when toggled
    pb_default = asyncio.run(finance_router.list_provider_balances(only_due=True, current_user=_user("acct-1", "accounts")))
    assert all(not p["is_test_persona"] for p in pb_default["providers"])
    pb_all = asyncio.run(finance_router.list_provider_balances(only_due=True, include_test_personas=True, current_user=_user("acct-1", "accounts")))
    assert any(p["is_test_persona"] and p["provider_user_id"] == "test-doc-1" for p in pb_all["providers"])


def test_commission_receivables_and_manual_refunds_close_with_clawback(monkeypatch):
    db = FakeSupabase(_seed_phase_d(fee_pct=20.0))
    _patch_all(monkeypatch, db)
    acct = _user("acct-1", "accounts")
    now = datetime.now(timezone.utc).isoformat()

    # Cash commission receivable
    db.store["provider_commission_receivables"].append({
        "id": "cr-1",
        "provider_user_id": "physio-u1",
        "booking_id": "bk-cash-1",
        "gross_amount": 1000.0,
        "commission_pct": 20.0,
        "commission_amount": 200.0,
        "status": "pending",
        "notes": "Cash visit",
        "created_at": now,
    })
    cr_list = asyncio.run(finance_router.list_commission_receivables(status="pending", current_user=acct))
    assert cr_list["total"] == 1

    cr_done = asyncio.run(finance_router.mark_commission_receivable_settled(
        "cr-1",
        finance_router.MarkCommissionSettledRequest(payment_reference="UPI-COMM-99"),
        current_user=acct,
    ))
    assert cr_done["status"] == "settled"
    assert any(a["action"] == "finance.commission_receivable_settled" for a in db.store["audit_log"])

    # Manual refund with already-credited provider wallet -> triggers idempotent clawback!
    db.store["bookings"].append({
        "id": "bk-mref",
        "booking_ref": "BK-MREF",
        "patient_id": "pat-1",
        "provider_id": "doc-u1",
        "service_type": "video_consult",
        "status": "cancelled",
        "created_at": now,
    })
    db.store["payments"].append({
        "id": "pay-mref",
        "booking_id": "bk-mref",
        "patient_id": "pat-1",
        "provider_id": "doc-u1",
        "amount": 500.0,
        "platform_fee": 100.0,
        "provider_payout": 400.0,
        "gateway": "merchant_upi_qr",
        "payment_method": "merchant_upi_qr",
        "status": "captured",
        "utr_number": "426100001111",
        "payer_upi_id": "asha@okaxis",
        "wallet_credited": True,
        "created_at": now,
    })
    WalletService.credit("doc-u1", 400.0, reason="service_payout", booking_id="bk-mref")
    db.store["payment_refunds"].append({
        "id": "mref-1",
        "payment_id": "pay-mref",
        "booking_id": "bk-mref",
        "patient_id": "pat-1",
        "gateway": "merchant_upi_qr",
        "amount": 500.0,
        "reason": "Patient cancelled",
        "status": "manual_pending",
        "created_at": now,
    })

    mr_list = asyncio.run(finance_router.list_manual_refunds(status="manual_pending", current_user=acct))
    assert mr_list["total"] == 1
    assert mr_list["items"][0]["provider_credited"] is True

    with patch.object(notif_mod.NotificationEngine, "send_multi", new=AsyncMock(return_value=[])) as mock_notif:
        mr_done = asyncio.run(finance_router.complete_manual_refund(
            "mref-1",
            finance_router.CompleteManualRefundRequest(refund_utr="REF-PNB-777"),
            current_user=acct,
        ))

    assert mr_done["status"] == "completed"
    assert mr_done["clawback"]["success"] is True
    assert WalletService.get_summary("doc-u1")["balance"] == 0.0
    assert db.store["payments"][0]["status"] == "refunded"
    assert any(a["action"] == "finance.manual_refund_completed" for a in db.store["audit_log"])
    mock_notif.assert_awaited()
