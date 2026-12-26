"""
Finance / Accounts & Universal Provider Settlements Router — Phase D.

Strictly scoped to `role in ("admin", "accounts")`.
Clinic/organization front-desk `staff`, `supervisor`, `doctor`, `patient`, and
every other role receive HTTP 403 on ALL endpoints here.

Security & Accounting Invariants:
  - NO admin user deletion, NO payment gateway / testing bypass toggles, NO
    clinical medical record mutations.
  - Every mutation is written to `audit_log` with actor ID, old/new state, and
    timestamp (never logs raw bank account numbers).
  - Concurrent double-approve / double-reject of a UTR is blocked by optimistic
    DB locks (`.eq("status", "verification_pending")`).
  - `test_bypass` / `waived` rows are excluded from platform financial KPIs.
  - Bank account numbers are masked on list/summary endpoints; `?reveal=true`
    decrypts strictly when PAYOUT_ENCRYPTION_KEY is configured and logs an
    explicit audit event.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.database import supabase
from app.middleware.auth import get_current_user
from app.services.audit import AuditActions, AuditService
from app.services.payout_accounts import (
    PayoutAccountError,
    PayoutEncryptionUnavailableError,
    get_payout_account_raw,
    mask_phone,
    sanitize_payout_row,
)
from app.services.wallet import WalletLedgerError, WalletService, _fetch_all_rows
from app.services.wallet_accrual import (
    TERMINAL_EXCLUDED_SIBLINGS,
    credit_pending_booking_on_payment_verify,
    is_cash_payment,
    is_test_or_waived_payment,
)
from app.utils.db_helpers import _rows
from app.utils.personas import is_test_persona

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/finance", tags=["Finance & Settlements"])

PROVIDER_ROLES: tuple[str, ...] = (
    "doctor",
    "physiotherapist",
    "nurse",
    "phlebotomist",
    "dietitian",
    "dentist",
    "pharmacy",
    "organization",
)

QUEUED_SETTLEMENT_STATUSES = ("pending", "pending_payout", "processing")
_PAYMENT_PROOFS_BUCKET = "payment-proofs"


def check_finance_access(current_user: dict) -> dict:
    """Allow ONLY Platform Admin (`admin`) or dedicated Finance Staff (`accounts`).

    Clinic front-desk `staff`, `supervisor`, and all clinical/patient roles are
    strictly denied with HTTP 403.
    """
    role = (current_user.get("role") or "").strip().lower()
    if role not in ("admin", "accounts"):
        raise HTTPException(
            status_code=403,
            detail="Finance / Accounts access required. Clinic staff and non-finance roles are not permitted.",
        )
    return current_user


def _num(val: Any) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return 0.0


def _fee_pct() -> float:
    try:
        from app.services.marketplace import PricingService
        return round(float(PricingService.platform_fee_pct()), 2)
    except Exception:
        return 20.0


def _is_missing_table_or_col(exc: Exception) -> bool:
    msg = str(exc).lower()
    return (
        "pgrst204" in msg
        or "pgrst205" in msg
        or "42p01" in msg
        or "42703" in msg
        or "could not find the table" in msg
        or "does not exist" in msg
    )


def _fetch_users_map(user_ids: List[str]) -> Dict[str, dict]:
    clean_ids = sorted({str(uid) for uid in user_ids if uid})
    if not supabase or not clean_ids:
        return {}
    out: Dict[str, dict] = {}
    for i in range(0, len(clean_ids), 200):
        chunk = clean_ids[i : i + 200]
        try:
            rows = _rows(
                supabase.table("users")
                .select("id, full_name, email, mobile, role, city, registrant_role, owner_email, is_active")
                .in_("id", chunk)
                .execute()
            )
            for r in rows:
                if r.get("id"):
                    out[str(r["id"])] = r
        except Exception as exc:
            logger.error(f"Finance user batch lookup failed: {exc}")
            raise HTTPException(status_code=503, detail="Unable to load user metadata right now.") from exc
    return out


def _fetch_bookings_map(booking_ids: List[str]) -> Dict[str, dict]:
    clean_ids = sorted({str(bid) for bid in booking_ids if bid})
    if not supabase or not clean_ids:
        return {}
    out: Dict[str, dict] = {}
    for i in range(0, len(clean_ids), 200):
        chunk = clean_ids[i : i + 200]
        try:
            rows = _rows(
                supabase.table("bookings")
                .select("id, booking_ref, patient_id, provider_id, provider_type, service_type, status, payment_status, series_id, final_amount, total_price, scheduled_date")
                .in_("id", chunk)
                .execute()
            )
            for r in rows:
                if r.get("id"):
                    out[str(r["id"])] = r
        except Exception as exc:
            if _is_missing_table_or_col(exc):
                # Fallback without booking_ref / scheduled_date on older schemas
                rows = _rows(
                    supabase.table("bookings")
                    .select("id, patient_id, provider_id, provider_type, service_type, status, payment_status, series_id, final_amount, total_price")
                    .in_("id", chunk)
                    .execute()
                )
                for r in rows:
                    if r.get("id"):
                        out[str(r["id"])] = r
            else:
                logger.error(f"Finance booking batch lookup failed: {exc}")
                raise HTTPException(status_code=503, detail="Unable to load booking metadata right now.") from exc
    return out


def _fetch_payout_accounts_map(provider_ids: List[str]) -> Dict[str, dict]:
    clean_ids = sorted({str(uid) for uid in provider_ids if uid})
    if not supabase or not clean_ids:
        return {}
    out: Dict[str, dict] = {}
    for i in range(0, len(clean_ids), 200):
        chunk = clean_ids[i : i + 200]
        try:
            rows = _rows(
                supabase.table("provider_payout_accounts")
                .select("*")
                .in_("provider_user_id", chunk)
                .execute()
            )
            for r in rows:
                uid = r.get("provider_user_id")
                if uid:
                    out[str(uid)] = sanitize_payout_row(r, reveal_account_number=False)
        except Exception as exc:
            if _is_missing_table_or_col(exc):
                logger.warning("provider_payout_accounts table missing; apply task23 migration.")
                return {}
            logger.error(f"Finance payout account batch lookup failed: {exc}")
            raise HTTPException(status_code=503, detail="Unable to load provider payout accounts right now.") from exc
    return out


# ─── Request Schemas ────────────────────────────────────────────────────────

VALID_QR_REJECTION_CODES = frozenset({
    "utr_not_found",
    "amount_mismatch",
    "wrong_beneficiary",
    "duplicate_or_tampered_proof",
    "payment_reversed",
    "cancelled_no_funds",
    "other",
})


class ApproveQRRequest(BaseModel):
    notes: Optional[str] = Field(default="", max_length=500)
    bank_statement_checked: Optional[bool] = None
    bank_credit_date: Optional[str] = Field(default=None, max_length=20)
    bank_statement_ref: Optional[str] = Field(default=None, max_length=120)


class RejectQRRequest(BaseModel):
    reason: str = Field(..., min_length=3, max_length=500)
    rejection_code: Optional[str] = Field(default=None, max_length=50)


class CreateSettlementRequest(BaseModel):
    provider_user_id: str = Field(..., min_length=1)
    amount: float = Field(..., gt=0)
    payment_id: Optional[str] = None
    notes: Optional[str] = Field(default="", max_length=500)


class ConfirmTransferRequest(BaseModel):
    bank_reference: str = Field(..., min_length=3, max_length=120)
    notes: Optional[str] = Field(default="", max_length=500)


class MarkCommissionSettledRequest(BaseModel):
    payment_reference: str = Field(..., min_length=3, max_length=120)
    notes: Optional[str] = Field(default="", max_length=500)


class CompleteManualRefundRequest(BaseModel):
    refund_utr: str = Field(..., min_length=3, max_length=120)
    notes: Optional[str] = Field(default="", max_length=500)


# ─── 1. Platform Finance Overview & Analytics ───────────────────────────────

@router.get("/overview")
async def get_finance_overview(
    include_test_personas: bool = False,
    current_user: dict = Depends(get_current_user),
):
    """Platform-wide KPIs across every provider role (excludes test_bypass / waived)."""
    check_finance_access(current_user)
    if not supabase:
        raise HTTPException(status_code=503, detail="Database unavailable.")

    fee_pct = _fee_pct()

    try:
        all_users = _fetch_all_rows(
            supabase.table("users")
            .select("id, full_name, email, role, registrant_role, owner_email, is_active")
            .in_("role", list(PROVIDER_ROLES))
        )
    except Exception as exc:
        logger.error(f"Finance overview users fetch failed: {exc}")
        raise HTTPException(status_code=503, detail="Unable to load provider directory for finance overview.") from exc

    user_by_id: Dict[str, dict] = {str(u["id"]): u for u in all_users if u.get("id")}
    excluded_ids = {
        uid for uid, u in user_by_id.items()
        if not include_test_personas and is_test_persona(u)
    }

    # Pending Merchant UPI QR verifications (real-money only, excludes test_bypass/waived)
    try:
        pending_qr_rows = _fetch_all_rows(
            supabase.table("payments")
            .select("id, amount, gateway, payment_method, razorpay_order_id, status")
            .eq("status", "verification_pending")
        )
    except Exception as exc:
        if _is_missing_table_or_col(exc):
            pending_qr_rows = []
        else:
            logger.error(f"Finance overview QR fetch failed: {exc}")
            raise HTTPException(status_code=503, detail="Unable to load pending UPI QR verifications.") from exc

    valid_pending_qr = [
        p for p in pending_qr_rows
        if not is_test_or_waived_payment(p) and not is_cash_payment(p)
    ]
    qr_pending_count = len(valid_pending_qr)
    qr_pending_amount = round(sum(_num(p.get("amount")) for p in valid_pending_qr), 2)

    # Provider wallets (positive receivable balances)
    try:
        wallet_rows = _fetch_all_rows(
            supabase.table("provider_wallets")
            .select("provider_user_id, balance, lifetime_earned, lifetime_paid, on_hold")
        )
    except Exception as exc:
        logger.error(f"Finance overview wallets fetch failed: {exc}")
        raise HTTPException(status_code=503, detail="Unable to load provider wallets.") from exc

    role_stats: Dict[str, Dict[str, Any]] = {
        r: {
            "role": r,
            "provider_count": 0,
            "receivable": 0.0,
            "queued": 0.0,
            "settled": 0.0,
            "cash_commission_owed": 0.0,
        }
        for r in PROVIDER_ROLES
    }
    for uid, u in user_by_id.items():
        if uid in excluded_ids:
            continue
        r = str(u.get("role") or "").lower()
        if r in role_stats:
            role_stats[r]["provider_count"] += 1

    total_receivable = 0.0
    for w in wallet_rows:
        uid = str(w.get("provider_user_id") or "")
        if uid in excluded_ids:
            continue
        bal = round(_num(w.get("balance")), 2)
        if bal > 0:
            total_receivable += bal
            r = str((user_by_id.get(uid) or {}).get("role") or "").lower()
            if r in role_stats:
                role_stats[r]["receivable"] = round(role_stats[r]["receivable"] + bal, 2)
    total_receivable = round(total_receivable, 2)

    # Settlements (queued vs completed, excluding test_bypass/waived linked payments)
    try:
        settlement_rows = _fetch_all_rows(
            supabase.table("settlements")
            .select("id, provider_id, payment_id, amount, status")
        )
    except Exception as exc:
        if _is_missing_table_or_col(exc):
            settlement_rows = []
        else:
            logger.error(f"Finance overview settlements fetch failed: {exc}")
            raise HTTPException(status_code=503, detail="Unable to load settlements.") from exc

    # Identify payment_ids belonging to test_bypass / waived so they never pollute KPIs
    linked_pay_ids = sorted({str(s["payment_id"]) for s in settlement_rows if s.get("payment_id")})
    excluded_pay_ids: set[str] = set()
    for i in range(0, len(linked_pay_ids), 200):
        chunk = linked_pay_ids[i : i + 200]
        try:
            p_rows = _rows(
                supabase.table("payments")
                .select("id, gateway, payment_method, razorpay_order_id")
                .in_("id", chunk)
                .execute()
            )
            for p in p_rows:
                if is_test_or_waived_payment(p):
                    excluded_pay_ids.add(str(p["id"]))
        except Exception:
            pass

    queued_count = 0
    queued_amount = 0.0
    total_settled_paid = 0.0
    for s in settlement_rows:
        pid = str(s.get("payment_id") or "")
        uid = str(s.get("provider_id") or "")
        if (pid and pid in excluded_pay_ids) or (uid and uid in excluded_ids):
            continue
        st = str(s.get("status") or "").strip().lower()
        amt = round(_num(s.get("amount")), 2)
        r = str((user_by_id.get(uid) or {}).get("role") or "").lower()
        if st in QUEUED_SETTLEMENT_STATUSES:
            queued_count += 1
            queued_amount += amt
            if r in role_stats:
                role_stats[r]["queued"] = round(role_stats[r]["queued"] + amt, 2)
        elif st == "completed":
            total_settled_paid += amt
            if r in role_stats:
                role_stats[r]["settled"] = round(role_stats[r]["settled"] + amt, 2)

    queued_amount = round(queued_amount, 2)
    total_settled_paid = round(total_settled_paid, 2)

    # Cash commission receivables (pending)
    try:
        recv_rows = _fetch_all_rows(
            supabase.table("provider_commission_receivables")
            .select("provider_user_id, commission_amount, status")
            .eq("status", "pending")
        )
    except Exception as exc:
        if _is_missing_table_or_col(exc):
            recv_rows = []
        else:
            logger.error(f"Finance overview commission receivables fetch failed: {exc}")
            raise HTTPException(status_code=503, detail="Unable to load commission receivables.") from exc

    total_cash_commission_pending = 0.0
    for rv in recv_rows:
        uid = str(rv.get("provider_user_id") or "")
        if uid in excluded_ids:
            continue
        amt = round(_num(rv.get("commission_amount")), 2)
        total_cash_commission_pending += amt
        r = str((user_by_id.get(uid) or {}).get("role") or "").lower()
        if r in role_stats:
            role_stats[r]["cash_commission_owed"] = round(role_stats[r]["cash_commission_owed"] + amt, 2)
    total_cash_commission_pending = round(total_cash_commission_pending, 2)

    # Manual refunds pending (merchant_upi_qr)
    try:
        refund_rows = _fetch_all_rows(
            supabase.table("payment_refunds")
            .select("id, amount, status")
            .eq("status", "manual_pending")
        )
    except Exception as exc:
        if _is_missing_table_or_col(exc):
            refund_rows = []
        else:
            logger.error(f"Finance overview manual refunds fetch failed: {exc}")
            raise HTTPException(status_code=503, detail="Unable to load manual refunds queue.") from exc

    manual_refunds_pending_count = len(refund_rows)
    manual_refunds_pending_amount = round(sum(_num(r.get("amount")) for r in refund_rows), 2)

    return {
        "success": True,
        "qr_pending_count": qr_pending_count,
        "qr_pending_amount": qr_pending_amount,
        "total_receivable_by_providers": total_receivable,
        "queued_settlements_count": queued_count,
        "queued_settlements_amount": queued_amount,
        "total_settled_paid": total_settled_paid,
        "total_cash_commission_pending": total_cash_commission_pending,
        "manual_refunds_pending_count": manual_refunds_pending_count,
        "manual_refunds_pending_amount": manual_refunds_pending_amount,
        "platform_fee_pct": fee_pct,
        "role_payables": list(role_stats.values()),
    }


# ─── 2. Merchant UPI QR Verification Queue ──────────────────────────────────

@router.get("/qr-verifications")
async def list_qr_verifications(
    status: str = Query(default="verification_pending"),
    q: Optional[str] = None,
    sort: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    current_user: dict = Depends(get_current_user),
):
    """List `merchant_upi_qr` payments with short-lived signed URLs for proof screenshots."""
    check_finance_access(current_user)
    if not supabase:
        raise HTTPException(status_code=503, detail="Database unavailable.")

    fee_pct = _fee_pct()
    clean_status = (status or "verification_pending").strip().lower()
    # Default FIFO (oldest first) for pending bank-verification SLA discipline
    eff_sort = (sort or ("oldest_first" if clean_status == "verification_pending" else "newest_first")).strip().lower()

    try:
        query = (
            supabase.table("payments")
            .select("*")
            .eq("gateway", "merchant_upi_qr")
            .order("submitted_at", desc=(eff_sort != "oldest_first"))
        )
        if clean_status and clean_status != "all":
            query = query.eq("status", clean_status)
        rows = _fetch_all_rows(query)
    except Exception as exc:
        if _is_missing_table_or_col(exc):
            # Fallback if gateway/submitted_at column absent pre-task22
            try:
                query = supabase.table("payments").select("*").eq("payment_method", "merchant_upi_qr")
                if clean_status and clean_status != "all":
                    query = query.eq("status", clean_status)
                rows = _fetch_all_rows(query)
            except Exception as inner_exc:
                logger.error(f"QR verification list failed: {inner_exc}")
                raise HTTPException(status_code=503, detail="Unable to load QR verification queue.") from inner_exc
        else:
            logger.error(f"QR verification list failed: {exc}")
            raise HTTPException(status_code=503, detail="Unable to load QR verification queue.") from exc

    rows = [r for r in rows if not is_test_or_waived_payment(r)]

    booking_ids = [str(r["booking_id"]) for r in rows if r.get("booking_id")]
    bookings_map = _fetch_bookings_map(booking_ids)

    user_ids: List[str] = []
    for r in rows:
        if r.get("patient_id"):
            user_ids.append(str(r["patient_id"]))
        if r.get("provider_id"):
            user_ids.append(str(r["provider_id"]))
        if r.get("verified_by"):
            user_ids.append(str(r["verified_by"]))
        bk = bookings_map.get(str(r.get("booking_id") or ""))
        if bk and bk.get("provider_id"):
            user_ids.append(str(bk["provider_id"]))
    users_map = _fetch_users_map(user_ids)

    rows.sort(
        key=lambda r: str(r.get("submitted_at") or r.get("created_at") or ""),
        reverse=(eff_sort != "oldest_first"),
    )

    now_utc = datetime.now(timezone.utc)
    from app.config import settings as _cfg
    warn_mins = int(round(float(getattr(_cfg, "MERCHANT_QR_SLA_WARNING_HOURS", 2.0)) * 60))
    crit_mins = int(round(float(getattr(_cfg, "MERCHANT_QR_SLA_CRITICAL_HOURS", 24.0)) * 60))

    search_q = (q or "").strip().lower()
    enriched: List[Dict[str, Any]] = []
    for r in rows:
        bk = bookings_map.get(str(r.get("booking_id") or "")) or {}
        pat = users_map.get(str(r.get("patient_id") or "")) or {}
        prov_uid = str(r.get("provider_id") or bk.get("provider_id") or "")
        prov = users_map.get(prov_uid) or {}
        verifier = users_map.get(str(r.get("verified_by") or "")) or {}

        gross = round(_num(r.get("amount")), 2)
        p_fee = round(_num(r.get("platform_fee")), 2) if r.get("platform_fee") is not None else round(gross * (fee_pct / 100.0), 2)
        p_share = round(_num(r.get("provider_payout")), 2) if r.get("provider_payout") is not None else round(gross - p_fee, 2)
        booking_ref = str(bk.get("booking_ref") or r.get("receipt_number") or (str(r.get("booking_id") or "")[:8].upper()))
        bk_status = str(bk.get("status") or "").strip().lower()
        pay_status = str(r.get("status") or "").strip().lower()

        submitted_iso = r.get("submitted_at") or r.get("created_at")
        age_minutes: Optional[int] = None
        sla_level = "normal"
        if submitted_iso:
            try:
                sub_dt = datetime.fromisoformat(str(submitted_iso).replace("Z", "+00:00"))
                if sub_dt.tzinfo is None:
                    sub_dt = sub_dt.replace(tzinfo=timezone.utc)
                age_minutes = max(0, int((now_utc - sub_dt).total_seconds() // 60))
                if pay_status == "verification_pending":
                    if age_minutes >= crit_mins:
                        sla_level = "critical"
                    elif age_minutes >= warn_mins:
                        sla_level = "warning"
            except Exception:
                pass

        if search_q:
            haystack = " ".join([
                str(r.get("utr_number") or ""),
                str(r.get("payer_upi_id") or ""),
                booking_ref,
                str(r.get("booking_id") or ""),
                str(r.get("receipt_number") or ""),
                str(pat.get("full_name") or ""),
                str(prov.get("full_name") or ""),
                str(bk.get("service_type") or ""),
                str(r.get("bank_statement_ref") or ""),
                str(r.get("rejection_code") or ""),
            ]).lower()
            if search_q not in haystack:
                continue

        cancelled_flag = bool(
            r.get("cancelled_while_pending")
            or bk_status in ("cancelled", "expired", "slot_rejected")
        )
        enriched.append({
            "payment_id": r.get("id"),
            "booking_id": r.get("booking_id"),
            "booking_ref": booking_ref,
            "booking_status": bk.get("status") or "",
            "booking_payment_status": bk.get("payment_status") or "",
            "series_id": bk.get("series_id"),
            "service_type": bk.get("service_type") or "",
            "patient_id": r.get("patient_id"),
            "patient_name": pat.get("full_name") or "Patient",
            "patient_phone_masked": mask_phone(pat.get("mobile")),
            "provider_user_id": prov_uid or None,
            "provider_name": prov.get("full_name") or "Provider",
            "provider_role": prov.get("role") or bk.get("provider_type") or "",
            "gross_amount": gross,
            "platform_fee": p_fee,
            "provider_share": p_share,
            "utr_number": r.get("utr_number") or "",
            "payer_upi_id": r.get("payer_upi_id") or "",
            "status": r.get("status") or "",
            "has_proof": bool((r.get("payment_proof_url") or "").strip()),
            "payment_proof_path": (r.get("payment_proof_url") or "").strip(),
            "submitted_at": submitted_iso,
            "age_minutes": age_minutes,
            "sla_level": sla_level,
            "attempt_number": int(r.get("attempt_number") or 1),
            "cancelled_while_pending": cancelled_flag,
            "service_already_started_or_done": bk_status in ("in_progress", "completed"),
            "bank_statement_checked": bool(r.get("bank_statement_checked")),
            "bank_credit_date": r.get("bank_credit_date") or "",
            "bank_statement_ref": r.get("bank_statement_ref") or "",
            "rejection_code": r.get("rejection_code") or "",
            "verified_by": r.get("verified_by"),
            "verified_by_name": verifier.get("full_name") or "",
            "verified_at": r.get("verified_at"),
            "rejection_reason": r.get("rejection_reason") or "",
            "receipt_number": r.get("receipt_number") or "",
            "wallet_credited": bool(r.get("wallet_credited")),
        })

    total = len(enriched)
    page = enriched[offset : offset + limit]

    # Generate short-lived signed URLs ONLY for the returned page (never leaks public paths).
    from app.services.storage import StorageService
    for item in page:
        path = item.pop("payment_proof_path", "")
        signed_url = ""
        if path:
            try:
                signed_url = StorageService.signed_url(path, expires=300, bucket=_PAYMENT_PROOFS_BUCKET) or ""
            except Exception as sg_err:
                logger.warning(f"Could not sign proof URL for payment {item.get('payment_id')}: {sg_err}")
        item["proof_signed_url"] = signed_url or None
        item["proof_expires_in"] = 300 if signed_url else None

    return {
        "success": True,
        "items": page,
        "total": total,
        "sort": eff_sort,
        "limit": limit,
        "offset": offset,
        "platform_fee_pct": fee_pct,
    }


@router.post("/qr-verifications/{payment_id}/approve")
async def approve_qr_verification(
    payment_id: str,
    body: Optional[ApproveQRRequest] = None,
    current_user: dict = Depends(get_current_user),
):
    """Approve a pending Merchant UPI QR UTR payment (optimistically locked).

    - Moves `payments.status`: `verification_pending` -> `captured`
    - Updates booking (and active series siblings) `payment_status='paid'`; if
      still `pending_payment`, sets `status='confirmed'` and activates dispatch.
    - Immediately credits provider wallet (80/20) for already-completed sessions
      via Phase C's `credit_pending_booking_on_payment_verify`.
    - Writes audit log and notifies patient (and any credited provider).
    """
    check_finance_access(current_user)
    if not supabase:
        raise HTTPException(status_code=503, detail="Database unavailable.")

    actor_id = current_user.get("sub")
    now_iso = datetime.now(timezone.utc).isoformat()
    fee_pct = _fee_pct()

    existing_rows = _rows(
        supabase.table("payments")
        .select("*")
        .eq("id", payment_id)
        .limit(1)
        .execute()
    )
    if not existing_rows:
        raise HTTPException(status_code=404, detail="Payment record not found.")
    existing = existing_rows[0]

    if is_test_or_waived_payment(existing):
        raise HTTPException(status_code=409, detail="Test or waived payment cannot be approved as bank receipt.")
    gw = str(existing.get("gateway") or existing.get("payment_method") or "").strip().lower()
    if gw != "merchant_upi_qr":
        raise HTTPException(status_code=400, detail="Only merchant_upi_qr payments can be approved here.")
    if str(existing.get("status") or "").lower() != "verification_pending":
        raise HTTPException(
            status_code=409,
            detail=f"Payment is in status '{existing.get('status')}', not 'verification_pending'.",
        )

    if body and body.bank_statement_checked is False:
        raise HTTPException(
            status_code=400,
            detail="You must confirm the bank statement verification checklist before approving this payment.",
        )

    clean_credit_date: Optional[str] = None
    if body and body.bank_credit_date and body.bank_credit_date.strip():
        raw_dt = body.bank_credit_date.strip()
        try:
            from datetime import date as _date
            _date.fromisoformat(raw_dt)
            clean_credit_date = raw_dt
        except ValueError:
            raise HTTPException(status_code=400, detail="bank_credit_date must be in YYYY-MM-DD format.")

    clean_statement_ref = ((body.bank_statement_ref if body else None) or "").strip()[:120]
    stmt_checked = True if (body is None or body.bank_statement_checked is None) else bool(body.bank_statement_checked)

    gross = round(_num(existing.get("amount")), 2)
    p_fee = round(_num(existing.get("platform_fee")), 2) if existing.get("platform_fee") is not None else round(gross * (fee_pct / 100.0), 2)
    p_payout = round(_num(existing.get("provider_payout")), 2) if existing.get("provider_payout") is not None else round(gross - p_fee, 2)

    lock_update: Dict[str, Any] = {
        "status": "captured",
        "captured_at": now_iso,
        "verified_by": actor_id,
        "verified_at": now_iso,
        "platform_fee": p_fee,
        "provider_payout": p_payout,
        "bank_statement_checked": stmt_checked,
        "updated_at": now_iso,
    }
    if clean_credit_date:
        lock_update["bank_credit_date"] = clean_credit_date
    if clean_statement_ref:
        lock_update["bank_statement_ref"] = clean_statement_ref

    upd_res = None
    for _ in range(4):
        try:
            upd_res = (
                supabase.table("payments")
                .update(lock_update)
                .eq("id", payment_id)
                .eq("status", "verification_pending")
                .execute()
            )
            break
        except Exception as lk_err:
            msg = str(lk_err).lower()
            removed = False
            for opt in ("bank_statement_checked", "bank_credit_date", "bank_statement_ref"):
                if opt in msg and opt in lock_update:
                    lock_update.pop(opt, None)
                    removed = True
            if not removed:
                raise
    if not upd_res or not (upd_res.data or []):
        raise HTTPException(
            status_code=409,
            detail="Payment was already verified, rejected, or modified by another request.",
        )

    updated_payment = dict(existing)
    updated_payment.update(lock_update)

    booking_id = existing.get("booking_id")
    booking_was_pending_payment = False
    routed_to_manual_refund = False
    manual_refund_result: Optional[Dict[str, Any]] = None
    booking_payment_status_out = "paid"
    service_type = ""
    credit_result: Dict[str, Any] = {
        "success": True,
        "credited_bookings": [],
        "deferred_bookings": [],
        "total_credited": 0.0,
        "errors": [],
    }
    if booking_id:
        b_rows = _rows(
            supabase.table("bookings")
            .select("id, status, service_type, series_id, payment_status, patient_id, final_amount, total_price")
            .eq("id", booking_id)
            .limit(1)
            .execute()
        )
        if b_rows:
            bk = b_rows[0]
            service_type = str(bk.get("service_type") or "").strip().lower()
            bk_status = str(bk.get("status") or "").strip().lower()
            series_id = bk.get("series_id")

            active_sibs: List[dict] = []
            if series_id:
                active_sibs = _rows(
                    supabase.table("bookings")
                    .select("id, status")
                    .eq("series_id", series_id)
                    .not_.in_("status", list(TERMINAL_EXCLUDED_SIBLINGS))
                    .execute()
                )
            elif bk_status not in TERMINAL_EXCLUDED_SIBLINGS:
                active_sibs = [bk]

            # LATE-ARRIVAL SAFETY: Booking (or entire series) was already cancelled/expired!
            # Real funds arrived in the bank — NEVER swallow them, NEVER revive the
            # booking back to 'confirmed', and NEVER credit the provider wallet!
            if not active_sibs:
                routed_to_manual_refund = True
                booking_payment_status_out = "refund_pending"
                try:
                    supabase.table("bookings").update({
                        "payment_status": "refund_pending",
                        "updated_at": now_iso,
                    }).eq("id", booking_id).execute()
                except Exception as ps_err:
                    # Pre-task25 CHECK constraint fallback: keep status untouched (cancelled/expired)
                    logger.warning(f"Could not set refund_pending on {booking_id}: {ps_err}")

                from app.services.payment import PaymentService
                manual_refund_result = PaymentService.initiate_refund(
                    booking_id=booking_id,
                    reason=(
                        f"Late bank verification: funds received (UTR {existing.get('utr_number') or '—'}) "
                        f"for already {bk_status or 'cancelled'} booking."
                    ),
                    actor_id=actor_id,
                    actor_role=(current_user.get("role") or "accounts").lower(),
                    cancel_fee_override=0.0,
                )
                try:
                    from app.services.ops_alerts import OpsAlertService
                    OpsAlertService.create_alert(
                        alert_type="merchant_qr_paid_for_cancelled_booking",
                        entity_type="payment",
                        entity_id=payment_id,
                        severity="critical",
                        details={
                            "booking_id": booking_id,
                            "booking_status": bk_status,
                            "utr_number": existing.get("utr_number"),
                            "amount": gross,
                            "manual_refund_id": (manual_refund_result or {}).get("refund_id"),
                        },
                    )
                except Exception:
                    pass
            else:
                if series_id:
                    for sib in active_sibs:
                        sib_upd = {"payment_status": "paid", "updated_at": now_iso}
                        if str(sib.get("status") or "").strip().lower() == "pending_payment":
                            sib_upd["status"] = "confirmed"
                            booking_was_pending_payment = True
                        supabase.table("bookings").update(sib_upd).eq("id", sib["id"]).execute()
                else:
                    if bk_status == "pending_payment":
                        booking_was_pending_payment = True
                    bk_upd = {"payment_status": "paid", "updated_at": now_iso}
                    if booking_was_pending_payment:
                        bk_upd["status"] = "confirmed"
                    supabase.table("bookings").update(bk_upd).eq("id", booking_id).execute()

                if booking_was_pending_payment:
                    try:
                        if service_type == "physiotherapy":
                            from app.services.physio_dispatch import PhysioDispatchService
                            await PhysioDispatchService.activate_paid_physio_bookings(
                                booking_id,
                                target_payment_status="paid",
                            )
                        elif service_type == "nurse_visit":
                            from app.services.nurse_dispatch import NurseDispatchService
                            await NurseDispatchService.activate_paid_nurse_bookings(
                                booking_id,
                                target_payment_status="paid",
                            )
                        elif service_type == "home_collection":
                            from app.routers.bookings import activate_home_collection_booking
                            await activate_home_collection_booking(booking_id)
                    except Exception as act_err:
                        logger.warning(f"Booking activation after QR approve failed for {booking_id}: {act_err}")

                # Phase C: credit provider wallet immediately if consultation/session already completed!
                credit_result = credit_pending_booking_on_payment_verify(updated_payment, actor_id=actor_id)

    # Resolve open UTR pending / SLA / cancel alerts (best-effort)
    try:
        supabase.table("ops_alerts").update({
            "status": "resolved",
            "resolved_at": now_iso,
            "resolved_by": actor_id,
        }).eq("entity_type", "payment").eq("entity_id", payment_id).in_(
            "alert_type", [
                "merchant_qr_utr_pending_verification",
                "merchant_qr_sla_warning",
                "merchant_qr_sla_breached",
                "merchant_qr_cancelled_unverified",
            ]
        ).eq("status", "open").execute()
    except Exception:
        pass

    AuditService.log(
        action=AuditActions.FINANCE_QR_APPROVED,
        entity_type="payment",
        entity_id=payment_id,
        actor_id=actor_id,
        details={
            "booking_id": booking_id,
            "utr_number": existing.get("utr_number"),
            "amount": gross,
            "platform_fee": p_fee,
            "provider_payout": p_payout,
            "old_status": "verification_pending",
            "new_status": "captured",
            "bank_statement_checked": stmt_checked,
            "bank_credit_date": clean_credit_date,
            "bank_statement_ref": clean_statement_ref,
            "routed_to_manual_refund": routed_to_manual_refund,
            "manual_refund_id": (manual_refund_result or {}).get("refund_id"),
            "notes": (body.notes if body else "") or "",
            "credit_result": credit_result,
            "actor_role": (current_user.get("role") or "").lower(),
            "timestamp": now_iso,
        },
    )

    # Notify patient & any newly credited provider(s)
    from app.services.notification_engine import NotificationEngine
    if existing.get("patient_id"):
        try:
            if routed_to_manual_refund:
                p_title = "Payment Received — Refund Initiated"
                p_body = (
                    f"We confirmed receipt of ₹{gross:.2f} (UTR: {existing.get('utr_number') or '—'}) "
                    "for your cancelled booking. Our accounts team has queued a manual refund back to your account."
                )
            else:
                p_title = "Payment Verified"
                p_body = (
                    f"Your UPI payment of ₹{gross:.2f} (UTR: {existing.get('utr_number') or '—'}) "
                    "has been verified by CallMedex Accounts."
                )
            await NotificationEngine.send_multi(
                user_id=str(existing["patient_id"]),
                channels=["in_app", "push", "email"],
                title=p_title,
                body=p_body,
                data={
                    "type": "refund_pending" if routed_to_manual_refund else "payment_verified",
                    "payment_id": payment_id,
                    "booking_id": booking_id,
                    "utr_number": existing.get("utr_number"),
                    "amount": gross,
                },
            )
        except Exception as n_err:
            logger.warning(f"Patient payment verified notification failed: {n_err}")

    for credited in (credit_result.get("credited_bookings") or []):
        if credited.get("duplicate") or not credited.get("payee_user_id"):
            continue
        try:
            await NotificationEngine.send_multi(
                user_id=str(credited["payee_user_id"]),
                channels=["in_app", "push", "email"],
                title="Earnings Credited to Wallet",
                body=(
                    f"₹{float(credited.get('amount') or 0):.2f} has been credited to your "
                    f"CallMedex wallet after UPI payment verification (booking {str(credited.get('booking_id') or '')[:8]})."
                ),
                data={
                    "type": "wallet_credited",
                    "payment_id": payment_id,
                    "booking_id": credited.get("booking_id"),
                    "amount": float(credited.get("amount") or 0),
                },
            )
        except Exception as pn_err:
            logger.warning(f"Provider wallet credit notification failed: {pn_err}")

    return {
        "success": True,
        "payment_id": payment_id,
        "booking_id": booking_id,
        "status": "captured",
        "booking_payment_status": booking_payment_status_out,
        "routed_to_manual_refund": routed_to_manual_refund,
        "manual_refund": manual_refund_result,
        "verified_at": now_iso,
        "bank_statement_checked": stmt_checked,
        "bank_credit_date": clean_credit_date,
        "bank_statement_ref": clean_statement_ref,
        "credit_result": credit_result,
        "message": (
            "Payment verified for cancelled booking and queued for manual refund (provider wallet NOT credited)."
            if routed_to_manual_refund
            else "UPI payment verified successfully."
        ),
    }


@router.post("/qr-verifications/{payment_id}/reject")
async def reject_qr_verification(
    payment_id: str,
    body: RejectQRRequest,
    current_user: dict = Depends(get_current_user),
):
    """Reject an unverified Merchant UPI QR UTR payment with a required reason."""
    check_finance_access(current_user)
    if not supabase:
        raise HTTPException(status_code=503, detail="Database unavailable.")

    clean_reason = (body.reason or "").strip()
    if len(clean_reason) < 3:
        raise HTTPException(status_code=400, detail="A non-empty rejection reason is required.")

    clean_code = (body.rejection_code or "").strip().lower() or None
    if clean_code and clean_code not in VALID_QR_REJECTION_CODES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid rejection_code '{clean_code}'.",
        )
    if clean_code == "other" and len(clean_reason) < 5:
        raise HTTPException(
            status_code=400,
            detail="Please provide a detailed rejection reason (at least 5 characters) when selecting 'Other'.",
        )

    actor_id = current_user.get("sub")
    now_iso = datetime.now(timezone.utc).isoformat()

    existing_rows = _rows(
        supabase.table("payments")
        .select("*")
        .eq("id", payment_id)
        .limit(1)
        .execute()
    )
    if not existing_rows:
        raise HTTPException(status_code=404, detail="Payment record not found.")
    existing = existing_rows[0]

    gw = str(existing.get("gateway") or existing.get("payment_method") or "").strip().lower()
    if gw != "merchant_upi_qr":
        raise HTTPException(status_code=400, detail="Only merchant_upi_qr payments can be rejected here.")
    if str(existing.get("status") or "").lower() != "verification_pending":
        raise HTTPException(
            status_code=409,
            detail=f"Payment is in status '{existing.get('status')}', not 'verification_pending'.",
        )

    rej_update: Dict[str, Any] = {
        "status": "rejected",
        "rejection_reason": clean_reason,
        "verified_by": actor_id,
        "verified_at": now_iso,
        "updated_at": now_iso,
    }
    if clean_code:
        rej_update["rejection_code"] = clean_code

    upd_res = None
    for _ in range(2):
        try:
            upd_res = (
                supabase.table("payments")
                .update(rej_update)
                .eq("id", payment_id)
                .eq("status", "verification_pending")
                .execute()
            )
            break
        except Exception as r_err:
            if "rejection_code" in str(r_err).lower() and "rejection_code" in rej_update:
                rej_update.pop("rejection_code", None)
                continue
            raise
    if not upd_res or not (upd_res.data or []):
        raise HTTPException(
            status_code=409,
            detail="Payment was already verified, rejected, or modified by another request.",
        )

    booking_id = existing.get("booking_id")
    post_service_alert_created = False
    booking_already_cancelled = False
    max_attempts_locked = False
    if booking_id:
        b_rows = _rows(
            supabase.table("bookings")
            .select("id, status, series_id")
            .eq("id", booking_id)
            .limit(1)
            .execute()
        )
        if b_rows:
            bk = b_rows[0]
            bk_status = str(bk.get("status") or "").strip().lower()
            series_id = bk.get("series_id")
            booking_already_cancelled = bk_status in TERMINAL_EXCLUDED_SIBLINGS
            service_already_happened = bk_status in ("in_progress", "completed")
            if series_id:
                sibs = _rows(
                    supabase.table("bookings")
                    .select("id, status")
                    .eq("series_id", series_id)
                    .not_.in_("status", list(TERMINAL_EXCLUDED_SIBLINGS))
                    .execute()
                )
                booking_already_cancelled = len(sibs) == 0
                for sib in sibs:
                    if str(sib.get("status") or "").lower() in ("in_progress", "completed"):
                        service_already_happened = True
                    supabase.table("bookings").update({
                        "payment_status": "payment_rejected",
                        "updated_at": now_iso,
                    }).eq("id", sib["id"]).execute()
            elif not booking_already_cancelled:
                supabase.table("bookings").update({
                    "payment_status": "payment_rejected",
                    "updated_at": now_iso,
                }).eq("id", booking_id).execute()

            if not service_already_happened and not booking_already_cancelled:
                try:
                    c_rows = _rows(
                        supabase.table("consultations")
                        .select("id, status")
                        .eq("booking_id", booking_id)
                        .limit(5)
                        .execute()
                    )
                    if any(str(c.get("status") or "").lower() in ("active", "in_progress", "ended", "completed") for c in c_rows):
                        service_already_happened = True
                except Exception:
                    pass

            if service_already_happened:
                from app.services.ops_alerts import OpsAlertService
                OpsAlertService.create_alert(
                    alert_type="qr_payment_rejected_post_service",
                    entity_type="booking",
                    entity_id=booking_id,
                    severity="critical",
                    details={
                        "payment_id": payment_id,
                        "utr_number": existing.get("utr_number"),
                        "amount": _num(existing.get("amount")),
                        "rejection_code": clean_code,
                        "rejection_reason": clean_reason,
                        "patient_id": existing.get("patient_id"),
                        "provider_id": existing.get("provider_id"),
                    },
                )
                post_service_alert_created = True

        # Check if this rejection locks self-submission at max attempts
        try:
            from app.config import settings as _cfg
            max_attempts = max(1, int(getattr(_cfg, "MERCHANT_QR_MAX_REJECTED_ATTEMPTS", 5)))
            bk_payments = _rows(
                supabase.table("payments")
                .select("id, gateway, payment_method, status, rejection_code")
                .eq("booking_id", booking_id)
                .execute()
            )
            rej_cnt = sum(
                1 for p in bk_payments
                if str(p.get("gateway") or p.get("payment_method") or "").lower() == "merchant_upi_qr"
                and str(p.get("status") or "").lower() == "rejected"
                and str(p.get("rejection_code") or "").lower() != "cancelled_no_funds"
            )
            if rej_cnt >= max_attempts:
                max_attempts_locked = True
                from app.services.ops_alerts import OpsAlertService
                existing_lock = _rows(
                    supabase.table("ops_alerts")
                    .select("id")
                    .eq("entity_type", "booking")
                    .eq("entity_id", booking_id)
                    .eq("alert_type", "merchant_qr_max_attempts_locked")
                    .eq("status", "open")
                    .limit(1)
                    .execute()
                )
                if not existing_lock:
                    OpsAlertService.create_alert(
                        alert_type="merchant_qr_max_attempts_locked",
                        entity_type="booking",
                        entity_id=booking_id,
                        severity="warning",
                        details={
                            "payment_id": payment_id,
                            "rejected_attempts": rej_cnt,
                            "max_attempts": max_attempts,
                        },
                    )
        except Exception:
            pass

    # Resolve open UTR pending / SLA / cancelled alerts
    try:
        supabase.table("ops_alerts").update({
            "status": "resolved",
            "resolved_at": now_iso,
            "resolved_by": actor_id,
        }).eq("entity_type", "payment").eq("entity_id", payment_id).in_(
            "alert_type", [
                "merchant_qr_utr_pending_verification",
                "merchant_qr_sla_warning",
                "merchant_qr_sla_breached",
                "merchant_qr_cancelled_unverified",
            ]
        ).eq("status", "open").execute()
    except Exception:
        pass

    AuditService.log(
        action=AuditActions.FINANCE_QR_REJECTED,
        entity_type="payment",
        entity_id=payment_id,
        actor_id=actor_id,
        details={
            "booking_id": booking_id,
            "utr_number": existing.get("utr_number"),
            "amount": _num(existing.get("amount")),
            "old_status": "verification_pending",
            "new_status": "rejected",
            "rejection_code": clean_code,
            "reason": clean_reason,
            "booking_already_cancelled": booking_already_cancelled,
            "post_service_alert_created": post_service_alert_created,
            "max_attempts_locked": max_attempts_locked,
            "actor_role": (current_user.get("role") or "").lower(),
            "timestamp": now_iso,
        },
    )

    if existing.get("patient_id"):
        try:
            from app.services.notification_engine import NotificationEngine
            if booking_already_cancelled:
                p_title = "Unverified Payment Closed (No Funds Received)"
                p_body = (
                    f"No funds were found for UTR {existing.get('utr_number') or '—'} on your cancelled booking. "
                    f"Note: {clean_reason}. No refund was required."
                )
            elif max_attempts_locked:
                p_title = "Payment Verification Locked — Contact Support"
                p_body = (
                    f"We could not verify your UPI payment (UTR: {existing.get('utr_number') or '—'}). "
                    f"Reason: {clean_reason}. Maximum self-submission attempts have been reached — please contact CallMedex Support."
                )
            else:
                p_title = "Payment Verification Failed"
                p_body = (
                    f"We could not verify your UPI payment (UTR: {existing.get('utr_number') or '—'}). "
                    f"Reason: {clean_reason}. Please retry payment from your Bookings page: /dashboard/patient/bookings"
                )
            await NotificationEngine.send_multi(
                user_id=str(existing["patient_id"]),
                channels=["in_app", "push", "email"],
                title=p_title,
                body=p_body,
                data={
                    "type": "payment_rejected",
                    "payment_id": payment_id,
                    "booking_id": booking_id,
                    "utr_number": existing.get("utr_number"),
                    "rejection_code": clean_code,
                    "reason": clean_reason,
                    "max_attempts_locked": max_attempts_locked,
                    "retry_url": "/dashboard/patient/bookings",
                },
            )
        except Exception as n_err:
            logger.warning(f"Patient payment rejected notification failed: {n_err}")

    return {
        "success": True,
        "payment_id": payment_id,
        "booking_id": booking_id,
        "status": "rejected",
        "booking_payment_status": "cancelled" if booking_already_cancelled else "payment_rejected",
        "rejection_code": clean_code,
        "rejection_reason": clean_reason,
        "post_service_alert_created": post_service_alert_created,
        "max_attempts_locked": max_attempts_locked,
        "message": (
            "Cancelled unverified payment closed (no funds arrived)."
            if booking_already_cancelled
            else "UPI payment rejected and patient notified."
        ),
    }


# ─── 3. Universal Provider Balances & Payout Account Reveal ─────────────────

@router.get("/provider-balances")
async def list_provider_balances(
    role: Optional[str] = None,
    q: Optional[str] = None,
    only_due: bool = True,
    include_test_personas: bool = False,
    current_user: dict = Depends(get_current_user),
):
    """List balances & masked payout details for EVERY provider role."""
    check_finance_access(current_user)
    if not supabase:
        raise HTTPException(status_code=503, detail="Database unavailable.")

    fee_pct = _fee_pct()
    role_filter = (role or "").strip().lower()
    if role_filter and role_filter != "all" and role_filter not in PROVIDER_ROLES:
        raise HTTPException(status_code=400, detail=f"Unsupported provider role filter '{role_filter}'.")

    target_roles = [role_filter] if (role_filter and role_filter != "all") else list(PROVIDER_ROLES)

    try:
        providers = _fetch_all_rows(
            supabase.table("users")
            .select("id, full_name, email, mobile, role, city, registrant_role, owner_email, is_active")
            .in_("role", target_roles)
        )
    except Exception as exc:
        logger.error(f"Provider balances users fetch failed: {exc}")
        raise HTTPException(status_code=503, detail="Unable to load providers.") from exc

    visible_providers = []
    for u in providers:
        tp = is_test_persona(u)
        if tp and not include_test_personas:
            continue
        u["_is_test_persona"] = tp
        visible_providers.append(u)

    pids = [str(u["id"]) for u in visible_providers if u.get("id")]

    # Batch load wallets, settlements, pending verification payment ids, commission receivables, payout accounts
    wallets_map: Dict[str, dict] = {}
    try:
        w_rows = _fetch_all_rows(supabase.table("provider_wallets").select("*"))
        for w in w_rows:
            uid = str(w.get("provider_user_id") or "")
            if uid:
                wallets_map[uid] = w
    except Exception as exc:
        logger.error(f"Provider balances wallets fetch failed: {exc}")
        raise HTTPException(status_code=503, detail="Unable to load provider wallets.") from exc

    queued_by_provider: Dict[str, float] = {}
    completed_by_provider: Dict[str, float] = {}
    try:
        s_rows = _fetch_all_rows(supabase.table("settlements").select("provider_id, amount, status"))
        for s in s_rows:
            uid = str(s.get("provider_id") or "")
            st = str(s.get("status") or "").strip().lower()
            amt = _num(s.get("amount"))
            if not uid:
                continue
            if st in QUEUED_SETTLEMENT_STATUSES:
                queued_by_provider[uid] = round(queued_by_provider.get(uid, 0.0) + amt, 2)
            elif st == "completed":
                completed_by_provider[uid] = round(completed_by_provider.get(uid, 0.0) + amt, 2)
    except Exception as exc:
        if not _is_missing_table_or_col(exc):
            logger.error(f"Provider balances settlements fetch failed: {exc}")
            raise HTTPException(status_code=503, detail="Unable to load settlements.") from exc

    cash_comm_by_provider: Dict[str, float] = {}
    try:
        rv_rows = _fetch_all_rows(
            supabase.table("provider_commission_receivables")
            .select("provider_user_id, commission_amount, status")
            .eq("status", "pending")
        )
        for rv in rv_rows:
            uid = str(rv.get("provider_user_id") or "")
            if uid:
                cash_comm_by_provider[uid] = round(
                    cash_comm_by_provider.get(uid, 0.0) + _num(rv.get("commission_amount")), 2
                )
    except Exception as exc:
        if not _is_missing_table_or_col(exc):
            logger.error(f"Provider balances receivables fetch failed: {exc}")
            raise HTTPException(status_code=503, detail="Unable to load commission receivables.") from exc

    providers_with_pending_qr: set[str] = set()
    try:
        vp_rows = _fetch_all_rows(
            supabase.table("payments")
            .select("provider_id, gateway, payment_method, razorpay_order_id")
            .eq("status", "verification_pending")
        )
        for vp in vp_rows:
            if not is_test_or_waived_payment(vp) and not is_cash_payment(vp) and vp.get("provider_id"):
                providers_with_pending_qr.add(str(vp["provider_id"]))
    except Exception as exc:
        if not _is_missing_table_or_col(exc):
            logger.warning(f"Pending QR provider scan failed: {exc}")

    payout_map = _fetch_payout_accounts_map(pids)

    search_q = (q or "").strip().lower()
    items: List[Dict[str, Any]] = []
    for u in visible_providers:
        uid = str(u["id"])
        w = wallets_map.get(uid) or {}
        bal = round(_num(w.get("balance")), 2)
        available = round(max(0.0, bal), 2)
        queued = round(queued_by_provider.get(uid, 0.0), 2)
        lifetime_earned = round(_num(w.get("lifetime_earned")), 2)
        lifetime_paid = round(max(_num(w.get("lifetime_paid")), completed_by_provider.get(uid, 0.0)), 2)
        cash_owed = round(cash_comm_by_provider.get(uid, 0.0), 2)
        pending_bank = 0.0
        if uid in providers_with_pending_qr:
            try:
                pending_bank = WalletService._compute_pending_bank_verification(uid, fee_pct)
            except WalletLedgerError:
                pending_bank = 0.0

        payout_summary = payout_map.get(uid)

        if only_due and not (available > 0 or queued > 0 or pending_bank > 0 or cash_owed > 0):
            continue

        if search_q:
            haystack = " ".join([
                str(u.get("full_name") or ""),
                str(u.get("email") or ""),
                str(u.get("role") or ""),
                str(u.get("city") or ""),
                str((payout_summary or {}).get("upi_vpa") or ""),
                str((payout_summary or {}).get("ifsc_code") or ""),
            ]).lower()
            if search_q not in haystack:
                continue

        items.append({
            "provider_user_id": uid,
            "name": u.get("full_name") or u.get("email") or "Provider",
            "email": u.get("email") or "",
            "role": u.get("role") or "",
            "city": u.get("city") or "",
            "is_active": bool(u.get("is_active", True)),
            "is_test_persona": bool(u.get("_is_test_persona")),
            "balance": bal,
            "available_to_settle": available,
            "max_creatable_payout": round(max(0.0, available - queued), 2),
            "pending_bank_verification": pending_bank,
            "pending_payout_queued": queued,
            "lifetime_earned": lifetime_earned,
            "lifetime_paid": lifetime_paid,
            "cash_commission_owed": cash_owed,
            "on_hold": bool(w.get("on_hold")),
            "hold_reason": w.get("hold_reason") or "",
            "last_settled_at": w.get("last_settled_at"),
            "payout_account": payout_summary,
        })

    items.sort(key=lambda r: (r["available_to_settle"], r["pending_payout_queued"], r["pending_bank_verification"]), reverse=True)

    return {
        "success": True,
        "providers": items,
        "total": len(items),
        "platform_fee_pct": fee_pct,
    }


@router.get("/providers/{provider_user_id}/payout-account")
async def get_provider_payout_account_for_finance(
    provider_user_id: str,
    reveal: bool = False,
    current_user: dict = Depends(get_current_user),
):
    """Finance Staff / Admin inspects a provider's payout details to execute transfer.

    Returns masked data by default; `?reveal=true` decrypts `account_number_enc`
    and writes an explicit audit log entry (NEVER logs raw account numbers).
    """
    check_finance_access(current_user)
    try:
        raw = get_payout_account_raw(provider_user_id)
    except PayoutAccountError as exc:
        raise HTTPException(status_code=503, detail=str(exc))

    if not raw:
        return {"success": True, "payout_account": None}

    try:
        sanitized = sanitize_payout_row(raw, reveal_account_number=reveal)
    except PayoutEncryptionUnavailableError as enc_err:
        raise HTTPException(status_code=503, detail=str(enc_err))
    except PayoutAccountError as exc:
        raise HTTPException(status_code=500, detail=str(exc))

    if reveal:
        AuditService.log(
            action=AuditActions.FINANCE_PAYOUT_ACCOUNT_REVEALED,
            entity_type="provider_payout_account",
            entity_id=provider_user_id,
            actor_id=current_user.get("sub"),
            details={
                "account_number_masked": raw.get("account_number_masked"),
                "payout_mode": raw.get("payout_mode"),
                "actor_role": (current_user.get("role") or "").lower(),
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
        )

    return {"success": True, "payout_account": sanitized}


# ─── 4. Settlements Queue, Batch Creation & Atomic Confirm Transfer ─────────

@router.get("/settlements")
async def list_finance_settlements(
    status: Optional[str] = None,
    provider_user_id: Optional[str] = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    current_user: dict = Depends(get_current_user),
):
    """Full settlement queue across all provider roles."""
    check_finance_access(current_user)
    if not supabase:
        raise HTTPException(status_code=503, detail="Database unavailable.")

    clean_status = (status or "").strip().lower()
    try:
        query = supabase.table("settlements").select("*").order("created_at", desc=True)
        if clean_status and clean_status != "all":
            query = query.eq("status", clean_status)
        if provider_user_id:
            query = query.eq("provider_id", provider_user_id)
        rows = _fetch_all_rows(query)
    except Exception as exc:
        if _is_missing_table_or_col(exc):
            return {"success": True, "items": [], "total": 0, "limit": limit, "offset": offset}
        logger.error(f"Finance settlements fetch failed: {exc}")
        raise HTTPException(status_code=503, detail="Unable to load settlements queue.") from exc

    prov_ids = [str(r["provider_id"]) for r in rows if r.get("provider_id")]
    pay_ids = [str(r["payment_id"]) for r in rows if r.get("payment_id")]
    users_map = _fetch_users_map(prov_ids)
    payout_map = _fetch_payout_accounts_map(prov_ids)

    payments_map: Dict[str, dict] = {}
    for i in range(0, len(pay_ids), 200):
        chunk = pay_ids[i : i + 200]
        try:
            p_rows = _rows(
                supabase.table("payments")
                .select("id, booking_id, receipt_number, gateway, payment_method, status, utr_number")
                .in_("id", chunk)
                .execute()
            )
            for p in p_rows:
                if p.get("id"):
                    payments_map[str(p["id"])] = p
        except Exception:
            pass

    booking_ids = [str(p["booking_id"]) for p in payments_map.values() if p.get("booking_id")]
    bookings_map = _fetch_bookings_map(booking_ids)

    rows.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
    total = len(rows)
    page_rows = rows[offset : offset + limit]

    items: List[Dict[str, Any]] = []
    for s in page_rows:
        uid = str(s.get("provider_id") or "")
        prov = users_map.get(uid) or {}
        pay = payments_map.get(str(s.get("payment_id") or "")) or {}
        bk = bookings_map.get(str(pay.get("booking_id") or "")) or {}
        booking_ref = ""
        if bk:
            booking_ref = str(bk.get("booking_ref") or str(bk.get("id") or "")[:8].upper())
        elif pay.get("booking_id"):
            booking_ref = str(pay["booking_id"])[:8].upper()
        items.append({
            "id": s.get("id"),
            "provider_user_id": uid,
            "provider_name": prov.get("full_name") or "Provider",
            "provider_role": prov.get("role") or "",
            "provider_email": prov.get("email") or "",
            "payment_id": s.get("payment_id"),
            "booking_id": pay.get("booking_id"),
            "booking_ref": booking_ref,
            "receipt_number": pay.get("receipt_number") or "",
            "amount": round(_num(s.get("amount")), 2),
            "currency": s.get("currency") or "INR",
            "status": s.get("status") or "",
            "bank_reference": s.get("bank_reference") or "",
            "notes": s.get("notes") or "",
            "payout_account": payout_map.get(uid),
            "created_at": s.get("created_at"),
            "updated_at": s.get("updated_at"),
            "completed_at": s.get("completed_at"),
        })

    return {
        "success": True,
        "items": items,
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.post("/settlements/create")
async def create_finance_settlement(
    body: CreateSettlementRequest,
    current_user: dict = Depends(get_current_user),
):
    """Create a `pending_payout` settlement batch for any provider with positive balance."""
    check_finance_access(current_user)
    if not supabase:
        raise HTTPException(status_code=503, detail="Database unavailable.")

    provider_uid = (body.provider_user_id or "").strip()
    amount = round(float(body.amount or 0), 2)
    if amount <= 0:
        raise HTTPException(status_code=400, detail="Settlement amount must be greater than zero.")

    u_rows = _rows(
        supabase.table("users")
        .select("id, full_name, role, email, registrant_role, owner_email")
        .eq("id", provider_uid)
        .limit(1)
        .execute()
    )
    if not u_rows:
        raise HTTPException(status_code=404, detail="Provider user not found.")
    provider_user = u_rows[0]

    try:
        w_summary = WalletService.get_summary(provider_uid, limit=1)
    except WalletLedgerError as exc:
        raise HTTPException(status_code=503, detail=str(exc))

    if w_summary.get("on_hold"):
        raise HTTPException(
            status_code=409,
            detail=f"Provider wallet is currently on hold: {w_summary.get('hold_reason') or 'Contact operations'}.",
        )

    available = round(float(w_summary.get("available_to_settle") or 0), 2)
    already_queued = round(float(w_summary.get("pending_payout_queued") or 0), 2)
    max_creatable = round(max(0.0, available - already_queued), 2)

    if available <= 0:
        raise HTTPException(
            status_code=409,
            detail="Provider has no positive withdrawable wallet balance to settle.",
        )
    if amount > max_creatable + 0.01:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Requested amount (₹{amount:.2f}) exceeds unqueued available balance "
                f"(₹{max_creatable:.2f}; wallet=₹{available:.2f}, already_queued=₹{already_queued:.2f})."
            ),
        )

    if body.payment_id:
        p_rows = _rows(
            supabase.table("payments")
            .select("*")
            .eq("id", body.payment_id)
            .limit(1)
            .execute()
        )
        if not p_rows:
            raise HTTPException(status_code=404, detail="Linked payment not found.")
        pay_row = p_rows[0]
        if is_test_or_waived_payment(pay_row) or is_cash_payment(pay_row):
            raise HTTPException(status_code=409, detail="Test, waived, or cash payment cannot be queued for bank settlement.")
        if str(pay_row.get("status") or "").lower() not in ("captured", "settled"):
            raise HTTPException(
                status_code=409,
                detail=f"Payment in status '{pay_row.get('status')}' cannot be settled.",
            )

    settlement_id = str(uuid.uuid4())
    now_iso = datetime.now(timezone.utc).isoformat()
    row = {
        "id": settlement_id,
        "provider_id": provider_uid,
        "payment_id": body.payment_id or None,
        "amount": amount,
        "currency": "INR",
        "status": "pending_payout",
        "bank_reference": "",
        "notes": (body.notes or f"Manual settlement batch created by {(current_user.get('role') or 'accounts').title()}").strip(),
        "created_at": now_iso,
        "updated_at": now_iso,
    }
    try:
        supabase.table("settlements").insert(row).execute()
    except Exception as ins_err:
        if "updated_at" in str(ins_err).lower():
            row.pop("updated_at", None)
            supabase.table("settlements").insert(row).execute()
        else:
            logger.error(f"Could not create settlement batch: {ins_err}")
            raise HTTPException(status_code=500, detail="Could not create settlement batch.")

    AuditService.log(
        action=AuditActions.FINANCE_SETTLEMENT_CREATED,
        entity_type="settlement",
        entity_id=settlement_id,
        actor_id=current_user.get("sub"),
        details={
            "provider_user_id": provider_uid,
            "provider_role": provider_user.get("role"),
            "payment_id": body.payment_id,
            "amount": amount,
            "status": "pending_payout",
            "available_at_creation": available,
            "already_queued_before": already_queued,
            "actor_role": (current_user.get("role") or "").lower(),
            "timestamp": now_iso,
        },
    )

    return {
        "success": True,
        "settlement": row,
        "message": f"Settlement batch of ₹{amount:.2f} queued for {provider_user.get('full_name') or 'provider'}.",
    }


@router.post("/settlements/{settlement_id}/confirm-transfer")
async def finance_confirm_settlement_transfer(
    settlement_id: str,
    body: ConfirmTransferRequest,
    current_user: dict = Depends(get_current_user),
):
    """Accounts Staff / Admin confirms NEFT/IMPS/UPI transfer for a settlement batch."""
    check_finance_access(current_user)
    from app.routers.payments import execute_confirm_settlement_transfer
    return await execute_confirm_settlement_transfer(
        settlement_id=settlement_id,
        bank_reference=body.bank_reference,
        notes=body.notes or "",
        current_user=current_user,
    )


# ─── 5. Cash-on-Visit Commission Receivables ────────────────────────────────

@router.get("/commission-receivables")
async def list_commission_receivables(
    status: str = Query(default="pending"),
    current_user: dict = Depends(get_current_user),
):
    """Track 20% platform commission receivables owed by providers on cash_on_visit bookings."""
    check_finance_access(current_user)
    if not supabase:
        raise HTTPException(status_code=503, detail="Database unavailable.")

    clean_status = (status or "pending").strip().lower()
    try:
        query = supabase.table("provider_commission_receivables").select("*").order("created_at", desc=True)
        if clean_status and clean_status != "all":
            query = query.eq("status", clean_status)
        rows = _fetch_all_rows(query)
    except Exception as exc:
        if _is_missing_table_or_col(exc):
            return {"success": True, "items": [], "total": 0}
        logger.error(f"Commission receivables fetch failed: {exc}")
        raise HTTPException(status_code=503, detail="Unable to load commission receivables.") from exc

    prov_ids = [str(r["provider_user_id"]) for r in rows if r.get("provider_user_id")]
    booking_ids = [str(r["booking_id"]) for r in rows if r.get("booking_id")]
    users_map = _fetch_users_map(prov_ids)
    bookings_map = _fetch_bookings_map(booking_ids)

    items = []
    for r in rows:
        prov = users_map.get(str(r.get("provider_user_id") or "")) or {}
        bk = bookings_map.get(str(r.get("booking_id") or "")) or {}
        booking_ref = str(bk.get("booking_ref") or str(r.get("booking_id") or "")[:8].upper())
        items.append({
            "id": r.get("id"),
            "provider_user_id": r.get("provider_user_id"),
            "provider_name": prov.get("full_name") or "Provider",
            "provider_role": prov.get("role") or bk.get("provider_type") or "",
            "booking_id": r.get("booking_id"),
            "booking_ref": booking_ref,
            "service_type": bk.get("service_type") or "",
            "gross_amount": round(_num(r.get("gross_amount")), 2),
            "commission_pct": round(_num(r.get("commission_pct")), 2),
            "commission_amount": round(_num(r.get("commission_amount")), 2),
            "status": r.get("status") or "",
            "notes": r.get("notes") or "",
            "settled_at": r.get("settled_at"),
            "created_at": r.get("created_at"),
        })

    return {"success": True, "items": items, "total": len(items)}


@router.post("/commission-receivables/{receivable_id}/mark-settled")
async def mark_commission_receivable_settled(
    receivable_id: str,
    body: MarkCommissionSettledRequest,
    current_user: dict = Depends(get_current_user),
):
    """Close a pending cash_on_visit 20% commission receivable with payment reference."""
    check_finance_access(current_user)
    if not supabase:
        raise HTTPException(status_code=503, detail="Database unavailable.")

    clean_ref = (body.payment_reference or "").strip()
    if len(clean_ref) < 3:
        raise HTTPException(status_code=400, detail="A valid payment reference is required.")

    rows = _rows(
        supabase.table("provider_commission_receivables")
        .select("*")
        .eq("id", receivable_id)
        .limit(1)
        .execute()
    )
    if not rows:
        raise HTTPException(status_code=404, detail="Commission receivable not found.")
    existing = rows[0]
    if str(existing.get("status") or "").lower() != "pending":
        raise HTTPException(
            status_code=409,
            detail=f"Receivable is already in status '{existing.get('status')}'.",
        )

    now_iso = datetime.now(timezone.utc).isoformat()
    note_suffix = f" | Settled ref: {clean_ref}" + (f" ({body.notes.strip()})" if body.notes and body.notes.strip() else "")
    new_notes = ((existing.get("notes") or "") + note_suffix).strip()

    upd_res = (
        supabase.table("provider_commission_receivables")
        .update({
            "status": "settled",
            "notes": new_notes,
            "settled_at": now_iso,
            "updated_at": now_iso,
        })
        .eq("id", receivable_id)
        .eq("status", "pending")
        .execute()
    )
    if not (upd_res.data or []):
        raise HTTPException(status_code=409, detail="Receivable was already updated by another request.")

    AuditService.log(
        action=AuditActions.FINANCE_COMMISSION_SETTLED,
        entity_type="provider_commission_receivable",
        entity_id=receivable_id,
        actor_id=current_user.get("sub"),
        details={
            "provider_user_id": existing.get("provider_user_id"),
            "booking_id": existing.get("booking_id"),
            "commission_amount": round(_num(existing.get("commission_amount")), 2),
            "old_status": "pending",
            "new_status": "settled",
            "payment_reference": clean_ref,
            "actor_role": (current_user.get("role") or "").lower(),
            "timestamp": now_iso,
        },
    )

    return {
        "success": True,
        "id": receivable_id,
        "status": "settled",
        "payment_reference": clean_ref,
        "settled_at": now_iso,
    }


# ─── 6. Manual Bank/UPI Refunds (merchant_upi_qr) ───────────────────────────

@router.get("/manual-refunds")
async def list_manual_refunds(
    status: str = Query(default="manual_pending"),
    current_user: dict = Depends(get_current_user),
):
    """List manual bank/UPI refunds for `merchant_upi_qr` payments."""
    check_finance_access(current_user)
    if not supabase:
        raise HTTPException(status_code=503, detail="Database unavailable.")

    clean_status = (status or "manual_pending").strip().lower()
    try:
        query = (
            supabase.table("payment_refunds")
            .select("*")
            .eq("gateway", "merchant_upi_qr")
            .order("created_at", desc=True)
        )
        if clean_status and clean_status != "all":
            query = query.eq("status", clean_status)
        rows = _fetch_all_rows(query)
    except Exception as exc:
        if _is_missing_table_or_col(exc):
            return {"success": True, "items": [], "total": 0}
        logger.error(f"Manual refunds fetch failed: {exc}")
        raise HTTPException(status_code=503, detail="Unable to load manual refunds queue.") from exc

    pat_ids = [str(r["patient_id"]) for r in rows if r.get("patient_id")]
    booking_ids = [str(r["booking_id"]) for r in rows if r.get("booking_id")]
    pay_ids = [str(r["payment_id"]) for r in rows if r.get("payment_id")]
    users_map = _fetch_users_map(pat_ids)
    bookings_map = _fetch_bookings_map(booking_ids)

    payments_map: Dict[str, dict] = {}
    for i in range(0, len(pay_ids), 200):
        chunk = pay_ids[i : i + 200]
        try:
            p_rows = _rows(
                supabase.table("payments")
                .select("id, provider_id, amount, utr_number, payer_upi_id, status, wallet_credited")
                .in_("id", chunk)
                .execute()
            )
            for p in p_rows:
                if p.get("id"):
                    payments_map[str(p["id"])] = p
        except Exception:
            pass

    credited_bookings: set[str] = set()
    if booking_ids:
        try:
            wt_rows = _rows(
                supabase.table("wallet_transactions")
                .select("booking_id")
                .in_("booking_id", sorted(set(booking_ids)))
                .eq("direction", "credit")
                .eq("reason", "service_payout")
                .execute()
            )
            credited_bookings = {str(w["booking_id"]) for w in wt_rows if w.get("booking_id")}
        except Exception:
            pass

    items = []
    for r in rows:
        pat = users_map.get(str(r.get("patient_id") or "")) or {}
        bk = bookings_map.get(str(r.get("booking_id") or "")) or {}
        pay = payments_map.get(str(r.get("payment_id") or "")) or {}
        bid = str(r.get("booking_id") or "")
        items.append({
            "id": r.get("id"),
            "payment_id": r.get("payment_id"),
            "booking_id": bid or None,
            "booking_ref": str(bk.get("booking_ref") or bid[:8].upper()),
            "patient_id": r.get("patient_id"),
            "patient_name": pat.get("full_name") or "Patient",
            "patient_phone_masked": mask_phone(pat.get("mobile")),
            "amount": round(_num(r.get("amount")), 2),
            "original_utr": pay.get("utr_number") or "",
            "payer_upi_id": pay.get("payer_upi_id") or "",
            "refund_utr": r.get("gateway_refund_id") or "",
            "reason": r.get("reason") or "",
            "status": r.get("status") or "",
            "provider_credited": bool(pay.get("wallet_credited") or (bid and bid in credited_bookings)),
            "payment_was_settled": str(pay.get("status") or "").lower() == "settled",
            "created_at": r.get("created_at"),
            "updated_at": r.get("updated_at"),
        })

    return {"success": True, "items": items, "total": len(items)}


@router.post("/manual-refunds/{refund_id}/complete")
async def complete_manual_refund(
    refund_id: str,
    body: CompleteManualRefundRequest,
    current_user: dict = Depends(get_current_user),
):
    """Mark a `manual_pending` UPI QR refund completed with UTR & handle wallet clawback."""
    check_finance_access(current_user)
    if not supabase:
        raise HTTPException(status_code=503, detail="Database unavailable.")

    clean_utr = (body.refund_utr or "").strip()
    if len(clean_utr) < 3 or len(clean_utr) > 120:
        raise HTTPException(status_code=400, detail="A valid refund UTR reference (3–120 chars) is required.")

    actor_id = current_user.get("sub")
    now_iso = datetime.now(timezone.utc).isoformat()
    fee_pct = _fee_pct()

    rows = _rows(
        supabase.table("payment_refunds")
        .select("*")
        .eq("id", refund_id)
        .limit(1)
        .execute()
    )
    if not rows:
        raise HTTPException(status_code=404, detail="Manual refund record not found.")
    existing = rows[0]

    if str(existing.get("status") or "").lower() != "manual_pending":
        raise HTTPException(
            status_code=409,
            detail=f"Refund is in status '{existing.get('status')}', not 'manual_pending'.",
        )

    upd_res = (
        supabase.table("payment_refunds")
        .update({
            "status": "completed",
            "gateway_refund_id": clean_utr,
            "updated_at": now_iso,
        })
        .eq("id", refund_id)
        .eq("status", "manual_pending")
        .execute()
    )
    if not (upd_res.data or []):
        raise HTTPException(status_code=409, detail="Refund was already completed by another request.")

    payment_id = existing.get("payment_id")
    booking_id = existing.get("booking_id")
    refund_amount = round(_num(existing.get("amount")), 2)
    clawback_result: Optional[Dict[str, Any]] = None

    pay_rows = _rows(
        supabase.table("payments")
        .select("*")
        .eq("id", payment_id)
        .limit(1)
        .execute()
    ) if payment_id else []
    payment = pay_rows[0] if pay_rows else None

    if payment:
        provider_uid = payment.get("provider_id")
        is_settled_payment = str(payment.get("status") or "").lower() == "settled"
        has_service_payout_tx = False
        payout_tx_amount = 0.0
        if provider_uid and booking_id:
            try:
                wt_rows = _rows(
                    supabase.table("wallet_transactions")
                    .select("id, amount")
                    .eq("booking_id", booking_id)
                    .eq("direction", "credit")
                    .eq("reason", "service_payout")
                    .limit(1)
                    .execute()
                )
                if wt_rows:
                    has_service_payout_tx = True
                    payout_tx_amount = round(_num(wt_rows[0].get("amount")), 2)
            except Exception as wt_err:
                logger.warning(f"Manual refund clawback check failed for {booking_id}: {wt_err}")

        if is_settled_payment or has_service_payout_tx:
            default_clawback = round(refund_amount * (1.0 - (fee_pct / 100.0)), 2)
            clawback_amount = (
                min(payout_tx_amount, default_clawback)
                if (has_service_payout_tx and payout_tx_amount > 0)
                else default_clawback
            )
            if provider_uid and clawback_amount > 0:
                clawback_result = WalletService.debit(
                    provider_user_id=provider_uid,
                    amount=clawback_amount,
                    reason="refund_clawback",
                    booking_id=booking_id,
                    notes=f"Manual refund clawback UTR {clean_utr} (refund {refund_id}, payment {payment_id})",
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
                        "refund_utr": clean_utr,
                        "payment_was_settled": is_settled_payment,
                        "refund_amount": refund_amount,
                        "clawback_amount": clawback_amount,
                        "clawback_result": clawback_result,
                    },
                )
            except Exception:
                pass

        # Mark payment 'refunded' if cumulative non-failed refunds cover captured amount
        try:
            all_refs = _rows(
                supabase.table("payment_refunds")
                .select("amount, status")
                .eq("payment_id", payment_id)
                .in_("status", ["initiated", "processing", "completed", "manual_pending"])
                .execute()
            )
            total_ref = round(sum(_num(rr.get("amount")) for rr in all_refs), 2)
            captured_total = round(_num(payment.get("amount")), 2)
            if captured_total > 0 and total_ref + 0.01 >= captured_total:
                supabase.table("payments").update({
                    "status": "refunded",
                    "updated_at": now_iso,
                }).eq("id", payment_id).execute()
        except Exception:
            pass

    # Resolve open manual_upi_qr_refund_required alert
    try:
        supabase.table("ops_alerts").update({
            "status": "resolved",
            "resolved_at": now_iso,
            "resolved_by": actor_id,
        }).eq("entity_type", "payment_refund").eq("entity_id", refund_id).eq(
            "alert_type", "manual_upi_qr_refund_required"
        ).eq("status", "open").execute()
    except Exception:
        pass

    AuditService.log(
        action=AuditActions.FINANCE_MANUAL_REFUND_COMPLETED,
        entity_type="payment_refund",
        entity_id=refund_id,
        actor_id=actor_id,
        details={
            "payment_id": payment_id,
            "booking_id": booking_id,
            "amount": refund_amount,
            "old_status": "manual_pending",
            "new_status": "completed",
            "refund_utr": clean_utr,
            "notes": (body.notes or "").strip(),
            "clawback_result": clawback_result,
            "actor_role": (current_user.get("role") or "").lower(),
            "timestamp": now_iso,
        },
    )

    if existing.get("patient_id"):
        try:
            from app.services.notification_engine import NotificationEngine
            await NotificationEngine.send_multi(
                user_id=str(existing["patient_id"]),
                channels=["in_app", "push", "email"],
                title="Refund Processed",
                body=(
                    f"Your manual refund of ₹{refund_amount:.2f} has been transferred. "
                    f"Refund UTR / reference: {clean_utr}."
                ),
                data={
                    "type": "refund_completed",
                    "refund_id": refund_id,
                    "booking_id": booking_id,
                    "amount": refund_amount,
                    "refund_utr": clean_utr,
                },
            )
        except Exception as n_err:
            logger.warning(f"Patient refund completed notification failed: {n_err}")

    return {
        "success": True,
        "refund_id": refund_id,
        "status": "completed",
        "refund_utr": clean_utr,
        "amount": refund_amount,
        "clawback": clawback_result,
    }
