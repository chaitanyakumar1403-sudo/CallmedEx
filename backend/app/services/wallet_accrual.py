"""Unified Platform Wallet Accrual Service — CallMedex.

Single authoritative source of truth for accruing real-money provider payouts
into `provider_wallets` / `wallet_transactions` across ALL provider roles:
  - Doctors, Dentists, Dietitians, Nurses, Physiotherapists
  - Pharmacies (order delivery completion)
  - Diagnostic Organizations / Labs (report publication / completion)

Invariants enforced here:
  1. Phlebotomists stay strictly on `samples.py` (`collection_payout`) — NEVER
     credited via `service_payout` or double-credited at booking completion.
  2. `test_bypass` / `waived` bookings NEVER accrue wallet money (₹0).
  3. `cash_on_visit` / `pay_on_visit` / `cash_collected` / `cash` bookings NEVER
     credit the CallMedex wallet; when cash is collected, the live platform fee
     commission is recorded idempotently in `provider_commission_receivables`.
  4. `verification_pending` / `qr_submitted_unverified` Merchant UPI QR payments
     NEVER credit the withdrawable wallet until Accounts Staff verifies the UTR
     (Phase D then calls `credit_pending_booking_on_payment_verify`).
  5. Only real captured/settled payments (`status in ('captured', 'settled')`)
     credit the wallet, using live `PricingService.platform_fee_pct()` (per
     session share for multi-session `series_id` bookings).
  6. Idempotent per booking via `WalletService.credit(..., reason='service_payout')`
     and DB partial unique index `uq_wallet_tx_booking_service_payout` (`task20`).
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from app.database import supabase

logger = logging.getLogger(__name__)

NON_PAYABLE_MODES = frozenset({"test_bypass", "waived"})
CASH_MODES = frozenset({
    "cash",
    "cash_on_visit",
    "pay_on_visit",
    "cash_pending",
    "cash_collected",
    "cash_on_delivery",
    "cod",
})
REAL_PAID_PAYMENT_STATUSES = frozenset({"captured", "settled"})
TERMINAL_EXCLUDED_SIBLINGS = frozenset({"cancelled", "expired", "slot_rejected"})

ROLE_TO_PROFILE_TABLE: Dict[str, str] = {
    "doctor": "doctors",
    "physiotherapist": "physiotherapists",
    "nurse": "nurses",
    "dietitian": "dietitians",
    "dentist": "dentists",
    "pharmacy": "pharmacies",
    "organization": "organizations",
}

ALL_PROFILE_TABLES: Tuple[str, ...] = (
    "organizations",
    "pharmacies",
    "doctors",
    "physiotherapists",
    "nurses",
    "dietitians",
    "dentists",
)


def _rows(result) -> List[dict]:
    data = getattr(result, "data", None) or []
    return [dict(r) for r in data if isinstance(r, dict)]


def _num(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _live_platform_fee_pct() -> float:
    from app.services.marketplace import PricingService
    return float(PricingService.platform_fee_pct())


def is_test_or_waived_payment(
    payment_row: Optional[dict],
    booking_row: Optional[dict] = None,
) -> bool:
    """Return True if payment or booking represents a ₹0 test_bypass or waived booking."""
    if booking_row:
        b_ps = str(booking_row.get("payment_status") or "").strip().lower()
        b_pm = str(booking_row.get("payment_method") or "").strip().lower()
        if b_ps in NON_PAYABLE_MODES or b_pm in NON_PAYABLE_MODES:
            return True
    if payment_row:
        gw = str(payment_row.get("gateway") or "").strip().lower()
        pm = str(payment_row.get("payment_method") or "").strip().lower()
        rz_oid = str(payment_row.get("razorpay_order_id") or "").strip().lower()
        rz_pid = str(payment_row.get("razorpay_payment_id") or "").strip().lower()
        if gw in NON_PAYABLE_MODES or pm in NON_PAYABLE_MODES:
            return True
        if rz_oid.startswith("test_bypass_") or rz_pid.startswith("pay_test_"):
            return True
    return False


def is_cash_payment(
    payment_row: Optional[dict],
    booking_row: Optional[dict] = None,
) -> bool:
    """Return True if payment or booking represents doorstep cash / COD."""
    if booking_row:
        b_ps = str(booking_row.get("payment_status") or "").strip().lower()
        b_pm = str(booking_row.get("payment_method") or "").strip().lower()
        if b_ps in CASH_MODES or b_pm in CASH_MODES:
            return True
    if payment_row:
        gw = str(payment_row.get("gateway") or "").strip().lower()
        pm = str(payment_row.get("payment_method") or "").strip().lower()
        if gw in CASH_MODES or pm in CASH_MODES:
            return True
    return False


def resolve_payee_user_id(
    raw_id: Optional[str],
    provider_type: Optional[str] = None,
) -> Optional[str]:
    """Resolve a `users.id` OR profile table `id` -> authoritative `users.id`.

    Checks `users`, then the hinted profile table (if any), then all remaining
    provider profile tables (`organizations`, `pharmacies`, `doctors`,
    `physiotherapists`, `nurses`, `dietitians`, `dentists`).
    """
    if not supabase or not raw_id:
        return None

    candidate = str(raw_id).strip()
    if not candidate:
        return None

    try:
        u_rows = _rows(
            supabase.table("users")
            .select("id")
            .eq("id", candidate)
            .limit(1)
            .execute()
        )
        if u_rows and u_rows[0].get("id"):
            return str(u_rows[0]["id"])
    except Exception as exc:
        logger.debug(f"resolve_payee_user_id users lookup failed for {candidate}: {exc}")

    ordered_tables: List[str] = []
    hint = ROLE_TO_PROFILE_TABLE.get((provider_type or "").strip().lower())
    if hint:
        ordered_tables.append(hint)
    for tbl in ALL_PROFILE_TABLES:
        if tbl not in ordered_tables:
            ordered_tables.append(tbl)

    for tbl in ordered_tables:
        try:
            p_rows = _rows(
                supabase.table(tbl)
                .select("user_id")
                .eq("id", candidate)
                .limit(1)
                .execute()
            )
            if p_rows and p_rows[0].get("user_id"):
                return str(p_rows[0]["user_id"])
        except Exception:
            continue

    return None


def _get_user_role(user_id: Optional[str]) -> str:
    if not supabase or not user_id:
        return ""
    try:
        rows = _rows(
            supabase.table("users")
            .select("role")
            .eq("id", user_id)
            .limit(1)
            .execute()
        )
        return str(rows[0].get("role") or "").strip().lower() if rows else ""
    except Exception:
        return ""


def _resolve_lab_org_user_id(booking: dict, sample: Optional[dict] = None) -> Optional[str]:
    """Resolve the receiving Diagnostic Organization's `users.id` (never a phlebotomist)."""
    candidates: List[Tuple[Optional[str], Optional[str]]] = []
    if sample and sample.get("destination_org_user_id"):
        candidates.append((sample.get("destination_org_user_id"), "organization"))
    if booking.get("provider_id"):
        candidates.append((booking.get("provider_id"), "organization"))

    for raw_id, hint in candidates:
        resolved = resolve_payee_user_id(raw_id, provider_type=hint)
        if resolved and _get_user_role(resolved) != "phlebotomist":
            return resolved

    # Fallback: dispatch_engine.update_status may overwrite bookings.provider_id
    # with the phlebotomist's user_id during home_collection, so always inspect
    # samples.destination_org_user_id when earlier candidates were absent or phlebo.
    if supabase and booking.get("id"):
        try:
            s_rows = _rows(
                supabase.table("samples")
                .select("destination_org_user_id")
                .eq("booking_id", booking["id"])
                .limit(10)
                .execute()
            )
            for s in s_rows:
                raw_dest = s.get("destination_org_user_id")
                if not raw_dest:
                    continue
                resolved = resolve_payee_user_id(raw_dest, provider_type="organization")
                if resolved and _get_user_role(resolved) != "phlebotomist":
                    return resolved
        except Exception:
            pass

    return None


def _pick_authoritative_payment(rows: List[dict]) -> Optional[dict]:
    """Select the single most authoritative payment row from candidate rows.

    Priority:
      1. Real-money captured/settled row (newest)
      2. Pending bank verification (`verification_pending`, newest)
      3. Captured test_bypass/waived row (so callers explicitly skip ₹0 tests)
      4. Newest remaining row (e.g. rejected/failed/created)
    """
    if not rows:
        return None
    sorted_rows = sorted(
        rows,
        key=lambda r: str(r.get("created_at") or ""),
        reverse=True,
    )
    for r in sorted_rows:
        st = str(r.get("status") or "").strip().lower()
        if st in REAL_PAID_PAYMENT_STATUSES and not is_test_or_waived_payment(r) and not is_cash_payment(r):
            return r
    for r in sorted_rows:
        if str(r.get("status") or "").strip().lower() == "verification_pending":
            return r
    for r in sorted_rows:
        st = str(r.get("status") or "").strip().lower()
        if st in REAL_PAID_PAYMENT_STATUSES:
            return r
    return sorted_rows[0]


def find_authoritative_payment_for_booking(booking: dict) -> Optional[dict]:
    """Locate authoritative `payments` row directly or via `series_id` siblings."""
    if not supabase:
        return None
    booking_id = booking.get("id")
    direct_rows: List[dict] = []
    if booking_id:
        try:
            direct_rows = _rows(
                supabase.table("payments")
                .select("*")
                .eq("booking_id", booking_id)
                .order("created_at", desc=True)
                .execute()
            )
        except Exception as exc:
            logger.warning(f"Payment lookup failed for booking {booking_id}: {exc}")

    chosen_direct = _pick_authoritative_payment(direct_rows)
    if chosen_direct and (
        str(chosen_direct.get("status") or "").strip().lower() in REAL_PAID_PAYMENT_STATUSES
        or str(chosen_direct.get("status") or "").strip().lower() == "verification_pending"
    ):
        return chosen_direct

    series_id = booking.get("series_id")
    if series_id:
        try:
            sibs = _rows(
                supabase.table("bookings")
                .select("id")
                .eq("series_id", series_id)
                .execute()
            )
            sib_ids = [s["id"] for s in sibs if s.get("id")]
            if sib_ids:
                series_rows = _rows(
                    supabase.table("payments")
                    .select("*")
                    .in_("booking_id", sib_ids)
                    .order("created_at", desc=True)
                    .execute()
                )
                all_rows = direct_rows + series_rows
                return _pick_authoritative_payment(all_rows)
        except Exception as exc:
            logger.warning(f"Series payment lookup failed for series {series_id}: {exc}")

    return chosen_direct


def _compute_booking_session_gross(booking: dict, payment: Optional[dict]) -> float:
    """Compute gross INR for a single booking (or single session in a series)."""
    b_gross = round(_num(
        booking.get("final_amount")
        if booking.get("final_amount") is not None
        else booking.get("total_price")
    ), 2)

    if booking.get("series_id"):
        if b_gross > 0:
            return b_gross
        # Fallback: divide series payment evenly across active sibling sessions
        if payment and _num(payment.get("amount")) > 0 and supabase:
            try:
                sibs = _rows(
                    supabase.table("bookings")
                    .select("id, status")
                    .eq("series_id", booking["series_id"])
                    .not_.in_("status", list(TERMINAL_EXCLUDED_SIBLINGS))
                    .execute()
                )
                count = max(1, len(sibs))
                return round(_num(payment.get("amount")) / count, 2)
            except Exception:
                pass
        return b_gross

    # Single booking: prefer authoritative captured/pending payment row amount
    if payment and _num(payment.get("amount")) > 0:
        return round(_num(payment["amount"]), 2)
    return b_gross


def _record_cash_commission_receivable(
    provider_user_id: str,
    booking_id: str,
    gross_amount: float,
    fee_pct: float,
    commission_amount: float,
    notes: str,
) -> bool:
    """Idempotently record cash_on_visit platform commission in `provider_commission_receivables`."""
    if not supabase or gross_amount <= 0 or commission_amount <= 0:
        return False
    now_iso = datetime.now(timezone.utc).isoformat()
    try:
        existing = _rows(
            supabase.table("provider_commission_receivables")
            .select("id")
            .eq("booking_id", booking_id)
            .limit(1)
            .execute()
        )
        if existing:
            return True
        supabase.table("provider_commission_receivables").insert({
            "id": str(uuid.uuid4()),
            "provider_user_id": provider_user_id,
            "booking_id": booking_id,
            "gross_amount": round(gross_amount, 2),
            "commission_pct": round(fee_pct, 2),
            "commission_amount": round(commission_amount, 2),
            "status": "pending",
            "notes": notes,
            "created_at": now_iso,
            "updated_at": now_iso,
        }).execute()
        return True
    except Exception as exc:
        if "23505" in str(exc) or "duplicate key" in str(exc).lower():
            return True
        logger.warning(f"Could not insert provider_commission_receivables for {booking_id}: {exc}")
        return False


def _mark_payment_wallet_credited(
    payment: dict,
    booking: dict,
    tx_id: Optional[str],
    now_iso: str,
) -> None:
    """Set `wallet_credited` / `wallet_tx_id` on the payment row safely."""
    if not supabase or not payment or not payment.get("id"):
        return
    mark_credited = True
    if booking.get("series_id"):
        try:
            sibs = _rows(
                supabase.table("bookings")
                .select("id, status")
                .eq("series_id", booking["series_id"])
                .not_.in_("status", list(TERMINAL_EXCLUDED_SIBLINGS))
                .execute()
            )
            mark_credited = bool(sibs) and all(
                str(s.get("status") or "").strip().lower() == "completed"
                for s in sibs
            )
        except Exception:
            mark_credited = False

    upd: Dict[str, Any] = {"updated_at": now_iso}
    if mark_credited:
        upd["wallet_credited"] = True
    if tx_id:
        upd["wallet_tx_id"] = tx_id

    for _ in range(3):
        try:
            supabase.table("payments").update(upd).eq("id", payment["id"]).execute()
            break
        except Exception as pe:
            msg = str(pe)
            removed = False
            for opt in ("wallet_credited", "wallet_tx_id"):
                if opt in msg and opt in upd:
                    upd.pop(opt, None)
                    removed = True
            if not removed:
                logger.debug(f"Could not update wallet_credited on payment {payment.get('id')}: {pe}")
                break


def accrue_booking_completion(
    booking_id: str,
    *,
    actor_id: Optional[str] = None,
    cash_collected: Optional[bool] = None,
    override_payee_user_id: Optional[str] = None,
    reason_label: Optional[str] = None,
    allow_org_for_home_collection: bool = False,
) -> Dict[str, Any]:
    """Idempotently accrue provider wallet payout (or cash receivable) for a completed booking."""
    if not supabase or not booking_id:
        return {
            "success": False,
            "skipped": True,
            "wallet_credited": False,
            "reason": "database_unavailable_or_missing_booking_id",
        }

    try:
        b_rows = _rows(
            supabase.table("bookings")
            .select("*")
            .eq("id", booking_id)
            .limit(1)
            .execute()
        )
    except Exception as exc:
        logger.error(f"accrue_booking_completion failed to load booking {booking_id}: {exc}")
        return {
            "success": False,
            "skipped": True,
            "wallet_credited": False,
            "reason": "booking_lookup_failed",
            "error": str(exc),
        }

    if not b_rows:
        return {
            "success": False,
            "skipped": True,
            "wallet_credited": False,
            "reason": "booking_not_found",
        }

    booking = b_rows[0]
    svc_type = str(booking.get("service_type") or "").strip().lower()
    prov_type = str(booking.get("provider_type") or "").strip().lower()

    # Never credit phlebotomists via service_payout — samples.py owns tube collection_payout!
    if svc_type == "home_collection" and not allow_org_for_home_collection:
        return {
            "success": True,
            "skipped": True,
            "wallet_credited": False,
            "mode": "home_collection_deferred_to_lab_report",
            "reason": "phlebotomist_uses_collection_payout",
        }
    if prov_type == "phlebotomist" and not override_payee_user_id:
        return {
            "success": True,
            "skipped": True,
            "wallet_credited": False,
            "mode": "phlebotomist_collection_payout",
            "reason": "phlebotomist_uses_collection_payout",
        }

    if override_payee_user_id:
        payee_uid = resolve_payee_user_id(override_payee_user_id, provider_type="organization")
    else:
        payee_uid = resolve_payee_user_id(booking.get("provider_id"), provider_type=prov_type)

    if not payee_uid:
        return {
            "success": True,
            "skipped": True,
            "wallet_credited": False,
            "mode": "payee_unresolved",
            "reason": "payee_unresolved",
        }

    if _get_user_role(payee_uid) == "phlebotomist":
        return {
            "success": True,
            "skipped": True,
            "wallet_credited": False,
            "mode": "phlebotomist_collection_payout",
            "reason": "phlebotomist_uses_collection_payout",
        }

    payment = find_authoritative_payment_for_booking(booking)
    fee_pct = _live_platform_fee_pct()
    gross_amount = _compute_booking_session_gross(booking, payment)
    platform_fee = round(gross_amount * (fee_pct / 100.0), 2)
    provider_share = round(gross_amount - platform_fee, 2)
    pay_status = str(booking.get("payment_status") or "").strip().lower()
    pay_method = str(booking.get("payment_method") or "").strip().lower()
    payment_state = str((payment or {}).get("status") or "").strip().lower()

    # 1. Test / waived bookings -> NEVER accrue wallet money!
    if is_test_or_waived_payment(payment, booking):
        return {
            "success": True,
            "skipped": True,
            "wallet_credited": False,
            "mode": pay_status if pay_status in NON_PAYABLE_MODES else str((payment or {}).get("gateway") or "test_bypass"),
            "reason": "test_or_waived_booking",
            "gross_amount": 0.0,
            "platform_fee_pct": round(fee_pct, 2),
            "platform_fee_amount": 0.0,
            "provider_share_amount": 0.0,
        }

    # 2. Cash / pay_on_visit -> NEVER credit wallet; log commission receivable when collected
    if is_cash_payment(payment, booking):
        is_collected = (
            cash_collected is True
            or (cash_collected is None and pay_status == "cash_collected")
        )
        receivable_recorded = False
        if is_collected and gross_amount > 0:
            receivable_recorded = _record_cash_commission_receivable(
                provider_user_id=payee_uid,
                booking_id=booking_id,
                gross_amount=gross_amount,
                fee_pct=fee_pct,
                commission_amount=platform_fee,
                notes=(
                    f"Cash on visit commission receivable "
                    f"({round(fee_pct, 2)}% of ₹{gross_amount:.2f})"
                ),
            )
        return {
            "success": True,
            "wallet_credited": False,
            "mode": "cash_on_visit",
            "cash_collection_status": "cash_collected" if is_collected else (pay_status or "pay_on_visit"),
            "gross_amount": gross_amount,
            "platform_fee_pct": round(fee_pct, 2),
            "platform_commission_receivable": platform_fee,
            "receivable_recorded": receivable_recorded,
            "provider_retained_cash": gross_amount if is_collected else 0.0,
            "provider_share_net": provider_share,
            "payee_user_id": payee_uid,
        }

    # 3. Merchant UPI QR awaiting bank verification -> pending_verification only!
    if pay_status == "qr_submitted_unverified" or payment_state == "verification_pending":
        return {
            "success": True,
            "pending_verification": True,
            "wallet_credited": False,
            "mode": "pending_bank_verification",
            "status": "pending_bank_verification",
            "reason": "merchant_qr_utr_pending_bank_verification",
            "gross_amount": gross_amount,
            "platform_fee_pct": round(fee_pct, 2),
            "platform_fee_amount": platform_fee,
            "provider_share_amount": provider_share,
            "payee_user_id": payee_uid,
        }

    # 4. Real verified money captured / settled -> idempotent WalletService.credit!
    if payment and payment_state in REAL_PAID_PAYMENT_STATUSES and provider_share > 0:
        from app.services.wallet import WalletService

        label = reason_label or (svc_type.replace("_", " ").title() if svc_type else "Service")
        wallet_res = WalletService.credit(
            provider_user_id=payee_uid,
            amount=provider_share,
            reason="service_payout",
            booking_id=booking_id,
            notes=f"{label} payout ({round(100 - fee_pct, 2)}% of ₹{gross_amount:.2f})",
            created_by=actor_id,
        )
        now_iso = datetime.now(timezone.utc).isoformat()
        if wallet_res.get("success"):
            _mark_payment_wallet_credited(
                payment=payment,
                booking=booking,
                tx_id=wallet_res.get("transaction_id"),
                now_iso=now_iso,
            )

        return {
            "success": bool(wallet_res.get("success")),
            "wallet_credited": bool(wallet_res.get("success") and not wallet_res.get("skipped")),
            "duplicate": bool(wallet_res.get("duplicate")),
            "mode": "wallet_credit",
            "transaction_id": wallet_res.get("transaction_id"),
            "gross_amount": gross_amount,
            "platform_fee_pct": round(fee_pct, 2),
            "platform_fee_amount": platform_fee,
            "provider_share_amount": provider_share,
            "balance": wallet_res.get("balance"),
            "payee_user_id": payee_uid,
            "error": None if wallet_res.get("success") else wallet_res.get("message"),
        }

    # 5. No verified real payment on record (unpaid / created / rejected / failed / refunded)
    return {
        "success": True,
        "skipped": True,
        "wallet_credited": False,
        "mode": pay_status or payment_state or "unpaid",
        "reason": f"no_real_funds_captured:{payment_state or pay_status or 'none'}",
        "gross_amount": gross_amount,
        "platform_fee_pct": round(fee_pct, 2),
        "provider_share_amount": 0.0,
        "payee_user_id": payee_uid,
    }


def accrue_lab_booking_completion(
    booking_id: Optional[str],
    *,
    sample: Optional[dict] = None,
    actor_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Credit the receiving Diagnostic Organization ONCE when a lab booking's reports finish.

    Never double-credits the phlebotomist (`samples.py` owns tube `collection_payout`).
    """
    if not supabase or not booking_id:
        return {
            "success": True,
            "skipped": True,
            "wallet_credited": False,
            "reason": "missing_booking_id",
        }

    try:
        b_rows = _rows(
            supabase.table("bookings")
            .select("*")
            .eq("id", booking_id)
            .limit(1)
            .execute()
        )
    except Exception as exc:
        logger.warning(f"accrue_lab_booking_completion booking lookup failed for {booking_id}: {exc}")
        return {"success": False, "skipped": True, "wallet_credited": False, "error": str(exc)}

    if not b_rows:
        return {"success": True, "skipped": True, "wallet_credited": False, "reason": "booking_not_found"}

    booking = b_rows[0]
    org_uid = _resolve_lab_org_user_id(booking, sample=sample)
    if not org_uid:
        return {
            "success": True,
            "skipped": True,
            "wallet_credited": False,
            "reason": "diagnostic_org_unresolved",
        }

    # If the booking has multiple non-rejected tubes, wait until all are report_ready/delivered/completed.
    try:
        sib_samples = _rows(
            supabase.table("samples")
            .select("id, status")
            .eq("booking_id", booking_id)
            .execute()
        )
        active_samples = [
            s for s in sib_samples
            if str(s.get("status") or "").strip().lower() != "rejected"
        ]
        if active_samples:
            done_states = {"report_ready", "delivered", "completed"}
            if not all(str(s.get("status") or "").strip().lower() in done_states for s in active_samples):
                return {
                    "success": True,
                    "skipped": True,
                    "wallet_credited": False,
                    "reason": "remaining_samples_pending_report",
                }
    except Exception as exc:
        logger.debug(f"Could not check sibling samples for booking {booking_id}: {exc}")

    return accrue_booking_completion(
        booking_id,
        actor_id=actor_id,
        override_payee_user_id=org_uid,
        reason_label="Diagnostic Lab",
        allow_org_for_home_collection=True,
    )


def accrue_pharmacy_order_completion(
    order_id: str,
    *,
    actor_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Idempotently credit a Pharmacy's `users.id` wallet when an order reaches `delivered`."""
    if not supabase or not order_id:
        return {
            "success": False,
            "skipped": True,
            "wallet_credited": False,
            "reason": "database_unavailable_or_missing_order_id",
        }

    try:
        rows = _rows(
            supabase.table("pharmacy_orders")
            .select("*")
            .eq("id", order_id)
            .limit(1)
            .execute()
        )
    except Exception as exc:
        logger.error(f"accrue_pharmacy_order_completion failed to load order {order_id}: {exc}")
        return {"success": False, "skipped": True, "wallet_credited": False, "error": str(exc)}

    if not rows:
        return {"success": False, "skipped": True, "wallet_credited": False, "reason": "order_not_found"}

    order = rows[0]
    pharmacy_uid = resolve_payee_user_id(order.get("pharmacy_id"), provider_type="pharmacy")
    if not pharmacy_uid:
        return {
            "success": True,
            "skipped": True,
            "wallet_credited": False,
            "reason": "pharmacy_payee_unresolved",
        }

    linked_booking_id = order.get("booking_id")
    payment: Optional[dict] = None
    if linked_booking_id:
        try:
            p_rows = _rows(
                supabase.table("payments")
                .select("*")
                .eq("booking_id", linked_booking_id)
                .order("created_at", desc=True)
                .execute()
            )
            payment = _pick_authoritative_payment(p_rows)
        except Exception:
            payment = None

    # Fallback: check if a payment row stores the pharmacy order ID in booking_id
    if not payment:
        try:
            p_rows = _rows(
                supabase.table("payments")
                .select("*")
                .eq("booking_id", order_id)
                .order("created_at", desc=True)
                .execute()
            )
            payment = _pick_authoritative_payment(p_rows)
        except Exception:
            payment = None

    # Fallback: payment_id column on pharmacy_orders (if present in DB schema)
    if not payment and order.get("payment_id"):
        try:
            p_rows = _rows(
                supabase.table("payments")
                .select("*")
                .eq("id", order["payment_id"])
                .limit(1)
                .execute()
            )
            payment = p_rows[0] if p_rows else None
        except Exception:
            payment = None

    fee_pct = _live_platform_fee_pct()
    order_gross = round(_num(
        (payment or {}).get("amount")
        or order.get("total_cost")
        or order.get("total_amount")
        or 0
    ), 2)
    platform_fee = round(order_gross * (fee_pct / 100.0), 2)
    provider_share = round(order_gross - platform_fee, 2)

    o_ps = str(order.get("payment_status") or "").strip().lower()
    o_pm = str(order.get("payment_method") or "").strip().lower()
    pay_state = str((payment or {}).get("status") or "").strip().lower()

    if is_test_or_waived_payment(payment, order) or o_ps in NON_PAYABLE_MODES or o_pm in NON_PAYABLE_MODES:
        return {
            "success": True,
            "skipped": True,
            "wallet_credited": False,
            "mode": o_ps or "test_bypass",
            "reason": "test_or_waived_order",
            "gross_amount": 0.0,
            "provider_share_amount": 0.0,
        }

    if is_cash_payment(payment, order) or o_ps in CASH_MODES or o_pm in CASH_MODES:
        receivable_recorded = False
        if linked_booking_id and order_gross > 0:
            receivable_recorded = _record_cash_commission_receivable(
                provider_user_id=pharmacy_uid,
                booking_id=linked_booking_id,
                gross_amount=order_gross,
                fee_pct=fee_pct,
                commission_amount=platform_fee,
                notes=f"Pharmacy COD commission receivable ({round(fee_pct, 2)}% of ₹{order_gross:.2f}) [pharmacy_order:{order_id}]",
            )
        return {
            "success": True,
            "wallet_credited": False,
            "mode": "cash_on_delivery",
            "gross_amount": order_gross,
            "platform_fee_pct": round(fee_pct, 2),
            "platform_commission_receivable": platform_fee,
            "receivable_recorded": receivable_recorded,
            "payee_user_id": pharmacy_uid,
        }

    if o_ps == "qr_submitted_unverified" or pay_state == "verification_pending":
        return {
            "success": True,
            "pending_verification": True,
            "wallet_credited": False,
            "mode": "pending_bank_verification",
            "status": "pending_bank_verification",
            "reason": "merchant_qr_utr_pending_bank_verification",
            "gross_amount": order_gross,
            "platform_fee_pct": round(fee_pct, 2),
            "platform_fee_amount": platform_fee,
            "provider_share_amount": provider_share,
            "payee_user_id": pharmacy_uid,
        }

    is_paid = bool(
        (payment and pay_state in REAL_PAID_PAYMENT_STATUSES)
        or (not payment and o_ps == "paid")
    )
    if not is_paid or provider_share <= 0:
        return {
            "success": True,
            "skipped": True,
            "wallet_credited": False,
            "mode": o_ps or pay_state or "unpaid",
            "reason": f"no_real_funds_captured:{pay_state or o_ps or 'none'}",
            "gross_amount": order_gross,
            "provider_share_amount": 0.0,
            "payee_user_id": pharmacy_uid,
        }

    # Deterministic idempotency guard for standalone pharmacy_orders (no bookings FK row)
    order_tag = f"[pharmacy_order:{order_id}]"
    try:
        existing_txs = _rows(
            supabase.table("wallet_transactions")
            .select("id, amount, notes")
            .eq("provider_user_id", pharmacy_uid)
            .eq("direction", "credit")
            .eq("reason", "service_payout")
            .execute()
        )
        for ex in existing_txs:
            if order_tag in str(ex.get("notes") or ""):
                return {
                    "success": True,
                    "wallet_credited": True,
                    "duplicate": True,
                    "mode": "wallet_credit",
                    "transaction_id": ex.get("id"),
                    "gross_amount": order_gross,
                    "platform_fee_pct": round(fee_pct, 2),
                    "platform_fee_amount": platform_fee,
                    "provider_share_amount": _num(ex.get("amount")),
                    "payee_user_id": pharmacy_uid,
                }
    except Exception as exc:
        logger.warning(f"Pharmacy order idempotency pre-check failed for {order_id}: {exc}")

    from app.services.wallet import WalletService

    wallet_res = WalletService.credit(
        provider_user_id=pharmacy_uid,
        amount=provider_share,
        reason="service_payout",
        booking_id=linked_booking_id or None,
        notes=f"Pharmacy order payout ({round(100 - fee_pct, 2)}% of ₹{order_gross:.2f}) {order_tag}",
        created_by=actor_id,
    )

    if payment and wallet_res.get("success"):
        _mark_payment_wallet_credited(
            payment=payment,
            booking={"id": linked_booking_id},
            tx_id=wallet_res.get("transaction_id"),
            now_iso=datetime.now(timezone.utc).isoformat(),
        )

    return {
        "success": bool(wallet_res.get("success")),
        "wallet_credited": bool(wallet_res.get("success") and not wallet_res.get("skipped")),
        "duplicate": bool(wallet_res.get("duplicate")),
        "mode": "wallet_credit",
        "transaction_id": wallet_res.get("transaction_id"),
        "gross_amount": order_gross,
        "platform_fee_pct": round(fee_pct, 2),
        "platform_fee_amount": platform_fee,
        "provider_share_amount": provider_share,
        "balance": wallet_res.get("balance"),
        "payee_user_id": pharmacy_uid,
        "error": None if wallet_res.get("success") else wallet_res.get("message"),
    }


def credit_pending_booking_on_payment_verify(
    payment_row: dict,
    *,
    actor_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Called by Phase D when Accounts Staff verifies a `merchant_upi_qr` UTR.

    Credits provider wallet ONLY for bookings/sessions already in `completed`
    status. Bookings still in progress/confirmed are deferred so completion
    credits the wallet naturally (zero double-credit).
    """
    if not supabase or not isinstance(payment_row, dict):
        return {
            "success": False,
            "credited_bookings": [],
            "deferred_bookings": [],
            "total_credited": 0.0,
            "errors": ["invalid_payment_row_or_db_unavailable"],
        }

    pay_status = str(payment_row.get("status") or "").strip().lower()
    if pay_status not in REAL_PAID_PAYMENT_STATUSES:
        return {
            "success": True,
            "skipped": True,
            "reason": f"payment_not_captured:{pay_status}",
            "credited_bookings": [],
            "deferred_bookings": [],
            "total_credited": 0.0,
            "errors": [],
        }

    if is_test_or_waived_payment(payment_row) or is_cash_payment(payment_row):
        return {
            "success": True,
            "skipped": True,
            "reason": "non_payable_payment_mode",
            "credited_bookings": [],
            "deferred_bookings": [],
            "total_credited": 0.0,
            "errors": [],
        }

    primary_booking_id = payment_row.get("booking_id")
    if not primary_booking_id:
        return {
            "success": True,
            "skipped": True,
            "reason": "no_booking_linked",
            "credited_bookings": [],
            "deferred_bookings": [],
            "total_credited": 0.0,
            "errors": [],
        }

    try:
        primary_rows = _rows(
            supabase.table("bookings")
            .select("id, status, series_id, service_type")
            .eq("id", primary_booking_id)
            .limit(1)
            .execute()
        )
    except Exception as exc:
        logger.error(f"credit_pending_booking_on_payment_verify booking load failed: {exc}")
        return {
            "success": False,
            "credited_bookings": [],
            "deferred_bookings": [],
            "total_credited": 0.0,
            "errors": [str(exc)],
        }

    if not primary_rows:
        return {
            "success": True,
            "skipped": True,
            "reason": "booking_not_found",
            "credited_bookings": [],
            "deferred_bookings": [],
            "total_credited": 0.0,
            "errors": [],
        }

    target_bookings = list(primary_rows)
    series_id = primary_rows[0].get("series_id")
    if series_id:
        try:
            sibs = _rows(
                supabase.table("bookings")
                .select("id, status, series_id, service_type")
                .eq("series_id", series_id)
                .not_.in_("status", list(TERMINAL_EXCLUDED_SIBLINGS))
                .execute()
            )
            if sibs:
                seen_ids = set()
                deduped = []
                for s in sibs:
                    sid = s.get("id")
                    if sid and sid not in seen_ids:
                        seen_ids.add(sid)
                        deduped.append(s)
                target_bookings = deduped
        except Exception as exc:
            logger.warning(f"Series lookup failed during payment verify credit for {series_id}: {exc}")

    credited: List[dict] = []
    deferred: List[str] = []
    errors: List[str] = []
    total_credited = 0.0

    for b in target_bookings:
        bid = b.get("id")
        b_status = str(b.get("status") or "").strip().lower()
        if not bid:
            continue
        if b_status != "completed":
            deferred.append(bid)
            continue

        is_lab = str(b.get("service_type") or "").strip().lower() == "home_collection"
        if is_lab:
            res = accrue_lab_booking_completion(bid, actor_id=actor_id)
        else:
            res = accrue_booking_completion(bid, actor_id=actor_id)

        if res.get("wallet_credited") and not res.get("duplicate"):
            amt = round(_num(res.get("provider_share_amount")), 2)
            total_credited = round(total_credited + amt, 2)
            credited.append({
                "booking_id": bid,
                "payee_user_id": res.get("payee_user_id"),
                "amount": amt,
                "transaction_id": res.get("transaction_id"),
            })
        elif res.get("duplicate"):
            credited.append({
                "booking_id": bid,
                "payee_user_id": res.get("payee_user_id"),
                "amount": round(_num(res.get("provider_share_amount")), 2),
                "duplicate": True,
                "transaction_id": res.get("transaction_id"),
            })
        elif not res.get("success"):
            errors.append(f"{bid}: {res.get('error') or res.get('reason')}")

    return {
        "success": len(errors) == 0,
        "credited_bookings": credited,
        "deferred_bookings": deferred,
        "total_credited": total_credited,
        "errors": errors,
    }
