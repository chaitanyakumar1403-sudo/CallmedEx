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
from app.config import settings
from app.services.payment import PaymentService
from app.services.payment_controls import PaymentControlsService, is_production_env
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


@router.post("/settlements/{settlement_id}/confirm-transfer")
async def confirm_settlement_transfer(
    settlement_id: str,
    body: ConfirmSettlementTransferRequest,
    current_user: dict = Depends(get_current_user),
):
    """Admin confirms an actual Route/NEFT/IMPS transfer for a pending_payout settlement.

    Only this endpoint (or a live payout-gateway webhook) may debit a provider's
    wallet for settlement and mark settlements.status='completed'.
    """
    if (current_user.get("role") or "").lower() != "admin":
        raise HTTPException(status_code=403, detail="Admin access required to confirm settlement transfers.")
    if not supabase:
        raise HTTPException(status_code=503, detail="Database unavailable.")

    from app.services.wallet import WalletService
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
        if pay_status in ("refunded", "failed", "cancelled"):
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
        lock_res = (
            supabase.table("settlements")
            .update({"status": "processing", "updated_at": now})
            .eq("id", settlement_id)
            .in_("status", ["pending", "pending_payout"])
            .execute()
        )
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
            # Resolve ALL booking IDs in the payment's scope (including sibling series sessions)
            all_booking_ids: list[str] = []
            primary_booking_id = payment_row.get("booking_id") if payment_row else None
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
                (payment_row and payment_row.get("wallet_credited"))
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
                        f"Confirmed manual transfer {body.bank_reference.strip()} "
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

    supabase.table("settlements").update({
        "status": "completed",
        "bank_reference": body.bank_reference.strip(),
        "notes": (body.notes or settlement.get("notes") or "").strip(),
        "completed_at": now,
        "updated_at": now,
    }).eq("id", settlement_id).execute()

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
                        .in_("status", ["initiated", "processing", "completed"])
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

    return {
        "success": True,
        "settlement_id": settlement_id,
        "status": "completed",
        "bank_reference": body.bank_reference.strip(),
        "wallet_debited": wallet_debited,
        "amount": amount,
    }


# ─── Provider Wallet Summary Router ─────────────────────────────────────────

wallet_router = APIRouter(prefix="/api/wallet", tags=["Wallet"])


@wallet_router.get("/summary")
async def get_wallet_summary(current_user: dict = Depends(get_current_user)):
    """Authenticated provider views wallet balance, earned/paid totals, hold status, and ledger."""
    from app.services.wallet import WalletService

    summary = WalletService.get_summary(current_user["sub"])
    return {"success": True, **summary}
