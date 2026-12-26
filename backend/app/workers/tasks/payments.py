"""
Payment background tasks.
Processes pending provider settlements and requests payment-receipt
WhatsApp notifications from MediAssist AI — CallMedex never sends WhatsApp
messages itself (see docs/integrations/mediassist-ai/).
"""
import asyncio
import logging
from datetime import datetime, timezone
from app.workers.celery_app import celery_app
from app.database import supabase
from app.integrations.mediassist_client import mediassist_client, MediAssistError

logger = logging.getLogger(__name__)


def _run_async(coro):
    """Bridge a Celery task's sync context to the async MediAssist client."""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


_NON_SETTLABLE_GATEWAYS = frozenset({"test_bypass", "waived", "cash"})


def _is_non_settlable_payment(payment: dict) -> bool:
    """Return True for Testing Mode bypass, waived, or doorstep cash rows."""
    gateway = str(payment.get("gateway") or "").strip().lower()
    method = str(payment.get("payment_method") or "").strip().lower()
    order_id = str(payment.get("razorpay_order_id") or "").strip().lower()
    if gateway in _NON_SETTLABLE_GATEWAYS or method in _NON_SETTLABLE_GATEWAYS:
        return True
    if order_id.startswith("test_bypass_"):
        return True
    return False


def _compute_eligible_payout(payment: dict, fee_pct: float) -> float:
    """Compute net unrefunded, unsettled payout eligible for payout queueing.

    For multi-session `series_id` bookings, NEVER uses raw original
    `payments.provider_payout` blindly — sums only completed, unrefunded
    sibling sessions minus prior settlements and wallet settlement debits.
    """
    payment_id = payment["id"]
    booking_id = payment.get("booking_id")
    raw_payout = round(float(payment.get("provider_payout") or 0), 2)

    prior_settlements = 0.0
    try:
        s_rows = (
            supabase.table("settlements")
            .select("amount, status")
            .eq("payment_id", payment_id)
            .in_("status", ["pending", "pending_payout", "processing", "completed"])
            .execute()
        ).data or []
        prior_settlements = round(sum(float(r.get("amount") or 0) for r in s_rows), 2)
    except Exception as se:
        logger.error(f"Could not read prior settlements for payment {payment_id}: {se}")
        return 0.0

    # Check active/completed refunds tied to this payment
    refund_rows = []
    try:
        refund_rows = (
            supabase.table("payment_refunds")
            .select("booking_id, amount, status")
            .eq("payment_id", payment_id)
            .in_("status", ["initiated", "processing", "completed", "manual_pending"])
            .execute()
        ).data or []
    except Exception as re_err:
        logger.error(f"Could not read payment_refunds for payment {payment_id}: {re_err}")
        return 0.0

    refunded_booking_ids = {r.get("booking_id") for r in refund_rows if r.get("booking_id")}
    total_refunded = round(sum(float(r.get("amount") or 0) for r in refund_rows), 2)

    # Check if this payment belongs to a multi-session series
    series_id = None
    if booking_id:
        try:
            b_rows = (
                supabase.table("bookings")
                .select("id, series_id, status")
                .eq("id", booking_id)
                .limit(1)
                .execute()
            ).data or []
            if b_rows:
                series_id = b_rows[0].get("series_id")
        except Exception:
            pass

    if series_id:
        try:
            siblings = (
                supabase.table("bookings")
                .select("id, status, final_amount, total_price")
                .eq("series_id", series_id)
                .execute()
            ).data or []
        except Exception as sib_err:
            logger.error(f"Could not load series {series_id} siblings for payment {payment_id}: {sib_err}")
            return 0.0

        sib_ids = [s["id"] for s in siblings if s.get("id")]
        completed_unrefunded_payout = 0.0
        for sib in siblings:
            if (sib.get("status") or "").lower() != "completed":
                continue
            if sib.get("id") in refunded_booking_ids:
                continue
            gross = float(
                sib.get("final_amount")
                if sib.get("final_amount") is not None
                else (sib.get("total_price") or 0)
            )
            if gross <= 0:
                continue
            fee = round(gross * (fee_pct / 100.0), 2)
            completed_unrefunded_payout += round(gross - fee, 2)

        completed_unrefunded_payout = round(completed_unrefunded_payout, 2)
        if raw_payout > 0:
            completed_unrefunded_payout = min(completed_unrefunded_payout, raw_payout)

        # Also deduct prior wallet settlement debits linked to sibling bookings
        prior_wallet_settlement = 0.0
        if sib_ids:
            try:
                wt_rows = (
                    supabase.table("wallet_transactions")
                    .select("amount")
                    .in_("booking_id", sib_ids)
                    .eq("direction", "debit")
                    .eq("reason", "settlement")
                    .execute()
                ).data or []
                prior_wallet_settlement = round(sum(float(w.get("amount") or 0) for w in wt_rows), 2)
            except Exception as wt_err:
                logger.error(f"Could not load wallet settlement debits for series {series_id}: {wt_err}")
                return 0.0

        net = round(completed_unrefunded_payout - prior_settlements - prior_wallet_settlement, 2)
        return max(0.0, net)

    # Single booking payment: skip if already fully/partially queued or refunded
    if prior_settlements > 0:
        return 0.0
    if booking_id and booking_id in refunded_booking_ids:
        return 0.0

    captured_amount = float(payment.get("amount") or 0)
    if captured_amount > 0 and total_refunded > 0:
        remaining_gross = max(0.0, captured_amount - total_refunded)
        eligible = round(remaining_gross * (1.0 - fee_pct / 100.0), 2)
        return max(0.0, min(eligible, raw_payout)) if raw_payout > 0 else max(0.0, eligible)

    return max(0.0, raw_payout)


@celery_app.task(name="app.workers.tasks.payments.process_pending_settlements", bind=True)
def process_pending_settlements(self):
    """
    Daily 2AM IST: Queue eligible captured real-money payments as `pending_payout`
    settlement rows awaiting verified Razorpay Route / NEFT / IMPS transfer.

    Strictly excludes `test_bypass`, `waived`, and `cash` payments, and NEVER
    debits a provider wallet or marks settlements `completed` without an actual
    payout confirmation.
    """
    if not supabase:
        return {"queued": 0, "settled": 0}

    try:
        # Find all captured (but not yet settled) payments
        try:
            result = (
                supabase.table("payments")
                .select(
                    "id, provider_id, booking_id, amount, provider_payout, status, "
                    "razorpay_order_id, razorpay_payment_id, gateway, payment_method, wallet_credited"
                )
                .eq("status", "captured")
                .execute()
            )
        except Exception:
            result = (
                supabase.table("payments")
                .select(
                    "id, provider_id, booking_id, amount, provider_payout, status, "
                    "razorpay_order_id, razorpay_payment_id, payment_method"
                )
                .eq("status", "captured")
                .execute()
            )

        payments = result.data or []
        queued_count = 0
        skipped_count = 0
        today_iso = datetime.now(timezone.utc).date().isoformat()
        now_iso = datetime.now(timezone.utc).isoformat()

        from app.services.marketplace import PricingService
        from app.services.wallet import WalletService

        fee_pct = PricingService.platform_fee_pct()

        for payment in payments:
            try:
                # Hard guard: unverified/rejected Merchant UPI QR payments (or any
                # non-captured status) must NEVER be queued for provider payout!
                pay_status = str(payment.get("status") or "").strip().lower()
                if pay_status != "captured":
                    skipped_count += 1
                    continue

                if _is_non_settlable_payment(payment):
                    skipped_count += 1
                    continue

                provider_id = payment.get("provider_id")
                if not provider_id:
                    skipped_count += 1
                    continue

                wallet = WalletService.ensure_wallet(provider_id)
                if wallet.get("on_hold"):
                    logger.info(
                        f"Skipping settlement queueing for payment {payment['id']} — wallet on hold for {provider_id}"
                    )
                    skipped_count += 1
                    continue

                eligible_amount = _compute_eligible_payout(payment, fee_pct)
                if eligible_amount <= 0:
                    skipped_count += 1
                    continue

                # Queue honestly as `pending_payout` — NEVER debit wallet or mark completed
                # before an actual Razorpay Route / NEFT / IMPS transfer is confirmed.
                settlement_row = {
                    "provider_id": provider_id,
                    "payment_id": payment["id"],
                    "amount": eligible_amount,
                    "status": "pending_payout",
                    "settlement_date": today_iso,
                    "notes": "Queued automatically; awaiting verified payout transfer confirmation.",
                    "created_at": now_iso,
                    "updated_at": now_iso,
                }
                try:
                    supabase.table("settlements").insert(settlement_row).execute()
                except Exception as ins_err:
                    # Legacy DB before task20 may not yet allow 'pending_payout' — fall back to 'pending', NEVER 'completed'.
                    if "settlements_status_check" in str(ins_err):
                        settlement_row["status"] = "pending"
                        supabase.table("settlements").insert(settlement_row).execute()
                    else:
                        raise

                queued_count += 1
            except Exception as pay_err:
                logger.error(f"Settlement queueing failed for payment {payment.get('id')}: {pay_err}")

        logger.info(f"Queued {queued_count} pending_payout settlements (skipped {skipped_count}/{len(payments)})")
        return {"queued": queued_count, "settled": 0, "skipped": skipped_count, "total": len(payments)}

    except Exception as e:
        logger.error(f"process_pending_settlements failed: {e}")
        raise self.retry(exc=e, countdown=300)  # Retry in 5 minutes


@celery_app.task(name="app.workers.tasks.payments.send_payment_receipt")
def send_payment_receipt(patient_mobile: str, patient_name: str, amount: float, booking_id: str, payment_id: str):
    """
    Async task: Send payment receipt via WhatsApp after successful payment.
    """
    try:
        _run_async(mediassist_client.send_notification(
            channel="whatsapp",
            recipient={"phone": patient_mobile},
            template="payment_receipt",
            template_data={
                "patient_name": patient_name,
                "amount_inr": amount,
                "booking_reference": booking_id,
                "payment_reference": payment_id,
            },
        ))
    except MediAssistError as e:
        logger.error(f"Payment receipt notification failed: {e}")


@celery_app.task(name="app.workers.tasks.payments.check_pending_merchant_qr_sla")
def check_pending_merchant_qr_sla():
    """Periodic SLA escalation sweep for unverified static Merchant UPI QR payments.

    - Warning threshold (default 2h): deduped `merchant_qr_sla_warning` ops alert
      + in-app/email reminder to `accounts` and `admin`.
    - Critical threshold (default 24h): deduped `merchant_qr_sla_breached` ops alert
      + escalation to `accounts` and `admin` + truthful patient reassurance update.
    - NEVER mutates `payments.status`, NEVER auto-approves, NEVER auto-rejects!
    """
    if not supabase:
        return {"checked": 0, "warned": 0, "escalated": 0}

    from app.config import settings as _cfg
    from app.services.notification_engine import NotificationEngine
    from app.services.ops_alerts import OpsAlertService

    warn_hours = float(getattr(_cfg, "MERCHANT_QR_SLA_WARNING_HOURS", 2.0))
    crit_hours = float(getattr(_cfg, "MERCHANT_QR_SLA_CRITICAL_HOURS", 24.0))
    now_utc = datetime.now(timezone.utc)
    now_iso = now_utc.isoformat()

    try:
        try:
            rows = (
                supabase.table("payments")
                .select("*")
                .eq("gateway", "merchant_upi_qr")
                .eq("status", "verification_pending")
                .execute()
            ).data or []
        except Exception as exc:
            if "gateway" in str(exc).lower():
                rows = (
                    supabase.table("payments")
                    .select("*")
                    .eq("payment_method", "merchant_upi_qr")
                    .eq("status", "verification_pending")
                    .execute()
                ).data or []
            else:
                raise
    except Exception as e:
        logger.error(f"check_pending_merchant_qr_sla fetch failed: {e}")
        return {"checked": 0, "warned": 0, "escalated": 0, "error": str(e)}

    if not rows:
        return {"checked": 0, "warned": 0, "escalated": 0}

    try:
        finance_users = (
            supabase.table("users")
            .select("id")
            .in_("role", ["admin", "accounts"])
            .limit(50)
            .execute()
        ).data or []
        finance_ids = [str(u["id"]) for u in finance_users if u.get("id")]
    except Exception:
        finance_ids = []

    def _has_open_alert(pid: str, alert_type: str) -> bool:
        try:
            existing = (
                supabase.table("ops_alerts")
                .select("id")
                .eq("entity_type", "payment")
                .eq("entity_id", pid)
                .eq("alert_type", alert_type)
                .limit(1)
                .execute()
            ).data or []
            return bool(existing)
        except Exception:
            return False

    def _stamp_payment_sla(pid: str, col: str) -> None:
        try:
            supabase.table("payments").update({
                col: now_iso,
                "updated_at": now_iso,
            }).eq("id", pid).execute()
        except Exception:
            # Pre-task25 fallback — ops_alerts dedupe above still prevents spamming.
            pass

    warned = 0
    escalated = 0
    for p in rows:
        pid = str(p.get("id") or "")
        if not pid:
            continue
        submitted_raw = p.get("submitted_at") or p.get("created_at") or ""
        if not submitted_raw:
            continue
        try:
            sub_dt = datetime.fromisoformat(str(submitted_raw).replace("Z", "+00:00"))
            if sub_dt.tzinfo is None:
                sub_dt = sub_dt.replace(tzinfo=timezone.utc)
        except Exception:
            continue

        age_hours = (now_utc - sub_dt).total_seconds() / 3600.0
        booking_id = str(p.get("booking_id") or "")
        utr = str(p.get("utr_number") or "—")
        amount = float(p.get("amount") or 0)
        patient_id = str(p.get("patient_id") or "")
        cancelled_flag = bool(p.get("cancelled_while_pending"))

        if age_hours >= crit_hours:
            already_escalated = bool(p.get("sla_breached_sent_at")) or _has_open_alert(
                pid, "merchant_qr_sla_breached"
            )
            if not already_escalated:
                OpsAlertService.create_alert(
                    alert_type="merchant_qr_sla_breached",
                    entity_type="payment",
                    entity_id=pid,
                    severity="critical",
                    details={
                        "booking_id": booking_id,
                        "utr_number": utr,
                        "amount": amount,
                        "age_hours": round(age_hours, 2),
                        "cancelled_while_pending": cancelled_flag,
                    },
                )
                for fuid in finance_ids:
                    try:
                        _run_async(NotificationEngine.send_multi(
                            user_id=fuid,
                            channels=["in_app", "email"],
                            title="CRITICAL: UPI QR Verification SLA Breached (>24h)",
                            body=(
                                f"UTR {utr} for ₹{amount:.2f} (booking {booking_id[:8]}) has been pending "
                                f"bank verification for {age_hours:.1f} hours. Please reconcile immediately."
                            ),
                            data={
                                "type": "merchant_qr_sla_breached",
                                "payment_id": pid,
                                "booking_id": booking_id,
                                "utr_number": utr,
                                "age_hours": round(age_hours, 2),
                            },
                        ))
                    except Exception as fn_err:
                        logger.warning(f"SLA critical staff notify failed for {pid}: {fn_err}")

                if patient_id and not cancelled_flag:
                    try:
                        _run_async(NotificationEngine.send_multi(
                            user_id=patient_id,
                            channels=["in_app", "email"],
                            title="Payment Verification Still In Progress",
                            body=(
                                f"We are still verifying your UPI payment of ₹{amount:.2f} "
                                f"(UTR: {utr}, booking ref: {booking_id[:8]}) with our bank statement. "
                                "Our accounts team has been alerted to prioritize this check. "
                                "If you need immediate assistance, please contact CallMedex Support."
                            ),
                            data={
                                "type": "payment_verification_delayed",
                                "payment_id": pid,
                                "booking_id": booking_id,
                                "utr_number": utr,
                            },
                        ))
                    except Exception as pn_err:
                        logger.warning(f"SLA critical patient notify failed for {pid}: {pn_err}")

                _stamp_payment_sla(pid, "sla_breached_sent_at")
                escalated += 1

        elif age_hours >= warn_hours:
            already_warned = bool(p.get("sla_warning_sent_at")) or _has_open_alert(
                pid, "merchant_qr_sla_warning"
            )
            if not already_warned:
                OpsAlertService.create_alert(
                    alert_type="merchant_qr_sla_warning",
                    entity_type="payment",
                    entity_id=pid,
                    severity="warning",
                    details={
                        "booking_id": booking_id,
                        "utr_number": utr,
                        "amount": amount,
                        "age_hours": round(age_hours, 2),
                        "cancelled_while_pending": cancelled_flag,
                    },
                )
                for fuid in finance_ids:
                    try:
                        _run_async(NotificationEngine.send_multi(
                            user_id=fuid,
                            channels=["in_app", "email"],
                            title="Reminder: UPI QR Payment Pending Verification",
                            body=(
                                f"UTR {utr} for ₹{amount:.2f} (booking {booking_id[:8]}) has been waiting "
                                f"{age_hours:.1f} hours in the verification queue."
                            ),
                            data={
                                "type": "merchant_qr_sla_warning",
                                "payment_id": pid,
                                "booking_id": booking_id,
                                "utr_number": utr,
                                "age_hours": round(age_hours, 2),
                            },
                        ))
                    except Exception as fn_err:
                        logger.warning(f"SLA warning staff notify failed for {pid}: {fn_err}")

                _stamp_payment_sla(pid, "sla_warning_sent_at")
                warned += 1

    logger.info(
        f"check_pending_merchant_qr_sla checked={len(rows)} warned={warned} escalated={escalated}"
    )
    return {"checked": len(rows), "warned": warned, "escalated": escalated}
