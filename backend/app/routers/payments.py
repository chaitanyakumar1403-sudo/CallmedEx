"""
Payments Router — Phase 6D
Patient payment flow: create order → Razorpay checkout → verify → confirm booking.
Provider earnings dashboard endpoint.
"""
import logging
import re
import uuid
from datetime import datetime, timezone
from fastapi import APIRouter, HTTPException, Depends, Request, UploadFile, File, Form
from typing import Literal
from pydantic import BaseModel, Field
from typing import Optional
from app.database import supabase
from app.middleware.auth import get_current_user
from app.config import settings
from app.services.payment import PaymentService
from app.services.payment_controls import (
    PaymentControlsService,
    is_production_env,
    is_valid_upi_vpa,
)
from app.services import payment_gateways

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/payments", tags=["Payments"])


class CreateOrderRequest(BaseModel):
    booking_id: str
    # The caller may still send what it believes the price to be, but it is
    # only ever cross-checked against the server's own figure — never charged.
    # Existing mobile clients send it; new ones can omit it entirely.
    amount: Optional[float] = Field(default=None, gt=0, description="Amount in INR (cross-check only)")
    provider_id: Optional[str] = None
    description: Optional[str] = "CallMedex Booking Payment"


class VerifyPaymentRequest(BaseModel):
    razorpay_order_id: str
    razorpay_payment_id: str
    razorpay_signature: str


class BypassConfirmRequest(BaseModel):
    booking_id: str


@router.get("/config")
async def get_payment_config():
    """Public runtime payment controls (set by Platform Admin in Dashboard)."""
    return {
        "success": True,
        **PaymentControlsService.get_public_config(),
    }


@router.post("/test-confirm")
async def bypass_confirm_payment(
    body: BypassConfirmRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    Confirm a booking via Testing Bypass (or when payments are waived by Admin).
    Hard-locked OFF in APP_ENV=production (403 regardless of DB settings).
    Also rejects with 403 when live payment mode is enforced (`testing_bypass_enabled=False`).
    """
    if is_production_env():
        raise HTTPException(
            status_code=403,
            detail="Test payment bypass is permanently disabled in production.",
        )

    controls = PaymentControlsService.get_controls()
    if controls["payments_enabled"] and not controls["testing_bypass_enabled"]:
        raise HTTPException(
            status_code=403,
            detail="Test payment bypass is disabled by Platform Admin. Please complete online payment.",
        )

    patient_id = current_user["sub"]
    try:
        amount = PaymentService.resolve_booking_amount(booking_id=body.booking_id, patient_id=patient_id)
    except PermissionError:
        raise HTTPException(status_code=403, detail="This booking is not yours.")
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))

    _assert_booking_payable_not_pending_qr(body.booking_id, patient_id)

    now_iso = datetime.now(timezone.utc).isoformat()
    pay_status = "waived" if not controls["payments_enabled"] else "test_bypass"
    test_payment_id = str(uuid.uuid4())
    test_order_id = f"test_bypass_{test_payment_id[:12]}"

    if supabase:
        # Update booking & multi-day series if applicable
        b_rows = (
            supabase.table("bookings")
            .select("id, service_type, series_id")
            .eq("id", body.booking_id)
            .limit(1)
            .execute()
        ).data or []

        if b_rows:
            b = b_rows[0]
            try:
                pay_row = {
                    "id": test_payment_id,
                    "booking_id": body.booking_id,
                    "patient_id": patient_id,
                    "provider_id": PaymentService.resolve_booking_payee(body.booking_id),
                    "amount": amount,
                    "platform_fee": round(amount * (float(controls.get("platform_fee_percent", 20)) / 100.0), 2),
                    "provider_payout": round(amount * (1.0 - float(controls.get("platform_fee_percent", 20)) / 100.0), 2),
                    "currency": "INR",
                    "razorpay_order_id": test_order_id,
                    "razorpay_payment_id": f"pay_test_{test_payment_id[:10]}",
                    "payment_method": pay_status,
                    "gateway": pay_status,
                    "status": "captured",
                    "captured_at": now_iso,
                    "created_at": now_iso,
                    "updated_at": now_iso,
                }
                try:
                    supabase.table("payments").insert(pay_row).execute()
                except Exception as inner_exc:
                    if "gateway" in str(inner_exc):
                        pay_row.pop("gateway", None)
                        supabase.table("payments").insert(pay_row).execute()
                    else:
                        raise
            except Exception as exc:
                logger.warning(f"Test bypass payment ledger insert skipped: {exc}")

            if b.get("series_id"):
                supabase.table("bookings").update({
                    "status": "confirmed",
                    "payment_status": pay_status,
                    "payment_method": pay_status,
                    "updated_at": now_iso,
                }).eq("series_id", b["series_id"]).execute()
            else:
                supabase.table("bookings").update({
                    "status": "confirmed",
                    "payment_status": pay_status,
                    "payment_method": pay_status,
                    "updated_at": now_iso,
                }).eq("id", body.booking_id).execute()

            if b.get("service_type") == "nurse_visit":
                from app.services.nurse_dispatch import NurseDispatchService
                await NurseDispatchService.activate_paid_nurse_bookings(body.booking_id)
            elif b.get("service_type") == "physiotherapy":
                from app.services.physio_dispatch import PhysioDispatchService
                await PhysioDispatchService.activate_paid_physio_bookings(body.booking_id)

    return {
        "success": True,
        "data": {
            "verified": True,
            "payment_id": test_payment_id,
            "booking_id": body.booking_id,
            "amount": amount,
            "status": pay_status,
        },
        "message": "Booking confirmed in Testing Mode and provider dispatched.",
    }


@router.post("/create-order")
async def create_order(
    body: CreateOrderRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    Patient creates a payment order for a booking.
    Returns Razorpay order_id and key_id for the frontend checkout widget.
    """
    controls = PaymentControlsService.get_controls()
    if not controls["payments_enabled"]:
        raise HTTPException(
            status_code=409,
            detail="Payments are currently waived by Platform Admin.",
        )
    if not controls["online_razorpay_enabled"]:
        raise HTTPException(
            status_code=409,
            detail="Online payment is currently disabled by Platform Admin.",
        )

    # The amount is resolved from the booking, never taken from the request.
    # Billing the client's own figure meant a patient could open an order for
    # any rupee value they liked — and verify_payment, which compares the
    # captured amount against that stored order, would then confirm it.
    try:
        amount = PaymentService.resolve_booking_amount(
            booking_id=body.booking_id, patient_id=current_user["sub"]
        )
    except PermissionError:
        raise HTTPException(status_code=403, detail="This booking is not yours.")
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))

    if amount <= 0:
        raise HTTPException(
            status_code=409,
            detail="This booking has no payable amount on record. Please contact support.",
        )

    # A client figure that disagrees with ours means the two are out of sync
    # (stale cart, changed catalog price). Refuse rather than silently charging
    # a different number than the patient was shown.
    if body.amount is not None and abs(float(body.amount) - amount) >= 0.01:
        raise HTTPException(
            status_code=409,
            detail=f"Amount mismatch. The amount payable for this booking is Rs {amount:.2f}.",
        )

    _assert_booking_payable_not_pending_qr(body.booking_id, current_user["sub"])

    # The payee is the server's record too, for the same reason the amount is.
    # body.provider_id was optional and unchecked: a client that omitted it
    # wrote a payment with no provider, so that provider's earnings page showed
    # zero for work they had been paid for — and a client that supplied someone
    # else's id credited the wrong ledger. It is accepted and ignored so older
    # mobile builds keep working.
    payee_id = PaymentService.resolve_booking_payee(body.booking_id) or body.provider_id

    try:
        result = PaymentService.create_order(
            amount=amount,
            booking_id=body.booking_id,
            patient_id=current_user["sub"],
            provider_id=payee_id,
            description=body.description or "CallMedex Booking Payment",
        )
        return {"success": True, "order": result}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Create order error: {e}")
        raise HTTPException(status_code=500, detail="Failed to create payment order")


@router.post("/verify")
async def verify_payment(
    body: VerifyPaymentRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    Frontend sends Razorpay callback data after successful checkout.
    Verifies the signature and updates the payment + booking status.
    """
    try:
        result = PaymentService.verify_payment(
            razorpay_order_id=body.razorpay_order_id,
            razorpay_payment_id=body.razorpay_payment_id,
            razorpay_signature=body.razorpay_signature,
        )

        if result.get("verified"):
            return {
                "success": True,
                "message": "Payment verified and booking confirmed!",
                "data": result,
            }
        else:
            raise HTTPException(
                status_code=400,
                detail=result.get("error", "Payment verification failed"),
            )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Verify payment error: {e}")
        raise HTTPException(status_code=500, detail="Payment verification failed")


@router.get("/my-transactions")
async def my_transactions(
    current_user: dict = Depends(get_current_user),
):
    """Patient views their payment history."""
    transactions = PaymentService.get_patient_transactions(current_user["sub"])
    return {"success": True, "transactions": transactions}


@router.get("/my-earnings")
async def my_earnings(
    limit: int = 50,
    current_user: dict = Depends(get_current_user),
):
    """Provider views their earnings and settlement summary."""
    from app.services.wallet import WalletLedgerError

    try:
        earnings = PaymentService.get_provider_earnings(current_user["sub"], limit=limit)
    except WalletLedgerError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    return {"success": True, "earnings": earnings}


# ─── Cashfree / PhonePe ─────────────────────────────────────────────────────

class GatewayOrderRequest(BaseModel):
    booking_id: str
    gateway: Literal["cashfree", "phonepe"]
    amount: Optional[float] = Field(default=None, gt=0, description="Amount in INR (cross-check only)")
    description: Optional[str] = "CallMedex Booking Payment"


class GatewayVerifyRequest(BaseModel):
    order_id: str = Field(min_length=6, max_length=63)


@router.post("/gateway/create-order")
async def create_gateway_order(
    body: GatewayOrderRequest,
    current_user: dict = Depends(get_current_user),
):
    """Open a Cashfree or PhonePe order. Same server-side amount and payee
    rules as the Razorpay /create-order route."""
    controls = PaymentControlsService.get_controls()
    if not controls["payments_enabled"]:
        raise HTTPException(status_code=409, detail="Payments are currently waived by Platform Admin.")
    if not controls.get(f"{body.gateway}_enabled"):
        raise HTTPException(status_code=409, detail=f"{body.gateway.title()} is currently disabled by Platform Admin.")

    try:
        amount = PaymentService.resolve_booking_amount(booking_id=body.booking_id, patient_id=current_user["sub"])
    except PermissionError:
        raise HTTPException(status_code=403, detail="This booking is not yours.")
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    if amount <= 0:
        raise HTTPException(status_code=409, detail="This booking has no payable amount on record. Please contact support.")
    if body.amount is not None and abs(float(body.amount) - amount) >= 0.01:
        raise HTTPException(status_code=409, detail=f"Amount mismatch. The amount payable for this booking is Rs {amount:.2f}.")

    _assert_booking_payable_not_pending_qr(body.booking_id, current_user["sub"])

    try:
        order = payment_gateways.create_order(
            gateway=body.gateway,
            amount=amount,
            booking_id=body.booking_id,
            patient_id=current_user["sub"],
            provider_id=PaymentService.resolve_booking_payee(body.booking_id),
            description=body.description or "CallMedex Booking Payment",
        )
    except payment_gateways.GatewayError as e:
        raise HTTPException(status_code=502, detail=str(e))
    return {"success": True, "order": order}


@router.post("/gateway/verify")
async def verify_gateway_payment(
    body: GatewayVerifyRequest,
    current_user: dict = Depends(get_current_user),
):
    """Browser asks after checkout/redirect. The status comes from the gateway, never the client."""
    try:
        result = payment_gateways.reconcile(body.order_id, patient_id=current_user["sub"])
    except payment_gateways.GatewayError as e:
        raise HTTPException(status_code=502, detail=str(e))
    if result.get("status") == "not_found":
        raise HTTPException(status_code=404, detail="Payment not found.")
    return {"success": True, "data": result}


@router.post("/webhook/cashfree")
async def cashfree_webhook(request: Request):
    raw = await request.body()
    if not payment_gateways.cashfree_webhook_valid(
        raw, request.headers.get("x-webhook-timestamp"), request.headers.get("x-webhook-signature")
    ):
        raise HTTPException(status_code=401, detail="Invalid signature")
    try:
        order_id = ((await request.json()).get("data") or {}).get("order", {}).get("order_id")
    except Exception:
        order_id = None
    if order_id:
        try:
            payment_gateways.reconcile(order_id)
        except payment_gateways.GatewayError:
            # 5xx makes Cashfree retry later.
            raise HTTPException(status_code=503, detail="Status check failed")
    return {"success": True}


@router.post("/webhook/phonepe")
async def phonepe_webhook(request: Request):
    if not payment_gateways.phonepe_webhook_valid(request.headers.get("authorization")):
        raise HTTPException(status_code=401, detail="Invalid authorization")
    try:
        payload = (await request.json()).get("payload") or {}
        order_id = payload.get("merchantOrderId")
    except Exception:
        order_id = None
    if order_id:
        try:
            payment_gateways.reconcile(order_id)
        except payment_gateways.GatewayError:
            raise HTTPException(status_code=503, detail="Status check failed")
    return {"success": True}


@router.post("/webhook/razorpay")
async def razorpay_webhook(request: Request):
    """Server-side Razorpay webhook receiver.

    Verifies X-Razorpay-Signature HMAC-SHA256 against RAZORPAY_WEBHOOK_SECRET.
    Fails closed (401) if the secret is unset or the signature is invalid.
    Handles payment.captured (idempotently via finalize_capture) and refund events.
    """
    raw = await request.body()
    sig = request.headers.get("x-razorpay-signature")
    if not PaymentService.razorpay_webhook_valid(raw, sig):
        raise HTTPException(status_code=401, detail="Invalid Razorpay webhook signature")
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON payload")
    result = PaymentService.handle_razorpay_webhook(payload)
    return {"success": True, **result}


class RefundRequest(BaseModel):
    booking_id: str
    reason: Optional[str] = ""


@router.post("/refund")
async def initiate_refund_endpoint(
    body: RefundRequest,
    current_user: dict = Depends(get_current_user),
):
    """Admin-only refund endpoint. Computes refundable amount strictly server-side."""
    if (current_user.get("role") or "").lower() != "admin":
        raise HTTPException(status_code=403, detail="Admin access required to initiate refunds.")

    result = PaymentService.initiate_refund(
        booking_id=body.booking_id,
        reason=body.reason or "Admin refund",
        actor_id=current_user["sub"],
        actor_role="admin",
    )
    if result.get("status") == "not_found":
        raise HTTPException(status_code=404, detail=result.get("error", "Booking not found"))
    if not result.get("success"):
        raise HTTPException(status_code=502, detail=result.get("error", "Refund failed"))
    return {"success": True, **result}


# ─── Static Bank Merchant UPI QR + UTR Verification Flow ────────────────────

_UTR_RE = re.compile(r"^[A-Z0-9]{10,22}$")
_PAYMENT_PROOFS_BUCKET = "payment-proofs"
_PROOF_ALLOWED_MIMES = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "application/pdf": "pdf",
}
_PROOF_MAX_BYTES = 5 * 1024 * 1024
_TERMINAL_UNPAYABLE_BOOKING_STATUSES = frozenset({"cancelled", "expired", "slot_rejected"})
_NON_DOWNGRADABLE_BOOKING_STATUSES = frozenset({
    "confirmed",
    "checked_in",
    "provider_accepted",
    "in_progress",
    "completed",
})


def _max_qr_rejected_attempts() -> int:
    try:
        val = int(getattr(settings, "MERCHANT_QR_MAX_REJECTED_ATTEMPTS", 5))
        return max(1, val)
    except (TypeError, ValueError):
        return 5


def _assert_booking_payable_not_pending_qr(booking_id: str, patient_id: str) -> None:
    """Prevent double-payment across Razorpay / Cashfree / PhonePe / test-bypass
    when a booking is cancelled/expired, already paid, or has a UTR awaiting
    bank verification."""
    if not supabase:
        return
    try:
        b_rows = (
            supabase.table("bookings")
            .select("id, status, payment_status")
            .eq("id", booking_id)
            .eq("patient_id", patient_id)
            .limit(1)
            .execute()
        ).data or []
    except Exception:
        b_rows = []
    if b_rows:
        bk = b_rows[0]
        b_st = str(bk.get("status") or "").strip().lower()
        p_st = str(bk.get("payment_status") or "").strip().lower()
        if b_st in _TERMINAL_UNPAYABLE_BOOKING_STATUSES:
            raise HTTPException(
                status_code=409,
                detail=f"Cannot pay for a {b_st} booking.",
            )
        if p_st in ("paid", "captured", "settled"):
            raise HTTPException(status_code=409, detail="This booking is already paid.")
        if p_st == "qr_submitted_unverified":
            raise HTTPException(
                status_code=409,
                detail="A UPI QR UTR has already been submitted for this booking and is pending bank verification.",
            )

    try:
        p_rows = (
            supabase.table("payments")
            .select("id, status")
            .eq("booking_id", booking_id)
            .eq("patient_id", patient_id)
            .in_("status", ["verification_pending", "captured", "settled"])
            .limit(1)
            .execute()
        ).data or []
    except Exception:
        p_rows = []
    if p_rows:
        st = str(p_rows[0].get("status") or "").strip().lower()
        if st in ("captured", "settled"):
            raise HTTPException(status_code=409, detail="This booking is already paid.")
        raise HTTPException(
            status_code=409,
            detail="A UPI QR UTR has already been submitted for this booking and is pending bank verification.",
        )


def _count_rejected_qr_attempts(payment_rows: list) -> int:
    """Count rejected merchant_upi_qr attempts for a booking (excluding
    cancellation-only closures if tagged)."""
    count = 0
    for row in payment_rows or []:
        gw = str(row.get("gateway") or row.get("payment_method") or "").strip().lower()
        st = str(row.get("status") or "").strip().lower()
        code = str(row.get("rejection_code") or "").strip().lower()
        if gw == "merchant_upi_qr" and st == "rejected" and code != "cancelled_no_funds":
            count += 1
    return count


def _ensure_max_attempts_not_locked(booking_id: str, patient_id: str, rejected_count: int) -> None:
    """Lock self-submission once rejected UTR attempts reach the configured cap."""
    max_attempts = _max_qr_rejected_attempts()
    if rejected_count < max_attempts:
        return
    if supabase:
        try:
            existing_alert = (
                supabase.table("ops_alerts")
                .select("id")
                .eq("entity_type", "booking")
                .eq("entity_id", booking_id)
                .eq("alert_type", "merchant_qr_max_attempts_locked")
                .eq("status", "open")
                .limit(1)
                .execute()
            ).data or []
            if not existing_alert:
                from app.services.ops_alerts import OpsAlertService
                OpsAlertService.create_alert(
                    alert_type="merchant_qr_max_attempts_locked",
                    entity_type="booking",
                    entity_id=booking_id,
                    severity="warning",
                    details={
                        "patient_id": patient_id,
                        "rejected_attempts": rejected_count,
                        "max_attempts": max_attempts,
                    },
                )
        except Exception:
            pass
    raise HTTPException(
        status_code=409,
        detail=(
            f"Maximum UTR verification attempts ({max_attempts}) reached for this booking. "
            "Self-submission is locked for security. Please contact CallMedex Support or Accounts for manual review."
        ),
    )


def _check_not_pharmacy_order_id(order_id: str) -> None:
    """Explicitly reject standalone pharmacy_orders IDs so they never silently
    fall through as 'Booking not found' or mis-route."""
    if not supabase:
        return
    try:
        rows = (
            supabase.table("pharmacy_orders")
            .select("id")
            .eq("id", order_id)
            .limit(1)
            .execute()
        ).data or []
    except Exception:
        return
    if rows:
        raise HTTPException(
            status_code=409,
            detail="Pharmacy orders do not yet support Merchant UPI QR checkout. Please pay via cash on delivery or contact support.",
        )


class MerchantQRCreateIntentRequest(BaseModel):
    booking_id: str
    amount: Optional[float] = Field(default=None, gt=0, description="Amount in INR (cross-check only)")
    description: Optional[str] = "CallMedex Booking Payment"


class MerchantQRSubmitUTRRequest(BaseModel):
    booking_id: str
    payment_id: Optional[str] = None
    utr_number: str = Field(..., min_length=1, max_length=40)
    payer_upi_id: Optional[str] = Field(default=None, max_length=100)
    proof_url: Optional[str] = Field(default=None, max_length=500)


def _is_valid_proof_path(path: str, patient_id: str, booking_id: str) -> bool:
    """Only allow opaque private object paths produced by /merchant-qr/upload-proof
    for this exact patient and booking — never arbitrary external URLs."""
    cleaned = (path or "").strip()
    if not cleaned:
        return True
    if ".." in cleaned or "\\" in cleaned or "://" in cleaned or cleaned.startswith("/"):
        return False
    expected_prefix = f"{patient_id}/{booking_id}/"
    if not cleaned.startswith(expected_prefix):
        return False
    filename = cleaned[len(expected_prefix):]
    return bool(re.match(r"^[a-f0-9]{32}\.(jpg|png|webp|pdf)$", filename))


def _is_duplicate_utr_error(err: Exception) -> bool:
    msg = str(err).lower()
    return ("23505" in msg or "duplicate key" in msg) and ("utr" in msg or "uq_payments_utr_number" in msg)


def _find_active_utr_conflict(utr: str, exclude_payment_id: Optional[str] = None) -> Optional[dict]:
    """Check if another active (non-failed, non-rejected) payment already claims this UTR."""
    if not supabase:
        return None
    norm = utr.strip().upper()
    try:
        rows = (
            supabase.table("payments")
            .select("id, booking_id, status, utr_number")
            .not_.in_("status", ["failed", "rejected"])
            .ilike("utr_number", norm)
            .limit(5)
            .execute()
        ).data or []
    except Exception as exc:
        logger.error(f"UTR uniqueness pre-check failed: {exc}")
        raise HTTPException(
            status_code=503,
            detail="Unable to verify UTR uniqueness right now. Please retry.",
        )
    for row in rows:
        if exclude_payment_id and str(row.get("id")) == str(exclude_payment_id):
            continue
        if (row.get("utr_number") or "").strip().upper() == norm:
            return row
    return None


@router.post("/merchant-qr/create-intent")
async def create_merchant_qr_intent(
    body: MerchantQRCreateIntentRequest,
    current_user: dict = Depends(get_current_user),
):
    """Create or reuse a Static Bank Merchant UPI QR payment intent.

    Amount and payee are always resolved strictly server-side from the booking.
    """
    controls = PaymentControlsService.get_controls()
    if not controls.get("payments_enabled", True):
        raise HTTPException(status_code=409, detail="Payments are currently waived by Platform Admin.")
    if not controls.get("merchant_qr_enabled", False):
        raise HTTPException(status_code=409, detail="Merchant UPI QR payment is currently disabled by Platform Admin.")

    upi_id = (controls.get("merchant_qr_upi_id") or "").strip()
    merchant_name = (controls.get("merchant_qr_merchant_name") or "").strip() or "CallMedex"
    if not is_valid_upi_vpa(upi_id):
        raise HTTPException(status_code=409, detail="Merchant UPI ID is not validly configured.")

    patient_id = current_user["sub"]
    try:
        amount = PaymentService.resolve_booking_amount(booking_id=body.booking_id, patient_id=patient_id)
    except PermissionError:
        raise HTTPException(status_code=403, detail="This booking is not yours.")
    except LookupError as e:
        _check_not_pharmacy_order_id(body.booking_id)
        raise HTTPException(status_code=404, detail=str(e))

    if amount <= 0:
        raise HTTPException(
            status_code=409,
            detail="This booking has no payable amount on record. Please contact support.",
        )
    if body.amount is not None and abs(float(body.amount) - amount) >= 0.01:
        raise HTTPException(
            status_code=409,
            detail=f"Amount mismatch. The amount payable for this booking is Rs {amount:.2f}.",
        )

    payee_id = PaymentService.resolve_booking_payee(body.booking_id)
    if not supabase:
        raise HTTPException(status_code=503, detail="Database unavailable.")

    b_meta = (
        supabase.table("bookings")
        .select("id, status, payment_status")
        .eq("id", body.booking_id)
        .eq("patient_id", patient_id)
        .limit(1)
        .execute()
    ).data or []
    if b_meta:
        b_st = str(b_meta[0].get("status") or "").strip().lower()
        b_ps = str(b_meta[0].get("payment_status") or "").strip().lower()
        if b_st in _TERMINAL_UNPAYABLE_BOOKING_STATUSES:
            raise HTTPException(
                status_code=409,
                detail=f"Cannot initiate UPI QR payment for a {b_st} booking.",
            )
        if b_ps in ("paid", "captured", "settled"):
            raise HTTPException(status_code=409, detail="This booking is already paid.")

    # Refuse creating a new intent if booking already has captured/settled, pending UTR,
    # or has exceeded the max rejected UTR attempts cap.
    existing_rows = (
        supabase.table("payments")
        .select("*")
        .eq("booking_id", body.booking_id)
        .eq("patient_id", patient_id)
        .order("created_at", desc=True)
        .limit(50)
        .execute()
    ).data or []

    rejected_count = _count_rejected_qr_attempts(existing_rows)
    _ensure_max_attempts_not_locked(body.booking_id, patient_id, rejected_count)
    max_attempts = _max_qr_rejected_attempts()
    next_attempt_number = rejected_count + 1

    reusable = None
    for row in existing_rows:
        st = str(row.get("status") or "").lower()
        gw = str(row.get("gateway") or row.get("payment_method") or "").lower()
        if st in ("captured", "settled"):
            raise HTTPException(status_code=409, detail="This booking is already paid.")
        if st == "verification_pending":
            raise HTTPException(
                status_code=409,
                detail="A UTR has already been submitted for this booking and is pending bank verification.",
            )
        if st == "created" and gw == "merchant_upi_qr" and abs(float(row.get("amount") or 0) - amount) < 0.01:
            reusable = row
            break

    from app.services.marketplace import PricingService
    fee_pct = PricingService.platform_fee_pct()
    platform_fee = round(amount * (fee_pct / 100.0), 2)
    provider_payout = round(amount - platform_fee, 2)
    now_iso = datetime.now(timezone.utc).isoformat()

    if reusable:
        payment_id = reusable["id"]
        order_ref = reusable.get("receipt_number") or f"qr_{payment_id.replace('-', '')[:16]}"
        attempt_number = int(reusable.get("attempt_number") or next_attempt_number)
    else:
        payment_id = str(uuid.uuid4())
        order_ref = f"CMXQR{payment_id.replace('-', '')[:12].upper()}"
        attempt_number = next_attempt_number
        pay_row = {
            "id": payment_id,
            "booking_id": body.booking_id,
            "patient_id": patient_id,
            "provider_id": payee_id,
            "amount": amount,
            "platform_fee": platform_fee,
            "provider_payout": provider_payout,
            "currency": "INR",
            "gateway": "merchant_upi_qr",
            "payment_method": "merchant_upi_qr",
            "status": "created",
            "receipt_number": order_ref,
            "attempt_number": attempt_number,
            "description": (body.description or "CallMedex Merchant UPI QR Payment")[:250],
            "created_at": now_iso,
            "updated_at": now_iso,
        }
        try:
            supabase.table("payments").insert(pay_row).execute()
        except Exception as exc:
            if "attempt_number" in str(exc).lower():
                pay_row.pop("attempt_number", None)
                try:
                    supabase.table("payments").insert(pay_row).execute()
                except Exception as exc2:
                    logger.error(f"Could not create merchant_upi_qr payment intent for {body.booking_id}: {exc2}")
                    raise HTTPException(status_code=500, detail="Failed to create UPI QR payment intent.")
            else:
                logger.error(f"Could not create merchant_upi_qr payment intent for {body.booking_id}: {exc}")
                raise HTTPException(status_code=500, detail="Failed to create UPI QR payment intent.")

    upi_uri = PaymentService.build_upi_intent_uri(
        upi_id=upi_id,
        merchant_name=merchant_name,
        amount=amount,
        order_ref=order_ref,
        note=f"CallMedex {order_ref}",
    )

    return {
        "success": True,
        "payment_id": payment_id,
        "order_ref": order_ref,
        "amount": round(amount, 2),
        "platform_fee": platform_fee,
        "provider_payout": provider_payout,
        "merchant_name": merchant_name,
        "upi_id": upi_id,
        "upi_intent_uri": upi_uri,
        "static_qr_image_url": (controls.get("merchant_qr_image_url") or "").strip(),
        "instructions": (controls.get("merchant_qr_instructions") or "").strip(),
        "allow_immediate_access": bool(controls.get("merchant_qr_allow_immediate_access", True)),
        "attempt_number": attempt_number,
        "rejected_attempts": rejected_count,
        "max_attempts": max_attempts,
    }


@router.post("/merchant-qr/upload-proof")
async def upload_merchant_qr_proof(
    booking_id: str = Form(...),
    file: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
):
    """Upload optional payment screenshot/PDF proof to private bucket `payment-proofs`.

    Strictly ownership-gated, MIME/magic-bytes validated, max 5 MB.
    Returns an opaque private object path (NEVER a public URL).
    """
    if not supabase:
        raise HTTPException(status_code=503, detail="Storage service unavailable.")

    patient_id = current_user["sub"]
    b_rows = (
        supabase.table("bookings")
        .select("id, patient_id, status")
        .eq("id", booking_id)
        .limit(1)
        .execute()
    ).data or []
    if not b_rows:
        raise HTTPException(status_code=404, detail="Booking not found.")
    if str(b_rows[0].get("patient_id")) != str(patient_id):
        raise HTTPException(status_code=403, detail="This booking is not yours.")
    if str(b_rows[0].get("status") or "").strip().lower() in _TERMINAL_UNPAYABLE_BOOKING_STATUSES:
        raise HTTPException(
            status_code=409,
            detail=f"Cannot upload payment proof for a {b_rows[0].get('status')} booking.",
        )

    prior_rows = (
        supabase.table("payments")
        .select("id, gateway, payment_method, status, rejection_code")
        .eq("booking_id", booking_id)
        .eq("patient_id", patient_id)
        .limit(50)
        .execute()
    ).data or []
    _ensure_max_attempts_not_locked(booking_id, patient_id, _count_rejected_qr_attempts(prior_rows))

    content_type = (file.content_type or "").lower().split(";")[0].strip()
    ext = _PROOF_ALLOWED_MIMES.get(content_type)
    if not ext:
        raise HTTPException(
            status_code=400,
            detail="Invalid proof file type. Allowed: JPEG, PNG, WebP, or PDF.",
        )

    raw_bytes = await file.read()
    if not raw_bytes or len(raw_bytes) > _PROOF_MAX_BYTES:
        raise HTTPException(status_code=400, detail="Proof file must be non-empty and at most 5 MB.")

    from app.services.storage import validate_magic_bytes
    if not validate_magic_bytes(raw_bytes, ext):
        raise HTTPException(status_code=400, detail="File contents do not match the declared file type.")

    object_path = f"{patient_id}/{booking_id}/{uuid.uuid4().hex}.{ext}"
    try:
        supabase.storage.from_(_PAYMENT_PROOFS_BUCKET).upload(
            object_path,
            raw_bytes,
            {"contentType": content_type, "upsert": "false"},
        )
    except Exception as exc:
        err_msg = str(exc).lower()
        if "bucket not found" in err_msg or "404" in err_msg:
            try:
                supabase.storage.create_bucket(_PAYMENT_PROOFS_BUCKET, options={"public": False})
                supabase.storage.from_(_PAYMENT_PROOFS_BUCKET).upload(
                    object_path,
                    raw_bytes,
                    {"contentType": content_type, "upsert": "false"},
                )
            except Exception as retry_err:
                logger.error(f"Payment proof upload retry failed: {retry_err}")
                raise HTTPException(status_code=502, detail="Could not store payment proof.")
        else:
            logger.error(f"Payment proof upload failed: {exc}")
            raise HTTPException(status_code=502, detail="Could not store payment proof.")

    return {
        "success": True,
        "proof_url": object_path,
        "bucket": _PAYMENT_PROOFS_BUCKET,
    }


@router.get("/merchant-qr/proof-url")
async def get_merchant_qr_proof_signed_url(
    payment_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Admin/Accounts-only short-lived signed URL preview for a private payment proof."""
    if (current_user.get("role") or "").lower() not in ("admin", "accounts"):
        raise HTTPException(status_code=403, detail="Admin/Accounts access required to view payment proofs.")
    if not supabase:
        raise HTTPException(status_code=503, detail="Storage service unavailable.")

    rows = (
        supabase.table("payments")
        .select("id, payment_proof_url")
        .eq("id", payment_id)
        .limit(1)
        .execute()
    ).data or []
    if not rows:
        raise HTTPException(status_code=404, detail="Payment record not found.")

    path = (rows[0].get("payment_proof_url") or "").strip()
    if not path:
        raise HTTPException(status_code=404, detail="No proof screenshot attached to this payment.")

    from app.services.storage import StorageService
    signed = StorageService.signed_url(path, expires=300, bucket=_PAYMENT_PROOFS_BUCKET)
    if not signed:
        raise HTTPException(status_code=502, detail="Could not generate signed preview URL.")
    return {"success": True, "signed_url": signed, "expires_in": 300}


@router.post("/merchant-qr/submit-utr")
async def submit_merchant_qr_utr(
    body: MerchantQRSubmitUTRRequest,
    current_user: dict = Depends(get_current_user),
):
    """Patient submits 12-digit UTR / NPCI reference ID after paying via static UPI QR.

    CRITICAL FINANCIAL INVARIANT:
    - Sets payments.status = 'verification_pending' and bookings.payment_status = 'qr_submitted_unverified'
    - NEVER marks payment 'captured' or booking 'paid'.
    - Grants booking access / confirmation ONLY if merchant_qr_allow_immediate_access is True.
    """
    if not supabase:
        raise HTTPException(status_code=503, detail="Database unavailable.")

    patient_id = current_user["sub"]
    b_rows = (
        supabase.table("bookings")
        .select("id, patient_id, service_type, series_id, status, payment_status, final_amount, total_price")
        .eq("id", body.booking_id)
        .limit(1)
        .execute()
    ).data or []
    if not b_rows:
        raise HTTPException(status_code=404, detail="Booking not found.")
    booking = b_rows[0]
    if str(booking.get("patient_id")) != str(patient_id):
        raise HTTPException(status_code=403, detail="This booking is not yours.")

    if (booking.get("status") or "").lower() in ("cancelled", "expired", "slot_rejected"):
        raise HTTPException(
            status_code=409,
            detail=f"Cannot submit UTR for a {booking.get('status')} booking.",
        )

    utr = re.sub(r"\s+", "", body.utr_number or "").upper()
    if not _UTR_RE.match(utr):
        raise HTTPException(
            status_code=400,
            detail="Invalid UTR / UPI Reference ID. Enter the 12-digit numeric UTR (or 10-22 character alphanumeric NPCI reference).",
        )

    payer_upi = (body.payer_upi_id or "").strip()
    if payer_upi and not is_valid_upi_vpa(payer_upi):
        raise HTTPException(status_code=400, detail="Invalid payer UPI ID format.")

    proof_path = (body.proof_url or "").strip()
    if proof_path and not _is_valid_proof_path(proof_path, patient_id, body.booking_id):
        raise HTTPException(
            status_code=400,
            detail="Invalid payment proof reference. Please upload the screenshot using the upload button.",
        )

    # Locate patient's created merchant_upi_qr payment intent
    all_pay_rows = (
        supabase.table("payments")
        .select("*")
        .eq("booking_id", body.booking_id)
        .eq("patient_id", patient_id)
        .order("created_at", desc=True)
        .limit(50)
        .execute()
    ).data or []

    rejected_count = _count_rejected_qr_attempts(all_pay_rows)
    _ensure_max_attempts_not_locked(body.booking_id, patient_id, rejected_count)
    max_attempts = _max_qr_rejected_attempts()
    pay_rows = [
        pr for pr in all_pay_rows
        if not body.payment_id or str(pr.get("id")) == str(body.payment_id)
    ]

    target_payment = None
    for pr in all_pay_rows:
        st = str(pr.get("status") or "").lower()
        if st in ("captured", "settled"):
            raise HTTPException(status_code=409, detail="This booking is already paid.")
        if st == "verification_pending":
            raise HTTPException(status_code=409, detail="A UTR has already been submitted for this booking.")

    for pr in pay_rows:
        st = str(pr.get("status") or "").lower()
        gw = str(pr.get("gateway") or pr.get("payment_method") or "").lower()
        if st == "created" and gw == "merchant_upi_qr":
            target_payment = pr
            break

    controls = PaymentControlsService.get_controls()
    if not target_payment:
        if not controls.get("merchant_qr_enabled", False):
            raise HTTPException(status_code=409, detail="Merchant UPI QR payment is currently disabled.")
        raise HTTPException(
            status_code=404,
            detail="No active UPI QR payment intent found for this booking. Please open Pay via UPI QR first.",
        )

    # Reject duplicate active UTR before updating (DB partial unique index also enforces under race)
    conflict = _find_active_utr_conflict(utr, exclude_payment_id=target_payment["id"])
    if conflict:
        raise HTTPException(
            status_code=409,
            detail="This UTR / UPI Reference ID has already been used for another booking. Please check your UPI app receipt.",
        )

    now_iso = datetime.now(timezone.utc).isoformat()
    attempt_number = rejected_count + 1
    upd_payload = {
        "status": "verification_pending",
        "utr_number": utr,
        "payer_upi_id": payer_upi or None,
        "payment_proof_url": proof_path or None,
        "attempt_number": attempt_number,
        "submitted_at": now_iso,
        "updated_at": now_iso,
    }
    upd_res = None
    for _ in range(2):
        try:
            upd_res = (
                supabase.table("payments")
                .update(upd_payload)
                .eq("id", target_payment["id"])
                .eq("status", "created")
                .execute()
            )
            break
        except Exception as upd_err:
            if "attempt_number" in str(upd_err).lower() and "attempt_number" in upd_payload:
                upd_payload.pop("attempt_number", None)
                continue
            if _is_duplicate_utr_error(upd_err):
                raise HTTPException(
                    status_code=409,
                    detail="This UTR / UPI Reference ID has already been used for another booking.",
                )
            logger.error(f"Could not submit UTR for payment {target_payment['id']}: {upd_err}")
            raise HTTPException(status_code=500, detail="Could not record UTR submission.")

    if not upd_res or not (upd_res.data or []):
        raise HTTPException(status_code=409, detail="Payment state changed; please refresh your booking.")

    allow_immediate = bool(controls.get("merchant_qr_allow_immediate_access", True))
    cur_booking_status = str(booking.get("status") or "").strip().lower()
    # CRITICAL FIX: NEVER overwrite an already confirmed/in_progress/completed
    # booking backwards on retry-after-rejection (preserves post-service recovery
    # so credit_pending_booking_on_payment_verify triggers on UTR #2 approval!).
    base_booking_update = {
        "payment_method": "merchant_upi_qr",
        "payment_status": "qr_submitted_unverified",
        "updated_at": now_iso,
    }
    effective_booking_status = cur_booking_status or ("confirmed" if allow_immediate else "pending_payment")

    series_id = booking.get("series_id")
    if series_id:
        sib_rows = (
            supabase.table("bookings")
            .select("id, status")
            .eq("series_id", series_id)
            .not_.in_("status", ["cancelled", "expired", "slot_rejected"])
            .execute()
        ).data or []
        for sib in sib_rows:
            sib_st = str(sib.get("status") or "").strip().lower()
            sib_upd = dict(base_booking_update)
            if sib_st not in _NON_DOWNGRADABLE_BOOKING_STATUSES:
                sib_upd["status"] = "confirmed" if allow_immediate else "pending_payment"
            supabase.table("bookings").update(sib_upd).eq("id", sib["id"]).execute()
            if str(sib.get("id")) == str(body.booking_id) and "status" in sib_upd:
                effective_booking_status = sib_upd["status"]
    else:
        bk_upd = dict(base_booking_update)
        if cur_booking_status not in _NON_DOWNGRADABLE_BOOKING_STATUSES:
            bk_upd["status"] = "confirmed" if allow_immediate else "pending_payment"
            effective_booking_status = bk_upd["status"]
        supabase.table("bookings").update(bk_upd).eq("id", body.booking_id).execute()

    svc_type = (booking.get("service_type") or "").lower()
    if allow_immediate and cur_booking_status not in ("completed", "in_progress"):
        if svc_type == "nurse_visit":
            from app.services.nurse_dispatch import NurseDispatchService
            await NurseDispatchService.activate_paid_nurse_bookings(
                body.booking_id,
                target_payment_status="qr_submitted_unverified",
            )
        elif svc_type == "physiotherapy":
            from app.services.physio_dispatch import PhysioDispatchService
            await PhysioDispatchService.activate_paid_physio_bookings(
                body.booking_id,
                target_payment_status="qr_submitted_unverified",
            )
        elif svc_type == "home_collection":
            try:
                from app.routers.bookings import activate_home_collection_booking
                await activate_home_collection_booking(body.booking_id)
            except Exception as hc_err:
                logger.warning(f"Home collection activation after UTR submit failed for {body.booking_id}: {hc_err}")

    # Notify Accounts Staff / Admins immediately via OpsAlertService + in-app notification
    try:
        from app.services.ops_alerts import OpsAlertService
        OpsAlertService.create_alert(
            alert_type="merchant_qr_utr_pending_verification",
            entity_type="payment",
            entity_id=target_payment["id"],
            severity="info",
            details={
                "booking_id": body.booking_id,
                "service_type": svc_type,
                "amount": float(target_payment.get("amount") or 0),
                "utr_number": utr,
                "payer_upi_id": payer_upi or None,
                "has_proof": bool(proof_path),
                "attempt_number": attempt_number,
                "allow_immediate_access": allow_immediate,
            },
        )
    except Exception as al_err:
        logger.warning(f"Ops alert for UTR submission failed: {al_err}")

    try:
        finance_users = (
            supabase.table("users")
            .select("id")
            .in_("role", ["admin", "accounts"])
            .limit(50)
            .execute()
        ).data or []
        for adm in finance_users:
            supabase.table("notifications").insert({
                "id": str(uuid.uuid4()),
                "user_id": adm["id"],
                "channel": "in_app",
                "title": "UPI QR UTR Pending Verification",
                "body": f"UTR {utr} submitted for ₹{float(target_payment.get('amount') or 0):.2f} (booking {body.booking_id[:8]}, attempt #{attempt_number}).",
                "data": {
                    "type": "merchant_qr_utr_pending",
                    "payment_id": target_payment["id"],
                    "booking_id": body.booking_id,
                    "utr_number": utr,
                    "attempt_number": attempt_number,
                },
                "status": "sent",
                "created_at": now_iso,
            }).execute()
    except Exception as n_err:
        logger.debug(f"Admin UTR notification skipped: {n_err}")

    return {
        "success": True,
        "payment_id": target_payment["id"],
        "booking_id": body.booking_id,
        "utr_number": utr,
        "status": "verification_pending",
        "payment_status": "qr_submitted_unverified",
        "booking_status": effective_booking_status,
        "allow_immediate_access": allow_immediate,
        "attempt_number": attempt_number,
        "max_attempts": max_attempts,
        "remaining_attempts": max(0, max_attempts - rejected_count - 1),
        "message": (
            "Payment Submitted — Bank Verification Pending. You can proceed with your booking while our accounts team verifies your UTR."
            if allow_immediate or cur_booking_status in ("confirmed", "in_progress", "completed")
            else "Payment Submitted — Bank Verification Pending. Your booking will activate once our accounts team verifies your UTR."
        ),
    }


class ConfirmSettlementTransferRequest(BaseModel):
    bank_reference: str = Field(..., min_length=3, max_length=120)
    notes: Optional[str] = ""


def _is_missing_col_error(err: Exception, col_name: str) -> bool:
    msg = str(err).lower()
    return col_name.lower() in msg and (
        "pgrst204" in msg
        or "42703" in msg
        or "does not exist" in msg
        or "could not find" in msg
    )


def _is_missing_tbl_error(err: Exception) -> bool:
    msg = str(err).lower()
    return (
        "pgrst205" in msg
        or "42p01" in msg
        or "could not find the table" in msg
        or ("relation " in msg and "does not exist" in msg)
    )


def _find_existing_settlement_debit(provider_id: str, settlement_id: str) -> Optional[dict]:
    """Locate an already-recorded settlement debit in wallet_transactions.

    Matches either the dedicated `settlement_id` column (task21) or the
    deterministic `[settlement:{settlement_id}]` note tag (pre-task21 DBs).
    Raises HTTP 503 (fail closed) on real database errors.
    """
    settlement_tag = f"[settlement:{settlement_id}]"
    try:
        rows = (
            supabase.table("wallet_transactions")
            .select("id, amount, settlement_id, notes")
            .eq("provider_user_id", provider_id)
            .eq("direction", "debit")
            .eq("reason", "settlement")
            .execute()
        ).data or []
    except Exception as exc:
        if _is_missing_col_error(exc, "settlement_id"):
            try:
                rows = (
                    supabase.table("wallet_transactions")
                    .select("id, amount, notes")
                    .eq("provider_user_id", provider_id)
                    .eq("direction", "debit")
                    .eq("reason", "settlement")
                    .execute()
                ).data or []
            except Exception as inner_exc:
                logger.error(
                    f"Settlement debit lookup failed for settlement={settlement_id}: {inner_exc}"
                )
                raise HTTPException(
                    status_code=503,
                    detail="Unable to verify wallet settlement ledger. Please retry.",
                )
        else:
            logger.error(
                f"Settlement debit lookup failed for settlement={settlement_id}: {exc}"
            )
            raise HTTPException(
                status_code=503,
                detail="Unable to verify wallet settlement ledger. Please retry.",
            )

    for row in rows:
        if (
            str(row.get("settlement_id") or "") == str(settlement_id)
            or settlement_tag in str(row.get("notes") or "")
        ):
            return row
    return None


async def execute_confirm_settlement_transfer(
    settlement_id: str,
    bank_reference: str,
    notes: str,
    current_user: dict,
) -> dict:
    """Shared hardened atomic settlement transfer confirmation logic.

    Used by both `/api/payments/settlements/{id}/confirm-transfer` and
    `/api/finance/settlements/{id}/confirm-transfer`.
    Supports both single-payment settlements (`payment_id` set) and
    consolidated wallet-level payout batches (`payment_id` is None).
    """
    caller_role = (current_user.get("role") or "").strip().lower()
    if caller_role not in ("admin", "accounts"):
        raise HTTPException(
            status_code=403,
            detail="Admin or Accounts staff access required to confirm settlement transfers.",
        )
    if not supabase:
        raise HTTPException(status_code=503, detail="Database unavailable.")

    clean_ref = (bank_reference or "").strip()
    if len(clean_ref) < 3 or len(clean_ref) > 120:
        raise HTTPException(
            status_code=400,
            detail="A valid bank reference (UTR / NEFT / IMPS, 3–120 chars) is required.",
        )

    from app.services.audit import AuditActions, AuditService
    from app.services.wallet import WalletLedgerError, WalletService
    from app.workers.tasks.payments import _is_non_settlable_payment

    s_rows = (
        supabase.table("settlements")
        .select("*")
        .eq("id", settlement_id)
        .limit(1)
        .execute()
    ).data or []
    if not s_rows:
        raise HTTPException(status_code=404, detail="Settlement record not found.")
    settlement = s_rows[0]

    cur_status = str(settlement.get("status") or "").lower()
    if cur_status not in ("pending", "pending_payout", "processing"):
        raise HTTPException(
            status_code=409,
            detail=f"Settlement cannot be confirmed from status '{cur_status}'.",
        )

    provider_id = settlement.get("provider_id")
    payment_id = settlement.get("payment_id")
    amount = round(float(settlement.get("amount") or 0), 2)
    if not provider_id or amount <= 0:
        raise HTTPException(status_code=400, detail="Settlement has invalid provider or payout amount.")

    payment_row = None
    if payment_id:
        p_rows = (
            supabase.table("payments")
            .select("*")
            .eq("id", payment_id)
            .limit(1)
            .execute()
        ).data or []
        payment_row = p_rows[0] if p_rows else None

    if payment_row:
        if _is_non_settlable_payment(payment_row):
            raise HTTPException(
                status_code=409,
                detail="Non-settlable payment (test_bypass, waived, or cash) cannot be settled via bank transfer.",
            )
        pay_status = str(payment_row.get("status") or "").lower()
        if pay_status in ("refunded", "failed", "cancelled", "verification_pending", "rejected"):
            raise HTTPException(
                status_code=409,
                detail=f"Payment in status '{pay_status}' cannot be settled via bank transfer.",
            )

    now = datetime.now(timezone.utc).isoformat()
    restore_status = cur_status if cur_status in ("pending", "pending_payout") else "pending_payout"

    def _restore_settlement_status() -> None:
        try:
            supabase.table("settlements").update({
                "status": restore_status,
                "updated_at": now,
            }).eq("id", settlement_id).execute()
        except Exception as re_err:
            if _is_missing_col_error(re_err, "updated_at"):
                try:
                    supabase.table("settlements").update({
                        "status": restore_status,
                    }).eq("id", settlement_id).execute()
                    return
                except Exception:
                    pass
            logger.error(f"Could not restore settlement {settlement_id} to {restore_status}: {re_err}")

    wallet_debited = False
    if cur_status == "processing":
        # Never blindly re-debit a settlement already in 'processing'.
        # Only finalize if a matching debit for this settlement_id already exists.
        existing_debit = _find_existing_settlement_debit(provider_id, settlement_id)
        if not existing_debit:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Settlement is currently processing; verify bank transfer and "
                    "wallet ledger before retrying."
                ),
            )
        logger.info(
            f"Settlement {settlement_id} already has wallet debit {existing_debit.get('id')}; "
            "finalizing completed without double-debiting."
        )
    else:
        # Optimistically lock settlement to 'processing' before checking/debiting wallet
        try:
            lock_res = (
                supabase.table("settlements")
                .update({"status": "processing", "updated_at": now})
                .eq("id", settlement_id)
                .in_("status", ["pending", "pending_payout"])
                .execute()
            )
        except Exception as lk_err:
            if _is_missing_col_error(lk_err, "updated_at"):
                lock_res = (
                    supabase.table("settlements")
                    .update({"status": "processing"})
                    .eq("id", settlement_id)
                    .in_("status", ["pending", "pending_payout"])
                    .execute()
                )
            else:
                raise
        if not (lock_res.data or []):
            raise HTTPException(status_code=409, detail="Settlement is already being processed by another request.")

        try:
            existing_debit = _find_existing_settlement_debit(provider_id, settlement_id)
        except HTTPException:
            _restore_settlement_status()
            raise

        if existing_debit:
            logger.info(
                f"Settlement {settlement_id} already has wallet debit {existing_debit.get('id')}; "
                "skipping duplicate debit and finalizing."
            )
        else:
            # Consolidated wallet-level settlement batch (no single payment_id FK)
            if not payment_row:
                try:
                    w_summary = WalletService.get_summary(provider_id, limit=1)
                except WalletLedgerError as wl_err:
                    _restore_settlement_status()
                    raise HTTPException(status_code=503, detail=str(wl_err))
                if w_summary.get("on_hold"):
                    _restore_settlement_status()
                    raise HTTPException(status_code=409, detail="Provider wallet is currently on hold.")
                available_bal = round(float(w_summary.get("available_to_settle") or 0), 2)
                if available_bal + 0.01 < amount:
                    _restore_settlement_status()
                    raise HTTPException(
                        status_code=409,
                        detail=(
                            f"Settlement amount (₹{amount:.2f}) exceeds available wallet balance "
                            f"(₹{available_bal:.2f})."
                        ),
                    )
                debit_res = WalletService.debit(
                    provider_user_id=provider_id,
                    amount=amount,
                    reason="settlement",
                    booking_id=None,
                    settlement_id=settlement_id,
                    notes=(
                        f"Confirmed manual transfer {clean_ref} "
                        f"for settlement {settlement_id} [settlement:{settlement_id}]"
                    ),
                    created_by=current_user.get("sub"),
                )
                if not debit_res.get("success"):
                    _restore_settlement_status()
                    raise HTTPException(
                        status_code=502,
                        detail=debit_res.get("message") or "Wallet settlement debit failed.",
                    )
                wallet_debited = not bool(debit_res.get("duplicate"))
            else:
                # Resolve ALL booking IDs in the payment's scope (including sibling series sessions)
                all_booking_ids: list[str] = []
                primary_booking_id = payment_row.get("booking_id")
                if primary_booking_id:
                    all_booking_ids.append(primary_booking_id)
                    try:
                        b_rows = (
                            supabase.table("bookings")
                            .select("id, series_id")
                            .eq("id", primary_booking_id)
                            .limit(1)
                            .execute()
                        ).data or []
                    except Exception as bk_err:
                        _restore_settlement_status()
                        logger.error(f"Booking lookup failed for settlement {settlement_id}: {bk_err}")
                        raise HTTPException(
                            status_code=503,
                            detail="Unable to resolve booking scope for settlement verification.",
                        )
                    series_id = b_rows[0].get("series_id") if b_rows else None
                    if series_id:
                        try:
                            sib_rows = (
                                supabase.table("bookings")
                                .select("id")
                                .eq("series_id", series_id)
                                .execute()
                            ).data or []
                        except Exception as sib_err:
                            _restore_settlement_status()
                            logger.error(
                                f"Series sibling lookup failed for series={series_id}, settlement={settlement_id}: {sib_err}"
                            )
                            raise HTTPException(
                                status_code=503,
                                detail="Unable to resolve series bookings for settlement verification.",
                            )
                        for sib in sib_rows:
                            sid = sib.get("id")
                            if sid and sid not in all_booking_ids:
                                all_booking_ids.append(sid)

                # Query wallet ledger across ALL bookings in scope; fail closed (503) on DB errors
                total_credits = 0.0
                total_clawbacks = 0.0
                total_prior_settlements = 0.0
                net_available_from_series = 0.0
                credited_booking_ids: set[str] = set()
                if all_booking_ids:
                    try:
                        wt_rows = (
                            supabase.table("wallet_transactions")
                            .select("id, booking_id, direction, amount, reason")
                            .eq("provider_user_id", provider_id)
                            .in_("booking_id", all_booking_ids)
                            .execute()
                        ).data or []
                    except Exception as wt_err:
                        _restore_settlement_status()
                        logger.error(
                            f"Wallet ledger lookup failed for settlement {settlement_id}: {wt_err}"
                        )
                        raise HTTPException(
                            status_code=503,
                            detail="Unable to read provider wallet ledger for settlement verification.",
                        )

                    for tx in wt_rows:
                        tx_dir = str(tx.get("direction") or "").lower()
                        tx_reason = str(tx.get("reason") or "").lower()
                        tx_amt = float(tx.get("amount") or 0)
                        if tx_dir == "credit" and tx_reason == "service_payout":
                            total_credits += tx_amt
                            if tx.get("booking_id"):
                                credited_booking_ids.add(tx["booking_id"])
                        elif tx_dir == "debit" and tx_reason == "refund_clawback":
                            total_clawbacks += tx_amt
                        elif tx_dir == "debit" and tx_reason == "settlement":
                            total_prior_settlements += tx_amt

                    total_credits = round(total_credits, 2)
                    total_clawbacks = round(total_clawbacks, 2)
                    total_prior_settlements = round(total_prior_settlements, 2)
                    net_available_from_series = round(
                        total_credits - total_clawbacks - total_prior_settlements, 2
                    )

                should_debit = bool(
                    payment_row.get("wallet_credited")
                    or net_available_from_series > 0
                )
                booking_id_for_tx = next(
                    (bid for bid in all_booking_ids if bid in credited_booking_ids),
                    primary_booking_id,
                )

                if should_debit:
                    if all_booking_ids and net_available_from_series + 0.01 < amount:
                        _restore_settlement_status()
                        raise HTTPException(
                            status_code=409,
                            detail=(
                                f"Settlement amount (₹{amount:.2f}) exceeds net unsettled wallet credit "
                                f"(₹{net_available_from_series:.2f}; credits=₹{total_credits:.2f}, "
                                f"clawbacks=₹{total_clawbacks:.2f}, prior_settlements=₹{total_prior_settlements:.2f})."
                            ),
                        )
                    wallet = WalletService.ensure_wallet(provider_id)
                    if wallet.get("on_hold"):
                        _restore_settlement_status()
                        raise HTTPException(status_code=409, detail="Provider wallet is currently on hold.")
                    debit_res = WalletService.debit(
                        provider_user_id=provider_id,
                        amount=amount,
                        reason="settlement",
                        booking_id=booking_id_for_tx,
                        settlement_id=settlement_id,
                        notes=(
                            f"Confirmed manual transfer {clean_ref} "
                            f"for settlement {settlement_id} [settlement:{settlement_id}]"
                        ),
                        created_by=current_user.get("sub"),
                    )
                    if not debit_res.get("success"):
                        _restore_settlement_status()
                        raise HTTPException(
                            status_code=502,
                            detail=debit_res.get("message") or "Wallet settlement debit failed.",
                        )
                    wallet_debited = not bool(debit_res.get("duplicate"))

    settlement_upd = {
        "status": "completed",
        "bank_reference": clean_ref,
        "notes": (notes or settlement.get("notes") or "").strip(),
        "completed_at": now,
        "updated_at": now,
    }
    try:
        supabase.table("settlements").update(settlement_upd).eq("id", settlement_id).execute()
    except Exception as upd_err:
        if _is_missing_col_error(upd_err, "updated_at"):
            settlement_upd.pop("updated_at", None)
            supabase.table("settlements").update(settlement_upd).eq("id", settlement_id).execute()
        else:
            raise

    # Update provider_wallets.last_settled_at so wallet panels reflect settlement time immediately.
    try:
        supabase.table("provider_wallets").update({
            "last_settled_at": now,
        }).eq("provider_user_id", provider_id).execute()
    except Exception as lw_err:
        logger.debug(f"Could not update provider_wallets.last_settled_at for {provider_id}: {lw_err}")

    if payment_id and payment_row:
        try:
            pay_status = str(payment_row.get("status") or "").lower()
            if pay_status == "captured" and not _is_non_settlable_payment(payment_row):
                total_refunded = 0.0
                try:
                    refund_rows = (
                        supabase.table("payment_refunds")
                        .select("amount, status")
                        .eq("payment_id", payment_id)
                        .in_("status", ["initiated", "processing", "completed", "manual_pending"])
                        .execute()
                    ).data or []
                    total_refunded = round(sum(float(r.get("amount") or 0) for r in refund_rows), 2)
                except Exception as rf_err:
                    if not _is_missing_tbl_error(rf_err):
                        raise

                if total_refunded <= 0:
                    all_completed = (
                        supabase.table("settlements")
                        .select("amount, status")
                        .eq("payment_id", payment_id)
                        .eq("status", "completed")
                        .execute()
                    ).data or []
                    total_settled = round(sum(float(r.get("amount") or 0) for r in all_completed), 2)
                    target_payout = round(float(payment_row.get("provider_payout") or 0), 2)
                    if total_settled + 0.01 >= target_payout and target_payout > 0:
                        supabase.table("payments").update({
                            "status": "settled",
                            "settled_at": now,
                            "updated_at": now,
                        }).eq("id", payment_id).execute()
        except Exception as pe:
            logger.warning(f"Could not mark payment {payment_id} settled after transfer confirm: {pe}")

    AuditService.log(
        action=AuditActions.FINANCE_SETTLEMENT_CONFIRMED,
        entity_type="settlement",
        entity_id=settlement_id,
        actor_id=current_user.get("sub"),
        details={
            "provider_id": provider_id,
            "payment_id": payment_id,
            "amount": amount,
            "bank_reference": clean_ref,
            "old_status": cur_status,
            "new_status": "completed",
            "wallet_debited": wallet_debited,
            "actor_role": caller_role,
            "timestamp": now,
        },
    )

    # Notify provider via in_app + push + email (never fail transfer if delivery fails)
    try:
        from app.services.notification_engine import NotificationEngine
        await NotificationEngine.send_multi(
            user_id=provider_id,
            channels=["in_app", "push", "email"],
            title="Settlement Payout Transferred",
            body=(
                f"CallMedex has transferred ₹{amount:.2f} to your payout account. "
                f"Bank reference / UTR: {clean_ref}."
            ),
            data={
                "type": "settlement_completed",
                "settlement_id": settlement_id,
                "amount": amount,
                "bank_reference": clean_ref,
            },
        )
    except Exception as notif_err:
        logger.warning(f"Provider settlement notification failed for {provider_id}: {notif_err}")

    return {
        "success": True,
        "settlement_id": settlement_id,
        "provider_id": provider_id,
        "status": "completed",
        "bank_reference": clean_ref,
        "wallet_debited": wallet_debited,
        "amount": amount,
    }


@router.post("/settlements/{settlement_id}/confirm-transfer")
async def confirm_settlement_transfer(
    settlement_id: str,
    body: ConfirmSettlementTransferRequest,
    current_user: dict = Depends(get_current_user),
):
    """Admin/Accounts confirms an actual Route/NEFT/IMPS transfer for a pending_payout settlement.

    Only this endpoint (or `/api/finance/settlements/{id}/confirm-transfer` or a
    live payout-gateway webhook) may debit a provider's wallet for settlement
    and mark settlements.status='completed'.
    """
    return await execute_confirm_settlement_transfer(
        settlement_id=settlement_id,
        bank_reference=body.bank_reference,
        notes=body.notes or "",
        current_user=current_user,
    )


# ─── Provider Wallet Summary Router ─────────────────────────────────────────

wallet_router = APIRouter(prefix="/api/wallet", tags=["Wallet"])


@wallet_router.get("/summary")
async def get_wallet_summary(
    provider_user_id: Optional[str] = None,
    limit: int = 50,
    current_user: dict = Depends(get_current_user),
):
    """Authenticated provider views wallet balance, honest buckets, hold status, and ledger.

    Optional `?provider_user_id=` is restricted strictly to `admin` / `accounts` roles.
    """
    from app.services.wallet import WalletLedgerError, WalletService

    caller_id = current_user["sub"]
    caller_role = (current_user.get("role") or "").strip().lower()
    target_uid = caller_id
    if provider_user_id and str(provider_user_id).strip() and str(provider_user_id).strip() != str(caller_id):
        if caller_role not in ("admin", "accounts"):
            raise HTTPException(
                status_code=403,
                detail="Only admin or accounts staff can view another provider's wallet.",
            )
        target_uid = str(provider_user_id).strip()

    try:
        summary = WalletService.get_summary(target_uid, limit=limit)
    except WalletLedgerError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    return {"success": True, **summary}


class PayoutAccountUpdateRequest(BaseModel):
    payout_mode: Literal["bank_transfer", "upi"]
    account_holder_name: str = Field(..., min_length=2, max_length=120)
    bank_name: Optional[str] = Field(default=None, max_length=120)
    account_number: Optional[str] = Field(default=None, max_length=32)
    ifsc_code: Optional[str] = Field(default=None, max_length=15)
    upi_vpa: Optional[str] = Field(default=None, max_length=100)


@wallet_router.get("/payout-account")
async def get_own_payout_account(current_user: dict = Depends(get_current_user)):
    """Authenticated provider views their own payout bank/UPI account (masked only)."""
    from app.services.payout_accounts import (
        PayoutAccountError,
        get_payout_account_raw,
        is_encryption_configured,
        sanitize_payout_row,
    )

    uid = current_user["sub"]
    try:
        row = get_payout_account_raw(uid)
    except PayoutAccountError as exc:
        raise HTTPException(status_code=503, detail=str(exc))

    return {
        "success": True,
        "encryption_configured": is_encryption_configured(),
        "payout_account": sanitize_payout_row(row, reveal_account_number=False),
    }


@wallet_router.put("/payout-account")
async def save_own_payout_account(
    body: PayoutAccountUpdateRequest,
    current_user: dict = Depends(get_current_user),
):
    """Authenticated provider saves/updates their own settlement bank/UPI details.

    Strict ownership scoping (`current_user['sub']`). Raw bank account numbers
    are NEVER stored in plaintext or logged.
    """
    from app.services.audit import AuditActions, AuditService
    from app.services.payout_accounts import (
        PayoutAccountError,
        PayoutEncryptionUnavailableError,
        get_payout_account_raw,
        is_encryption_configured,
        sanitize_payout_row,
        upsert_payout_account,
        validate_and_build_payload,
    )

    uid = current_user["sub"]
    try:
        existing = get_payout_account_raw(uid)
    except PayoutAccountError as exc:
        raise HTTPException(status_code=503, detail=str(exc))

    try:
        payload = validate_and_build_payload(
            provider_user_id=uid,
            payout_mode=body.payout_mode,
            account_holder_name=body.account_holder_name,
            bank_name=body.bank_name,
            account_number=body.account_number,
            ifsc_code=body.ifsc_code,
            upi_vpa=body.upi_vpa,
            existing_row=existing,
        )
    except PayoutEncryptionUnavailableError as enc_err:
        raise HTTPException(status_code=503, detail=str(enc_err))
    except ValueError as val_err:
        raise HTTPException(status_code=400, detail=str(val_err))

    try:
        saved = upsert_payout_account(payload)
    except PayoutAccountError as exc:
        raise HTTPException(status_code=503, detail=str(exc))

    # Audit log strictly stores masked values ONLY — never raw account numbers!
    AuditService.log(
        action=AuditActions.FINANCE_PAYOUT_ACCOUNT_UPDATED,
        entity_type="provider_payout_account",
        entity_id=uid,
        actor_id=uid,
        details={
            "old_payout_mode": (existing or {}).get("payout_mode"),
            "old_account_masked": (existing or {}).get("account_number_masked"),
            "old_upi_vpa": (existing or {}).get("upi_vpa"),
            "new_payout_mode": payload.get("payout_mode"),
            "new_account_masked": payload.get("account_number_masked"),
            "new_ifsc_code": payload.get("ifsc_code"),
            "new_upi_vpa": payload.get("upi_vpa"),
            "timestamp": payload.get("updated_at"),
        },
    )

    return {
        "success": True,
        "encryption_configured": is_encryption_configured(),
        "payout_account": sanitize_payout_row(saved, reveal_account_number=False),
        "message": "Payout account details saved successfully.",
    }
