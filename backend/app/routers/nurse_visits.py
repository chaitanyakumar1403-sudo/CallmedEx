"""
Home Nursing Services, Coverage, Booking, Roster & Clinical Documentation Router (§5.6 & §12.1)
- Patient-facing nursing services, locality coverage & slot radar, single/daily series bookings
- Nurse-facing 14-day roster & leave self-service
- Clinical visit vitals, wound care notes & IV infusion logs
"""
import logging
import math
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Optional, Dict, Any, List
from urllib.parse import urlparse
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.database import supabase
from app.middleware.auth import get_current_user, get_optional_current_user
from app.services.nurse_dispatch import (
    CLOSED_DISPATCH_STATUSES,
    IST,
    NurseDispatchService,
    NurseServiceError,
    _extract_slot_hhmm,
    _parse_hhmm_to_minutes,
    get_nursing_catalog,
)
from app.utils.db_helpers import _rows

logger = logging.getLogger(__name__)


def _today_ist() -> date:
    """Return today's calendar date in IST (UTC+05:30)."""
    return datetime.now(IST).date()


# Clinical documentation & vitals routes (existing prefix preserved)
router = APIRouter(prefix="/api/nurse/visits", tags=["Home Nursing Visits (§5.6)"])

# End-to-end patient booking, locality coverage & nurse roster routes
nurse_router = APIRouter(prefix="/api/nurse", tags=["Home Nursing Services & Scheduling"])


# ─── Schemas ─────────────────────────────────────────────────────────────────

class NurseVitalsLogRequest(BaseModel):
    vitals: Dict[str, Any] = Field(
        default={},
        description="Recorded patient vitals: bp_systolic, bp_diastolic, heart_rate, spo2, temperature_f, blood_glucose"
    )
    wound_care_notes: Optional[str] = None
    iv_logs: Optional[Dict[str, Any]] = None
    procedure_notes: Optional[str] = None
    attachment_url: Optional[str] = None


class NurseBookingRequest(BaseModel):
    service_id: str
    patient_lat: float
    patient_lng: float
    patient_address: str
    patient_address_details: Optional[dict] = None
    city: Optional[str] = ""
    district: Optional[str] = ""
    booking_date: Optional[str] = None       # YYYY-MM-DD (IST)
    slot_time: Optional[str] = "NOW"         # "NOW" or "HH:MM"
    urgency: str = "auto"                    # "auto" | "urgent" | "scheduled"
    repeat_days: int = Field(default=1, ge=1, le=30)
    repeat_frequency: str = "daily"          # "daily" | "alternate_days"
    family_member_id: Optional[str] = None
    notes: str = ""
    payment_method: str = "online"           # "online" | "cash_on_visit" | "test_bypass" | "merchant_upi_qr"


class NurseCancelRequest(BaseModel):
    cancel_series: bool = False
    reason: Optional[str] = "Cancelled by patient"


class NurseAvailabilityRequest(BaseModel):
    date: str                                # YYYY-MM-DD
    status: str = "available"                # available | half_day | leave | unavailable
    shift_window: str = "all_day"            # all_day | morning | evening


class NurseSessionCompleteRequest(BaseModel):
    cash_collected: bool = False
    vitals: Optional[Dict[str, Any]] = None
    wound_care_notes: Optional[str] = None
    iv_logs: Optional[Dict[str, Any]] = None
    procedure_notes: Optional[str] = None
    attachment_url: Optional[str] = None


class NurseRatingRequest(BaseModel):
    stars: int = Field(..., ge=1, le=5)
    comment: str = ""


def _record_nurse_booking_history(
    booking_id: str,
    old_status: str,
    new_status: str,
    changed_by: Optional[str] = None,
    notes: str = "",
) -> None:
    if not supabase:
        return
    valid_by = None
    audit_notes = notes
    if changed_by:
        try:
            uuid.UUID(str(changed_by))
            valid_by = str(changed_by)
        except (ValueError, AttributeError):
            audit_notes = f"[{changed_by}] {notes}".strip()
    try:
        supabase.table("booking_history").insert({
            "id": str(uuid.uuid4()),
            "booking_id": booking_id,
            "old_status": old_status,
            "new_status": new_status,
            "changed_by": valid_by,
            "notes": audit_notes,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }).execute()
    except Exception as he:
        logger.warning(f"Failed to record booking_history for nurse booking {booking_id}: {he}")


async def cancel_nurse_booking_core(
    *,
    booking_id: str,
    actor_user_id: str,
    actor_role: str,
    cancel_series: bool = False,
    reason: str = "Cancelled by patient",
) -> dict:
    """Unified nursing booking cancellation helper shared by /api/nurse and /api/dispatch."""
    if not supabase:
        raise HTTPException(status_code=503, detail="Database unavailable.")

    b_rows = _rows(
        supabase.table("bookings")
        .select("*")
        .eq("id", booking_id)
        .limit(1)
        .execute()
    )
    if not b_rows:
        raise HTTPException(status_code=404, detail="Booking not found.")
    primary = b_rows[0]

    # Resolve assigned nurse from booking OR active dispatch_requests for ownership check
    assigned_nurse_uid = primary.get("provider_id") or primary.get("assigned_nurse_id")
    if not assigned_nurse_uid:
        try:
            dr_owner = _rows(
                supabase.table("dispatch_requests")
                .select("assigned_provider_id")
                .eq("booking_id", booking_id)
                .order("created_at", desc=True)
                .limit(1)
                .execute()
            )
            if dr_owner and dr_owner[0].get("assigned_provider_id"):
                assigned_nurse_uid = dr_owner[0]["assigned_provider_id"]
        except Exception:
            pass

    role_l = (actor_role or "").lower()
    is_patient = primary.get("patient_id") == actor_user_id
    is_assigned_nurse = assigned_nurse_uid is not None and assigned_nurse_uid == actor_user_id
    is_admin = role_l == "admin"
    if not (is_patient or is_assigned_nurse or is_admin):
        raise HTTPException(status_code=403, detail="Not authorized to cancel this booking.")

    if cancel_series and primary.get("series_id"):
        target_rows = _rows(
            supabase.table("bookings")
            .select("*")
            .eq("series_id", primary["series_id"])
            .execute()
        )
        if not target_rows:
            target_rows = [primary]
    else:
        target_rows = [primary]

    active_targets = [r for r in target_rows if (r.get("status") or "").lower() != "cancelled"]
    if not active_targets:
        return {
            "success": True,
            "already_cancelled": True,
            "cancelled_count": 0,
            "booking_ids": [r["id"] for r in target_rows],
            "refund_results": [],
            "message": "Booking was already cancelled.",
        }

    clean_reason = (reason or "").strip() or "Cancelled by patient"
    now_iso = datetime.now(timezone.utc).isoformat()
    effective_role = "admin" if is_admin else ("nurse" if is_assigned_nurse and not is_patient else "patient")

    cancellable: List[tuple] = []
    for b in active_targets:
        st = (b.get("status") or "").lower()
        drs = _rows(
            supabase.table("dispatch_requests")
            .select("id, status, assigned_provider_id")
            .eq("booking_id", b["id"])
            .execute()
        )
        live_dr_status = None
        for d in drs:
            ds = (d.get("status") or "").lower()
            if ds in ("arrived", "in_progress", "completed"):
                live_dr_status = ds
                break
        eff_st = live_dr_status or st
        if eff_st in ("arrived", "in_progress", "completed"):
            if not cancel_series:
                raise HTTPException(
                    status_code=400,
                    detail=f"Cannot cancel a nursing visit that is already '{eff_st}'.",
                )
            continue
        cancellable.append((b, drs))

    if not cancellable:
        raise HTTPException(status_code=400, detail="No cancellable nursing visits remain in this series.")

    cancelled_ids: List[str] = []
    transitioned: List[dict] = []
    notified_nurse_ids: set = set()
    if assigned_nurse_uid:
        notified_nurse_ids.add(assigned_nurse_uid)

    for b, drs in cancellable:
        tid = b["id"]
        old_st = b.get("status") or ""
        note_suffix = f"\n[{now_iso}] Cancelled: {clean_reason}"
        upd_res = (
            supabase.table("bookings")
            .update({
                "status": "cancelled",
                "notes": ((b.get("notes") or "") + note_suffix).strip(),
                "updated_at": now_iso,
            })
            .eq("id", tid)
            .neq("status", "cancelled")
            .execute()
        )
        if not _rows(upd_res):
            continue

        transitioned.append(b)
        cancelled_ids.append(tid)

        try:
            for dr in drs:
                if dr.get("assigned_provider_id"):
                    notified_nurse_ids.add(dr["assigned_provider_id"])
                if (dr.get("status") or "").lower() not in CLOSED_DISPATCH_STATUSES:
                    supabase.table("dispatch_requests").update({
                        "status": "cancelled",
                        "cancel_reason": clean_reason,
                        "updated_at": now_iso,
                    }).eq("id", dr["id"]).execute()
                supabase.table("dispatch_offers").update({
                    "status": "expired",
                    "responded_at": now_iso,
                }).eq("dispatch_request_id", dr["id"]).eq("status", "pending").execute()
        except Exception as de:
            logger.warning(f"Failed closing dispatch on cancel for nurse booking {tid}: {de}")

        _record_nurse_booking_history(tid, old_st, "cancelled", actor_user_id, clean_reason)

    if not transitioned:
        return {
            "success": True,
            "already_cancelled": True,
            "cancelled_count": 0,
            "booking_ids": [b["id"] for b, _ in cancellable],
            "refund_results": [],
            "message": "Booking was already cancelled.",
        }

    # Refunds (idempotent, skipping non-real-funds; flags pending QR and creates
    # manual_pending payment_refunds row for captured Merchant UPI QR payments!)
    from app.services.payment import PaymentService

    non_refundable_gateways = {
        "test_bypass", "waived", "cash", "cash_on_visit",
        "pay_on_visit",
    }
    refund_results: List[dict] = []
    for b in transitioned:
        pay_status = (b.get("payment_status") or "").lower()
        pay_method = (b.get("payment_method") or "").lower()
        if pay_status == "qr_submitted_unverified":
            try:
                rf = PaymentService.initiate_refund(
                    booking_id=b["id"],
                    reason=clean_reason,
                    actor_id=actor_user_id,
                    actor_role=effective_role,
                    cancel_fee_override=0.0,
                )
                refund_results.append(rf)
            except Exception as rf_err:
                logger.warning(f"Could not flag unverified QR payment for cancelled nurse booking {b['id']}: {rf_err}")
            continue
        if pay_status != "paid":
            continue
        if pay_method in non_refundable_gateways:
            refund_results.append({
                "success": True,
                "skipped": True,
                "booking_id": b["id"],
                "gateway": pay_method,
                "reason": "no_real_funds_captured",
            })
            continue
        captured_payment = None
        try:
            captured_payment = PaymentService._find_captured_payment_for_booking(b)
        except Exception as cp_err:
            logger.warning(f"Could not inspect captured payment for nurse booking {b['id']}: {cp_err}")
        captured_gw = str((captured_payment or {}).get("gateway") or (captured_payment or {}).get("payment_method") or "").strip().lower()
        if captured_gw in non_refundable_gateways:
            refund_results.append({
                "success": True,
                "skipped": True,
                "booking_id": b["id"],
                "gateway": captured_gw,
                "reason": "no_real_funds_captured",
            })
            continue
        try:
            rf = PaymentService.initiate_refund(
                booking_id=b["id"],
                reason=clean_reason,
                actor_id=actor_user_id,
                actor_role=effective_role,
                cancel_fee_override=0.0,
            )
            refund_results.append(rf)
        except Exception as rf_err:
            logger.error(f"Auto-refund failed for cancelled nurse booking {b['id']}: {rf_err}")
            refund_results.append({
                "success": False,
                "booking_id": b["id"],
                "status": "failed",
                "error": str(rf_err),
            })

    # Notifications (in_app + push + email) — never rolls back a successful cancellation
    from app.services.notification_engine import NotificationEngine
    from app.services.push import CHANNEL_APPOINTMENTS
    from app.services.email import EmailService

    recipients: List[tuple] = []
    if effective_role == "patient":
        for nuid in notified_nurse_ids:
            recipients.append((nuid, "provider", "Home Nursing Visit Cancelled", f"A patient cancelled their home nursing visit ({len(cancelled_ids)} visit{'s' if len(cancelled_ids) > 1 else ''}). Reason: {clean_reason}", "/dashboard/nurse"))
    else:
        if primary.get("patient_id"):
            recipients.append((primary["patient_id"], "patient", "Home Nursing Visit Cancelled", f"Your home nursing visit ({len(cancelled_ids)} visit{'s' if len(cancelled_ids) > 1 else ''}) was cancelled. Reason: {clean_reason}", "/dashboard/patient"))

    for rec_uid, rec_role, n_title, n_body, action_url in recipients:
        try:
            await NotificationEngine.send_multi(
                user_id=rec_uid,
                channels=["in_app", "push"],
                title=n_title,
                body=n_body,
                data={
                    "booking_id": booking_id,
                    "cancelled_ids": cancelled_ids,
                    "service_type": "nurse_visit",
                    "type": "booking_cancelled",
                    "action_url": action_url,
                    "channel_id": CHANNEL_APPOINTMENTS,
                },
            )
        except Exception as ne:
            logger.warning(f"Nurse cancel notification failed for {rec_uid}: {ne}")

        try:
            u_rows = _rows(supabase.table("users").select("full_name, email").eq("id", rec_uid).limit(1).execute())
            if u_rows and u_rows[0].get("email"):
                EmailService.send_booking_alert_email(
                    to_email=u_rows[0]["email"],
                    recipient_role=rec_role,
                    recipient_name=u_rows[0].get("full_name") or ("Nurse" if rec_role == "provider" else "Patient"),
                    booking_details={
                        "booking_id": booking_id,
                        "service_type": "nurse_visit",
                        "slot_time": primary.get("slot_start") or "",
                        "notes": f"CANCELLED: {clean_reason}",
                        "amount": float(primary.get("final_amount") or primary.get("total_price") or 0),
                        "provider_role": "nurse",
                        "action_url": action_url,
                    },
                )
        except Exception as ee:
            logger.warning(f"Nurse cancel email failed for {rec_uid}: {ee}")

    return {
        "success": True,
        "already_cancelled": False,
        "cancelled_count": len(cancelled_ids),
        "booking_ids": cancelled_ids,
        "refund_results": refund_results,
        "message": f"Cancelled {len(cancelled_ids)} nursing visit(s).",
    }


# ─── Patient-Facing Coverage & Booking Endpoints ─────────────────────────────

@nurse_router.get("/services")
async def list_nursing_services():
    """Return CallMedex canonical nursing procedures, durations, and transparent tariffs."""
    return {"success": True, "services": get_nursing_catalog()}


@nurse_router.get("/coverage")
async def check_nurse_coverage(
    lat: float = Query(..., description="Patient latitude"),
    lng: float = Query(..., description="Patient longitude"),
    target_date: Optional[str] = Query(None, description="YYYY-MM-DD (IST)"),
    city: Optional[str] = Query(None),
    district: Optional[str] = Query(None),
    service_id: Optional[str] = Query(None),
    current_user: Optional[dict] = Depends(get_optional_current_user),
):
    """
    Real-time locality coverage check & available nurse time slots.
    Zero nurse PII is exposed before acceptance.
    """
    if not (math.isfinite(lat) and math.isfinite(lng)) or not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
        raise HTTPException(status_code=422, detail="Coordinates must be finite values within valid latitude/longitude bounds.")
    if target_date:
        try:
            date.fromisoformat(target_date.strip())
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid target_date format. Use YYYY-MM-DD.")
    try:
        return await NurseDispatchService.check_coverage_and_slots(
            patient_lat=lat,
            patient_lng=lng,
            target_date=target_date,
            city=city,
            district=district,
            service_id=service_id,
        )
    except NurseServiceError as nse:
        raise HTTPException(status_code=nse.status_code, detail=nse.message)


@nurse_router.post("/bookings")
async def create_nurse_booking(
    req: NurseBookingRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    Book a one-time or recurring multi-day home nursing visit (e.g. Daily Dressing).
    Auto-selects Live Urgent Radar (<1 hr today) or Tiered Nearest Advance Assignment.
    """
    if current_user.get("role") != "patient":
        raise HTTPException(status_code=403, detail="Only patients can book nursing visits.")

    if req.payment_method not in ("online", "cash_on_visit", "test_bypass", "merchant_upi_qr"):
        raise HTTPException(status_code=400, detail="Invalid payment method.")

    try:
        res = await NurseDispatchService.create_nurse_booking(
            patient_id=current_user["sub"],
            service_id=req.service_id,
            patient_lat=req.patient_lat,
            patient_lng=req.patient_lng,
            patient_address=req.patient_address,
            patient_address_details=req.patient_address_details,
            city=req.city,
            district=req.district,
            booking_date=req.booking_date,
            slot_time=req.slot_time,
            urgency=req.urgency,
            repeat_days=req.repeat_days,
            repeat_frequency=req.repeat_frequency,
            family_member_id=req.family_member_id,
            notes=req.notes,
            payment_method=req.payment_method,
        )
        if not res.get("success"):
            if res.get("no_coverage"):
                raise HTTPException(status_code=422, detail=res.get("message"))
            raise HTTPException(status_code=400, detail=res.get("message", "Booking failed"))
        return res
    except NurseServiceError as nse:
        raise HTTPException(status_code=nse.status_code, detail=nse.message)
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as exc:
        logger.error(f"create_nurse_booking failed: {exc}")
        raise HTTPException(status_code=500, detail="Could not create nursing booking.")


@nurse_router.post("/bookings/{booking_id}/cancel")
async def cancel_nurse_booking(
    booking_id: str,
    body: Optional[NurseCancelRequest] = None,
    current_user: dict = Depends(get_current_user),
):
    """Cancel a nursing visit (or full recurring series) and release any active dispatch."""
    return await cancel_nurse_booking_core(
        booking_id=booking_id,
        actor_user_id=current_user["sub"],
        actor_role=current_user.get("role") or "patient",
        cancel_series=bool(body and body.cancel_series),
        reason=(body.reason if body else None) or "Cancelled by patient",
    )


# ─── Unified Completion, Rating & Receivables ────────────────────────────────

@nurse_router.post("/sessions/{booking_id}/complete")
async def complete_nurse_session(
    booking_id: str,
    body: Optional[NurseSessionCompleteRequest] = None,
    current_user: dict = Depends(get_current_user),
):
    """Unified home nursing session completion with OTP check, optimistic lock, and 80/20 settlement."""
    if not supabase:
        raise HTTPException(status_code=503, detail="Database unavailable.")

    caller_uid = current_user["sub"]
    caller_role = (current_user.get("role") or "").lower()
    if caller_role not in ("nurse", "admin"):
        raise HTTPException(status_code=403, detail="Only the assigned nurse or admin can complete this visit.")

    req = body or NurseSessionCompleteRequest()
    booking = _load_visit_booking(booking_id)

    if (booking.get("service_type") or "").lower() != "nurse_visit":
        raise HTTPException(status_code=400, detail="This endpoint is for home nursing visits only.")

    assigned_uid = booking.get("provider_id") or booking.get("assigned_nurse_id") or booking.get("assigned_provider_id")
    if not assigned_uid:
        raise HTTPException(status_code=409, detail="No nurse is assigned to this booking.")
    if assigned_uid == booking.get("patient_id"):
        raise HTTPException(status_code=409, detail="Invalid nurse assignment (provider cannot equal patient).")
    if caller_role != "admin" and caller_uid != assigned_uid:
        raise HTTPException(status_code=403, detail="Only the assigned nurse can complete this visit.")

    # Validate clinical payload upfront before mutating booking state
    validated_vitals = _validate_vitals_ranges(req.vitals or {})
    validated_attachment_url = _validate_attachment_url(req.attachment_url)

    prev_status = (booking.get("status") or "").lower()
    if prev_status in ("cancelled", "expired", "slot_rejected"):
        raise HTTPException(status_code=409, detail=f"Cannot complete a {prev_status} booking.")

    from app.services.payment_controls import is_booking_payment_access_allowed
    pay_ok, pay_reason = is_booking_payment_access_allowed(booking)
    if not pay_ok:
        raise HTTPException(status_code=402, detail=pay_reason)

    drs = _rows(
        supabase.table("dispatch_requests")
        .select("*")
        .eq("booking_id", booking_id)
        .order("created_at", desc=True)
        .execute()
    )
    active_dispatch = drs[0] if drs else None
    otp_verified_ok = any(
        (d.get("status") or "").lower() in ("in_progress", "completed")
        for d in drs
    )
    if not otp_verified_ok:
        raise HTTPException(
            status_code=409,
            detail="Nursing visit cannot be completed before OTP arrival verification starts the session.",
        )

    now_iso = datetime.now(timezone.utc).isoformat()
    already_completed = (prev_status == "completed")

    pay_method = (booking.get("payment_method") or "online").lower()
    pay_status = (booking.get("payment_status") or "pending").lower()
    is_cash_visit = (
        pay_method == "cash_on_visit"
        or pay_status in ("pay_on_visit", "cash_collected", "cash_pending")
    )

    booking_updates: Dict[str, Any] = {"updated_at": now_iso}
    if not already_completed:
        booking_updates["status"] = "completed"

    cash_status = None
    if is_cash_visit:
        cash_status = "cash_collected" if req.cash_collected else "cash_pending"
        booking_updates["payment_status"] = cash_status

    if not already_completed:
        upd_res = (
            supabase.table("bookings")
            .update(booking_updates)
            .eq("id", booking_id)
            .not_.in_("status", ["completed", "cancelled", "expired", "slot_rejected"])
            .execute()
        )
        if not _rows(upd_res):
            re_read = _rows(supabase.table("bookings").select("status").eq("id", booking_id).limit(1).execute())
            if re_read and (re_read[0].get("status") or "").lower() == "completed":
                already_completed = True
            else:
                raise HTTPException(status_code=409, detail="Booking status changed concurrently. Please refresh and retry.")
    else:
        supabase.table("bookings").update(booking_updates).eq("id", booking_id).execute()

    if active_dispatch and (active_dispatch.get("status") or "").lower() == "in_progress":
        try:
            supabase.table("dispatch_requests").update({
                "status": "completed",
                "completed_at": now_iso,
                "updated_at": now_iso,
            }).eq("id", active_dispatch["id"]).execute()
        except Exception as de:
            logger.warning(f"Failed marking nurse dispatch completed for booking {booking_id}: {de}")

    # Server-side 80/20 settlement math (live platform_fee_pct)
    from app.services.marketplace import PricingService
    from app.services.payment import PaymentService
    from app.services.wallet import WalletService

    fee_pct = PricingService.platform_fee_pct()
    gross_amount = round(float(
        booking.get("final_amount")
        if booking.get("final_amount") is not None
        else (booking.get("total_price") or 0)
    ), 2)
    platform_fee = round(gross_amount * (fee_pct / 100.0), 2)
    provider_share = round(gross_amount - platform_fee, 2)

    payout_summary: Dict[str, Any]
    if is_cash_visit:
        receivable_recorded = False
        if req.cash_collected and pay_status not in ("test_bypass", "waived") and gross_amount > 0:
            recv_row = {
                "id": str(uuid.uuid4()),
                "provider_user_id": assigned_uid,
                "booking_id": booking_id,
                "gross_amount": gross_amount,
                "commission_pct": round(fee_pct, 2),
                "commission_amount": platform_fee,
                "status": "pending",
                "notes": f"Doorstep cash_on_visit nursing commission receivable ({round(fee_pct, 2)}% of ₹{gross_amount:.2f})",
                "created_at": now_iso,
                "updated_at": now_iso,
            }
            try:
                existing_recv = _rows(
                    supabase.table("provider_commission_receivables")
                    .select("id")
                    .eq("booking_id", booking_id)
                    .limit(1)
                    .execute()
                )
                if existing_recv:
                    receivable_recorded = True
                else:
                    supabase.table("provider_commission_receivables").insert(recv_row).execute()
                    receivable_recorded = True
            except Exception as recv_err:
                if "23505" in str(recv_err) or "duplicate key" in str(recv_err).lower():
                    receivable_recorded = True
                else:
                    logger.warning(f"Could not insert nursing commission receivable for {booking_id}: {recv_err}")

        payout_summary = {
            "mode": "cash_on_visit",
            "wallet_credited": False,
            "cash_collection_status": cash_status or pay_status,
            "gross_amount": gross_amount,
            "platform_fee_pct": round(fee_pct, 2),
            "platform_commission_receivable": platform_fee,
            "receivable_recorded": receivable_recorded,
            "provider_retained_cash": gross_amount if req.cash_collected else 0.0,
            "provider_share_net": provider_share,
        }
    elif pay_status == "qr_submitted_unverified":
        # Clinical visit completed cleanly, but funds are NOT yet bank-verified.
        # NEVER credit withdrawable wallet until Accounts Staff verifies the UTR!
        payout_summary = {
            "mode": "pending_bank_verification",
            "status": "pending_bank_verification",
            "wallet_credited": False,
            "reason": "merchant_qr_utr_pending_bank_verification",
            "gross_amount": gross_amount,
            "platform_fee_pct": round(fee_pct, 2),
            "platform_fee_amount": platform_fee,
            "provider_share_amount": provider_share,
        }
    elif pay_status == "paid" and pay_method not in ("test_bypass", "waived", "qr_submitted_unverified") and gross_amount > 0:
        payment = PaymentService._find_captured_payment_for_booking(booking)
        if payment and not booking.get("series_id") and float(payment.get("amount") or 0) > 0:
            gross_amount = round(float(payment["amount"]), 2)
            platform_fee = round(gross_amount * (fee_pct / 100.0), 2)
            provider_share = round(gross_amount - platform_fee, 2)

        wallet_res = WalletService.credit(
            provider_user_id=assigned_uid,
            amount=provider_share,
            reason="service_payout",
            booking_id=booking_id,
            notes=f"Home nursing visit payout ({round(100 - fee_pct, 2)}% of ₹{gross_amount:.2f})",
            created_by=caller_uid,
        )

        if payment and wallet_res.get("success"):
            tx_id = wallet_res.get("transaction_id")
            mark_credited = True
            if booking.get("series_id"):
                sibs = _rows(
                    supabase.table("bookings")
                    .select("id, status")
                    .eq("series_id", booking["series_id"])
                    .not_.in_("status", ["cancelled", "expired", "slot_rejected"])
                    .execute()
                )
                mark_credited = all((s.get("status") or "").lower() == "completed" for s in sibs)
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
                        break

        payout_summary = {
            "mode": "wallet_credit",
            "wallet_credited": bool(wallet_res.get("success") and not wallet_res.get("skipped")),
            "duplicate": bool(wallet_res.get("duplicate")),
            "transaction_id": wallet_res.get("transaction_id"),
            "gross_amount": gross_amount,
            "platform_fee_pct": round(fee_pct, 2),
            "platform_fee_amount": platform_fee,
            "provider_share_amount": provider_share,
            "balance": wallet_res.get("balance"),
            "error": None if wallet_res.get("success") else wallet_res.get("message"),
        }
    else:
        payout_summary = {
            "mode": pay_status or "unpaid",
            "wallet_credited": False,
            "reason": f"no_real_funds_captured:{pay_status}",
            "gross_amount": gross_amount,
            "platform_fee_pct": round(fee_pct, 2),
            "provider_share_amount": 0.0,
        }

    if not already_completed:
        _record_nurse_booking_history(
            booking_id,
            prev_status,
            "completed",
            changed_by=caller_uid,
            notes="Completed home nursing visit.",
        )
        if booking.get("patient_id"):
            try:
                from app.services.notification_engine import NotificationEngine
                from app.services.push import CHANNEL_APPOINTMENTS
                await NotificationEngine.send_multi(
                    user_id=booking["patient_id"],
                    channels=["in_app", "push"],
                    title="Home Nursing Visit Completed",
                    body="Your nursing visit is complete! Review your care logs and rate your nurse in your dashboard.",
                    data={
                        "type": "nurse_visit_completed",
                        "booking_id": booking_id,
                        "service_type": "nurse_visit",
                        "action_url": "/dashboard/patient",
                        "channel_id": CHANNEL_APPOINTMENTS,
                    },
                )
            except Exception as ne:
                logger.warning(f"Nurse completion notification failed for {booking_id}: {ne}")

    # Persist clinical vitals, wound/IV/procedure notes & sync all 6 biomarkers via shared helper
    log_result: Dict[str, Any] = {"log_id": None, "biomarkers_saved": 0, "warnings": []}
    has_clinical_payload = bool(
        validated_vitals
        or (req.wound_care_notes or "").strip()
        or req.iv_logs
        or (req.procedure_notes or "").strip()
        or validated_attachment_url
    )
    if has_clinical_payload:
        try:
            log_result = _persist_nurse_visit_log(
                booking_id=booking_id,
                patient_id=booking.get("patient_id"),
                nurse_id=caller_uid,
                parsed_vitals=validated_vitals,
                wound_care_notes=req.wound_care_notes,
                iv_logs=req.iv_logs,
                procedure_notes=req.procedure_notes,
                attachment_url=validated_attachment_url,
                now_iso=now_iso,
                dedupe=True,
            )
        except Exception as log_exc:
            logger.warning(f"Failed saving nurse_visit_logs during completion for {booking_id}: {log_exc}")
            log_result["warnings"].append("Visit completed, but clinical care log could not be saved. Please retry saving notes.")

    return {
        "success": True,
        "booking_id": booking_id,
        "status": "completed",
        "already_completed": already_completed,
        "payout": payout_summary,
        "log_id": log_result.get("log_id"),
        "biomarkers_saved": log_result.get("biomarkers_saved", 0),
        "warnings": log_result.get("warnings", []),
    }


@nurse_router.post("/bookings/{booking_id}/rate")
async def rate_nurse_booking(
    booking_id: str,
    body: NurseRatingRequest,
    current_user: dict = Depends(get_current_user),
):
    """Patient rates a completed home nursing booking."""
    from app.services import ratings

    result = ratings.submit_booking_rating(
        booking_id=booking_id,
        patient_user_id=current_user["sub"],
        stars=body.stars,
        comment=body.comment,
    )
    if not result.get("success"):
        raise HTTPException(
            status_code=result.get("status", 400),
            detail=result.get("error", "Could not save rating."),
        )

    return {
        "success": True,
        "booking_id": booking_id,
        "provider_user_id": result.get("provider_user_id"),
        "summary": result.get("summary"),
        "message": "Thanks — your rating has been recorded.",
    }


@nurse_router.get("/commission-receivables")
async def get_nurse_commission_receivables(current_user: dict = Depends(get_current_user)):
    """Return persisted cash_on_visit commission receivables for the signed-in nurse."""
    role = (current_user.get("role") or "").lower()
    if role not in ("nurse", "admin"):
        raise HTTPException(status_code=403, detail="Nurses only.")
    if not supabase:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    try:
        q = supabase.table("provider_commission_receivables").select("*")
        if role != "admin":
            q = q.eq("provider_user_id", current_user["sub"])
        rows = _rows(q.order("created_at", desc=True).limit(100).execute())
    except Exception as exc:
        logger.error(f"Could not load nurse commission receivables for {current_user['sub']}: {exc}")
        raise HTTPException(status_code=503, detail="Could not load commission receivables.")

    pending = [r for r in rows if (r.get("status") or "").lower() == "pending"]
    pending_total = round(sum(float(r.get("commission_amount") or 0) for r in pending), 2)
    return {
        "success": True,
        "receivables": rows,
        "pending_count": len(pending),
        "pending_total": pending_total,
    }


# ─── Nurse 14-Day Roster & Availability Self-Service ─────────────────────────

@nurse_router.get("/roster")
async def get_nurse_roster(
    from_date: str = Query(""),
    to_date: str = Query(""),
    user: dict = Depends(get_current_user),
):
    """Fetch this nurse's own 14-day shift/leave roster entries."""
    if user.get("role") not in ("nurse", "admin"):
        raise HTTPException(status_code=403, detail="Nurses only.")
    if not supabase:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    try:
        q = supabase.table("nurse_roster").select("*").eq("nurse_user_id", user["sub"])
        if from_date:
            q = q.gte("roster_date", from_date)
        if to_date:
            q = q.lte("roster_date", to_date)
        rows = _rows(q.order("roster_date", desc=False).execute())
        return {"roster": rows}
    except Exception as exc:
        logger.error(f"get_nurse_roster failed for {user['sub']}: {exc}")
        raise HTTPException(status_code=503, detail="Could not load nurse roster. Please retry.")


@nurse_router.post("/availability")
async def set_nurse_availability(
    body: NurseAvailabilityRequest,
    user: dict = Depends(get_current_user),
):
    """Nurse sets availability/shift/leave for today or ANY future date (IST); auto-reassigns conflicting jobs."""
    if user.get("role") != "nurse":
        raise HTTPException(status_code=403, detail="Nurses only.")
    if body.status not in ("available", "half_day", "leave", "unavailable"):
        raise HTTPException(status_code=400, detail=f"Invalid status: {body.status}")
    if body.shift_window not in ("all_day", "morning", "evening"):
        raise HTTPException(status_code=400, detail=f"Invalid shift_window: {body.shift_window}")

    try:
        target_date = date.fromisoformat(body.date)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid date format. Use YYYY-MM-DD.")
    if target_date < _today_ist():
        raise HTTPException(status_code=400, detail="Cannot update availability for past dates.")

    if not supabase:
        raise HTTPException(status_code=503, detail="Database unavailable.")

    uid = user["sub"]
    now_iso = datetime.now(timezone.utc).isoformat()
    effective_shift = body.shift_window if body.status == "half_day" else "all_day"
    try:
        existing = _rows(
            supabase.table("nurse_roster")
            .select("id")
            .eq("nurse_user_id", uid)
            .eq("roster_date", body.date)
            .limit(1)
            .execute()
        )
        payload = {
            "status": body.status,
            "shift_window": effective_shift,
            "updated_at": now_iso,
        }
        if existing:
            supabase.table("nurse_roster").update(payload).eq("id", existing[0]["id"]).execute()
        else:
            supabase.table("nurse_roster").insert({
                **payload,
                "nurse_user_id": uid,
                "roster_date": body.date,
            }).execute()
    except Exception as exc:
        logger.error(f"nurse_roster write failed for {uid} on {body.date}: {exc}")
        raise HTTPException(status_code=503, detail="Could not save availability. Please retry.")

    # Auto-reassign conflicting advance dispatches for ALL future dates (leave, unavailable, AND half_day)
    reassigned: List[dict] = []
    escalated: List[dict] = []
    if body.status in ("leave", "unavailable", "half_day"):
        try:
            adv_jobs = _rows(
                supabase.table("dispatch_requests")
                .select("id, booking_id, patient_id, slot_time, scheduled_for, status")
                .eq("provider_type", "nurse")
                .eq("assigned_provider_id", uid)
                .eq("scheduled_for", body.date)
                .in_("status", ["provider_notified", "provider_accepted"])
                .execute()
            )
            for dr in adv_jobs:
                if body.status == "half_day":
                    hhmm = _extract_slot_hhmm(dr)
                    slot_min = _parse_hhmm_to_minutes(hhmm)
                    if slot_min is not None:
                        # Working morning -> afternoon/evening (>= 13:30) conflicts
                        if effective_shift == "morning" and slot_min < 13 * 60 + 30:
                            continue
                        # Working evening -> morning (< 13:30) conflicts
                        if effective_shift == "evening" and slot_min >= 13 * 60 + 30:
                            continue
                res = await NurseDispatchService.reassign_nurse_dispatch(dr["id"], declined_nurse_id=uid)
                if res.get("reassigned"):
                    reassigned.append(res)
                else:
                    escalated.append({"dispatch_id": dr["id"], "booking_id": dr.get("booking_id"), **res})
                    patient_id = dr.get("patient_id")
                    if patient_id:
                        try:
                            from app.services.notification_engine import NotificationEngine
                            from app.services.push import CHANNEL_APPOINTMENTS
                            await NotificationEngine.send_multi(
                                user_id=patient_id,
                                channels=["in_app", "push"],
                                title="Nurse Reassignment In Progress",
                                body=(
                                    f"Your assigned nurse became unavailable for your visit on {body.date}. "
                                    "Our operations team has been alerted and is finding a replacement."
                                ),
                                data={
                                    "type": "nurse_reassignment_escalated",
                                    "dispatch_id": dr["id"],
                                    "booking_id": dr.get("booking_id") or "",
                                    "action_url": "/dashboard/patient",
                                    "channel_id": CHANNEL_APPOINTMENTS,
                                },
                            )
                        except Exception as n_err:
                            logger.warning(f"Failed notifying patient {patient_id} of nurse escalation: {n_err}")
        except Exception as r_err:
            logger.warning(f"Failed auto-reassigning nurse leave jobs: {r_err}")

        # Also detect direct-assigned nurse bookings lacking any dispatch_requests row
        try:
            direct_b = _rows(
                supabase.table("bookings")
                .select("id, patient_id, collection_date, slot_id, slot_start, status")
                .eq("service_type", "nurse_visit")
                .eq("provider_id", uid)
                .eq("collection_date", body.date)
                .not_.in_("status", ["cancelled", "completed", "expired", "no_show", "slot_rejected"])
                .execute()
            )
            for db in direct_b:
                if body.status == "half_day":
                    hhmm = _extract_slot_hhmm(db)
                    slot_min = _parse_hhmm_to_minutes(hhmm)
                    if slot_min is not None:
                        if effective_shift == "morning" and slot_min < 13 * 60 + 30:
                            continue
                        if effective_shift == "evening" and slot_min >= 13 * 60 + 30:
                            continue
                has_dr = _rows(
                    supabase.table("dispatch_requests")
                    .select("id")
                    .eq("booking_id", db["id"])
                    .not_.in_("status", list(CLOSED_DISPATCH_STATUSES))
                    .limit(1)
                    .execute()
                )
                if has_dr:
                    continue
                escalated.append({
                    "booking_id": db["id"],
                    "dispatch_id": None,
                    "direct_booking_conflict": True,
                })
                try:
                    from app.services.ops_alerts import OpsAlertService
                    OpsAlertService.create_alert(
                        alert_type="nurse_direct_booking_conflict",
                        entity_type="booking",
                        entity_id=db["id"],
                        severity="warning",
                        details={"date": body.date, "nurse_user_id": uid, "booking_id": db["id"]},
                    )
                except Exception:
                    pass
                patient_id = db.get("patient_id")
                if patient_id:
                    try:
                        from app.services.notification_engine import NotificationEngine
                        from app.services.push import CHANNEL_APPOINTMENTS
                        await NotificationEngine.send_multi(
                            user_id=patient_id,
                            channels=["in_app", "push"],
                            title="Nurse Reassignment In Progress",
                            body=(
                                f"Your assigned nurse became unavailable for your visit on {body.date}. "
                                "Our operations team has been alerted and is finding a replacement."
                            ),
                            data={
                                "type": "nurse_reassignment_escalated",
                                "booking_id": db["id"],
                                "action_url": "/dashboard/patient",
                                "channel_id": CHANNEL_APPOINTMENTS,
                            },
                        )
                    except Exception as n_err:
                        logger.warning(f"Failed notifying patient {patient_id} of direct nurse conflict: {n_err}")
        except Exception as db_err:
            logger.warning(f"Failed checking direct nurse booking conflicts: {db_err}")

    warning_parts = []
    if reassigned:
        warning_parts.append(f"{len(reassigned)} scheduled nursing visit(s) on {body.date} have been reassigned to nearby nurses.")
    if escalated:
        warning_parts.append(f"{len(escalated)} visit(s) could not be auto-reassigned and were escalated to Operations; affected patients were notified.")

    return {
        "ok": True,
        "date": body.date,
        "status": body.status,
        "shift_window": effective_shift,
        "reassigned": reassigned,
        "escalated": escalated,
        "warning": " ".join(warning_parts) if warning_parts else None,
    }


# ─── Clinical Bedside Vitals & Logs (§5.6) ───────────────────────────────────

_VITAL_BOUNDS = {
    "spo2": (0.0, 100.0, "SpO2 (%)"),
    "heart_rate": (20.0, 260.0, "Heart rate (bpm)"),
    "pulse": (20.0, 260.0, "Pulse rate (bpm)"),
    "temperature_f": (85.0, 115.0, "Body temperature (°F)"),
    "blood_glucose": (10.0, 1200.0, "Blood glucose (mg/dL)"),
    "bp_systolic": (40.0, 300.0, "Systolic BP (mmHg)"),
    "bp_diastolic": (20.0, 200.0, "Diastolic BP (mmHg)"),
    "gcs": (3.0, 15.0, "GCS score"),
}


def _validate_vitals_ranges(vitals: Dict[str, Any]) -> Dict[str, float]:
    """Validate finite numeric bounds on supplied clinical vitals (422 on invalid input)."""
    parsed: Dict[str, float] = {}
    for key, (lo, hi, label) in _VITAL_BOUNDS.items():
        if key not in vitals or vitals[key] is None or vitals[key] == "":
            continue
        raw = vitals[key]
        if isinstance(raw, bool):
            raise HTTPException(status_code=422, detail=f"{label} must be a valid number.")
        try:
            val = float(raw)
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail=f"{label} must be a valid number.")
        if not math.isfinite(val):
            raise HTTPException(status_code=422, detail=f"{label} must be a finite number.")
        if val < lo or val > hi:
            raise HTTPException(status_code=422, detail=f"{label} must be between {lo:g} and {hi:g}.")
        parsed[key] = val
    if "bp_systolic" in parsed and "bp_diastolic" in parsed and parsed["bp_systolic"] <= parsed["bp_diastolic"]:
        raise HTTPException(status_code=422, detail="Systolic BP must be greater than diastolic BP.")
    return parsed


def _assigned_provider_ids(booking: dict) -> tuple:
    return tuple(
        uid for uid in (
            booking.get("provider_id"),
            booking.get("assigned_nurse_id"),
            booking.get("assigned_provider_id"),
        )
        if uid
    )


def _require_visit_reader(booking: dict, user_id: str, role: str, action: str) -> None:
    """Allow assigned nurse/provider, patient on the visit, or admin to read visit records."""
    if (role or "").lower() == "admin":
        return
    if user_id in _assigned_provider_ids(booking) or user_id == booking.get("patient_id"):
        return
    raise HTTPException(403, f"Not authorized to {action} this visit.")


def _require_visit_writer(booking: dict, user_id: str, role: str, action: str) -> None:
    """Only assigned nurse/provider or admin may write clinical documentation (patients rejected 403)."""
    role_l = (role or "").lower()
    if role_l == "admin":
        return
    if role_l == "patient":
        raise HTTPException(403, f"Patients are not authorized to {action} this visit.")
    if user_id in _assigned_provider_ids(booking):
        return
    raise HTTPException(403, f"Not authorized to {action} this visit.")


def _load_visit_booking(booking_id: str) -> dict:
    rows = _rows(
        supabase.table("bookings")
        .select("*")
        .eq("id", booking_id)
        .limit(1)
        .execute()
    )
    if not rows:
        raise HTTPException(404, "Nursing booking not found.")
    booking = rows[0]
    # Also resolve assigned_provider_id from active dispatch if bookings.provider_id isn't set yet
    if not booking.get("provider_id"):
        try:
            dr = _rows(
                supabase.table("dispatch_requests")
                .select("assigned_provider_id")
                .eq("booking_id", booking_id)
                .order("created_at", desc=True)
                .limit(1)
                .execute()
            )
            if dr and dr[0].get("assigned_provider_id"):
                booking["assigned_provider_id"] = dr[0]["assigned_provider_id"]
        except Exception:
            pass
    return booking


def _validate_attachment_url(url: Optional[str]) -> Optional[str]:
    """Allow only http:// or https:// attachment URLs (reject javascript:, data:, etc.)."""
    if url is None:
        return None
    cleaned = str(url).strip()
    if not cleaned:
        return None
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise HTTPException(
            status_code=422,
            detail="Attachment URL must start with http:// or https://.",
        )
    return cleaned


def _persist_nurse_visit_log(
    *,
    booking_id: str,
    patient_id: Optional[str],
    nurse_id: str,
    parsed_vitals: Dict[str, float],
    wound_care_notes: Optional[str],
    iv_logs: Optional[Dict[str, Any]],
    procedure_notes: Optional[str],
    attachment_url: Optional[str],
    now_iso: str,
    dedupe: bool = False,
) -> Dict[str, Any]:
    """Persist validated nurse_visit_logs row and sync all 6 biomarkers to patient_biomarkers."""
    clean_wound = (wound_care_notes or "").strip() or None
    clean_proc = (procedure_notes or "").strip() or None

    if dedupe:
        try:
            existing_logs = _rows(
                supabase.table("nurse_visit_logs")
                .select("id, vitals, wound_care_notes, iv_logs, procedure_notes, attachment_url")
                .eq("booking_id", booking_id)
                .execute()
            )
            for ex in existing_logs:
                if (
                    (ex.get("vitals") or {}) == parsed_vitals
                    and ((ex.get("wound_care_notes") or "").strip() or None) == clean_wound
                    and (ex.get("iv_logs") or None) == (iv_logs or None)
                    and ((ex.get("procedure_notes") or "").strip() or None) == clean_proc
                    and (ex.get("attachment_url") or None) == attachment_url
                ):
                    return {
                        "log_id": ex.get("id"),
                        "biomarkers_saved": 0,
                        "warnings": [],
                        "deduplicated": True,
                    }
        except Exception:
            pass

    ins = supabase.table("nurse_visit_logs").insert({
        "booking_id": booking_id,
        "patient_id": patient_id,
        "nurse_id": nurse_id,
        "vitals": parsed_vitals,
        "wound_care_notes": clean_wound,
        "iv_logs": iv_logs,
        "procedure_notes": clean_proc,
        "attachment_url": attachment_url,
        "created_at": now_iso,
    }).execute()
    log_id = ins.data[0]["id"] if ins.data else None

    biomarkers_saved = 0
    warnings: List[str] = []
    if patient_id and parsed_vitals:
        biomarker_entries = []
        if "spo2" in parsed_vitals:
            biomarker_entries.append({"code": "SPO2", "name": "Oxygen Saturation (SpO2)", "val": parsed_vitals["spo2"], "unit": "%"})
        if "heart_rate" in parsed_vitals or "pulse" in parsed_vitals:
            hr_val = parsed_vitals.get("heart_rate", parsed_vitals.get("pulse"))
            biomarker_entries.append({"code": "HEART_RATE", "name": "Pulse Rate", "val": hr_val, "unit": "bpm"})
        if "blood_glucose" in parsed_vitals:
            biomarker_entries.append({"code": "GLUCOSE_RANDOM", "name": "Random Blood Glucose", "val": parsed_vitals["blood_glucose"], "unit": "mg/dL"})
        if "bp_systolic" in parsed_vitals:
            biomarker_entries.append({"code": "BP_SYSTOLIC", "name": "Systolic Blood Pressure", "val": parsed_vitals["bp_systolic"], "unit": "mmHg"})
        if "bp_diastolic" in parsed_vitals:
            biomarker_entries.append({"code": "BP_DIASTOLIC", "name": "Diastolic Blood Pressure", "val": parsed_vitals["bp_diastolic"], "unit": "mmHg"})
        if "temperature_f" in parsed_vitals:
            biomarker_entries.append({"code": "TEMPERATURE_F", "name": "Body Temperature", "val": parsed_vitals["temperature_f"], "unit": "°F"})

        for be in biomarker_entries:
            try:
                supabase.table("patient_biomarkers").insert({
                    "patient_id": patient_id,
                    "observation_code": be["code"],
                    "observation_name": be["name"],
                    "value_number": be["val"],
                    "unit": be["unit"],
                    "recorded_at": now_iso,
                }).execute()
                biomarkers_saved += 1
            except Exception as bm_err:
                logger.warning(f"Failed writing patient_biomarkers {be['code']} for booking {booking_id}: {bm_err}")
                warnings.append(f"Could not sync biomarker {be['code']} to patient timeline.")

    return {
        "log_id": log_id,
        "biomarkers_saved": biomarkers_saved,
        "warnings": warnings,
        "deduplicated": False,
    }


@router.post("/{booking_id}/vitals")
async def record_nurse_visit_vitals(
    booking_id: str,
    payload: NurseVitalsLogRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    Record clinical vitals and care log for a home nursing visit.
    Accessible ONLY by assigned nurse/provider or admin (patients rejected with 403).
    """
    if not supabase:
        raise HTTPException(503, "Database unavailable.")

    nurse_id = current_user["sub"]
    role = current_user.get("role") or ""

    booking = _load_visit_booking(booking_id)
    if (booking.get("service_type") or "").lower() != "nurse_visit":
        raise HTTPException(status_code=400, detail="This booking is not a home nursing visit.")

    _require_visit_writer(booking, nurse_id, role, "log vitals for")
    parsed_vitals = _validate_vitals_ranges(payload.vitals or {})
    validated_attachment_url = _validate_attachment_url(payload.attachment_url)

    patient_id = booking.get("patient_id")
    now = datetime.now(timezone.utc).isoformat()

    try:
        saved = _persist_nurse_visit_log(
            booking_id=booking_id,
            patient_id=patient_id,
            nurse_id=nurse_id,
            parsed_vitals=parsed_vitals,
            wound_care_notes=payload.wound_care_notes,
            iv_logs=payload.iv_logs,
            procedure_notes=payload.procedure_notes,
            attachment_url=validated_attachment_url,
            now_iso=now,
            dedupe=False,
        )
    except Exception as exc:
        logger.error(f"Failed to record nurse visit log: {exc}")
        raise HTTPException(500, "Failed to save visit vitals.")

    warnings = saved["warnings"]
    return {
        "success": True,
        "log_id": saved["log_id"],
        "booking_id": booking_id,
        "biomarkers_saved": saved["biomarkers_saved"],
        "warnings": warnings,
        "message": (
            "Nursing vitals saved, with biomarker sync warnings."
            if warnings
            else "Nursing vitals and procedure documentation logged successfully."
        ),
    }


@router.get("/{booking_id}/logs")
async def get_nurse_visit_logs(
    booking_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Retrieve clinical logs and vitals history for a nursing visit."""
    if not supabase:
        raise HTTPException(status_code=503, detail="Database unavailable.")

    _require_visit_reader(
        _load_visit_booking(booking_id),
        current_user["sub"],
        current_user.get("role") or "",
        "view clinical logs for",
    )

    try:
        logs = _rows(
            supabase.table("nurse_visit_logs")
            .select("*")
            .eq("booking_id", booking_id)
            .order("created_at", desc=True)
            .execute()
        )
        return {"success": True, "logs": logs, "count": len(logs)}
    except Exception as exc:
        logger.error(f"get_nurse_visit_logs failed for {booking_id}: {exc}")
        raise HTTPException(status_code=503, detail="Could not load nursing visit logs. Please retry.")
