"""
Payment Service — Phase 6D
Razorpay integration for creating orders, verifying payments,
and initiating settlements to providers.
"""
import uuid
import hmac
import hashlib
import logging
from urllib.parse import quote
from datetime import datetime, timezone
from typing import Optional, Dict, Any
from app.config import settings
from app.database import supabase

logger = logging.getLogger(__name__)

# Every partner MOU fixes the same split — 20% platform fee, 80% to the
# provider (doctor, dental, dietitian, nursing, physiotherapy, diagnostic,
# ECG/X-ray). Phlebotomists are the one exception: they are engaged salaried
# or per verified collection, not on a percentage.
#
# The live figure comes from PricingService.platform_fee_pct() so operations
# can move it from platform_settings without a deploy. This constant is the
# fallback that function itself falls back to, kept only so the module reads
# without a lookup; never compute a split from it directly.
PLATFORM_COMMISSION_RATE = 0.20


def _platform_fee_rate() -> float:
    """The platform's share as a fraction, from the one place that defines it."""
    from app.services.marketplace import PricingService

    return PricingService.platform_fee_pct() / 100.0


def _get_razorpay_client():
    """Lazy-load the Razorpay client."""
    if not settings.RAZORPAY_KEY_ID or not settings.RAZORPAY_KEY_SECRET:
        return None
    try:
        import razorpay
        return razorpay.Client(auth=(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET))
    except ImportError:
        logger.error("razorpay package not installed. Run: pip install razorpay")
        return None


class PaymentService:

    @staticmethod
    def build_upi_intent_uri(
        upi_id: str,
        merchant_name: str,
        amount: float,
        order_ref: str,
        note: str = "",
    ) -> str:
        """Build an NPCI-compatible `upi://pay?...` deep link with strict %20 encoding."""
        pa = quote((upi_id or "").strip(), safe="@._-")
        pn = quote((merchant_name or "CallMedex").strip()[:80], safe="")
        am = f"{round(float(amount), 2):.2f}"
        tr = quote((order_ref or "").strip()[:35], safe="-_")
        tn = quote((note or f"CallMedex {order_ref}").strip()[:60], safe="")
        return f"upi://pay?pa={pa}&pn={pn}&am={am}&cu=INR&tr={tr}&tn={tn}"

    @staticmethod
    def signature_is_valid(order_id, payment_id, signature, secret) -> bool:
        if not (order_id and payment_id and signature and secret):
            return False
        expected = hmac.new(
            secret.encode("utf-8"),
            f"{order_id}|{payment_id}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(expected, signature)

    @staticmethod
    def amounts_match(order_amount, paid_amount) -> bool:
        try:
            return abs(float(order_amount) - float(paid_amount)) < 0.01
        except (TypeError, ValueError):
            return False

    @staticmethod
    def resolve_booking_payee(booking_id: str) -> Optional[str]:
        """The users.id whose payout ledger this booking's payment belongs to.

        create_order took provider_id straight from the request body, optional
        and unchecked. Two ways that went wrong:

          * a client that simply omitted it (the schema allows it) wrote a
            payment with no provider at all, so get_provider_earnings — which
            filters on payments.provider_id — reported zero to a provider who
            had been paid;
          * anyone could name somebody else's id and credit their ledger.

        bookings.provider_id is the server's own record of who is owed. For
        diagnostics it holds organizations.id rather than a users.id (see the
        allocation in routers/bookings.create_booking), so resolve that through
        to the organisation's login user — otherwise the centre's earnings page
        is empty for the same reason.

        Returns None only when the booking or provider cannot be read; the
        caller keeps its existing behaviour in that case.
        """
        if not supabase:
            return None
        try:
            rows = (
                supabase.table("bookings")
                .select("provider_id, provider_type")
                .eq("id", booking_id)
                .limit(1)
                .execute()
            ).data or []
            if not rows:
                return None
            provider_id = rows[0].get("provider_id")
            if not provider_id:
                return None

            user_rows = (
                supabase.table("users").select("id")
                .eq("id", provider_id).limit(1).execute()
            ).data or []
            if user_rows:
                return provider_id

            org_rows = (
                supabase.table("organizations").select("user_id")
                .eq("id", provider_id).limit(1).execute()
            ).data or []
            if org_rows and org_rows[0].get("user_id"):
                return org_rows[0]["user_id"]
            return None
        except Exception as e:
            logger.warning(
                f"Could not resolve the payee for booking {booking_id}: {e}"
            )
            return None

    @staticmethod
    def resolve_booking_amount(booking_id: str, patient_id: str) -> float:
        """The rupee amount this patient actually owes for this booking, read
        from the server's own records.

        create_order used to bill whatever figure the caller put in the request
        body, so a 4,000 rupee collection could be settled with 1 rupee and
        verify_payment would still confirm it — the signature and amount checks
        there both compare against that same client-supplied number, so nothing
        downstream could catch it.

        Preference order matters. booking_tests.price_charged is written by the
        server from the catalog at booking time, so it is the one figure no
        client has ever touched. bookings.total_price / final_amount is the
        client's own number and is used only where there are no priced test rows
        (consultations, home visits), because it is still the best record we hold.

        Raises PermissionError when the booking is not this patient's, and
        LookupError when it does not exist — a payment must never be attachable
        to somebody else's booking.
        """
        if not supabase:
            raise LookupError("Booking records are unavailable.")

        try:
            rows = (
                supabase.table("bookings")
                .select("id, patient_id, total_price, final_amount, series_id, service_type")
                .eq("id", booking_id)
                .limit(1)
                .execute()
            ).data or []
        except Exception:
            rows = (
                supabase.table("bookings")
                .select("id, patient_id, total_price, final_amount, service_type")
                .eq("id", booking_id)
                .limit(1)
                .execute()
            ).data or []
        if not rows:
            raise LookupError("Booking not found.")

        booking = rows[0]
        if str(booking.get("patient_id")) != str(patient_id):
            raise PermissionError("This booking belongs to another patient.")

        # Multi-session nursing or physiotherapy series billed together on primary booking checkout
        if booking.get("series_id") and booking.get("service_type") in ("nurse_visit", "physiotherapy"):
            try:
                series_rows = (
                    supabase.table("bookings")
                    .select("total_price, final_amount, status")
                    .eq("series_id", booking["series_id"])
                    .eq("patient_id", patient_id)
                    .not_.in_("status", ["cancelled", "slot_rejected", "expired"])
                    .execute()
                ).data or []
                if len(series_rows) > 1:
                    series_total = sum(
                        float(r.get("final_amount") if r.get("final_amount") is not None else (r.get("total_price") or 0))
                        for r in series_rows
                    )
                    if series_total > 0:
                        return round(series_total, 2)
            except Exception:
                pass

        # final_amount is only ever written by the server (lab bookings priced
        # in bookings.create_booking, nurse visits in nurse_dispatch). It wins
        # over booking_tests, whose per-test rows cannot express a package
        # price or the 30% add-on offer.
        if booking.get("final_amount") is not None:
            try:
                server_amount = round(float(booking["final_amount"]), 2)
                if server_amount > 0:
                    return server_amount
            except (TypeError, ValueError):
                pass

        priced = (
            supabase.table("booking_tests")
            .select("price_charged")
            .eq("booking_id", booking_id)
            .execute()
        ).data or []
        tests_total = sum(float(r.get("price_charged") or 0) for r in priced)
        if tests_total > 0:
            return round(tests_total, 2)

        fallback = booking.get("final_amount")
        if fallback is None:
            fallback = booking.get("total_price")
        try:
            return round(float(fallback or 0), 2)
        except (TypeError, ValueError):
            return 0.0

    @staticmethod
    def create_order(
        amount: float,
        booking_id: str,
        patient_id: str,
        provider_id: str = None,
        description: str = "",
    ) -> Dict[str, Any]:
        """
        Create a Razorpay order for a booking.
        Amount should be in INR (e.g., 500.00).
        Returns: { order_id, razorpay_order_id, amount, key_id }
        """
        payment_id = str(uuid.uuid4())
        amount_paise = int(amount * 100)  # Razorpay uses paise

        platform_fee = round(amount * _platform_fee_rate(), 2)
        provider_payout = round(amount - platform_fee, 2)

        receipt = f"rcpt_{payment_id[:8]}"

        client = _get_razorpay_client()
        razorpay_order_id = None

        if client:
            try:
                rz_order = client.order.create({
                    "amount": amount_paise,
                    "currency": "INR",
                    "receipt": receipt,
                    "notes": {
                        "booking_id": booking_id,
                        "patient_id": patient_id,
                        "platform": "CallMedex",
                    },
                })
                razorpay_order_id = rz_order["id"]
                logger.info(f"Razorpay order created: {razorpay_order_id}")
            except Exception as e:
                logger.error(f"Razorpay order creation failed: {e}")
                raise ValueError(f"Payment gateway error: {str(e)}")
        else:
            if settings.APP_ENV == "development" and settings.ENABLE_DEV_MOCK_PAYMENT:
                # Simulate strictly for local development
                razorpay_order_id = f"order_dev_{uuid.uuid4().hex[:12]}"
                logger.warning("Razorpay not configured — using simulated order ID in local development mode")
            else:
                logger.error("Razorpay payment gateway credentials not configured on backend.")
                raise ValueError("Online payment is currently unavailable. Payment gateway is not configured.")

        # Store in database
        payment_record = {
            "id": payment_id,
            "booking_id": booking_id,
            "patient_id": patient_id,
            "provider_id": provider_id,
            "amount": amount,
            "platform_fee": platform_fee,
            "provider_payout": provider_payout,
            "currency": "INR",
            "razorpay_order_id": razorpay_order_id,
            "gateway": "razorpay",
            "status": "created",
            "description": description,
            "receipt_number": receipt,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }

        if supabase:
            try:
                supabase.table("payments").insert(payment_record).execute()
            except Exception as e:
                if "gateway" in str(e):
                    payment_record.pop("gateway", None)
                    try:
                        supabase.table("payments").insert(payment_record).execute()
                    except Exception as e2:
                        logger.error(f"Could not save payment order {razorpay_order_id} to DB: {e2}")
                        raise RuntimeError("Failed to persist payment order.") from e2
                else:
                    logger.error(f"Could not save payment order {razorpay_order_id} to DB: {e}")
                    raise RuntimeError("Failed to persist payment order.") from e

        return {
            "payment_id": payment_id,
            "razorpay_order_id": razorpay_order_id,
            "amount": amount,
            "amount_paise": amount_paise,
            "platform_fee": platform_fee,
            "provider_payout": provider_payout,
            "key_id": settings.RAZORPAY_KEY_ID or "rzp_test_DEMO",
            "currency": "INR",
            "receipt": receipt,
            "description": description,
        }

    @staticmethod
    def verify_payment(
        razorpay_order_id: str,
        razorpay_payment_id: str,
        razorpay_signature: str,
    ) -> Dict[str, Any]:
        """
        Verify payment signature from Razorpay callback.
        Returns: { verified: bool, payment_id, status }
        """
        client = _get_razorpay_client()

        # Fail closed: no configured secret or an invalid signature means unverified.
        if not settings.RAZORPAY_KEY_SECRET or not PaymentService.signature_is_valid(
            razorpay_order_id, razorpay_payment_id, razorpay_signature, settings.RAZORPAY_KEY_SECRET
        ):
            logger.warning(f"Payment signature invalid/missing for {razorpay_order_id}")
            return {"verified": False, "error": "Invalid payment signature"}

        # Amount check: stored order amount (rupees) vs Razorpay-captured amount (paise -> rupees)
        stored_amount = None
        if supabase:
            row = supabase.table("payments").select("amount").eq("razorpay_order_id", razorpay_order_id).execute()
            if row.data:
                stored_amount = row.data[0]["amount"]

        try:
            captured = client.payment.fetch(razorpay_payment_id)
            captured_rupees = float(captured.get("amount", 0)) / 100.0
        except Exception as e:
            logger.error(f"Could not fetch payment for amount check: {e}")
            return {"verified": False, "error": "Could not confirm payment amount"}

        if stored_amount is None or not PaymentService.amounts_match(stored_amount, captured_rupees):
            logger.warning(f"Amount check failed on {razorpay_order_id}: stored={stored_amount} captured={captured_rupees}")
            return {"verified": False, "error": "Amount could not be confirmed"}

        # Update payment status in DB — with race-condition protection
        # Only update if the payment is still in "created" status (idempotent guard).
        # If it's already "captured", this is a duplicate callback and we return
        # the existing record without re-confirming the booking.
        now = datetime.now(timezone.utc).isoformat()
        if supabase:
            try:
                # First check current status to prevent double-processing
                current = (
                    supabase.table("payments")
                    .select("id, status, booking_id, amount")
                    .eq("razorpay_order_id", razorpay_order_id)
                    .limit(1)
                    .execute()
                )

                if not current.data:
                    return {"verified": False, "error": "Payment record not found"}

                existing = current.data[0]

                # Idempotent: if already captured, return the existing record
                if existing.get("status") == "captured":
                    logger.info(
                        f"Payment {razorpay_order_id} already captured — "
                        "duplicate callback ignored."
                    )
                    return {
                        "verified": True,
                        "payment_id": existing["id"],
                        "booking_id": existing.get("booking_id"),
                        "amount": existing["amount"],
                        "status": "captured",
                        "duplicate": True,
                    }

                # Only transition from "created" to "captured"
                if existing.get("status") != "created":
                    logger.warning(
                        f"Payment {razorpay_order_id} has unexpected status "
                        f"'{existing.get('status')}' — cannot capture."
                    )
                    return {"verified": False, "error": f"Payment is in '{existing.get('status')}' state, not 'created'"}

                # Atomic update — only capture if still "created"
                update_fields = {
                    "razorpay_payment_id": razorpay_payment_id,
                    "razorpay_signature": razorpay_signature,
                    "gateway": "razorpay",
                    "gateway_payment_id": razorpay_payment_id,
                    "status": "captured",
                    "captured_at": now,
                    "updated_at": now,
                }
                result = None
                for _ in range(3):
                    try:
                        result = (
                            supabase.table("payments")
                            .update(update_fields)
                            .eq("razorpay_order_id", razorpay_order_id)
                            .eq("status", "created")  # ← optimistic lock: only update if still "created"
                            .execute()
                        )
                        break
                    except Exception as ue:
                        msg = str(ue)
                        removed = False
                        for opt in ("gateway", "gateway_payment_id"):
                            if opt in msg and opt in update_fields:
                                update_fields.pop(opt, None)
                                removed = True
                        if not removed:
                            raise

                if result.data:
                    payment = result.data[0]

                    booking_id = payment.get("booking_id")
                    PaymentService.finalize_capture(payment)

                    return {
                        "verified": True,
                        "payment_id": payment["id"],
                        "booking_id": booking_id,
                        "amount": payment["amount"],
                        "status": "captured",
                    }

                # If the update returned 0 rows, another callback already captured it
                return {"verified": False, "error": "Payment was already processed"}

            except Exception as e:
                logger.error(f"DB update after payment verification failed: {e}")
                return {"verified": False, "error": "Could not record payment"}

        return {"verified": False, "error": "Payment record not found"}

    @staticmethod
    def finalize_capture(payment: Dict[str, Any]) -> None:
        """Confirm the booking a freshly captured payment belongs to, activate
        nurse dispatch, and send the receipt. Shared by every gateway."""
        # Also update booking status to confirmed, but ONLY if
        # the booking is in a pre-confirmation state (not cancelled/completed)
        booking_id = payment.get("booking_id")
        now = datetime.now(timezone.utc).isoformat()
        if booking_id and supabase:
            try:
                # Only confirm bookings that are awaiting payment
                confirmable_statuses = [
                    "pending", "pending_review", "slot_allotted",
                    "slot_accepted", "pending_payment",
                ]
                supabase.table("bookings").update({
                    "status": "confirmed",
                    "payment_status": "paid",
                    "updated_at": now,
                }).eq("id", booking_id).in_("status", confirmable_statuses).execute()

                # Activate nursing visit dispatch / multi-day series synchronously upon verified payment
                b_meta = (
                    supabase.table("bookings")
                    .select("service_type")
                    .eq("id", booking_id)
                    .limit(1)
                    .execute()
                ).data or []
                if b_meta and b_meta[0].get("service_type") == "nurse_visit":
                    import asyncio
                    from concurrent.futures import ThreadPoolExecutor
                    from app.services.nurse_dispatch import NurseDispatchService
                    try:
                        asyncio.get_running_loop()
                        with ThreadPoolExecutor(max_workers=1) as pool:
                            pool.submit(
                                asyncio.run,
                                NurseDispatchService.activate_paid_nurse_bookings(booking_id),
                            ).result(timeout=15)
                    except RuntimeError:
                        asyncio.run(NurseDispatchService.activate_paid_nurse_bookings(booking_id))
                elif b_meta and b_meta[0].get("service_type") == "physiotherapy":
                    import asyncio
                    from concurrent.futures import ThreadPoolExecutor
                    from app.services.physio_dispatch import PhysioDispatchService
                    try:
                        asyncio.get_running_loop()
                        with ThreadPoolExecutor(max_workers=1) as pool:
                            pool.submit(
                                asyncio.run,
                                PhysioDispatchService.activate_paid_physio_bookings(booking_id),
                            ).result(timeout=15)
                    except RuntimeError:
                        asyncio.run(PhysioDispatchService.activate_paid_physio_bookings(booking_id))
                elif b_meta and b_meta[0].get("service_type") == "home_collection":
                    import asyncio
                    from concurrent.futures import ThreadPoolExecutor
                    from app.routers.bookings import activate_home_collection_booking
                    try:
                        asyncio.get_running_loop()
                        with ThreadPoolExecutor(max_workers=1) as pool:
                            pool.submit(
                                asyncio.run,
                                activate_home_collection_booking(booking_id),
                            ).result(timeout=15)
                    except RuntimeError:
                        asyncio.run(activate_home_collection_booking(booking_id))
            except Exception as e:
                logger.error(f"Failed to update booking {booking_id}: {e}")

        PaymentService._notify_payment_receipt(payment)

    @staticmethod
    def _notify_payment_receipt(payment: Dict[str, Any]) -> None:
        """Best-effort WhatsApp receipt via MediAssist AI. Never raises —
        a notification failure must never affect a payment that already
        captured successfully."""
        if not supabase:
            return
        try:
            patient_id = payment.get("patient_id")
            if not patient_id:
                return
            patient_res = (
                supabase.table("users").select("full_name, mobile")
                .eq("id", patient_id).limit(1).execute()
            )
            if not patient_res.data or not patient_res.data[0].get("mobile"):
                return
            patient = patient_res.data[0]

            from app.workers.tasks.payments import send_payment_receipt
            send_payment_receipt.delay(
                patient_mobile=patient["mobile"],
                patient_name=patient.get("full_name", "Patient"),
                amount=payment["amount"],
                booking_id=payment.get("booking_id", ""),
                payment_id=payment["id"],
            )
        except Exception as e:
            logger.warning(f"Payment receipt notification enqueue failed for {payment.get('id')}: {e}")

    @staticmethod
    def get_patient_transactions(patient_id: str, limit: int = 20) -> list:
        """Get payment history for a patient."""
        if not supabase:
            return []
        try:
            result = (
                supabase.table("payments")
                .select("id, amount, status, description, created_at, razorpay_payment_id, payment_method")
                .eq("patient_id", patient_id)
                .order("created_at", desc=True)
                .limit(limit)
                .execute()
            )
            return result.data or []
        except Exception as e:
            logger.warning(f"Could not fetch transactions: {e}")
            return []

    @staticmethod
    def get_provider_earnings(provider_id: str, limit: int = 50) -> Dict[str, Any]:
        """Get authoritative earnings summary aligned with `WalletService.get_summary`.

        - Computes totals across ALL verified real-money rows (NO `limit=20` truncation).
        - Strictly excludes `test_bypass`, `waived`, `cash`, `cash_on_visit`,
          `pay_on_visit`, `verification_pending`, `rejected`, `failed`, `created`,
          and `refunded` rows from earnings totals.
        - Raises `WalletLedgerError` on database errors so callers surface HTTP 503
          instead of returning fake ₹0.
        """
        from app.services.wallet import WalletLedgerError, WalletService, _fetch_all_rows
        from app.services.wallet_accrual import is_cash_payment, is_test_or_waived_payment

        if not supabase:
            return {
                "total_earned": 0.0,
                "settled": 0.0,
                "pending_settlement": 0.0,
                "available_to_settle": 0.0,
                "pending_bank_verification": 0.0,
                "pending_payout_queued": 0.0,
                "cash_commission_owed": 0.0,
                "balance": 0.0,
                "lifetime_earned": 0.0,
                "lifetime_paid": 0.0,
                "on_hold": False,
                "hold_reason": "",
                "platform_fee_pct": 20.0,
                "transaction_count": 0,
                "transactions": [],
            }

        wallet_summary = WalletService.get_summary(provider_id, limit=limit)

        try:
            all_payments = _fetch_all_rows(
                supabase.table("payments")
                .select("*")
                .eq("provider_id", provider_id)
                .in_("status", ["captured", "settled"])
                .order("created_at", desc=True)
            )
        except Exception as exc:
            logger.error(f"Could not fetch provider payments for {provider_id}: {exc}")
            raise WalletLedgerError("Unable to load provider payment history right now. Please retry.") from exc

        verified_payments = [
            p for p in all_payments
            if not is_test_or_waived_payment(p) and not is_cash_payment(p)
        ]

        payments_total = round(sum(float(p.get("provider_payout") or 0) for p in verified_payments), 2)
        payments_settled = round(
            sum(
                float(p.get("provider_payout") or 0)
                for p in verified_payments
                if str(p.get("status") or "").strip().lower() == "settled"
            ),
            2,
        )

        # Align headline summary directly with authoritative wallet ledger when credited;
        # fallback to verified captured/settled payments total if ledger has no entries yet.
        has_wallet_entries = (
            float(wallet_summary.get("lifetime_earned") or 0) > 0
            or float(wallet_summary.get("settled_amount") or 0) > 0
            or bool(wallet_summary.get("transactions"))
        )
        total_earned = round(float(wallet_summary["lifetime_earned"]), 2) if has_wallet_entries else payments_total
        settled = round(float(wallet_summary["settled_amount"]), 2) if has_wallet_entries else payments_settled
        pending_settlement = (
            round(float(wallet_summary["available_to_settle"]), 2)
            if has_wallet_entries
            else round(max(0.0, payments_total - payments_settled), 2)
        )

        safe_limit = max(1, min(int(limit or 50), 200))
        tx_out = [
            {
                "id": t.get("id"),
                "amount": t.get("amount"),
                "provider_payout": t.get("provider_payout"),
                "platform_fee": t.get("platform_fee"),
                "status": t.get("status"),
                "gateway": t.get("gateway"),
                "payment_method": t.get("payment_method"),
                "description": t.get("description"),
                "booking_id": t.get("booking_id"),
                "created_at": t.get("created_at"),
            }
            for t in verified_payments[:safe_limit]
        ]

        return {
            "total_earned": total_earned,
            "settled": settled,
            "pending_settlement": pending_settlement,
            "available_to_settle": round(float(wallet_summary.get("available_to_settle") or 0), 2),
            "pending_bank_verification": round(float(wallet_summary.get("pending_bank_verification") or 0), 2),
            "pending_payout_queued": round(float(wallet_summary.get("pending_payout_queued") or 0), 2),
            "cash_commission_owed": round(float(wallet_summary.get("cash_commission_owed") or 0), 2),
            "balance": round(float(wallet_summary.get("balance") or 0), 2),
            "lifetime_earned": round(float(wallet_summary.get("lifetime_earned") or 0), 2),
            "lifetime_paid": round(float(wallet_summary.get("lifetime_paid") or 0), 2),
            "on_hold": bool(wallet_summary.get("on_hold")),
            "hold_reason": wallet_summary.get("hold_reason") or "",
            "platform_fee_pct": float(wallet_summary.get("platform_fee_pct") or 20.0),
            "transaction_count": len(verified_payments),
            "transactions": tx_out,
        }

    # ─── Razorpay Webhook (HMAC-SHA256, fail-closed, idempotent) ─────────

    @staticmethod
    def razorpay_webhook_valid(raw_body: bytes, signature: Optional[str]) -> bool:
        """Verify X-Razorpay-Signature HMAC-SHA256 against RAZORPAY_WEBHOOK_SECRET.

        Fails closed when RAZORPAY_WEBHOOK_SECRET is unset or signature is missing.
        """
        secret = (getattr(settings, "RAZORPAY_WEBHOOK_SECRET", "") or "").strip()
        sig = (signature or "").strip()
        if not secret or not sig or not raw_body:
            return False
        expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, sig)

    @staticmethod
    def handle_razorpay_webhook(payload: Dict[str, Any]) -> Dict[str, Any]:
        """Handle Razorpay webhook events idempotently with optimistic locking."""
        if not supabase:
            return {"handled": False, "error": "Database unavailable"}

        event = str((payload or {}).get("event") or "").strip().lower()
        now = datetime.now(timezone.utc).isoformat()

        if event == "payment.captured":
            entity = (((payload.get("payload") or {}).get("payment") or {}).get("entity") or {})
            order_id = str(entity.get("order_id") or "").strip()
            rz_pay_id = str(entity.get("id") or "").strip()
            raw_amt = entity.get("amount")
            if not order_id or not rz_pay_id:
                return {"handled": False, "reason": "missing_order_or_payment_id"}

            rows = (
                supabase.table("payments")
                .select("*")
                .eq("razorpay_order_id", order_id)
                .limit(1)
                .execute()
            ).data or []
            if not rows:
                logger.warning(f"Razorpay webhook payment.captured for unknown order {order_id}")
                return {"handled": False, "reason": "payment_not_found"}

            existing = rows[0]
            if existing.get("status") in ("captured", "settled"):
                return {
                    "handled": True,
                    "duplicate": True,
                    "payment_id": existing["id"],
                    "booking_id": existing.get("booking_id"),
                    "status": existing["status"],
                }
            if existing.get("status") != "created":
                return {
                    "handled": False,
                    "reason": f"unexpected_status:{existing.get('status')}",
                }

            try:
                captured_rupees = float(raw_amt or 0) / 100.0
            except (TypeError, ValueError):
                return {"handled": False, "reason": "invalid_amount"}

            if not PaymentService.amounts_match(existing.get("amount"), captured_rupees):
                logger.error(
                    f"Razorpay webhook amount mismatch for {order_id}: "
                    f"stored={existing.get('amount')} captured={captured_rupees}"
                )
                return {"handled": False, "reason": "amount_mismatch"}

            update_fields = {
                "razorpay_payment_id": rz_pay_id,
                "gateway": "razorpay",
                "gateway_payment_id": rz_pay_id,
                "status": "captured",
                "captured_at": now,
                "updated_at": now,
            }
            result = None
            for _ in range(3):
                try:
                    result = (
                        supabase.table("payments")
                        .update(update_fields)
                        .eq("id", existing["id"])
                        .eq("status", "created")
                        .execute()
                    )
                    break
                except Exception as ue:
                    msg = str(ue)
                    removed = False
                    for opt in ("gateway", "gateway_payment_id"):
                        if opt in msg and opt in update_fields:
                            update_fields.pop(opt, None)
                            removed = True
                    if not removed:
                        raise

            if not result or not result.data:
                return {
                    "handled": True,
                    "duplicate": True,
                    "payment_id": existing["id"],
                    "status": "captured",
                }

            captured_row = result.data[0]
            PaymentService.finalize_capture(captured_row)
            return {
                "handled": True,
                "payment_id": captured_row["id"],
                "booking_id": captured_row.get("booking_id"),
                "status": "captured",
            }

        if event in ("refund.processed", "refund.failed"):
            entity = (((payload.get("payload") or {}).get("refund") or {}).get("entity") or {})
            gw_refund_id = str(entity.get("id") or "").strip()
            if not gw_refund_id:
                return {"handled": False, "reason": "missing_refund_id"}

            target_status = "completed" if event == "refund.processed" else "failed"
            try:
                rows = (
                    supabase.table("payment_refunds")
                    .select("*")
                    .eq("gateway_refund_id", gw_refund_id)
                    .limit(1)
                    .execute()
                ).data or []
                if not rows:
                    return {"handled": False, "reason": "refund_not_found"}

                ref_row = rows[0]
                supabase.table("payment_refunds").update({
                    "status": target_status,
                    "updated_at": now,
                }).eq("id", ref_row["id"]).execute()

                if target_status == "failed":
                    from app.services.ops_alerts import OpsAlertService
                    OpsAlertService.create_alert(
                        alert_type="refund_failed",
                        entity_type="payment_refund",
                        entity_id=ref_row["id"],
                        severity="critical",
                        details={
                            "gateway": "razorpay",
                            "gateway_refund_id": gw_refund_id,
                            "booking_id": ref_row.get("booking_id"),
                            "amount": ref_row.get("amount"),
                        },
                    )
                elif target_status == "completed" and ref_row.get("payment_id"):
                    # Re-sum cumulative completed refunds and flip payment to refunded once fully covered
                    try:
                        pay_id = ref_row["payment_id"]
                        p_rows = (
                            supabase.table("payments")
                            .select("id, amount, status")
                            .eq("id", pay_id)
                            .limit(1)
                            .execute()
                        ).data or []
                        if p_rows:
                            captured_total = round(float(p_rows[0].get("amount") or 0), 2)
                            comp_rows = (
                                supabase.table("payment_refunds")
                                .select("amount")
                                .eq("payment_id", pay_id)
                                .eq("status", "completed")
                                .execute()
                            ).data or []
                            completed_sum = round(sum(float(r.get("amount") or 0) for r in comp_rows), 2)
                            if captured_total > 0 and completed_sum + 0.01 >= captured_total:
                                supabase.table("payments").update({
                                    "status": "refunded",
                                    "updated_at": now,
                                }).eq("id", pay_id).execute()
                    except Exception as sum_err:
                        logger.error(f"Could not reconcile refunded total for payment {ref_row.get('payment_id')}: {sum_err}")
                return {
                    "handled": True,
                    "refund_id": ref_row["id"],
                    "status": target_status,
                }
            except Exception as e:
                logger.error(f"Razorpay refund webhook update failed for {gw_refund_id}: {e}")
                return {"handled": False, "error": str(e)}

        return {"handled": False, "ignored_event": event}

    # ─── Unified Refund Pipeline (Idempotent & Fail-Honest) ──────────────

    @staticmethod
    def _find_captured_payment_for_booking(booking: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Locate captured payment for a booking directly or via its series primary booking."""
        if not supabase:
            return None
        b_id = booking.get("id")
        if b_id:
            rows = (
                supabase.table("payments")
                .select("*")
                .eq("booking_id", b_id)
                .in_("status", ["captured", "settled"])
                .order("created_at", desc=True)
                .limit(1)
                .execute()
            ).data or []
            if rows:
                return rows[0]

        series_id = booking.get("series_id")
        if series_id:
            sibs = (
                supabase.table("bookings")
                .select("id")
                .eq("series_id", series_id)
                .execute()
            ).data or []
            sib_ids = [s["id"] for s in sibs if s.get("id")]
            if sib_ids:
                rows = (
                    supabase.table("payments")
                    .select("*")
                    .in_("booking_id", sib_ids)
                    .in_("status", ["captured", "settled"])
                    .order("created_at", desc=True)
                    .limit(1)
                    .execute()
                ).data or []
                if rows:
                    return rows[0]
        return None

    @staticmethod
    def initiate_refund(
        booking_id: str,
        reason: str = "",
        actor_id: Optional[str] = None,
        actor_role: str = "system",
        cancel_fee_override: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Compute refundable amount server-side and initiate an idempotent refund.

        Uses `payment_refunds` rows so double-cancelling or retrying NEVER refunds twice.
        Fails honestly (status='failed' + OpsAlertService alert) if a gateway is
        unconfigured or rejects the refund.
        """
        if not supabase:
            return {"success": False, "status": "failed", "error": "Database unavailable"}

        b_rows = (
            supabase.table("bookings")
            .select("*")
            .eq("id", booking_id)
            .limit(1)
            .execute()
        ).data or []
        if not b_rows:
            return {"success": False, "status": "not_found", "error": "Booking not found"}
        booking = b_rows[0]

        payment = PaymentService._find_captured_payment_for_booking(booking)
        if not payment:
            # Check if there is an unverified Merchant UPI QR submission waiting in queue.
            pending_qr_rows = (
                supabase.table("payments")
                .select("*")
                .eq("booking_id", booking_id)
                .eq("status", "verification_pending")
                .order("created_at", desc=True)
                .limit(1)
                .execute()
            ).data or []
            if not pending_qr_rows and booking.get("series_id"):
                sibs = (
                    supabase.table("bookings")
                    .select("id")
                    .eq("series_id", booking["series_id"])
                    .execute()
                ).data or []
                sib_ids = [s["id"] for s in sibs if s.get("id")]
                if sib_ids:
                    pending_qr_rows = (
                        supabase.table("payments")
                        .select("*")
                        .in_("booking_id", sib_ids)
                        .eq("status", "verification_pending")
                        .order("created_at", desc=True)
                        .limit(1)
                        .execute()
                    ).data or []

            if pending_qr_rows:
                pq = pending_qr_rows[0]
                now_iso = datetime.now(timezone.utc).isoformat()
                # CRITICAL REAL-MONEY SAFETY:
                # NEVER silently flip a verification_pending QR payment to 'rejected'
                # on cancellation — if funds actually arrived on the bank statement,
                # Accounts MUST still see it in the active Pending Verification queue
                # so it can be verified straight into a `manual_pending` refund (never
                # swallowed and never crediting the provider wallet).
                upd_payload = {
                    "cancelled_while_pending": True,
                    "updated_at": now_iso,
                }
                for _ in range(2):
                    try:
                        supabase.table("payments").update(upd_payload).eq(
                            "id", pq["id"]
                        ).eq("status", "verification_pending").execute()
                        break
                    except Exception as flag_err:
                        if "cancelled_while_pending" in str(flag_err).lower() and "cancelled_while_pending" in upd_payload:
                            upd_payload.pop("cancelled_while_pending", None)
                            continue
                        logger.warning(f"Could not flag cancelled_while_pending on QR payment {pq['id']}: {flag_err}")
                        break
                try:
                    existing_alerts = (
                        supabase.table("ops_alerts")
                        .select("id")
                        .eq("entity_type", "payment")
                        .eq("entity_id", pq["id"])
                        .eq("alert_type", "merchant_qr_cancelled_unverified")
                        .eq("status", "open")
                        .limit(1)
                        .execute()
                    ).data or []
                    if not existing_alerts:
                        from app.services.ops_alerts import OpsAlertService
                        OpsAlertService.create_alert(
                            alert_type="merchant_qr_cancelled_unverified",
                            entity_type="payment",
                            entity_id=pq["id"],
                            severity="warning",
                            details={
                                "booking_id": booking_id,
                                "utr_number": pq.get("utr_number"),
                                "amount": float(pq.get("amount") or 0),
                                "reason": reason or "Cancelled before UTR verification",
                                "action_required": (
                                    "Booking cancelled while UTR pending. Verify on bank statement: "
                                    "if funds arrived, click Verify Received (routes to manual_pending refund, zero provider credit); "
                                    "if no funds arrived, reject with 'cancelled_no_funds'."
                                ),
                            },
                        )
                except Exception:
                    pass
                return {
                    "success": True,
                    "skipped": True,
                    "gateway": "merchant_upi_qr",
                    "payment_id": pq["id"],
                    "payment_status": "verification_pending",
                    "cancelled_while_pending": True,
                    "reason": "unverified_qr_flagged_check_bank",
                    "manual_check_required": True,
                    "amount": 0.0,
                }

            return {
                "success": True,
                "skipped": True,
                "reason": "no_captured_payment",
                "amount": 0.0,
            }

        payment_id = payment["id"]
        gateway = str(payment.get("gateway") or payment.get("payment_method") or "").strip().lower()
        if not gateway:
            rz_oid = str(payment.get("razorpay_order_id") or "")
            if rz_oid.startswith("test_bypass_"):
                gateway = "test_bypass"
            elif payment.get("razorpay_payment_id") or rz_oid:
                gateway = "razorpay"

        if gateway in ("test_bypass", "waived", "cash"):
            return {
                "success": True,
                "skipped": True,
                "gateway": gateway,
                "reason": "no_real_funds_captured",
                "amount": 0.0,
            }

        # Idempotency guard: if a non-failed refund already exists for (payment_id, booking_id), return it!
        try:
            existing_refs = (
                supabase.table("payment_refunds")
                .select("*")
                .eq("payment_id", payment_id)
                .eq("booking_id", booking_id)
                .in_("status", ["initiated", "processing", "completed", "manual_pending"])
                .limit(1)
                .execute()
            ).data or []
            if existing_refs:
                ex = existing_refs[0]
                return {
                    "success": True,
                    "duplicate": True,
                    "refund_id": ex["id"],
                    "gateway": ex.get("gateway"),
                    "gateway_refund_id": ex.get("gateway_refund_id"),
                    "amount": float(ex.get("amount") or 0),
                    "status": ex.get("status"),
                }
        except Exception as ex_err:
            logger.warning(f"payment_refunds idempotency read failed for booking {booking_id}: {ex_err}")
            return {"success": False, "status": "failed", "error": "Could not verify prior refund state"}

        # Compute server-side refundable amount strictly from captured payment & booking fee policy
        captured_total = round(float(payment.get("amount") or 0), 2)
        booking_price = round(float(
            booking.get("final_amount")
            if booking.get("final_amount") is not None
            else (booking.get("total_price") or captured_total)
        ), 2)
        base_for_booking = min(captured_total, booking_price) if booking_price > 0 else captured_total

        try:
            prior_all = (
                supabase.table("payment_refunds")
                .select("amount, status")
                .eq("payment_id", payment_id)
                .in_("status", ["initiated", "processing", "completed", "manual_pending"])
                .execute()
            ).data or []
            already_refunded = round(sum(float(r.get("amount") or 0) for r in prior_all), 2)
        except Exception as prior_err:
            # Fail closed: never default already_refunded to 0.0 on a DB read error.
            logger.error(f"Could not compute prior refunds for payment {payment_id}: {prior_err}")
            return {
                "success": False,
                "status": "failed",
                "error": "Could not verify prior refund total. Refund aborted safely.",
            }

        remaining_captured = round(max(0.0, captured_total - already_refunded), 2)

        if cancel_fee_override is not None:
            fee_amount = round(max(0.0, float(cancel_fee_override)), 2)
        elif (booking.get("service_type") or "").lower() == "physiotherapy":
            from app.services.physio_dispatch import PhysioDispatchService
            policy = PhysioDispatchService._compute_cancel_policy(
                booking, actor_role=actor_role
            )
            fee_amount = round(float(policy.get("fee_amount") or 0), 2)
        else:
            fee_amount = 0.0

        refund_amount = round(min(remaining_captured, max(0.0, base_for_booking - fee_amount)), 2)
        if refund_amount <= 0:
            return {
                "success": True,
                "skipped": True,
                "reason": "zero_refundable_amount",
                "fee_amount": fee_amount,
                "amount": 0.0,
            }

        now = datetime.now(timezone.utc).isoformat()
        refund_id = str(uuid.uuid4())
        clean_reason = (reason or "Booking cancellation refund").strip()[:500]
        refund_row = {
            "id": refund_id,
            "payment_id": payment_id,
            "booking_id": booking_id,
            "patient_id": booking.get("patient_id") or payment.get("patient_id"),
            "gateway": gateway if gateway in ("razorpay", "cashfree", "phonepe", "merchant_upi_qr") else "razorpay",
            "gateway_refund_id": None,
            "amount": refund_amount,
            "reason": clean_reason,
            "status": "manual_pending" if gateway == "merchant_upi_qr" else "initiated",
            "created_at": now,
            "updated_at": now,
        }
        try:
            supabase.table("payment_refunds").insert(refund_row).execute()
        except Exception as ins_err:
            if "23505" in str(ins_err) or "duplicate key" in str(ins_err).lower():
                return {"success": True, "duplicate": True, "status": refund_row["status"], "amount": refund_amount}
            logger.error(f"Could not insert payment_refunds row for booking {booking_id}: {ins_err}")
            return {"success": False, "status": "failed", "error": "Could not record refund request"}

        # Static Bank Merchant UPI QR payments have NO gateway API — NEVER call
        # Razorpay/Cashfree/PhonePe SDKs; alert Accounts Staff for manual bank/UPI refund!
        if gateway == "merchant_upi_qr":
            try:
                from app.services.ops_alerts import OpsAlertService
                OpsAlertService.create_alert(
                    alert_type="manual_upi_qr_refund_required",
                    entity_type="payment_refund",
                    entity_id=refund_id,
                    severity="critical",
                    details={
                        "booking_id": booking_id,
                        "payment_id": payment_id,
                        "utr_number": payment.get("utr_number"),
                        "payer_upi_id": payment.get("payer_upi_id"),
                        "amount": refund_amount,
                        "fee_amount": fee_amount,
                        "reason": clean_reason,
                    },
                )
            except Exception as al_err:
                logger.error(f"Could not create manual UPI QR refund alert for {booking_id}: {al_err}")
            return {
                "success": True,
                "manual_refund_required": True,
                "refund_id": refund_id,
                "payment_id": payment_id,
                "booking_id": booking_id,
                "gateway": "merchant_upi_qr",
                "gateway_refund_id": None,
                "amount": refund_amount,
                "fee_amount": fee_amount,
                "status": "manual_pending",
            }

        # Execute upstream gateway refund honestly
        gw_refund_id: Optional[str] = None
        final_status = "failed"
        error_msg = ""
        try:
            if gateway == "razorpay":
                client = _get_razorpay_client()
                rz_pay_id = payment.get("razorpay_payment_id") or payment.get("gateway_payment_id")
                if not client:
                    raise RuntimeError("Razorpay refund gateway is not configured on the server.")
                if not rz_pay_id:
                    raise RuntimeError("Missing Razorpay payment ID for refund.")
                rz_res = client.payment.refund(rz_pay_id, {
                    "amount": int(round(refund_amount * 100)),
                    "notes": {
                        "booking_id": booking_id,
                        "refund_id": refund_id,
                        "reason": clean_reason[:200],
                    },
                })
                gw_refund_id = str(rz_res.get("id") or "") or None
                rz_st = str(rz_res.get("status") or "processed").lower()
                final_status = "completed" if rz_st == "processed" else ("failed" if rz_st == "failed" else "processing")
            elif gateway in ("cashfree", "phonepe"):
                from app.services import payment_gateways
                order_id = str(payment.get("receipt_number") or "")
                gw_res = payment_gateways.initiate_refund(
                    gateway=gateway,
                    order_id=order_id,
                    refund_id=f"ref_{refund_id[:20]}",
                    amount=refund_amount,
                    reason=clean_reason,
                )
                gw_refund_id = gw_res.get("gateway_refund_id")
                final_status = gw_res.get("status") or "processing"
            else:
                raise RuntimeError(f"Unsupported payment gateway '{gateway}' for automated refund.")
        except Exception as gw_err:
            final_status = "failed"
            error_msg = str(gw_err)
            logger.error(f"Refund failed for booking {booking_id} via {gateway}: {gw_err}")

        # Persist final refund status
        try:
            supabase.table("payment_refunds").update({
                "gateway_refund_id": gw_refund_id,
                "status": final_status,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }).eq("id", refund_id).execute()
        except Exception as upd_err:
            logger.error(f"Could not update payment_refunds {refund_id}: {upd_err}")

        if final_status == "failed":
            try:
                from app.services.ops_alerts import OpsAlertService
                OpsAlertService.create_alert(
                    alert_type="refund_failed",
                    entity_type="payment_refund",
                    entity_id=refund_id,
                    severity="critical",
                    details={
                        "booking_id": booking_id,
                        "payment_id": payment_id,
                        "gateway": gateway,
                        "amount": refund_amount,
                        "error": error_msg,
                    },
                )
            except Exception:
                pass
            return {
                "success": False,
                "refund_id": refund_id,
                "payment_id": payment_id,
                "booking_id": booking_id,
                "gateway": gateway,
                "amount": refund_amount,
                "fee_amount": fee_amount,
                "status": "failed",
                "error": error_msg or "Refund gateway failed",
            }

        # If provider payout was already credited to wallet or settled, claw back idempotently / alert Ops.
        clawback_result: Optional[Dict[str, Any]] = None
        provider_uid = payment.get("provider_id")
        is_settled_payment = str(payment.get("status") or "").lower() == "settled"
        has_service_payout_tx = False
        payout_tx_amount = 0.0
        if provider_uid:
            try:
                wt_rows = (
                    supabase.table("wallet_transactions")
                    .select("id, amount")
                    .eq("booking_id", booking_id)
                    .eq("direction", "credit")
                    .eq("reason", "service_payout")
                    .limit(1)
                    .execute()
                ).data or []
                if wt_rows:
                    has_service_payout_tx = True
                    payout_tx_amount = round(float(wt_rows[0].get("amount") or 0), 2)
            except Exception as wt_err:
                logger.warning(f"Could not inspect service_payout ledger before clawback for {booking_id}: {wt_err}")

        if is_settled_payment or has_service_payout_tx:
            fee_rate = _platform_fee_rate()
            default_clawback = round(refund_amount * (1.0 - fee_rate), 2)
            clawback_amount = min(payout_tx_amount, default_clawback) if (has_service_payout_tx and payout_tx_amount > 0) else default_clawback
            if provider_uid and clawback_amount > 0:
                from app.services.wallet import WalletService
                clawback_result = WalletService.debit(
                    provider_user_id=provider_uid,
                    amount=clawback_amount,
                    reason="refund_clawback",
                    booking_id=booking_id,
                    notes=f"Automatic refund clawback for refund {refund_id} (payment {payment_id})",
                    created_by=actor_id,
                )
            try:
                from app.services.ops_alerts import OpsAlertService
                OpsAlertService.create_alert(
                    alert_type="refund_clawback_required" if (is_settled_payment or not (clawback_result or {}).get("success")) else "refund_clawback_recorded",
                    entity_type="payment_refund",
                    entity_id=refund_id,
                    severity="critical",
                    details={
                        "booking_id": booking_id,
                        "payment_id": payment_id,
                        "provider_id": provider_uid,
                        "payment_was_settled": is_settled_payment,
                        "had_service_payout_credit": has_service_payout_tx,
                        "refund_amount": refund_amount,
                        "clawback_amount": clawback_amount,
                        "clawback_result": clawback_result,
                    },
                )
            except Exception as al_err:
                logger.error(f"Could not raise refund clawback alert for {booking_id}: {al_err}")

        # Mark payment refunded only if cumulative non-failed refunds cover full captured amount
        if already_refunded + refund_amount + 0.01 >= captured_total:
            try:
                supabase.table("payments").update({
                    "status": "refunded",
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                }).eq("id", payment_id).execute()
            except Exception:
                pass

        return {
            "success": True,
            "refund_id": refund_id,
            "payment_id": payment_id,
            "booking_id": booking_id,
            "gateway": gateway,
            "gateway_refund_id": gw_refund_id,
            "amount": refund_amount,
            "fee_amount": fee_amount,
            "status": final_status,
            "clawback": clawback_result,
        }
