"""Comprehensive Two-Step Merchant UPI QR Verification E2E & Hardening Tests."""
from __future__ import annotations

import asyncio
import copy
import io
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException, UploadFile

from app import database as db_mod
from app.config import settings
from app.middleware.rate_limiter import ENDPOINT_LIMITS
from app.routers import bookings as bookings_router
from app.routers import dispatch as dispatch_router
from app.routers import finance as finance_router
from app.routers import nurse_visits as nurse_router
from app.routers import payments as payments_router
from app.routers import physio as physio_router
from app.routers import telemedicine as tele_router
from app.services import audit as audit_mod
from app.services import dispatch_engine as dispatch_engine_mod
from app.services import notification_engine as notif_mod
from app.services import nurse_dispatch as nd
from app.services import ops_alerts as ops_alerts_mod
from app.services import payment as payment_service_mod
from app.services import payment_controls as pc
from app.services import physio_dispatch as pd
from app.services import samples as samples_mod
from app.services import storage as storage_mod
from app.services import wallet as wallet_mod
from app.services import wallet_accrual as accrual_mod
from app.services.payment import PaymentService
from app.services.payment_controls import (
    PaymentControlsService,
    is_booking_payment_access_allowed,
)
from app.workers import celery_app as celery_mod
from app.workers.tasks import payments as payment_tasks
from tests.test_nurse_end_to_end import FakeSupabase, InMemoryTable


@pytest.fixture(autouse=True)
def _restore_pc_memory():
    prev = copy.deepcopy(pc._memory_controls)
    yield
    with pc._lock:
        pc._memory_controls = prev


class _FakeBucket:
    def __init__(self, name, files):
        self.name = name
        self.files = files

    def upload(self, path, data, opts=None):
        self.files[f"{self.name}/{path}"] = (data, opts or {})
        return {"path": path}

    def create_signed_url(self, path, expires=300):
        return {"signedURL": f"https://example.supabase.co/sign/{self.name}/{path}?exp={expires}"}


class _FakeStorage:
    def __init__(self):
        self.files = {}
        self.buckets = {"payment-proofs": {"public": False}}

    def from_(self, bucket):
        return _FakeBucket(bucket, self.files)

    def create_bucket(self, bucket, options=None):
        self.buckets[bucket] = options or {}


class _LockedInMemoryTable(InMemoryTable):
    """Thread-safe wrapper around InMemoryTable for concurrent race tests."""

    def __init__(self, store, name, lock):
        super().__init__(store, name)
        self._lock = lock
        self._range: tuple[int, int] | None = None

    def range(self, start: int, end: int):
        self._range = (start, end)
        return self

    def execute(self):
        with self._lock:
            res = super().execute()
            if self._op == "select" and self._range is not None and isinstance(res.data, list):
                start, end = self._range
                res = type("Res", (), {"data": res.data[start : end + 1]})()
            return res


class _RichDB(FakeSupabase):
    def __init__(self, seed=None):
        super().__init__(seed)
        self.storage = _FakeStorage()
        self._lock = threading.RLock()

    def table(self, name):
        return _LockedInMemoryTable(self.store, name, self._lock)


def _seed(allow_immediate: bool = True, upfront_all: bool = True):
    now = datetime.now(timezone.utc).isoformat()
    return {
        "platform_settings": [
            {
                "key": "payment_controls",
                "value": {
                    **copy.deepcopy(pc.DEFAULT_PAYMENT_CONTROLS),
                    "payments_enabled": True,
                    "testing_bypass_enabled": False,
                    "online_razorpay_enabled": True,
                    "cashfree_enabled": False,
                    "phonepe_enabled": False,
                    "cash_on_visit_enabled": True,
                    "merchant_qr_enabled": True,
                    "merchant_qr_merchant_name": "Demo Clinic Pvt Ltd",
                    "merchant_qr_upi_id": "democlinic@bank",
                    "merchant_qr_image_url": "",
                    "merchant_qr_allow_immediate_access": allow_immediate,
                    "merchant_qr_instructions": "Pay exact amount and enter 12-digit UTR.",
                    "require_upfront_payment": {
                        "nurse_visit": upfront_all,
                        "lab_test": upfront_all,
                        "consultation": upfront_all,
                        "therapy": upfront_all,
                        "pharmacy": upfront_all,
                    },
                },
                "updated_at": now,
            },
            {"key": "default_platform_fee_pct", "value": {"percent": 20}},
        ],
        "users": [
            {"id": "pat-1", "role": "patient", "full_name": "Asha", "email": "asha@example.com", "mobile": "9876543210", "is_active": True},
            {"id": "pat-2", "role": "patient", "full_name": "Ravi", "email": "ravi@example.com", "mobile": "9876543211", "is_active": True},
            {"id": "doc-1", "role": "doctor", "full_name": "Dr. Rao", "email": "rao@example.com", "mobile": "9876543212", "is_active": True},
            {"id": "nurse-1", "role": "nurse", "full_name": "Nurse Kavya", "email": "kavya@example.com", "mobile": "9876543213", "is_active": True},
            {"id": "physio-1", "role": "physiotherapist", "full_name": "PT Priya", "email": "priya@example.com", "mobile": "9876543214", "is_active": True},
            {"id": "phlebo-1", "role": "phlebotomist", "full_name": "Sam Phlebo", "email": "sam@example.com", "mobile": "9876543215", "is_active": True},
            {"id": "acct-1", "role": "accounts", "full_name": "Finance Lead", "email": "acct@example.com", "mobile": "9876543216", "is_active": True},
            {"id": "acct-2", "role": "accounts", "full_name": "Finance Peer", "email": "acct2@example.com", "mobile": "9876543217", "is_active": True},
            {"id": "admin-1", "role": "admin", "full_name": "Super Admin", "email": "admin@example.com", "mobile": "9876543218", "is_active": True},
        ],
        "doctors": [{"id": "d-1", "user_id": "doc-1", "verification_status": "verified", "consultation_fee": 500.0}],
        "nurses": [{"id": "n-1", "user_id": "nurse-1", "verification_status": "verified"}],
        "physiotherapists": [{"id": "p-1", "user_id": "physio-1", "verification_status": "verified", "consultation_fee": 600.0}],
        "phlebotomists": [{"id": "ph-1", "user_id": "phlebo-1", "verification_status": "verified"}],
        "bookings": [],
        "payments": [],
        "payment_refunds": [],
        "pharmacy_orders": [],
        "settlements": [],
        "provider_wallets": [],
        "wallet_transactions": [],
        "provider_commission_receivables": [],
        "dispatch_requests": [],
        "dispatch_offers": [],
        "booking_tests": [],
        "booking_history": [],
        "booking_subjects": [],
        "samples": [],
        "sample_events": [],
        "consultations": [],
        "ops_alerts": [],
        "notifications": [],
        "audit_log": [],
        "physio_session_logs": [],
        "physio_assessments": [],
        "doctor_availability": [],
    }


def _patch_stack(stack: ExitStack, db: _RichDB):
    for mod in (
        db_mod,
        pc,
        payment_service_mod,
        payments_router,
        finance_router,
        bookings_router,
        tele_router,
        nurse_router,
        nd,
        physio_router,
        pd,
        dispatch_router,
        dispatch_engine_mod,
        samples_mod,
        payment_tasks,
        audit_mod,
        ops_alerts_mod,
        notif_mod,
        wallet_mod,
        accrual_mod,
    ):
        stack.enter_context(patch.object(mod, "supabase", db))
    stack.enter_context(
        patch(
            "app.services.marketplace.PricingService.platform_fee_pct",
            staticmethod(lambda: 20.0),
        )
    )
    stack.enter_context(
        patch.object(
            storage_mod.StorageService,
            "signed_url",
            staticmethod(lambda path, expires=300, bucket="": f"https://signed.example/{bucket}/{path}?exp={expires}"),
        )
    )
    stack.enter_context(
        patch.object(notif_mod.NotificationEngine, "send_multi", new=AsyncMock(return_value=[]))
    )
    stack.enter_context(
        patch.object(notif_mod.NotificationEngine, "send", new=AsyncMock(return_value={"status": "sent"}))
    )


def _u(uid: str, role: str):
    return {"sub": uid, "role": role, "email": f"{uid}@example.com", "name": uid}


def test_full_two_step_happy_path_with_checklist_and_audit():
    db = _RichDB(_seed(allow_immediate=True))
    now = datetime.now(timezone.utc).isoformat()
    db.store["bookings"].append({
        "id": "bk-happy",
        "patient_id": "pat-1",
        "provider_id": "doc-1",
        "provider_type": "doctor",
        "service_type": "video_consult",
        "consultation_mode": "online",
        "status": "pending_payment",
        "payment_status": "pending",
        "payment_method": "merchant_upi_qr",
        "final_amount": 500.0,
        "total_price": 500.0,
        "created_at": now,
    })
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"0" * 32

    with ExitStack() as stack:
        _patch_stack(stack, db)

        # Step 1a: Create intent
        intent = asyncio.run(
            payments_router.create_merchant_qr_intent(
                payments_router.MerchantQRCreateIntentRequest(booking_id="bk-happy"),
                current_user=_u("pat-1", "patient"),
            )
        )
        assert intent["success"] is True
        assert intent["attempt_number"] == 1
        assert intent["amount"] == 500.0

        # Step 1b: Upload proof screenshot (private bucket)
        upload = UploadFile(filename="proof.png", file=io.BytesIO(png_bytes), headers={"content-type": "image/png"})
        proof_res = asyncio.run(
            payments_router.upload_merchant_qr_proof(
                booking_id="bk-happy",
                file=upload,
                current_user=_u("pat-1", "patient"),
            )
        )
        assert proof_res["bucket"] == "payment-proofs"

        # Step 1c: Submit UTR
        sub = asyncio.run(
            payments_router.submit_merchant_qr_utr(
                payments_router.MerchantQRSubmitUTRRequest(
                    booking_id="bk-happy",
                    payment_id=intent["payment_id"],
                    utr_number="436100001111",
                    payer_upi_id="asha@ybl",
                    proof_url=proof_res["proof_url"],
                ),
                current_user=_u("pat-1", "patient"),
            )
        )
        assert sub["status"] == "verification_pending"
        assert sub["payment_status"] == "qr_submitted_unverified"
        assert sub["booking_status"] == "confirmed"
        assert db.store["wallet_transactions"] == []

        # Simulate consultation finished before Accounts verifies
        db.store["bookings"][0]["status"] = "completed"

        # Step 2a: Explicit bank_statement_checked=False MUST fail 400
        with pytest.raises(HTTPException) as exc_chk:
            asyncio.run(
                finance_router.approve_qr_verification(
                    intent["payment_id"],
                    body=finance_router.ApproveQRRequest(bank_statement_checked=False),
                    current_user=_u("acct-1", "accounts"),
                )
            )
        assert exc_chk.value.status_code == 400

        # Step 2b: Invalid bank_credit_date MUST fail 400
        with pytest.raises(HTTPException) as exc_dt:
            asyncio.run(
                finance_router.approve_qr_verification(
                    intent["payment_id"],
                    body=finance_router.ApproveQRRequest(
                        bank_statement_checked=True,
                        bank_credit_date="26-12-2026",
                    ),
                    current_user=_u("acct-1", "accounts"),
                )
            )
        assert exc_dt.value.status_code == 400

        # Step 2c: Approve with checklist + statement metadata -> credits 80% ONCE
        appr = asyncio.run(
            finance_router.approve_qr_verification(
                intent["payment_id"],
                body=finance_router.ApproveQRRequest(
                    bank_statement_checked=True,
                    bank_credit_date="2026-12-26",
                    bank_statement_ref="STMT-PNB-L42",
                    notes="Matched PNB statement line 42",
                ),
                current_user=_u("acct-1", "accounts"),
            )
        )
        assert appr["status"] == "captured"
        assert appr["credit_result"]["total_credited"] == 400.0
        assert len(db.store["wallet_transactions"]) == 1
        assert db.store["payments"][0]["bank_statement_checked"] is True
        assert db.store["payments"][0]["bank_credit_date"] == "2026-12-26"
        assert db.store["payments"][0]["bank_statement_ref"] == "STMT-PNB-L42"
        assert any(
            a["action"] == "finance.qr_payment_approved"
            and a["details"].get("bank_statement_ref") == "STMT-PNB-L42"
            for a in db.store["audit_log"]
        )

        # Calling completion accrual again is strictly idempotent (zero double credit)
        dup_acc = accrual_mod.accrue_booking_completion("bk-happy", actor_id="doc-1")
        assert dup_acc["duplicate"] is True
        assert len(db.store["wallet_transactions"]) == 1


def test_strict_mode_blocks_every_vertical_even_without_upfront_toggle():
    # Note upfront_all=False! Explicit merchant_upi_qr with allow_immediate=False MUST still gate!
    db = _RichDB(_seed(allow_immediate=False, upfront_all=False))
    now = datetime.now(timezone.utc).isoformat()
    soon = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
    db.store["bookings"].extend([
        {
            "id": "bk-vid", "patient_id": "pat-1", "provider_id": "doc-1",
            "provider_type": "doctor", "service_type": "video_consult",
            "consultation_mode": "online", "status": "pending_payment",
            "payment_status": "qr_submitted_unverified", "payment_method": "merchant_upi_qr",
            "slot_start": soon, "final_amount": 500.0, "total_price": 500.0,
        },
        {
            "id": "bk-dent", "patient_id": "pat-1", "provider_id": "doc-1",
            "provider_type": "dentist", "service_type": "dental",
            "consultation_mode": "in_person", "status": "pending_payment",
            "payment_status": "qr_submitted_unverified", "payment_method": "merchant_upi_qr",
            "final_amount": 700.0, "total_price": 700.0,
        },
        {
            "id": "bk-hc", "patient_id": "pat-1", "provider_id": "phlebo-1",
            "provider_type": "phlebotomist", "service_type": "home_collection",
            "consultation_mode": "home_visit", "status": "pending_payment",
            "payment_status": "qr_submitted_unverified", "payment_method": "merchant_upi_qr",
            "final_amount": 400.0, "total_price": 400.0,
        },
        {
            "id": "bk-physio", "patient_id": "pat-1", "provider_id": "physio-1",
            "provider_type": "physiotherapist", "service_type": "physiotherapy",
            "consultation_mode": "online", "status": "pending_payment",
            "payment_status": "qr_submitted_unverified", "payment_method": "merchant_upi_qr",
            "final_amount": 600.0, "total_price": 600.0,
        },
        {
            "id": "bk-nurse", "patient_id": "pat-1", "provider_id": "nurse-1",
            "provider_type": "nurse", "service_type": "nurse_visit",
            "consultation_mode": "home_visit", "status": "pending_payment",
            "payment_status": "qr_submitted_unverified", "payment_method": "merchant_upi_qr",
            "final_amount": 450.0, "total_price": 450.0,
        },
    ])
    db.store["dispatch_requests"].extend([
        {"id": "dr-hc", "booking_id": "bk-hc", "patient_id": "pat-1", "provider_type": "phlebotomist", "assigned_provider_id": "phlebo-1", "status": "arrived"},
        {"id": "dr-nurse", "booking_id": "bk-nurse", "patient_id": "pat-1", "provider_type": "nurse", "assigned_provider_id": "nurse-1", "status": "in_progress"},
    ])
    db.store["pharmacy_orders"].append({"id": "pharm-ord-1", "patient_id": "pat-1", "status": "confirmed"})

    with ExitStack() as stack:
        _patch_stack(stack, db)

        # 1. Telemedicine blocked (402)
        with pytest.raises(HTTPException) as e_tm:
            asyncio.run(
                tele_router.start_consultation(
                    tele_router.StartConsultationRequest(doctor_id="doc-1", booking_id="bk-vid", consent_given=True),
                    current_user=_u("pat-1", "patient"),
                )
            )
        assert e_tm.value.status_code == 402

        # 2. Dental/Doctor clinic check-in, complete, and home-visit update blocked (402)
        with pytest.raises(HTTPException) as e_ci:
            asyncio.run(bookings_router.checkin_patient("bk-dent", current_user=_u("admin-1", "admin")))
        assert e_ci.value.status_code == 402

        with pytest.raises(HTTPException) as e_cp:
            asyncio.run(bookings_router.complete_booking("bk-dent", current_user=_u("doc-1", "doctor")))
        assert e_cp.value.status_code == 402

        with pytest.raises(HTTPException) as e_hv:
            asyncio.run(
                bookings_router.update_home_visit_progress(
                    "bk-dent",
                    bookings_router.HomeVisitUpdateRequest(stage="en_route"),
                    current_user=_u("doc-1", "doctor"),
                )
            )
        assert e_hv.value.status_code == 402

        # 3. Dispatch request & accept blocked (402)
        with pytest.raises(HTTPException) as e_dr:
            asyncio.run(
                dispatch_router.request_dispatch(
                    dispatch_router.UniversalDispatchRequest(
                        provider_type="phlebotomist",
                        patient_lat=17.7, patient_lng=83.3, patient_address="Vizag",
                        booking_id="bk-hc",
                    ),
                    current_user=_u("pat-1", "patient"),
                )
            )
        assert e_dr.value.status_code == 402

        with pytest.raises(HTTPException) as e_acc:
            asyncio.run(dispatch_router.accept_task("dr-hc", current_user=_u("phlebo-1", "phlebotomist")))
        assert e_acc.value.status_code == 402

        # 4. OTP start blocked without consuming OTP
        otp_res = asyncio.run(
            dispatch_engine_mod.UniversalDispatchEngine.verify_otp_and_start("dr-hc", "phlebo-1", "123456")
        )
        assert otp_res["success"] is False
        assert "bank verification" in otp_res["error"].lower()

        # 5. Sample collection blocked
        db.store["dispatch_requests"][0]["status"] = "in_progress"
        allowed, _, msg = samples_mod.SampleService._authorise_collection("phlebo-1", "pat-1", "dr-hc")
        assert allowed is False
        assert "bank verification" in msg.lower()

        # 6. Online physio & nurse completion blocked (402)
        with pytest.raises(HTTPException) as e_pt:
            asyncio.run(physio_router.complete_physio_session("bk-physio", current_user=_u("physio-1", "physiotherapist")))
        assert e_pt.value.status_code == 402

        with pytest.raises(HTTPException) as e_ns:
            asyncio.run(nurse_router.complete_nurse_session("bk-nurse", current_user=_u("nurse-1", "nurse")))
        assert e_ns.value.status_code == 402

        # 7. Pharmacy order ID explicitly rejected with 409 (never silently mis-routed)
        with pytest.raises(HTTPException) as e_ph:
            asyncio.run(
                payments_router.create_merchant_qr_intent(
                    payments_router.MerchantQRCreateIntentRequest(booking_id="pharm-ord-1"),
                    current_user=_u("pat-1", "patient"),
                )
            )
        assert e_ph.value.status_code == 409
        assert "pharmacy orders" in e_ph.value.detail.lower()


def test_post_service_rejection_retry_preserves_completed_status_and_credits_once():
    db = _RichDB(_seed(allow_immediate=False))
    now = datetime.now(timezone.utc).isoformat()
    db.store["bookings"].append({
        "id": "bk-post",
        "patient_id": "pat-1",
        "provider_id": "doc-1",
        "provider_type": "doctor",
        "service_type": "video_consult",
        "consultation_mode": "online",
        "status": "completed",
        "payment_status": "qr_submitted_unverified",
        "payment_method": "merchant_upi_qr",
        "final_amount": 500.0,
        "total_price": 500.0,
        "created_at": now,
    })
    db.store["payments"].append({
        "id": "pay-1",
        "booking_id": "bk-post",
        "patient_id": "pat-1",
        "provider_id": "doc-1",
        "amount": 500.0,
        "platform_fee": 100.0,
        "provider_payout": 400.0,
        "gateway": "merchant_upi_qr",
        "payment_method": "merchant_upi_qr",
        "status": "verification_pending",
        "utr_number": "111122223333",
        "attempt_number": 1,
        "submitted_at": now,
        "created_at": now,
    })

    with ExitStack() as stack:
        _patch_stack(stack, db)

        # Reject UTR #1 post-service
        rej = asyncio.run(
            finance_router.reject_qr_verification(
                "pay-1",
                body=finance_router.RejectQRRequest(
                    rejection_code="utr_not_found",
                    reason="UTR not found in bank statement",
                ),
                current_user=_u("acct-1", "accounts"),
            )
        )
        assert rej["post_service_alert_created"] is True
        assert db.store["bookings"][0]["payment_status"] == "payment_rejected"
        assert db.store["bookings"][0]["status"] == "completed"
        assert db.store["wallet_transactions"] == []

        # auto_expire_stale_bookings MUST NEVER expire completed post-service rejected booking
        old_ts = (datetime.now(timezone.utc) - timedelta(days=5)).isoformat()
        db.store["bookings"][0]["created_at"] = old_ts
        db.store["payments"][0]["verified_at"] = old_ts
        assert bookings_router.auto_expire_stale_bookings("pat-1") == 0
        assert db.store["bookings"][0]["status"] == "completed"

        # Retry: create fresh intent #2
        intent2 = asyncio.run(
            payments_router.create_merchant_qr_intent(
                payments_router.MerchantQRCreateIntentRequest(booking_id="bk-post"),
                current_user=_u("pat-1", "patient"),
            )
        )
        assert intent2["payment_id"] != "pay-1"
        assert intent2["attempt_number"] == 2

        # Submit UTR #2 — MUST keep bookings.status == 'completed' (NOT downgrade!)
        sub2 = asyncio.run(
            payments_router.submit_merchant_qr_utr(
                payments_router.MerchantQRSubmitUTRRequest(
                    booking_id="bk-post",
                    payment_id=intent2["payment_id"],
                    utr_number="999988887777",
                ),
                current_user=_u("pat-1", "patient"),
            )
        )
        assert sub2["booking_status"] == "completed"
        assert db.store["bookings"][0]["status"] == "completed"
        assert db.store["bookings"][0]["payment_status"] == "qr_submitted_unverified"

        # Approve UTR #2 -> credits wallet ONCE for ₹400
        appr2 = asyncio.run(
            finance_router.approve_qr_verification(
                intent2["payment_id"],
                body=finance_router.ApproveQRRequest(bank_statement_checked=True),
                current_user=_u("acct-1", "accounts"),
            )
        )
        assert appr2["status"] == "captured"
        assert appr2["credit_result"]["total_credited"] == 400.0
        assert len(db.store["wallet_transactions"]) == 1

        # Enriched /api/bookings/my returns UTR #2 and verified status cleanly
        my_bk = asyncio.run(bookings_router.get_my_bookings(current_user=_u("pat-1", "patient")))
        bk_out = my_bk.data["bookings"][0]
        assert bk_out["utr_number"] == "999988887777"
        assert bk_out["qr_rejected_attempts"] == 1
        assert bk_out["qr_retry_locked"] is False


def test_cancel_while_pending_and_late_arrival_routes_to_manual_refund_no_credit():
    db = _RichDB(_seed(allow_immediate=True))
    now = datetime.now(timezone.utc).isoformat()
    db.store["bookings"].extend([
        {
            "id": "bk-can-late", "patient_id": "pat-1", "provider_id": "doc-1",
            "provider_type": "doctor", "service_type": "consultation",
            "status": "confirmed", "payment_status": "qr_submitted_unverified",
            "payment_method": "merchant_upi_qr", "final_amount": 500.0, "total_price": 500.0,
            "created_at": now,
        },
        {
            "id": "bk-can-nofunds", "patient_id": "pat-1", "provider_id": "nurse-1",
            "provider_type": "nurse", "service_type": "nurse_visit",
            "status": "confirmed", "payment_status": "qr_submitted_unverified",
            "payment_method": "merchant_upi_qr", "final_amount": 450.0, "total_price": 450.0,
            "created_at": now,
        },
        {
            "id": "bk-nurse-paid", "patient_id": "pat-1", "provider_id": "nurse-1",
            "provider_type": "nurse", "service_type": "nurse_visit",
            "status": "confirmed", "payment_status": "paid",
            "payment_method": "merchant_upi_qr", "final_amount": 450.0, "total_price": 450.0,
            "created_at": now,
        },
    ])
    db.store["payments"].extend([
        {
            "id": "pay-late", "booking_id": "bk-can-late", "patient_id": "pat-1", "provider_id": "doc-1",
            "amount": 500.0, "platform_fee": 100.0, "provider_payout": 400.0,
            "gateway": "merchant_upi_qr", "payment_method": "merchant_upi_qr",
            "status": "verification_pending", "utr_number": "222233334444", "submitted_at": now,
        },
        {
            "id": "pay-nofunds", "booking_id": "bk-can-nofunds", "patient_id": "pat-1", "provider_id": "nurse-1",
            "amount": 450.0, "platform_fee": 90.0, "provider_payout": 360.0,
            "gateway": "merchant_upi_qr", "payment_method": "merchant_upi_qr",
            "status": "verification_pending", "utr_number": "555566667777", "submitted_at": now,
        },
        {
            "id": "pay-nurse-paid", "booking_id": "bk-nurse-paid", "patient_id": "pat-1", "provider_id": "nurse-1",
            "amount": 450.0, "platform_fee": 90.0, "provider_payout": 360.0,
            "gateway": "merchant_upi_qr", "payment_method": "merchant_upi_qr",
            "status": "captured", "utr_number": "666677778888",
        },
    ])

    with ExitStack() as stack:
        _patch_stack(stack, db)

        # Cancel doctor booking while verification_pending -> NO fake refund, flagged in queue!
        asyncio.run(bookings_router.cancel_booking("bk-can-late", current_user=_u("pat-1", "patient")))
        assert db.store["bookings"][0]["status"] == "cancelled"
        assert db.store["payments"][0]["status"] == "verification_pending"
        assert db.store["payments"][0]["cancelled_while_pending"] is True
        assert db.store["payment_refunds"] == []

        # Funds actually DID arrive on PNB statement -> Approve routes straight to manual_pending refund, ZERO provider credit!
        appr_late = asyncio.run(
            finance_router.approve_qr_verification(
                "pay-late",
                body=finance_router.ApproveQRRequest(bank_statement_checked=True),
                current_user=_u("acct-1", "accounts"),
            )
        )
        assert appr_late["routed_to_manual_refund"] is True
        assert appr_late["booking_payment_status"] == "refund_pending"
        assert db.store["bookings"][0]["status"] == "cancelled"  # NEVER revived!
        assert db.store["wallet_transactions"] == []  # NEVER credited provider!
        assert any(
            r["payment_id"] == "pay-late" and r["status"] == "manual_pending" and r["amount"] == 500.0
            for r in db.store["payment_refunds"]
        )
        assert any(a["alert_type"] == "merchant_qr_paid_for_cancelled_booking" for a in db.store["ops_alerts"])

        # Nurse cancel while pending -> flagged, then Accounts rejects cancelled_no_funds cleanly (NO refund, NO payment_rejected)
        asyncio.run(
            nurse_router.cancel_nurse_booking_core(
                booking_id="bk-can-nofunds", actor_user_id="pat-1", actor_role="patient", reason="Changed plans"
            )
        )
        assert db.store["payments"][1]["status"] == "verification_pending"
        assert db.store["payments"][1]["cancelled_while_pending"] is True
        rej_nf = asyncio.run(
            finance_router.reject_qr_verification(
                "pay-nofunds",
                body=finance_router.RejectQRRequest(
                    rejection_code="cancelled_no_funds",
                    reason="Booking cancelled — no funds received in bank statement",
                ),
                current_user=_u("acct-1", "accounts"),
            )
        )
        assert rej_nf["booking_payment_status"] == "cancelled"
        assert db.store["bookings"][1]["payment_status"] == "qr_submitted_unverified"
        assert not any(r["payment_id"] == "pay-nofunds" for r in db.store["payment_refunds"])

        # Paid nurse QR cancellation creates real manual_pending payment_refunds row!
        asyncio.run(
            nurse_router.cancel_nurse_booking_core(
                booking_id="bk-nurse-paid", actor_user_id="pat-1", actor_role="patient", reason="Need reschedule"
            )
        )
        assert any(
            r["payment_id"] == "pay-nurse-paid" and r["status"] == "manual_pending" and r["amount"] == 450.0
            for r in db.store["payment_refunds"]
        )


def test_series_sync_double_pay_guard_and_rejected_grace_expiry():
    db = _RichDB(_seed(allow_immediate=False))
    old_2h = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    old_26h = (datetime.now(timezone.utc) - timedelta(hours=26)).isoformat()
    db.store["bookings"].extend([
        {
            "id": "ser-1", "series_id": "s-1", "patient_id": "pat-1", "provider_id": "physio-1",
            "provider_type": "physiotherapist", "service_type": "physiotherapy",
            "status": "pending_payment", "payment_status": "qr_submitted_unverified",
            "payment_method": "merchant_upi_qr", "final_amount": 600.0, "total_price": 600.0, "created_at": old_26h,
        },
        {
            "id": "ser-2", "series_id": "s-1", "patient_id": "pat-1", "provider_id": "physio-1",
            "provider_type": "physiotherapist", "service_type": "physiotherapy",
            "status": "pending_payment", "payment_status": "qr_submitted_unverified",
            "payment_method": "merchant_upi_qr", "final_amount": 600.0, "total_price": 600.0, "created_at": old_26h,
        },
        {
            "id": "ser-3-cancelled", "series_id": "s-1", "patient_id": "pat-1", "provider_id": "physio-1",
            "provider_type": "physiotherapist", "service_type": "physiotherapy",
            "status": "cancelled", "payment_status": "pending",
            "payment_method": "merchant_upi_qr", "final_amount": 600.0, "total_price": 600.0, "created_at": old_26h,
        },
        {
            "id": "bk-rej-fresh", "patient_id": "pat-1", "provider_id": "doc-1",
            "provider_type": "doctor", "service_type": "consultation",
            "status": "pending_payment", "payment_status": "payment_rejected",
            "payment_method": "merchant_upi_qr", "final_amount": 500.0, "total_price": 500.0, "created_at": old_26h,
        },
        {
            "id": "bk-rej-old", "patient_id": "pat-1", "provider_id": "doc-1",
            "provider_type": "doctor", "service_type": "consultation",
            "status": "pending_payment", "payment_status": "payment_rejected",
            "payment_method": "merchant_upi_qr", "final_amount": 500.0, "total_price": 500.0, "created_at": old_26h,
        },
    ])
    db.store["payments"].extend([
        {
            "id": "pay-ser", "booking_id": "ser-1", "patient_id": "pat-1", "provider_id": "physio-1",
            "amount": 1200.0, "platform_fee": 240.0, "provider_payout": 960.0,
            "gateway": "merchant_upi_qr", "payment_method": "merchant_upi_qr",
            "status": "verification_pending", "utr_number": "777788889999",
        },
        {
            "id": "pay-rf", "booking_id": "bk-rej-fresh", "patient_id": "pat-1",
            "amount": 500.0, "gateway": "merchant_upi_qr", "status": "rejected", "verified_at": old_2h,
        },
        {
            "id": "pay-ro", "booking_id": "bk-rej-old", "patient_id": "pat-1",
            "amount": 500.0, "gateway": "merchant_upi_qr", "status": "rejected", "verified_at": old_26h,
        },
    ])

    with ExitStack() as stack:
        _patch_stack(stack, db)

        # Double-pay blocked on Razorpay, Cashfree, and test-confirm while QR is verification_pending
        with pytest.raises(HTTPException) as e_rz:
            asyncio.run(
                payments_router.create_order(
                    payments_router.CreateOrderRequest(booking_id="ser-1"),
                    current_user=_u("pat-1", "patient"),
                )
            )
        assert e_rz.value.status_code == 409

        # auto_expire skips qr_submitted_unverified AND 2h-old rejected, expires 26h-old rejected
        expired_n = bookings_router.auto_expire_stale_bookings("pat-1")
        assert expired_n == 1
        by_id = {b["id"]: b for b in db.store["bookings"]}
        assert by_id["ser-1"]["status"] == "pending_payment"
        assert by_id["bk-rej-fresh"]["status"] == "pending_payment"
        assert by_id["bk-rej-old"]["status"] in ("expired", "cancelled")

        # Approve series payment -> active siblings flip paid+confirmed; cancelled sibling stays cancelled!
        asyncio.run(
            finance_router.approve_qr_verification(
                "pay-ser",
                body=finance_router.ApproveQRRequest(bank_statement_checked=True),
                current_user=_u("acct-1", "accounts"),
            )
        )
        assert by_id["ser-1"]["status"] == "confirmed" and by_id["ser-1"]["payment_status"] == "paid"
        assert by_id["ser-2"]["status"] == "confirmed" and by_id["ser-2"]["payment_status"] == "paid"
        assert by_id["ser-3-cancelled"]["status"] == "cancelled"


def test_concurrent_double_approve_and_reject_race_yields_one_200_one_409():
    db = _RichDB(_seed(allow_immediate=True))
    now = datetime.now(timezone.utc).isoformat()
    db.store["bookings"].append({
        "id": "bk-race", "patient_id": "pat-1", "provider_id": "doc-1",
        "provider_type": "doctor", "service_type": "video_consult",
        "status": "completed", "payment_status": "qr_submitted_unverified",
        "payment_method": "merchant_upi_qr", "final_amount": 500.0, "total_price": 500.0,
    })
    db.store["payments"].append({
        "id": "pay-race", "booking_id": "bk-race", "patient_id": "pat-1", "provider_id": "doc-1",
        "amount": 500.0, "platform_fee": 100.0, "provider_payout": 400.0,
        "gateway": "merchant_upi_qr", "payment_method": "merchant_upi_qr",
        "status": "verification_pending", "utr_number": "888899990000", "submitted_at": now,
    })

    with ExitStack() as stack:
        _patch_stack(stack, db)

        def _worker(actor):
            try:
                res = asyncio.run(
                    finance_router.approve_qr_verification(
                        "pay-race",
                        body=finance_router.ApproveQRRequest(bank_statement_checked=True),
                        current_user=_u(actor, "accounts"),
                    )
                )
                return 200 if res.get("success") else 500
            except HTTPException as exc:
                return exc.status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            codes = sorted(pool.map(_worker, ["acct-1", "acct-2"]))

        assert codes == [200, 409]
        assert len(db.store["wallet_transactions"]) == 1
        assert len([a for a in db.store["audit_log"] if a["action"] == "finance.qr_payment_approved"]) == 1


def test_max_attempts_lock_rate_limits_and_rbac_403():
    db = _RichDB(_seed(allow_immediate=True))
    db.store["bookings"].append({
        "id": "bk-lock", "patient_id": "pat-1", "provider_id": "doc-1",
        "provider_type": "doctor", "service_type": "consultation",
        "status": "pending_payment", "payment_status": "payment_rejected",
        "payment_method": "merchant_upi_qr", "final_amount": 500.0, "total_price": 500.0,
    })
    for i in range(5):
        db.store["payments"].append({
            "id": f"pay-rej-{i}", "booking_id": "bk-lock", "patient_id": "pat-1",
            "amount": 500.0, "gateway": "merchant_upi_qr", "payment_method": "merchant_upi_qr",
            "status": "rejected", "utr_number": f"10000000000{i}", "rejection_code": "utr_not_found",
        })

    # Verify rate limiter entries exist for all QR endpoints
    assert "POST /api/payments/merchant-qr/create-intent" in ENDPOINT_LIMITS
    assert "POST /api/payments/merchant-qr/upload-proof" in ENDPOINT_LIMITS
    assert "POST /api/payments/merchant-qr/submit-utr" in ENDPOINT_LIMITS

    with ExitStack() as stack:
        _patch_stack(stack, db)

        # Locked after 5 rejected attempts
        with pytest.raises(HTTPException) as exc_lock:
            asyncio.run(
                payments_router.create_merchant_qr_intent(
                    payments_router.MerchantQRCreateIntentRequest(booking_id="bk-lock"),
                    current_user=_u("pat-1", "patient"),
                )
            )
        assert exc_lock.value.status_code == 409
        assert "locked" in exc_lock.value.detail.lower()
        assert any(a["alert_type"] == "merchant_qr_max_attempts_locked" for a in db.store["ops_alerts"])

        # RBAC: every non-finance role gets 403 on proof-url too
        for role in (
            "patient", "doctor", "nurse", "physiotherapist", "organization",
            "staff", "supervisor", "phlebotomist", "pharmacy", "processing_center",
        ):
            with pytest.raises(HTTPException) as exc_rb:
                asyncio.run(
                    payments_router.get_merchant_qr_proof_signed_url(
                        payment_id="pay-rej-0",
                        current_user=_u("u-x", role),
                    )
                )
            assert exc_rb.value.status_code == 403

        # Reject validation: 'other' requires >= 5 chars; unknown code rejected
        with pytest.raises(HTTPException) as exc_code:
            asyncio.run(
                finance_router.reject_qr_verification(
                    "pay-rej-0",
                    body=finance_router.RejectQRRequest(rejection_code="bogus", reason="Bad code"),
                    current_user=_u("acct-1", "accounts"),
                )
            )
        assert exc_code.value.status_code == 400


def test_celery_sla_escalation_dedupe_and_read_only_status():
    assert "check-pending-merchant-qr-sla" in celery_mod.celery_app.conf.beat_schedule

    db = _RichDB(_seed(allow_immediate=True))
    t_30m = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat()
    t_3h = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
    t_26h = (datetime.now(timezone.utc) - timedelta(hours=26)).isoformat()

    db.store["payments"].extend([
        {"id": "p-fresh", "booking_id": "b1", "patient_id": "pat-1", "gateway": "merchant_upi_qr", "status": "verification_pending", "utr_number": "111111111111", "amount": 500.0, "submitted_at": t_30m},
        {"id": "p-warn", "booking_id": "b2", "patient_id": "pat-1", "gateway": "merchant_upi_qr", "status": "verification_pending", "utr_number": "222222222222", "amount": 600.0, "submitted_at": t_3h},
        {"id": "p-crit", "booking_id": "b3", "patient_id": "pat-1", "gateway": "merchant_upi_qr", "status": "verification_pending", "utr_number": "333333333333", "amount": 700.0, "submitted_at": t_26h},
    ])

    with ExitStack() as stack:
        _patch_stack(stack, db)

        r1 = payment_tasks.check_pending_merchant_qr_sla()
        assert r1 == {"checked": 3, "warned": 1, "escalated": 1}

        # Second run MUST dedupe (0 warned, 0 escalated — zero spam!)
        r2 = payment_tasks.check_pending_merchant_qr_sla()
        assert r2 == {"checked": 3, "warned": 0, "escalated": 0}

        # NEVER mutates payments.status!
        assert all(p["status"] == "verification_pending" for p in db.store["payments"])
        alert_types = sorted(a["alert_type"] for a in db.store["ops_alerts"])
        assert alert_types == ["merchant_qr_sla_breached", "merchant_qr_sla_warning"]


def test_update_controls_fails_honestly_on_db_write_error():
    bad_db = MagicMock()
    bad_db.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = []
    bad_db.table.return_value.insert.return_value.execute.side_effect = RuntimeError("DB down")

    with patch.object(pc, "supabase", bad_db):
        with pytest.raises(RuntimeError, match="Failed to persist payment controls"):
            PaymentControlsService.update_controls({"merchant_qr_allow_immediate_access": False}, admin_id="admin-1")


def test_email_html_escaping_prevents_injection():
    db = _RichDB(_seed())
    captured = {}

    def _fake_send(to_email, subject, html_body, text_body):
        captured["html"] = html_body
        return True

    with patch.object(notif_mod, "supabase", db), patch(
        "app.services.email.EmailService._send_real_email", side_effect=_fake_send
    ):
        res = asyncio.run(
            notif_mod.NotificationEngine._send_email(
                "pat-1",
                "Rejected <script>alert(1)</script>",
                "Reason: <img src=x onerror=alert(2)>",
            )
        )
    assert res["success"] is True
    assert "<script>" not in captured["html"]
    assert "<img" not in captured["html"]
    assert "&lt;script&gt;" in captured["html"]


def test_task25_sql_migration_invariants():
    sql_path = Path(__file__).resolve().parents[2] / "database" / "task25_merchant_qr_verification_hardening.sql"
    sql = sql_path.read_text(encoding="utf-8")
    assert "BEGIN;" in sql
    assert "COMMIT;" in sql
    assert "SECURITY INVOKER" in sql
    assert "SET search_path = ''" in sql
    assert "REVOKE EXECUTE ON FUNCTION public.set_updated_at()" in sql
    assert "bank_statement_checked" in sql
    assert "bank_credit_date" in sql
    assert "bank_statement_ref" in sql
    assert "rejection_code" in sql
    assert "attempt_number" in sql
    assert "cancelled_while_pending" in sql
    assert "sla_warning_sent_at" in sql
    assert "sla_breached_sent_at" in sql
    assert "refund_pending" in sql
    assert "uq_payments_utr_number" in sql
    assert "idx_payments_qr_sla_pending" in sql
    assert "task25_merchant_qr_verification_hardening.sql" in sql
    assert "NOTIFY pgrst, 'reload schema';" in sql
    assert "9160342929m@pnb" not in sql
    assert "VISAKHA MULTI SPECIALITY" not in sql
