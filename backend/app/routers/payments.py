"""
Payments Router — Phase 6D
Patient payment flow: create order → Razorpay checkout → verify → confirm booking.
Provider earnings dashboard endpoint.
"""
import logging
import uuid
from datetime import datetime, timezone
from fastapi import APIRouter, HTTPException, Depends, Request
from typing import Literal
from pydantic import BaseModel, Field
from typing import Optional
from app.database import supabase
from app.middleware.auth import get_current_user
from app.services.payment import PaymentService
from app.services.payment_controls import PaymentControlsService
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
    Strictly rejects with 403 when live payment mode is enforced (`testing_bypass_enabled=False`).
    """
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
                supabase.table("payments").insert({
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
                    "status": "captured",
                    "captured_at": now_iso,
                    "created_at": now_iso,
                    "updated_at": now_iso,
                }).execute()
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
    current_user: dict = Depends(get_current_user),
):
    """Provider views their earnings and settlement summary."""
    earnings = PaymentService.get_provider_earnings(current_user["sub"])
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
