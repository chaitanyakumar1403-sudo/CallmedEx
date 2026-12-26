"""Phase C Regression Tests — Unified Platform Wallet Ledger & Real-Time Accrual."""
from __future__ import annotations

import asyncio
import copy
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from app.models.schemas import BookingStatus
from app.routers import bookings as bookings_router
from app.routers import payments as payments_router
from app.routers import pharmacy_orders as pharmacy_router
from app.routers import physio as physio_router
from app.routers import samples as samples_router
from app.services import dispatch_engine as de_mod
from app.services import payment as payment_mod
from app.services import samples as samples_svc_mod
from app.services import telemedicine as tele_mod
from app.services import wallet as wallet_mod
from app.services import wallet_accrual as accrual_mod
from app.services.dispatch_engine import UniversalDispatchEngine
from app.services.payment import PaymentService
from app.services.samples import SampleService
from app.services.telemedicine import TelemedicineService
from app.services.wallet import WalletLedgerError, WalletService
from app.services.wallet_accrual import (
    accrue_booking_completion,
    accrue_lab_booking_completion,
    credit_pending_booking_on_payment_verify,
)
from tests.test_nurse_end_to_end import FakeSupabase, InMemoryTable


def _make_seed(fee_pct: float = 20.0):
    now = datetime.now(timezone.utc).isoformat()
    return {
        "platform_settings": [
            {"key": "default_platform_fee_pct", "value": {"percent": fee_pct}},
        ],
        "users": [
            {"id": "pat-1", "role": "patient", "full_name": "Asha Patient", "email": "asha@example.com"},
            {"id": "doc-u1", "role": "doctor", "full_name": "Dr. Rao", "email": "rao@example.com"},
            {"id": "nurse-u1", "role": "nurse", "full_name": "Nurse Kavya", "email": "kavya@example.com"},
            {"id": "diet-u1", "role": "dietitian", "full_name": "DT Meera", "email": "meera@example.com"},
            {"id": "dent-u1", "role": "dentist", "full_name": "Dr. Teeth", "email": "dent@example.com"},
            {"id": "pharm-u1", "role": "pharmacy", "full_name": "Apollo Meds", "email": "pharm@example.com"},
            {"id": "org-u1", "role": "organization", "full_name": "Vizag Diagnostics", "email": "org@example.com"},
            {"id": "phlebo-u1", "role": "phlebotomist", "full_name": "Ravi Phlebo", "email": "phlebo@example.com"},
            {"id": "physio-u1", "role": "physiotherapist", "full_name": "PT Priya", "email": "priya@example.com"},
            {"id": "admin-1", "role": "admin", "full_name": "Platform Admin", "email": "admin@example.com"},
            {"id": "acct-1", "role": "accounts", "full_name": "Accounts Staff", "email": "acct@example.com"},
        ],
        "doctors": [{"id": "doc-prof-1", "user_id": "doc-u1", "specialization": "General"}],
        "nurses": [{"id": "nurse-prof-1", "user_id": "nurse-u1", "total_completed": 0}],
        "dietitians": [{"id": "diet-prof-1", "user_id": "diet-u1"}],
        "dentists": [{"id": "dent-prof-1", "user_id": "dent-u1"}],
        "pharmacies": [{"id": "pharm-prof-1", "user_id": "pharm-u1", "pharmacy_name": "Apollo Meds"}],
        "organizations": [{"id": "org-prof-1", "user_id": "org-u1", "organization_name": "Vizag Diagnostics"}],
        "physiotherapists": [{"id": "physio-prof-1", "user_id": "physio-u1"}],
        "phlebotomists": [{"id": "phlebo-prof-1", "user_id": "phlebo-u1", "per_collection_rate": 150.0}],
        "bookings": [],
        "payments": [],
        "settlements": [],
        "provider_wallets": [],
        "wallet_transactions": [],
        "provider_commission_receivables": [],
        "consultations": [],
        "dispatch_requests": [],
        "pharmacy_orders": [],
        "samples": [],
        "sample_events": [],
        "booking_status_history": [],
        "documents": [],
        "notifications": [],
        "_now": now,
    }


def _patch_db(monkeypatch, db: FakeSupabase):
    for mod in (
        wallet_mod,
        accrual_mod,
        payment_mod,
        payments_router,
        bookings_router,
        tele_mod,
        de_mod,
        pharmacy_router,
        samples_svc_mod,
        samples_router,
        physio_router,
    ):
        monkeypatch.setattr(mod, "supabase", db, raising=False)
    monkeypatch.setattr(
        "app.services.marketplace.PricingService.platform_fee_pct",
        staticmethod(lambda: float(db.store["platform_settings"][0]["value"]["percent"])),
    )


def _seed_paid_booking(db: FakeSupabase, booking_id: str, provider_id: str, provider_type: str, service_type: str, amount: float, payment_status: str = "paid", pay_state: str = "captured", gateway: str = "razorpay", series_id: str | None = None):
    now = datetime.now(timezone.utc).isoformat()
    b = {
        "id": booking_id,
        "patient_id": "pat-1",
        "provider_id": provider_id,
        "provider_type": provider_type,
        "service_type": service_type,
        "status": "confirmed",
        "payment_status": payment_status,
        "payment_method": gateway,
        "final_amount": amount,
        "total_price": amount,
        "series_id": series_id,
        "created_at": now,
        "updated_at": now,
    }
    db.store["bookings"].append(b)
    p = {
        "id": f"pay-{booking_id}",
        "booking_id": booking_id,
        "patient_id": "pat-1",
        "provider_id": provider_id,
        "amount": amount,
        "platform_fee": round(amount * 0.2, 2),
        "provider_payout": round(amount * 0.8, 2),
        "status": pay_state,
        "gateway": gateway,
        "payment_method": gateway,
        "created_at": now,
        "updated_at": now,
    }
    db.store["payments"].append(p)
    return b, p


@pytest.mark.asyncio
async def test_doctor_video_finalize_credits_once(monkeypatch):
    db = FakeSupabase(_make_seed(fee_pct=20.0))
    _patch_db(monkeypatch, db)
    now = datetime.now(timezone.utc).isoformat()
    _seed_paid_booking(db, "bk-doc-1", "doc-prof-1", "doctor", "video_consultation", 500.0)
    db.store["consultations"].append({
        "id": "cons-doc-1",
        "booking_id": "bk-doc-1",
        "patient_id": "pat-1",
        "doctor_id": "doc-u1",
        "provider_role": "doctor",
        "consultation_kind": "medical",
        "status": "in_progress",
        "created_at": now,
    })

    res1 = await TelemedicineService.finalize_consultation(
        "cons-doc-1",
        "Patient reports mild fever.",
        doctor_rx={"diagnosis": "Viral Fever", "clinical_notes": "Rest and hydration."},
    )
    res2 = await TelemedicineService.finalize_consultation(
        "cons-doc-1",
        "Patient reports mild fever.",
        doctor_rx={"diagnosis": "Viral Fever", "clinical_notes": "Rest and hydration."},
    )

    assert res1["payout"]["wallet_credited"] is True
    assert res1["payout"]["provider_share_amount"] == 400.0
    assert res2["payout"]["duplicate"] is True
    summary = WalletService.get_summary("doc-u1")
    assert summary["balance"] == 400.0
    assert summary["lifetime_earned"] == 400.0
    assert len(summary["transactions"]) == 1


@pytest.mark.asyncio
async def test_dietitian_video_and_physio_excluded_from_telemed_payout(monkeypatch):
    db = FakeSupabase(_make_seed(fee_pct=15.0))
    _patch_db(monkeypatch, db)
    now = datetime.now(timezone.utc).isoformat()
    _seed_paid_booking(db, "bk-diet-1", "diet-prof-1", "dietitian", "video_consultation", 1000.0)
    db.store["consultations"].append({
        "id": "cons-diet-1",
        "booking_id": "bk-diet-1",
        "patient_id": "pat-1",
        "doctor_id": "diet-u1",
        "provider_role": "dietitian",
        "consultation_kind": "dietetics",
        "status": "in_progress",
        "created_at": now,
    })
    res = await TelemedicineService.finalize_consultation(
        "cons-diet-1",
        "Discussed diabetic meal chart.",
        doctor_rx={"clinical_notes": "1600 kcal low-GI diet."},
    )
    assert res["payout"]["wallet_credited"] is True
    assert res["payout"]["platform_fee_pct"] == 15.0
    assert res["payout"]["provider_share_amount"] == 850.0
    assert WalletService.get_summary("diet-u1")["balance"] == 850.0

    # Physio consultation finalized via telemedicine must NOT accrue via telemed drug-Rx path
    _seed_paid_booking(db, "bk-pt-1", "physio-u1", "physiotherapist", "physiotherapy", 800.0)
    db.store["consultations"].append({
        "id": "cons-pt-1",
        "booking_id": "bk-pt-1",
        "patient_id": "pat-1",
        "doctor_id": "physio-u1",
        "provider_role": "physiotherapist",
        "consultation_kind": "physiotherapy",
        "status": "in_progress",
        "created_at": now,
    })
    pt_res = await TelemedicineService.finalize_consultation(
        "cons-pt-1",
        "Knee rehab exercises",
        doctor_rx={"clinical_notes": "ACL week 2 protocol."},
    )
    assert "payout" not in pt_res
    assert WalletService.get_summary("physio-u1")["balance"] == 0.0


@pytest.mark.asyncio
async def test_nurse_home_visit_dispatch_completion_credits_once(monkeypatch):
    db = FakeSupabase(_make_seed(fee_pct=20.0))
    _patch_db(monkeypatch, db)
    now = datetime.now(timezone.utc).isoformat()
    _seed_paid_booking(db, "bk-nurse-1", "nurse-u1", "nurse", "nurse_visit", 600.0)
    db.store["dispatch_requests"].append({
        "id": "disp-nurse-1",
        "booking_id": "bk-nurse-1",
        "patient_id": "pat-1",
        "assigned_provider_id": "nurse-u1",
        "provider_type": "nurse",
        "status": "in_progress",
        "created_at": now,
    })

    out1 = await UniversalDispatchEngine.update_status("disp-nurse-1", "completed", provider_id="nurse-u1")
    out2 = await UniversalDispatchEngine.update_status("disp-nurse-1", "completed", provider_id="nurse-u1")

    assert out1["success"] is True
    assert out1["payout"]["wallet_credited"] is True
    assert out1["payout"]["provider_share_amount"] == 480.0
    assert out2["payout"]["duplicate"] is True
    assert WalletService.get_summary("nurse-u1")["balance"] == 480.0


@pytest.mark.asyncio
async def test_dentist_booking_complete_and_status_credit_once(monkeypatch):
    db = FakeSupabase(_make_seed(fee_pct=20.0))
    _patch_db(monkeypatch, db)
    _seed_paid_booking(db, "bk-dent-1", "dent-prof-1", "dentist", "dental_care", 1200.0)

    # First via PATCH /{id}/status -> completed
    await bookings_router.update_booking_status(
        "bk-dent-1",
        BookingStatus.COMPLETED,
        current_user={"sub": "admin-1", "role": "admin"},
    )
    # Second via PATCH /{id}/complete
    await bookings_router.complete_booking(
        "bk-dent-1",
        current_user={"sub": "admin-1", "role": "admin"},
    )

    summary = WalletService.get_summary("dent-u1")
    assert summary["balance"] == 960.0
    assert len(summary["transactions"]) == 1


@pytest.mark.asyncio
async def test_pharmacy_order_delivered_credits_once(monkeypatch):
    db = FakeSupabase(_make_seed(fee_pct=20.0))
    _patch_db(monkeypatch, db)
    now = datetime.now(timezone.utc).isoformat()
    db.store["pharmacy_orders"].append({
        "id": "ord-pharm-1",
        "patient_id": "pat-1",
        "pharmacy_id": "pharm-prof-1",
        "total_cost": 750.0,
        "status": "out_for_delivery",
        "payment_status": "paid",
        "created_at": now,
    })

    req = pharmacy_router.OrderStatusUpdate(status="delivered")
    res1 = await pharmacy_router.update_order_status(
        "ord-pharm-1", req, current_user={"sub": "pharm-u1", "role": "pharmacy"}
    )
    assert res1["payout"]["wallet_credited"] is True
    assert res1["payout"]["provider_share_amount"] == 600.0

    # Double call directly on helper simulates retry / idempotency
    res2 = accrual_mod.accrue_pharmacy_order_completion("ord-pharm-1", actor_id="pharm-u1")
    assert res2["duplicate"] is True
    assert WalletService.get_summary("pharm-u1")["balance"] == 600.0
    assert len(WalletService.get_summary("pharm-u1")["transactions"]) == 1


@pytest.mark.asyncio
async def test_organization_lab_report_credits_org_once_and_never_phlebo(monkeypatch):
    db = FakeSupabase(_make_seed(fee_pct=20.0))
    _patch_db(monkeypatch, db)
    now = datetime.now(timezone.utc).isoformat()
    _seed_paid_booking(db, "bk-lab-1", "org-prof-1", "organization", "home_collection", 1000.0)
    db.store["samples"].extend([
        {
            "id": "smp-1",
            "booking_id": "bk-lab-1",
            "patient_id": "pat-1",
            "phlebotomist_user_id": "phlebo-u1",
            "destination_org_user_id": "org-u1",
            "barcode": "CMX-000001",
            "status": "received",
            "created_at": now,
        },
        {
            "id": "smp-2",
            "booking_id": "bk-lab-1",
            "patient_id": "pat-1",
            "phlebotomist_user_id": "phlebo-u1",
            "destination_org_user_id": "org-u1",
            "barcode": "CMX-000002",
            "status": "received",
            "created_at": now,
        },
    ])

    # Dispatch engine completion for phlebotomist MUST NOT credit service_payout to phlebo OR org
    db.store["dispatch_requests"].append({
        "id": "disp-phlebo-1",
        "booking_id": "bk-lab-1",
        "patient_id": "pat-1",
        "assigned_provider_id": "phlebo-u1",
        "provider_type": "phlebotomist",
        "status": "in_progress",
        "created_at": now,
    })
    await UniversalDispatchEngine.update_status("disp-phlebo-1", "completed", provider_id="phlebo-u1")
    assert WalletService.get_summary("phlebo-u1")["balance"] == 0.0
    assert WalletService.get_summary("org-u1")["balance"] == 0.0

    # First tube report ready while second tube still pending -> wait before crediting org
    with patch("app.services.notification_engine.NotificationEngine.send_multi", new=AsyncMock()):
        r1 = await SampleService.upload_report("smp-1", "org-u1", "https://example.com/r1.pdf")
        assert r1["payout"]["wallet_credited"] is False
        assert r1["payout"]["reason"] == "remaining_samples_pending_report"

        # Second tube report ready -> credits org ONCE!
        r2 = await SampleService.upload_report("smp-2", "org-u1", "https://example.com/r2.pdf")
        assert r2["payout"]["wallet_credited"] is True
        assert r2["payout"]["provider_share_amount"] == 800.0

    # Retried accrual call -> duplicate, zero double credit!
    r3 = accrue_lab_booking_completion("bk-lab-1", actor_id="org-u1")
    assert r3["duplicate"] is True
    assert WalletService.get_summary("org-u1")["balance"] == 800.0
    # Phlebotomist never receives service_payout
    assert WalletService.get_summary("phlebo-u1")["balance"] == 0.0


def test_test_bypass_and_waived_credit_zero(monkeypatch):
    db = FakeSupabase(_make_seed(fee_pct=20.0))
    _patch_db(monkeypatch, db)
    _seed_paid_booking(db, "bk-test-1", "doc-u1", "doctor", "video_consultation", 500.0, payment_status="test_bypass", pay_state="captured", gateway="test_bypass")
    _seed_paid_booking(db, "bk-waiv-1", "doc-u1", "doctor", "video_consultation", 500.0, payment_status="waived", pay_state="captured", gateway="waived")

    r1 = accrue_booking_completion("bk-test-1", actor_id="doc-u1")
    r2 = accrue_booking_completion("bk-waiv-1", actor_id="doc-u1")

    assert r1["skipped"] is True and r1["wallet_credited"] is False
    assert r2["skipped"] is True and r2["wallet_credited"] is False
    assert WalletService.get_summary("doc-u1")["balance"] == 0.0
    assert WalletService.get_summary("doc-u1")["lifetime_earned"] == 0.0


def test_cash_on_visit_logs_receivable_never_credits_wallet(monkeypatch):
    db = FakeSupabase(_make_seed(fee_pct=20.0))
    _patch_db(monkeypatch, db)
    _seed_paid_booking(
        db, "bk-cash-1", "nurse-u1", "nurse", "nurse_visit", 1000.0,
        payment_status="cash_collected", pay_state="created", gateway="cash_on_visit",
    )

    r1 = accrue_booking_completion("bk-cash-1", actor_id="nurse-u1", cash_collected=True)
    r2 = accrue_booking_completion("bk-cash-1", actor_id="nurse-u1", cash_collected=True)

    assert r1["wallet_credited"] is False and r1["receivable_recorded"] is True
    assert r1["platform_commission_receivable"] == 200.0
    assert r2["receivable_recorded"] is True
    assert len(db.store["provider_commission_receivables"]) == 1
    summary = WalletService.get_summary("nurse-u1")
    assert summary["balance"] == 0.0
    assert summary["cash_commission_owed"] == 200.0


def test_qr_unverified_shows_pending_verification_and_verify_credits_only_completed(monkeypatch):
    db = FakeSupabase(_make_seed(fee_pct=20.0))
    _patch_db(monkeypatch, db)

    # Completed booking paid via unverified QR
    b_done, p_done = _seed_paid_booking(
        db, "bk-qr-done", "doc-u1", "doctor", "video_consultation", 1000.0,
        payment_status="qr_submitted_unverified", pay_state="verification_pending", gateway="merchant_upi_qr",
    )
    b_done["status"] = "completed"

    # Uncompleted booking paid via unverified QR
    b_open, p_open = _seed_paid_booking(
        db, "bk-qr-open", "doc-u1", "doctor", "video_consultation", 500.0,
        payment_status="qr_submitted_unverified", pay_state="verification_pending", gateway="merchant_upi_qr",
    )
    b_open["status"] = "confirmed"

    acc_res = accrue_booking_completion("bk-qr-done", actor_id="doc-u1")
    assert acc_res["pending_verification"] is True
    assert acc_res["wallet_credited"] is False

    summary = WalletService.get_summary("doc-u1")
    assert summary["available_to_settle"] == 0.0
    assert summary["pending_bank_verification"] == 800.0  # only completed ₹1000 * 0.8

    # Phase D verifies both payments -> flips payments to captured & bookings to paid
    p_done["status"] = "captured"
    b_done["payment_status"] = "paid"
    v_done = credit_pending_booking_on_payment_verify(p_done, actor_id="acct-1")
    assert v_done["total_credited"] == 800.0
    assert len(v_done["credited_bookings"]) == 1

    # Re-calling verify on already-credited booking does NOT double-credit
    v_done_2 = credit_pending_booking_on_payment_verify(p_done, actor_id="acct-1")
    assert v_done_2["total_credited"] == 0.0
    assert v_done_2["credited_bookings"][0]["duplicate"] is True

    # Open booking must NOT be credited on verify (deferred until completion)
    p_open["status"] = "captured"
    b_open["payment_status"] = "paid"
    v_open = credit_pending_booking_on_payment_verify(p_open, actor_id="acct-1")
    assert v_open["total_credited"] == 0.0
    assert v_open["deferred_bookings"] == ["bk-qr-open"]
    assert WalletService.get_summary("doc-u1")["balance"] == 800.0

    # Later completing open booking credits ₹400 exactly once
    b_open["status"] = "completed"
    later = accrue_booking_completion("bk-qr-open", actor_id="doc-u1")
    assert later["wallet_credited"] is True
    assert later["provider_share_amount"] == 400.0
    assert WalletService.get_summary("doc-u1")["balance"] == 1200.0


def test_get_provider_earnings_sums_more_than_20_rows_and_excludes_invalid(monkeypatch):
    db = FakeSupabase(_make_seed(fee_pct=20.0))
    _patch_db(monkeypatch, db)
    now = datetime.now(timezone.utc)

    # 25 real captured payments of ₹500 (₹400 provider share each) -> ₹10,000 total!
    for i in range(25):
        ts = (now - timedelta(minutes=i)).isoformat()
        db.store["payments"].append({
            "id": f"pay-real-{i}",
            "booking_id": f"bk-real-{i}",
            "patient_id": "pat-1",
            "provider_id": "doc-u1",
            "amount": 500.0,
            "platform_fee": 100.0,
            "provider_payout": 400.0,
            "status": "settled" if i < 5 else "captured",
            "gateway": "razorpay",
            "payment_method": "razorpay",
            "created_at": ts,
        })

    # Invalid rows that must be excluded
    db.store["payments"].extend([
        {"id": "p-test", "provider_id": "doc-u1", "amount": 9999, "provider_payout": 7999, "status": "captured", "gateway": "test_bypass", "created_at": now.isoformat()},
        {"id": "p-waiv", "provider_id": "doc-u1", "amount": 9999, "provider_payout": 7999, "status": "captured", "gateway": "waived", "created_at": now.isoformat()},
        {"id": "p-cash", "provider_id": "doc-u1", "amount": 9999, "provider_payout": 7999, "status": "captured", "gateway": "cash_on_visit", "created_at": now.isoformat()},
        {"id": "p-pend", "provider_id": "doc-u1", "amount": 9999, "provider_payout": 7999, "status": "verification_pending", "gateway": "merchant_upi_qr", "created_at": now.isoformat()},
        {"id": "p-rej", "provider_id": "doc-u1", "amount": 9999, "provider_payout": 7999, "status": "rejected", "gateway": "merchant_upi_qr", "created_at": now.isoformat()},
    ])

    earnings = PaymentService.get_provider_earnings("doc-u1", limit=20)
    assert earnings["total_earned"] == 10000.0
    assert earnings["settled"] == 2000.0
    assert earnings["pending_settlement"] == 8000.0
    assert earnings["transaction_count"] == 25
    assert len(earnings["transactions"]) == 20  # paginated list, full totals!


@pytest.mark.asyncio
async def test_wallet_summary_rbac_for_provider_user_id(monkeypatch):
    db = FakeSupabase(_make_seed(fee_pct=20.0))
    _patch_db(monkeypatch, db)
    WalletService.credit("doc-u1", 400.0, "service_payout", booking_id="bk-x")

    # Non-admin / non-accounts requesting another provider's wallet -> 403
    for role in ("doctor", "nurse", "patient", "pharmacy", "organization"):
        with pytest.raises(HTTPException) as exc:
            await payments_router.get_wallet_summary(
                provider_user_id="doc-u1",
                current_user={"sub": "other-u1", "role": role},
            )
        assert exc.value.status_code == 403

    # Admin & accounts -> 200
    adm = await payments_router.get_wallet_summary(
        provider_user_id="doc-u1",
        current_user={"sub": "admin-1", "role": "admin"},
    )
    acct = await payments_router.get_wallet_summary(
        provider_user_id="doc-u1",
        current_user={"sub": "acct-1", "role": "accounts"},
    )
    assert adm["balance"] == 400.0
    assert acct["balance"] == 400.0


@pytest.mark.asyncio
async def test_wallet_summary_and_my_earnings_surface_503_on_db_outage(monkeypatch):
    class BrokenDB:
        def table(self, name):
            raise RuntimeError("Supabase timeout")

    _patch_db(monkeypatch, BrokenDB())

    with pytest.raises(WalletLedgerError):
        WalletService.get_summary("doc-u1")

    with pytest.raises(HTTPException) as exc1:
        await payments_router.get_wallet_summary(current_user={"sub": "doc-u1", "role": "doctor"})
    assert exc1.value.status_code == 503

    with pytest.raises(HTTPException) as exc2:
        await payments_router.my_earnings(current_user={"sub": "doc-u1", "role": "doctor"})
    assert exc2.value.status_code == 503
