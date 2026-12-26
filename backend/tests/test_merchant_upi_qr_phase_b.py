"""Phase B Regression Tests — Platform-Wide Merchant UPI QR Payment Rail + UTR Verification."""
from __future__ import annotations

import asyncio
import copy
import io
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import HTTPException, UploadFile

from app.models.schemas import BookingCreate, ServiceType
from app.routers import bookings as bookings_router
from app.routers import nurse_visits as nurse_router
from app.routers import payments as payments_router
from app.routers import physio as physio_router
from app.routers import telemedicine as tele_router
from app.services import nurse_dispatch as nd
from app.services import payment as payment_service_mod
from app.services import payment_controls as pc
from app.services import physio_dispatch as pd
from app.services.payment import PaymentService
from app.services.payment_controls import PaymentControlsService
from app.workers.tasks import payments as payment_tasks
from tests.test_nurse_end_to_end import FakeSupabase, InMemoryTable


@pytest.fixture(autouse=True)
def _restore_payment_controls_memory():
    """Prevent in-memory PaymentControlsService cache from leaking across test modules."""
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
        return {"signedURL": f"https://example.supabase.co/storage/v1/object/sign/{self.name}/{path}?token=abc"}

    def get_public_url(self, path):
        return f"https://example.supabase.co/storage/v1/object/public/{self.name}/{path}"


class _FakeStorage:
    def __init__(self):
        self.files = {}
        self.buckets = {"payment-proofs": {"public": False}, "merchant-assets": {"public": True}}

    def from_(self, bucket):
        return _FakeBucket(bucket, self.files)

    def create_bucket(self, bucket, options=None):
        self.buckets[bucket] = options or {}


class _RichFakeSupabase(FakeSupabase):
    def __init__(self, seed=None):
        super().__init__(seed)
        self.storage = _FakeStorage()

    def table(self, name):
        return InMemoryTable(self.store, name)


def _base_seed():
    now_iso = datetime.now(timezone.utc).isoformat()
    return {
        "platform_settings": [
            {
                "key": "payment_controls",
                "value": {
                    **copy.deepcopy(pc.DEFAULT_PAYMENT_CONTROLS),
                    "payments_enabled": True,
                    "testing_bypass_enabled": False,
                    "online_razorpay_enabled": False,
                    "cashfree_enabled": False,
                    "phonepe_enabled": False,
                    "cash_on_visit_enabled": True,
                    "merchant_qr_enabled": True,
                    "merchant_qr_merchant_name": "Test Multispeciality Clinic",
                    "merchant_qr_upi_id": "testclinic@pnb",
                    "merchant_qr_image_url": "",
                    "merchant_qr_allow_immediate_access": True,
                    "merchant_qr_instructions": "Enter 12-digit UTR after paying.",
                    "require_upfront_payment": {
                        "nurse_visit": True,
                        "lab_test": True,
                        "consultation": True,
                        "therapy": True,
                        "pharmacy": True,
                    },
                },
                "updated_at": now_iso,
            },
            {"key": "default_platform_fee_pct", "value": {"percent": 20}},
        ],
        "users": [
            {"id": "pat-1", "role": "patient", "full_name": "Asha Patient", "email": "asha@example.com", "mobile": "9999990001", "is_active": True},
            {"id": "pat-2", "role": "patient", "full_name": "Other Patient", "email": "other@example.com", "mobile": "9999990002", "is_active": True},
            {"id": "doc-1", "role": "doctor", "full_name": "Dr. Rao", "email": "rao@example.com", "mobile": "9999990003", "is_active": True},
            {"id": "physio-1", "role": "physiotherapist", "full_name": "PT Priya", "email": "priya@example.com", "mobile": "9999990004", "is_active": True},
            {"id": "nurse-1", "role": "nurse", "full_name": "Nurse Kavya", "email": "kavya@example.com", "mobile": "9999990005", "is_active": True},
            {"id": "admin-1", "role": "admin", "full_name": "Platform Admin", "email": "admin@example.com", "mobile": "9999990006", "is_active": True},
        ],
        "doctors": [
            {
                "id": "doc-row-1",
                "user_id": "doc-1",
                "verification_status": "verified",
                "consultation_fee": 500.0,
                "home_visit_fee": 800.0,
                "is_active": True,
            }
        ],
        "physiotherapists": [
            {"id": "physio-row-1", "user_id": "physio-1", "verification_status": "verified", "consultation_fee": 600.0}
        ],
        "nurses": [
            {"id": "nurse-row-1", "user_id": "nurse-1", "verification_status": "verified"}
        ],
        "bookings": [],
        "payments": [],
        "payment_refunds": [],
        "settlements": [],
        "wallet_transactions": [],
        "provider_wallets": [],
        "dispatch_requests": [],
        "booking_tests": [],
        "booking_history": [],
        "ops_alerts": [],
        "notifications": [],
        "consultations": [],
        "samples": [],
        "physio_assessments": [],
        "physio_session_logs": [],
        "doctor_availability": [],
    }


def _patch_all(db):
    return [
        patch.object(pc, "supabase", db),
        patch.object(payment_service_mod, "supabase", db),
        patch.object(payments_router, "supabase", db),
        patch.object(payment_tasks, "supabase", db),
        patch.object(bookings_router, "supabase", db),
        patch.object(tele_router, "supabase", db),
        patch.object(physio_router, "supabase", db),
        patch.object(nurse_router, "supabase", db),
        patch.object(nd, "supabase", db),
        patch.object(pd, "supabase", db),
        patch("app.services.ops_alerts.supabase", db),
        patch("app.services.wallet.supabase", db),
        patch("app.services.marketplace.supabase", db),
    ]


def _enter(stack, patches):
    for p in patches:
        stack.enter_context(p)


def test_controls_validation_and_public_config():
    from contextlib import ExitStack

    db = _RichFakeSupabase(_base_seed())
    db.store["platform_settings"][0]["value"]["merchant_qr_enabled"] = False
    db.store["platform_settings"][0]["value"]["merchant_qr_upi_id"] = ""

    with ExitStack() as stack:
        _enter(stack, _patch_all(db))

        # Cannot enable without valid UPI ID
        with pytest.raises(ValueError, match="UPI ID"):
            PaymentControlsService.update_controls({"merchant_qr_enabled": True}, admin_id="admin-1")

        # Invalid VPA rejected
        with pytest.raises(ValueError, match="UPI ID"):
            PaymentControlsService.update_controls({"merchant_qr_upi_id": "not-a-vpa"}, admin_id="admin-1")

        # Unsafe image URL rejected
        for bad_url in ("javascript:alert(1)", "data:text/html,<script>", "//evil.com/x.png", "http://insecure.local/qr.png"):
            with pytest.raises(ValueError, match="URL"):
                PaymentControlsService.update_controls({"merchant_qr_image_url": bad_url}, admin_id="admin-1")

        # Valid settings save and appear cleanly in public config
        updated = PaymentControlsService.update_controls(
            {
                "merchant_qr_enabled": True,
                "merchant_qr_merchant_name": "Acme Clinic Pvt Ltd",
                "merchant_qr_upi_id": "acmeclinic@pnb",
                "merchant_qr_image_url": "https://cdn.example.com/qr.png",
                "merchant_qr_allow_immediate_access": False,
                "merchant_qr_instructions": "Pay exact bill amount.",
            },
            admin_id="admin-1",
        )
        assert updated["merchant_qr_enabled"] is True
        pub = PaymentControlsService.get_public_config()
        assert pub["merchant_qr_upi_id"] == "acmeclinic@pnb"
        assert pub["merchant_qr_allow_immediate_access"] is False
        assert pub["merchant_qr_merchant_name"] == "Acme Clinic Pvt Ltd"

        # Prod lock on testing_bypass_enabled remains enforced
        with patch.object(pc.settings, "APP_ENV", "production"):
            with pytest.raises(PermissionError):
                PaymentControlsService.update_controls({"testing_bypass_enabled": True}, admin_id="admin-1")


def test_create_intent_guards_and_server_amount():
    from contextlib import ExitStack

    seed = _base_seed()
    seed["bookings"].append({
        "id": "bk-1",
        "patient_id": "pat-1",
        "provider_id": "doc-1",
        "provider_type": "doctor",
        "service_type": "video_consult",
        "consultation_mode": "online",
        "status": "pending_payment",
        "payment_status": "pending",
        "final_amount": 500.0,
        "total_price": 500.0,
        "created_at": datetime.now(timezone.utc).isoformat(),
    })
    db = _RichFakeSupabase(seed)

    with ExitStack() as stack:
        _enter(stack, _patch_all(db))

        # Disabled -> 409
        db.store["platform_settings"][0]["value"]["merchant_qr_enabled"] = False
        with pytest.raises(HTTPException) as exc:
            asyncio.run(payments_router.create_merchant_qr_intent(
                payments_router.MerchantQRCreateIntentRequest(booking_id="bk-1"),
                {"sub": "pat-1", "role": "patient"},
            ))
        assert exc.value.status_code == 409

        # Re-enable
        db.store["platform_settings"][0]["value"]["merchant_qr_enabled"] = True

        # Wrong patient -> 403
        with pytest.raises(HTTPException) as exc:
            asyncio.run(payments_router.create_merchant_qr_intent(
                payments_router.MerchantQRCreateIntentRequest(booking_id="bk-1"),
                {"sub": "pat-2", "role": "patient"},
            ))
        assert exc.value.status_code == 403

        # Tampered client amount -> 409
        with pytest.raises(HTTPException) as exc:
            asyncio.run(payments_router.create_merchant_qr_intent(
                payments_router.MerchantQRCreateIntentRequest(booking_id="bk-1", amount=1.0),
                {"sub": "pat-1", "role": "patient"},
            ))
        assert exc.value.status_code == 409

        # Happy path builds proper upi://pay URI with server amount/payee and 80/20 split
        res1 = asyncio.run(payments_router.create_merchant_qr_intent(
            payments_router.MerchantQRCreateIntentRequest(booking_id="bk-1"),
            {"sub": "pat-1", "role": "patient"},
        ))
        assert res1["success"] is True
        assert res1["amount"] == 500.0
        assert res1["platform_fee"] == 100.0
        assert res1["provider_payout"] == 400.0
        parsed = urlparse(res1["upi_intent_uri"])
        assert parsed.scheme == "upi" and parsed.netloc == "pay"
        qs = parse_qs(parsed.query)
        assert qs["pa"] == ["testclinic@pnb"]
        assert qs["am"] == ["500.00"]
        assert qs["cu"] == ["INR"]
        assert qs["tr"] == [res1["order_ref"]]

        # Calling again reuses the existing 'created' payment row
        res2 = asyncio.run(payments_router.create_merchant_qr_intent(
            payments_router.MerchantQRCreateIntentRequest(booking_id="bk-1"),
            {"sub": "pat-1", "role": "patient"},
        ))
        assert res2["payment_id"] == res1["payment_id"]
        assert len(db.store["payments"]) == 1
        assert db.store["payments"][0]["provider_id"] == "doc-1"
        assert db.store["payments"][0]["gateway"] == "merchant_upi_qr"


def test_submit_utr_duplicate_and_never_marks_paid():
    from contextlib import ExitStack

    now_iso = datetime.now(timezone.utc).isoformat()
    seed = _base_seed()
    seed["bookings"].extend([
        {
            "id": "bk-a",
            "patient_id": "pat-1",
            "provider_id": "doc-1",
            "provider_type": "doctor",
            "service_type": "video_consult",
            "consultation_mode": "online",
            "status": "pending_payment",
            "payment_status": "pending",
            "final_amount": 500.0,
            "total_price": 500.0,
            "created_at": now_iso,
        },
        {
            "id": "bk-b",
            "patient_id": "pat-1",
            "provider_id": "doc-1",
            "provider_type": "doctor",
            "service_type": "video_consult",
            "consultation_mode": "online",
            "status": "pending_payment",
            "payment_status": "pending",
            "final_amount": 500.0,
            "total_price": 500.0,
            "created_at": now_iso,
        },
    ])
    db = _RichFakeSupabase(seed)

    with ExitStack() as stack:
        _enter(stack, _patch_all(db))

        intent_a = asyncio.run(payments_router.create_merchant_qr_intent(
            payments_router.MerchantQRCreateIntentRequest(booking_id="bk-a"),
            {"sub": "pat-1", "role": "patient"},
        ))
        intent_b = asyncio.run(payments_router.create_merchant_qr_intent(
            payments_router.MerchantQRCreateIntentRequest(booking_id="bk-b"),
            {"sub": "pat-1", "role": "patient"},
        ))

        # Invalid UTR rejected
        with pytest.raises(HTTPException) as exc:
            asyncio.run(payments_router.submit_merchant_qr_utr(
                payments_router.MerchantQRSubmitUTRRequest(
                    booking_id="bk-a", payment_id=intent_a["payment_id"], utr_number="123"
                ),
                {"sub": "pat-1", "role": "patient"},
            ))
        assert exc.value.status_code == 400

        # Arbitrary external proof URL rejected
        with pytest.raises(HTTPException) as exc:
            asyncio.run(payments_router.submit_merchant_qr_utr(
                payments_router.MerchantQRSubmitUTRRequest(
                    booking_id="bk-a",
                    payment_id=intent_a["payment_id"],
                    utr_number="436123456789",
                    proof_url="https://evil.example.com/fake.png",
                ),
                {"sub": "pat-1", "role": "patient"},
            ))
        assert exc.value.status_code == 400

        # Valid UTR submit on bk-a sets verification_pending / qr_submitted_unverified (NEVER paid/captured)
        sub_a = asyncio.run(payments_router.submit_merchant_qr_utr(
            payments_router.MerchantQRSubmitUTRRequest(
                booking_id="bk-a",
                payment_id=intent_a["payment_id"],
                utr_number="4361 2345 6789",
                payer_upi_id="asha@okicici",
            ),
            {"sub": "pat-1", "role": "patient"},
        ))
        assert sub_a["status"] == "verification_pending"
        assert sub_a["payment_status"] == "qr_submitted_unverified"
        assert sub_a["booking_status"] == "confirmed"
        pay_a = next(p for p in db.store["payments"] if p["id"] == intent_a["payment_id"])
        bk_a = next(b for b in db.store["bookings"] if b["id"] == "bk-a")
        assert pay_a["status"] == "verification_pending"
        assert pay_a["utr_number"] == "436123456789"
        assert bk_a["payment_status"] == "qr_submitted_unverified"
        assert bk_a["payment_status"] != "paid"
        assert len(db.store["ops_alerts"]) == 1
        assert db.store["ops_alerts"][0]["alert_type"] == "merchant_qr_utr_pending_verification"

        # Duplicate active UTR on bk-b rejected with 409
        with pytest.raises(HTTPException) as exc:
            asyncio.run(payments_router.submit_merchant_qr_utr(
                payments_router.MerchantQRSubmitUTRRequest(
                    booking_id="bk-b",
                    payment_id=intent_b["payment_id"],
                    utr_number="436123456789",
                ),
                {"sub": "pat-1", "role": "patient"},
            ))
        assert exc.value.status_code == 409


def test_immediate_access_toggle_on_vs_off_for_telemedicine():
    from contextlib import ExitStack

    future_start = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
    seed = _base_seed()
    seed["bookings"].append({
        "id": "bk-tele",
        "patient_id": "pat-1",
        "provider_id": "doc-1",
        "provider_type": "doctor",
        "service_type": "video_consult",
        "consultation_mode": "online",
        "status": "pending_payment",
        "payment_status": "pending",
        "payment_method": "merchant_upi_qr",
        "slot_start": future_start,
        "final_amount": 500.0,
        "total_price": 500.0,
        "created_at": datetime.now(timezone.utc).isoformat(),
    })
    db = _RichFakeSupabase(seed)

    with ExitStack() as stack:
        _enter(stack, _patch_all(db))

        # Immediate access OFF: UTR submit leaves status=pending_payment; telemedicine start returns 402
        db.store["platform_settings"][0]["value"]["merchant_qr_allow_immediate_access"] = False
        intent = asyncio.run(payments_router.create_merchant_qr_intent(
            payments_router.MerchantQRCreateIntentRequest(booking_id="bk-tele"),
            {"sub": "pat-1", "role": "patient"},
        ))
        sub = asyncio.run(payments_router.submit_merchant_qr_utr(
            payments_router.MerchantQRSubmitUTRRequest(
                booking_id="bk-tele", payment_id=intent["payment_id"], utr_number="998877665544"
            ),
            {"sub": "pat-1", "role": "patient"},
        ))
        assert sub["booking_status"] == "pending_payment"
        assert db.store["bookings"][0]["status"] == "pending_payment"

        with pytest.raises(HTTPException) as exc:
            asyncio.run(tele_router.start_consultation(
                tele_router.StartConsultationRequest(booking_id="bk-tele", doctor_id="doc-1"),
                {"sub": "pat-1", "role": "patient"},
            ))
        assert exc.value.status_code == 402

        # Immediate access ON: telemedicine start passes payment gate
        db.store["platform_settings"][0]["value"]["merchant_qr_allow_immediate_access"] = True
        with patch.object(
            tele_router.TelemedicineService,
            "create_consultation",
            new=AsyncMock(return_value={
                "consultation_id": "cons-1",
                "room_name": "rm-1",
                "video_url": "https://meet.example/rm-1",
                "consultation_kind": "doctor",
            }),
        ), patch.object(
            tele_router.TelemedicineService,
            "generate_daily_meeting_token",
            new=AsyncMock(return_value="tok-1"),
        ):
            started = asyncio.run(tele_router.start_consultation(
                tele_router.StartConsultationRequest(booking_id="bk-tele", doctor_id="doc-1"),
                {"sub": "pat-1", "role": "patient"},
            ))
        assert started.get("success") is True or started.get("consultation_id") == "cons-1"


def test_auto_expire_and_settlements_skip_unverified_qr():
    from contextlib import ExitStack

    old_ts = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
    seed = _base_seed()
    seed["bookings"].extend([
        {
            "id": "bk-qr-hold",
            "patient_id": "pat-1",
            "provider_id": "doc-1",
            "service_type": "video_consult",
            "status": "pending_payment",
            "payment_status": "qr_submitted_unverified",
            "payment_method": "merchant_upi_qr",
            "created_at": old_ts,
        },
        {
            "id": "bk-unpaid-hold",
            "patient_id": "pat-1",
            "provider_id": "doc-1",
            "service_type": "video_consult",
            "status": "pending_payment",
            "payment_status": "pending",
            "payment_method": "online",
            "created_at": old_ts,
        },
    ])
    seed["payments"].extend([
        {
            "id": "pay-unverified",
            "booking_id": "bk-qr-hold",
            "patient_id": "pat-1",
            "provider_id": "doc-1",
            "amount": 500.0,
            "provider_payout": 400.0,
            "gateway": "merchant_upi_qr",
            "payment_method": "merchant_upi_qr",
            "status": "verification_pending",
        },
        {
            "id": "pay-rejected",
            "booking_id": "bk-rej",
            "patient_id": "pat-1",
            "provider_id": "doc-1",
            "amount": 500.0,
            "provider_payout": 400.0,
            "gateway": "merchant_upi_qr",
            "payment_method": "merchant_upi_qr",
            "status": "rejected",
        },
        {
            "id": "pay-cap-manual-ref",
            "booking_id": "bk-cap-ref",
            "patient_id": "pat-1",
            "provider_id": "doc-1",
            "amount": 500.0,
            "provider_payout": 400.0,
            "gateway": "merchant_upi_qr",
            "payment_method": "merchant_upi_qr",
            "status": "captured",
        },
    ])
    seed["payment_refunds"].append({
        "id": "rf-1",
        "payment_id": "pay-cap-manual-ref",
        "booking_id": "bk-cap-ref",
        "patient_id": "pat-1",
        "gateway": "merchant_upi_qr",
        "amount": 500.0,
        "status": "manual_pending",
    })
    db = _RichFakeSupabase(seed)

    with ExitStack() as stack:
        _enter(stack, _patch_all(db))

        expired = bookings_router.auto_expire_stale_bookings()
        assert expired == 1
        qr_bk = next(b for b in db.store["bookings"] if b["id"] == "bk-qr-hold")
        unpaid_bk = next(b for b in db.store["bookings"] if b["id"] == "bk-unpaid-hold")
        assert qr_bk["status"] == "pending_payment"  # NOT expired!
        assert unpaid_bk["status"] == "expired"

        res = payment_tasks.process_pending_settlements.run()
        assert res["queued"] == 0
        assert len(db.store["settlements"]) == 0


def test_physio_and_nurse_completion_skip_wallet_credit_when_qr_unverified():
    from contextlib import ExitStack

    now_iso = datetime.now(timezone.utc).isoformat()
    seed = _base_seed()
    seed["bookings"].extend([
        {
            "id": "bk-physio-qr",
            "patient_id": "pat-1",
            "provider_id": "physio-1",
            "provider_type": "physiotherapist",
            "service_type": "physiotherapy",
            "consultation_mode": "in_person",
            "status": "confirmed",
            "payment_method": "merchant_upi_qr",
            "payment_status": "qr_submitted_unverified",
            "final_amount": 600.0,
            "total_price": 600.0,
            "created_at": now_iso,
        },
        {
            "id": "bk-nurse-qr",
            "patient_id": "pat-1",
            "provider_id": "nurse-1",
            "provider_type": "nurse",
            "service_type": "nurse_visit",
            "consultation_mode": "home_visit",
            "status": "confirmed",
            "payment_method": "merchant_upi_qr",
            "payment_status": "qr_submitted_unverified",
            "final_amount": 400.0,
            "total_price": 400.0,
            "created_at": now_iso,
        },
    ])
    seed["dispatch_requests"].append({
        "id": "dr-nurse-qr",
        "booking_id": "bk-nurse-qr",
        "assigned_provider_id": "nurse-1",
        "provider_type": "nurse",
        "status": "in_progress",
    })
    db = _RichFakeSupabase(seed)

    with ExitStack() as stack:
        _enter(stack, _patch_all(db))

        p_res = asyncio.run(physio_router.complete_physio_session(
            "bk-physio-qr",
            physio_router.PhysioSessionCompleteRequest(session_notes="Done cleanly"),
            {"sub": "physio-1", "role": "physiotherapist"},
        ))
        assert p_res["payout"]["mode"] == "pending_bank_verification"
        assert p_res["payout"]["wallet_credited"] is False

        n_res = asyncio.run(nurse_router.complete_nurse_session(
            "bk-nurse-qr",
            nurse_router.NurseSessionCompleteRequest(notes="Visit completed"),
            {"sub": "nurse-1", "role": "nurse"},
        ))
        assert n_res["payout"]["mode"] == "pending_bank_verification"
        assert n_res["payout"]["wallet_credited"] is False
        assert len(db.store["wallet_transactions"]) == 0


def test_activate_helpers_preserve_qr_submitted_unverified_status():
    from contextlib import ExitStack

    seed = _base_seed()
    seed["bookings"].extend([
        {
            "id": "bk-p-act",
            "patient_id": "pat-1",
            "provider_id": "physio-1",
            "service_type": "physiotherapy",
            "consultation_mode": "in_person",
            "status": "pending_payment",
            "payment_status": "pending",
            "payment_method": "merchant_upi_qr",
            "final_amount": 600.0,
        },
        {
            "id": "bk-n-act",
            "patient_id": "pat-1",
            "provider_id": "nurse-1",
            "service_type": "nurse_visit",
            "consultation_mode": "home_visit",
            "status": "pending_payment",
            "payment_status": "pending",
            "payment_method": "merchant_upi_qr",
            "final_amount": 400.0,
            "collection_lat": 17.7,
            "collection_lng": 83.3,
        },
    ])
    db = _RichFakeSupabase(seed)

    with ExitStack() as stack:
        _enter(stack, _patch_all(db))
        stack.enter_context(patch.object(pd.PhysioDispatchService, "_dispatch_and_notify_bookings", new=AsyncMock(return_value=[])))
        stack.enter_context(patch.object(nd.NurseDispatchService, "dispatch_bookings", new=AsyncMock(return_value=[])))

        asyncio.run(pd.PhysioDispatchService.activate_paid_physio_bookings("bk-p-act", target_payment_status="qr_submitted_unverified"))
        asyncio.run(nd.NurseDispatchService.activate_paid_nurse_bookings("bk-n-act", target_payment_status="qr_submitted_unverified"))

        bp = next(b for b in db.store["bookings"] if b["id"] == "bk-p-act")
        bn = next(b for b in db.store["bookings"] if b["id"] == "bk-n-act")
        assert bp["status"] == "confirmed" and bp["payment_status"] == "qr_submitted_unverified"
        assert bn["status"] == "confirmed" and bn["payment_status"] == "qr_submitted_unverified"


def test_initiate_refund_never_calls_razorpay_for_merchant_qr():
    from contextlib import ExitStack

    seed = _base_seed()
    seed["bookings"].extend([
        {"id": "bk-qr-pend", "patient_id": "pat-1", "service_type": "video_consult", "final_amount": 500.0},
        {"id": "bk-qr-cap", "patient_id": "pat-1", "service_type": "video_consult", "final_amount": 500.0},
    ])
    seed["payments"].extend([
        {
            "id": "pay-pend",
            "booking_id": "bk-qr-pend",
            "patient_id": "pat-1",
            "amount": 500.0,
            "gateway": "merchant_upi_qr",
            "payment_method": "merchant_upi_qr",
            "status": "verification_pending",
            "utr_number": "111122223333",
        },
        {
            "id": "pay-cap",
            "booking_id": "bk-qr-cap",
            "patient_id": "pat-1",
            "amount": 500.0,
            "gateway": "merchant_upi_qr",
            "payment_method": "merchant_upi_qr",
            "status": "captured",
            "utr_number": "444455556666",
            "payer_upi_id": "asha@ybl",
        },
    ])
    db = _RichFakeSupabase(seed)

    with ExitStack() as stack:
        _enter(stack, _patch_all(db))
        mock_rzp = stack.enter_context(patch.object(payment_service_mod, "_get_razorpay_client"))

        # Unverified QR -> stays verification_pending flagged cancelled_while_pending,
        # ₹0 refund, ops alert (never hides real funds from Accounts reconciliation!)
        r_pend = PaymentService.initiate_refund("bk-qr-pend", reason="Patient cancelled", actor_id="admin-1", actor_role="admin")
        assert r_pend["success"] is True and r_pend["amount"] == 0.0
        assert r_pend["manual_check_required"] is True
        assert r_pend["cancelled_while_pending"] is True
        assert db.store["payments"][0]["status"] == "verification_pending"
        assert db.store["payments"][0]["cancelled_while_pending"] is True

        # Captured QR -> manual_pending refund row + critical ops alert, NEVER calls Razorpay
        r_cap = PaymentService.initiate_refund("bk-qr-cap", reason="Doctor unavailable", actor_id="admin-1", actor_role="admin")
        assert r_cap["success"] is True
        assert r_cap["status"] == "manual_pending"
        assert r_cap["manual_refund_required"] is True
        assert r_cap["amount"] == 500.0
        assert db.store["payment_refunds"][0]["status"] == "manual_pending"
        assert db.store["payment_refunds"][0]["gateway"] == "merchant_upi_qr"
        mock_rzp.assert_not_called()


def test_booking_create_respects_payment_method_and_legacy_defaults():
    from contextlib import ExitStack

    tomorrow = (datetime.now(timezone.utc) + timedelta(days=2)).strftime("%Y-%m-%d")
    seed = _base_seed()
    db = _RichFakeSupabase(seed)

    with ExitStack() as stack:
        _enter(stack, _patch_all(db))

        # merchant_upi_qr -> pending_payment + pending
        res_qr = asyncio.run(bookings_router.create_booking(
            BookingCreate(
                provider_id="doc-1",
                provider_type="doctor",
                service_type=ServiceType.VIDEO_CONSULT,
                slot_id=f"doc-1|{tomorrow}|10:00",
                consultation_mode="online",
                payment_method="merchant_upi_qr",
            ),
            {"sub": "pat-1", "role": "patient", "full_name": "Asha"},
        ))
        assert res_qr.data["status"] == "pending_payment"
        assert res_qr.data["payment_status"] == "pending"
        assert res_qr.data["payment_method"] == "merchant_upi_qr"

        # Legacy caller omitting payment_method when upfront is OFF keeps default 'confirmed'
        db.store["platform_settings"][0]["value"]["require_upfront_payment"]["consultation"] = False
        res_legacy = asyncio.run(bookings_router.create_booking(
            BookingCreate(
                provider_id="doc-1",
                provider_type="doctor",
                service_type=ServiceType.DOCTOR_APPOINTMENT,
                slot_id=f"doc-1|{tomorrow}|11:00",
                consultation_mode="in_person",
            ),
            {"sub": "pat-1", "role": "patient", "full_name": "Asha"},
        ))
        assert res_legacy.data["status"] == "confirmed"


def test_upload_proof_security_and_signed_url():
    from contextlib import ExitStack

    seed = _base_seed()
    seed["bookings"].append({"id": "bk-up", "patient_id": "pat-1", "service_type": "video_consult"})
    db = _RichFakeSupabase(seed)

    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
    fake_png = UploadFile(filename="proof.png", file=io.BytesIO(png_bytes), headers={"content-type": "image/png"})
    bad_magic = UploadFile(filename="fake.png", file=io.BytesIO(b"<html>bad</html>"), headers={"content-type": "image/png"})

    with ExitStack() as stack:
        _enter(stack, _patch_all(db))

        # Non-owner rejected (403)
        with pytest.raises(HTTPException) as exc:
            asyncio.run(payments_router.upload_merchant_qr_proof("bk-up", fake_png, {"sub": "pat-2", "role": "patient"}))
        assert exc.value.status_code == 403

        # Spoofed magic bytes rejected (400)
        with pytest.raises(HTTPException) as exc:
            asyncio.run(payments_router.upload_merchant_qr_proof("bk-up", bad_magic, {"sub": "pat-1", "role": "patient"}))
        assert exc.value.status_code == 400

        # Valid PNG uploaded to private bucket returning opaque object path
        fake_png2 = UploadFile(filename="proof.png", file=io.BytesIO(png_bytes), headers={"content-type": "image/png"})
        res = asyncio.run(payments_router.upload_merchant_qr_proof("bk-up", fake_png2, {"sub": "pat-1", "role": "patient"}))
        assert res["success"] is True
        assert res["bucket"] == "payment-proofs"
        assert res["proof_url"].startswith("pat-1/bk-up/")
        assert "http" not in res["proof_url"]

        # Only Admin can generate signed preview URL
        db.store["payments"].append({"id": "pay-proof", "payment_proof_url": res["proof_url"]})
        with pytest.raises(HTTPException) as exc:
            asyncio.run(payments_router.get_merchant_qr_proof_signed_url("pay-proof", {"sub": "pat-1", "role": "patient"}))
        assert exc.value.status_code == 403

        with patch("app.services.storage.supabase", db):
            signed = asyncio.run(payments_router.get_merchant_qr_proof_signed_url("pay-proof", {"sub": "admin-1", "role": "admin"}))
        assert signed["success"] is True
        assert "sign/payment-proofs/" in signed["signed_url"]


def test_task22_migration_has_required_guards_and_no_hardcoded_vpa():
    sql_path = Path(__file__).resolve().parents[2] / "database" / "task22_merchant_qr_and_unified_wallet.sql"
    sql = sql_path.read_text(encoding="utf-8")
    for token in (
        "BEGIN;",
        "COMMIT;",
        "NOTIFY pgrst, 'reload schema';",
        "verification_pending",
        "rejected",
        "merchant_upi_qr",
        "utr_number",
        "uq_payments_utr_number",
        "manual_pending",
        "trg_settlements_updated_at",
        "qr_submitted_unverified",
        "payment_rejected",
        "payment-proofs",
        "AS RESTRICTIVE",
        "schema_migrations",
    ):
        assert token in sql, f"Missing {token!r} in task22 migration"
    assert "9160342929m@pnb" not in sql
    assert "VISAKHA MULTI SPECIALITY" not in sql
