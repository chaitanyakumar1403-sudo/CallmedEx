"""
Home Nursing Services, Coverage, Booking, Roster & Clinical Documentation Router (§5.6 & §12.1)
- Patient-facing nursing services, locality coverage & slot radar, single/daily series bookings
- Nurse-facing 14-day roster & leave self-service
- Clinical visit vitals, wound care notes & IV infusion logs
"""
import logging
from datetime import date, datetime, timezone
from typing import Optional, Dict, Any
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.database import supabase
from app.middleware.auth import get_current_user, get_optional_current_user
from app.services.nurse_dispatch import NurseDispatchService, get_nursing_catalog
from app.utils.db_helpers import _rows

logger = logging.getLogger(__name__)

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
    payment_method: str = "online"           # "online" | "cash_on_visit" | "test_bypass"


class NurseCancelRequest(BaseModel):
    cancel_series: bool = False
    reason: Optional[str] = "Cancelled by patient"


class NurseAvailabilityRequest(BaseModel):
    date: str                                # YYYY-MM-DD
    status: str = "available"                # available | half_day | leave | unavailable
    shift_window: str = "all_day"            # all_day | morning | evening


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
    return await NurseDispatchService.check_coverage_and_slots(
        patient_lat=lat,
        patient_lng=lng,
        target_date=target_date,
        city=city,
        district=district,
        service_id=service_id,
    )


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

    if req.payment_method not in ("online", "cash_on_visit", "test_bypass"):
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
    if not supabase:
        return {"success": True, "cancelled": 1}

    b_rows = _rows(
        supabase.table("bookings")
        .select("*")
        .eq("id", booking_id)
        .limit(1)
        .execute()
    )
    if not b_rows:
        raise HTTPException(status_code=404, detail="Booking not found.")
    booking = b_rows[0]
    if current_user.get("role") != "admin" and booking.get("patient_id") != current_user["sub"]:
        raise HTTPException(status_code=403, detail="Not authorized to cancel this booking.")
    if booking.get("status") in ("in_progress", "completed"):
        raise HTTPException(status_code=400, detail="Cannot cancel a visit that has already started or completed.")

    cancel_series = bool(body and body.cancel_series)
    reason = (body.reason if body else None) or "Cancelled by patient"
    now_iso = datetime.now(timezone.utc).isoformat()

    target_ids = [booking_id]
    if cancel_series and booking.get("series_id"):
        series_rows = _rows(
            supabase.table("bookings")
            .select("id, status")
            .eq("series_id", booking["series_id"])
            .not_.in_("status", ["in_progress", "completed", "cancelled"])
            .execute()
        )
        target_ids = [r["id"] for r in series_rows] or [booking_id]

    for tid in target_ids:
        supabase.table("bookings").update({
            "status": "cancelled",
            "updated_at": now_iso,
        }).eq("id", tid).execute()

        try:
            drs = _rows(
                supabase.table("dispatch_requests")
                .select("id, assigned_provider_id")
                .eq("booking_id", tid)
                .in_("status", ["searching", "provider_notified", "provider_accepted", "en_route", "arrived"])
                .execute()
            )
            for dr in drs:
                supabase.table("dispatch_requests").update({
                    "status": "cancelled",
                    "cancel_reason": reason,
                    "updated_at": now_iso,
                }).eq("id", dr["id"]).execute()
                supabase.table("dispatch_offers").update({
                    "status": "expired",
                }).eq("dispatch_request_id", dr["id"]).eq("status", "pending").execute()
        except Exception as de:
            logger.warning(f"Failed closing dispatch on cancel for booking {tid}: {de}")

    return {"success": True, "cancelled_count": len(target_ids), "booking_ids": target_ids}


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
        return {"roster": []}
    try:
        q = supabase.table("nurse_roster").select("*").eq("nurse_user_id", user["sub"])
        if from_date:
            q = q.gte("roster_date", from_date)
        if to_date:
            q = q.lte("roster_date", to_date)
        rows = _rows(q.order("roster_date", desc=False).execute())
        return {"roster": rows}
    except Exception:
        return {"roster": []}


@nurse_router.post("/availability")
async def set_nurse_availability(
    body: NurseAvailabilityRequest,
    user: dict = Depends(get_current_user),
):
    """Nurse sets availability/shift/leave for today or future date; auto-reassigns near-term jobs on leave."""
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
    if target_date < date.today():
        raise HTTPException(status_code=400, detail="Cannot update availability for past dates.")

    if not supabase:
        return {"ok": True, "simulated": True}

    uid = user["sub"]
    now_iso = datetime.now(timezone.utc).isoformat()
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
            "shift_window": body.shift_window if body.status == "half_day" else "all_day",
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
        logger.warning(f"nurse_roster write failed (migration pending?): {exc}")

    # Auto-reassign any advance dispatches assigned to this nurse on that date if marking leave/unavailable
    reassigned: list = []
    if body.status in ("leave", "unavailable") and (target_date - date.today()).days <= 2:
        try:
            adv_jobs = _rows(
                supabase.table("dispatch_requests")
                .select("id")
                .eq("provider_type", "nurse")
                .eq("assigned_provider_id", uid)
                .eq("scheduled_for", body.date)
                .in_("status", ["provider_notified", "provider_accepted"])
                .execute()
            )
            for dr in adv_jobs:
                res = await NurseDispatchService.reassign_nurse_dispatch(dr["id"], declined_nurse_id=uid)
                if res.get("reassigned"):
                    reassigned.append(res)
        except Exception as r_err:
            logger.warning(f"Failed auto-reassigning nurse leave jobs: {r_err}")

    return {
        "ok": True,
        "date": body.date,
        "status": body.status,
        "reassigned": reassigned,
        "warning": (
            f"{len(reassigned)} scheduled nursing visit(s) on {body.date} have been reassigned to nearby nurses."
            if reassigned else None
        ),
    }


# ─── Clinical Bedside Vitals & Logs (§5.6) ───────────────────────────────────

def _require_visit_party(booking: dict, user_id: str, role: str, action: str) -> None:
    """Assert caller is attached to this nursing visit (nurse, provider, patient, or admin)."""
    if role == "admin":
        return
    assigned = (
        booking.get("provider_id"),
        booking.get("assigned_nurse_id"),
        booking.get("assigned_provider_id"),
    )
    if user_id in assigned or user_id == booking.get("patient_id"):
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
                .limit(1)
                .execute()
            )
            if dr and dr[0].get("assigned_provider_id"):
                booking["assigned_provider_id"] = dr[0]["assigned_provider_id"]
        except Exception:
            pass
    return booking


@router.post("/{booking_id}/vitals")
async def record_nurse_visit_vitals(
    booking_id: str,
    payload: NurseVitalsLogRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    Record clinical vitals and care log for a home nursing visit.
    Accessible by assigned nurse, provider, or admin.
    """
    if not supabase:
        raise HTTPException(500, "Database unavailable.")

    nurse_id = current_user["sub"]
    role = current_user.get("role") or ""

    booking = _load_visit_booking(booking_id)
    patient_id = booking.get("patient_id")

    _require_visit_party(booking, nurse_id, role, "log vitals for")

    now = datetime.now(timezone.utc).isoformat()

    try:
        ins = supabase.table("nurse_visit_logs").insert({
            "booking_id": booking_id,
            "patient_id": patient_id,
            "nurse_id": nurse_id,
            "vitals": payload.vitals,
            "wound_care_notes": payload.wound_care_notes,
            "iv_logs": payload.iv_logs,
            "procedure_notes": payload.procedure_notes,
            "attachment_url": payload.attachment_url,
            "created_at": now,
        }).execute()
        log_id = ins.data[0]["id"] if ins.data else None
    except Exception as exc:
        logger.error(f"Failed to record nurse visit log: {exc}")
        raise HTTPException(500, "Failed to save visit vitals.")

    # Extract blood pressure / heart rate / glucose into patient_biomarkers if provided
    v = payload.vitals or {}
    if patient_id:
        biomarker_entries = []
        if v.get("spo2"):
            biomarker_entries.append({"code": "SPO2", "name": "Oxygen Saturation (SpO2)", "val": float(v["spo2"]), "unit": "%"})
        if v.get("heart_rate") or v.get("pulse"):
            biomarker_entries.append({"code": "HEART_RATE", "name": "Pulse Rate", "val": float(v.get("heart_rate") or v.get("pulse")), "unit": "bpm"})
        if v.get("blood_glucose"):
            biomarker_entries.append({"code": "GLUCOSE_RANDOM", "name": "Random Blood Glucose", "val": float(v["blood_glucose"]), "unit": "mg/dL"})

        for be in biomarker_entries:
            try:
                supabase.table("patient_biomarkers").insert({
                    "patient_id": patient_id,
                    "observation_code": be["code"],
                    "observation_name": be["name"],
                    "value_number": be["val"],
                    "unit": be["unit"],
                    "recorded_at": now,
                }).execute()
            except Exception:
                pass

    return {
        "success": True,
        "log_id": log_id,
        "booking_id": booking_id,
        "message": "Nursing vitals and procedure documentation logged successfully.",
    }


@router.get("/{booking_id}/logs")
async def get_nurse_visit_logs(
    booking_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Retrieve clinical logs and vitals history for a nursing visit."""
    if not supabase:
        return {"success": True, "logs": []}

    _require_visit_party(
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
        logger.error(f"get_nurse_visit_logs failed: {exc}")
        return {"success": True, "logs": []}
