"""
Physiotherapy Services, Coverage Radar, Booking, Lifecycle & Roster Router — CallMedex (Phase 3)

Provides unified `/api/physio/*` endpoints mirroring `/api/nurse/*`:
- GET  /api/physio/services
- GET  /api/physio/coverage
- POST /api/physio/bookings
- GET  /api/physio/bookings
- GET  /api/physio/bookings/{booking_id}/tracking
- POST /api/physio/bookings/{booking_id}/cancel
- POST /api/physio/bookings/{booking_id}/reschedule
- GET  /api/physio/roster
- POST /api/physio/availability
- POST /api/physio/assessments
- GET  /api/physio/assessments
- GET  /api/physio/assessments/{assessment_id}
- PATCH /api/physio/assessments/{assessment_id}
- POST /api/physio/exercise-plans
- GET  /api/physio/exercise-plans
- POST /api/physio/exercise-plans/{plan_id}/send-email
- GET  /api/physio/patients/{patient_id}/progress
- POST /api/physio/sessions/{booking_id}/complete
- POST /api/physio/bookings/{booking_id}/rate
- GET  /api/physio/wallet
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.database import supabase
from app.middleware.auth import get_current_user, get_optional_current_user
from app.services.audit import AuditService
from app.services.email import EmailService
from app.services.marketplace import PricingService
from app.services.physio_dispatch import (
    PhysioDispatchService,
    PhysioServiceError,
    _resolve_physio_identity,
    get_physio_catalog,
)
from app.utils.db_helpers import _rows

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/physio", tags=["Physiotherapy Services & Scheduling"])


# ─── Schemas ─────────────────────────────────────────────────────────────────

class PhysioBookingCreateRequest(BaseModel):
    provider_id: Optional[str] = None
    mode: str = "home_visit"                  # online | home_visit | in_person
    service_ids: List[str] = Field(default_factory=list)
    booking_date: str = ""                    # YYYY-MM-DD (IST)
    slot_time: str = "NOW"                    # "HH:MM" or "NOW" (urgent home_visit)
    repeat_sessions: int = Field(default=1, ge=1, le=30)
    repeat_frequency: str = "daily"           # daily | alternate_days | weekdays | twice_weekly | weekly
    family_member_id: Optional[str] = None
    patient_lat: Optional[float] = None
    patient_lng: Optional[float] = None
    patient_address: str = ""
    city: str = ""
    district: str = ""
    urgency: str = "auto"                     # auto | urgent | scheduled
    payment_method: str = "online"            # online | cash_on_visit | test_bypass | merchant_upi_qr
    notes: str = ""
    total_price: Optional[float] = None       # Optional client quote for stale-price guard (409)


class PhysioCancelRequest(BaseModel):
    cancel_series: bool = False
    reason: Optional[str] = ""


class PhysioRescheduleRequest(BaseModel):
    new_date: str                             # YYYY-MM-DD (IST)
    new_slot_time: str                        # HH:MM
    reason: Optional[str] = ""


class PhysioAvailabilityRequest(BaseModel):
    date: str                                 # YYYY-MM-DD (IST)
    status: str = "available"                 # available | half_day | leave | unavailable
    shift_window: str = "all_day"             # all_day | morning | evening
    max_jobs: int = Field(default=8, ge=0, le=30)
    notes: str = ""


# ─── Catalog & Coverage Radar ────────────────────────────────────────────────

@router.get("/services")
async def list_physio_services():
    """Canonical physiotherapy catalog enriched with live 80/20 commercial split."""
    fee_pct = PricingService.platform_fee_pct()
    return {
        "success": True,
        "services": get_physio_catalog(),
        "commercial_split": {
            "platform_fee_pct": round(fee_pct, 2),
            "provider_share_pct": round(100.0 - fee_pct, 2),
        },
    }


@router.get("/coverage")
async def check_physio_coverage(
    lat: Optional[float] = Query(None, description="Patient latitude"),
    lng: Optional[float] = Query(None, description="Patient longitude"),
    target_date: Optional[str] = Query(None, description="YYYY-MM-DD (IST)"),
    mode: str = Query("home_visit", description="home_visit | in_person | online"),
    city: Optional[str] = Query(None),
    district: Optional[str] = Query(None),
    service_id: Optional[str] = Query(None),
    provider_id: Optional[str] = Query(None),
    current_user: Optional[dict] = Depends(get_optional_current_user),
):
    """
    Physiotherapy coverage radar & 14-day IST slot availability.
    Zero PII (no phone/email/exact live GPS) is returned before acceptance.
    """
    try:
        return await PhysioDispatchService.check_coverage_and_slots(
            lat=lat,
            lng=lng,
            target_date=target_date,
            mode=mode,
            city=city,
            district=district,
            service_id=service_id,
            provider_id=provider_id,
        )
    except PhysioServiceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)




# ─── Bookings & Lifecycle ────────────────────────────────────────────────────

@router.post("/bookings")
async def create_physio_booking(
    req: PhysioBookingCreateRequest,
    current_user: dict = Depends(get_current_user),
):
    """Unified physiotherapy booking across online, home_visit (named or auto-assign), and in_person."""
    if current_user.get("role") != "patient":
        raise HTTPException(status_code=403, detail="Only patients can book physiotherapy sessions.")
    try:
        return await PhysioDispatchService.create_physio_booking(
            patient_id=current_user["sub"],
            mode=req.mode,
            booking_date=req.booking_date,
            slot_time=req.slot_time,
            provider_id=req.provider_id,
            service_ids=req.service_ids,
            repeat_sessions=req.repeat_sessions,
            repeat_frequency=req.repeat_frequency,
            family_member_id=req.family_member_id,
            patient_lat=req.patient_lat,
            patient_lng=req.patient_lng,
            patient_address=req.patient_address,
            city=req.city,
            district=req.district,
            urgency=req.urgency,
            payment_method=req.payment_method,
            notes=req.notes,
            quoted_total=req.total_price,
        )
    except PhysioServiceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    except Exception as exc:
        logger.error(f"create_physio_booking failed: {exc}")
        raise HTTPException(status_code=500, detail="Could not create physiotherapy booking.")


@router.get("/bookings")
async def list_physio_bookings(
    timeframe: str = Query("today", description="today|tomorrow|upcoming|completed|cancelled|all"),
    mode: str = Query("all", description="all|online|home_visit|in_person"),
    date: Optional[str] = Query(None, description="YYYY-MM-DD (IST)"),
    limit: int = Query(100, ge=1, le=200),
    offset: int = Query(0, ge=0),
    current_user: dict = Depends(get_current_user),
):
    """Physiotherapist booking queue enriched with patient, dispatch, assessment, and branch info."""
    role = (current_user.get("role") or "").lower()
    if role not in ("physiotherapist", "admin"):
        raise HTTPException(status_code=403, detail="Physiotherapists only.")
    try:
        return await PhysioDispatchService.get_physio_bookings_queue(
            user_id=current_user["sub"],
            role=role,
            timeframe=timeframe,
            mode=mode,
            target_date=date,
            limit=limit,
            offset=offset,
        )
    except PhysioServiceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)



@router.get("/bookings/{booking_id}/tracking")
async def get_physio_booking_tracking(
    booking_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Patient- or provider-facing tracking summary bridging booking, dispatch, series & rehab plan."""
    try:
        return await PhysioDispatchService.get_booking_tracking(
            booking_id=booking_id,
            actor_user_id=current_user["sub"],
            actor_role=(current_user.get("role") or "").lower(),
        )
    except PhysioServiceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)



@router.post("/bookings/{booking_id}/cancel")
async def cancel_physio_booking(
    booking_id: str,
    body: Optional[PhysioCancelRequest] = None,
    current_user: dict = Depends(get_current_user),
):
    """Cancel a single physiotherapy session or full series with IST time-relative fee policy."""
    try:
        return await PhysioDispatchService.cancel_physio_booking(
            booking_id=booking_id,
            actor_user_id=current_user["sub"],
            actor_role=(current_user.get("role") or "").lower(),
            cancel_series=bool(body and body.cancel_series),
            reason=(body.reason if body else "") or "",
        )
    except PhysioServiceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)



@router.post("/bookings/{booking_id}/reschedule")
async def reschedule_physio_booking(
    booking_id: str,
    body: PhysioRescheduleRequest,
    current_user: dict = Depends(get_current_user),
):
    """Reschedule a physiotherapy session to another verified open slot of the same mode."""
    try:
        return await PhysioDispatchService.reschedule_physio_booking(
            booking_id=booking_id,
            actor_user_id=current_user["sub"],
            actor_role=(current_user.get("role") or "").lower(),
            new_date=body.new_date,
            new_slot_time=body.new_slot_time,
            reason=body.reason or "",
        )
    except PhysioServiceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)



# ─── 14-Day Self-Service Roster & Leave (IST) ────────────────────────────────

@router.get("/roster")
async def get_physio_roster(
    from_date: str = Query(""),
    to_date: str = Query(""),
    current_user: dict = Depends(get_current_user),
):
    """Fetch this physiotherapist's 14-day IST availability/leave roster."""
    if (current_user.get("role") or "").lower() not in ("physiotherapist", "admin"):
        raise HTTPException(status_code=403, detail="Physiotherapists only.")
    rows = await PhysioDispatchService.get_physio_roster(current_user["sub"], from_date, to_date)
    return {"success": True, "roster": rows}


@router.post("/availability")
async def set_physio_availability(
    body: PhysioAvailabilityRequest,
    current_user: dict = Depends(get_current_user),
):
    """Set physiotherapist roster status (available/half_day/leave/unavailable) in IST."""
    if (current_user.get("role") or "").lower() != "physiotherapist":
        raise HTTPException(status_code=403, detail="Physiotherapists only.")
    try:
        return await PhysioDispatchService.set_physio_availability(
            physio_user_id=current_user["sub"],
            target_date_str=body.date,
            status=body.status,
            shift_window=body.shift_window,
            max_jobs=body.max_jobs,
            notes=body.notes,
        )
    except PhysioServiceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)


# ─── Rehab Assessments, Exercise Protocols, Progress, Completion & Ratings ──

VALID_SIDES = frozenset({"left", "right", "bilateral", "central", "unspecified"})
VALID_ASSESSMENT_TYPES = frozenset({"initial", "progress", "discharge", "home_session", "tele_rehab"})


class ExerciseItem(BaseModel):
    name: str = Field(..., min_length=1, max_length=180)
    sets: Optional[int] = Field(default=None, ge=1, le=50)
    reps: Optional[int] = Field(default=None, ge=1, le=200)
    hold_seconds: Optional[int] = Field(default=None, ge=0, le=600)
    frequency_per_day: Optional[int] = Field(default=None, ge=1, le=20)
    duration_weeks: Optional[int] = Field(default=None, ge=1, le=52)
    instructions: str = ""
    precaution: str = ""


class NestedExercisePlanInput(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    exercises: List[ExerciseItem] = Field(default_factory=list)
    home_care_advice: List[str] = Field(default_factory=list)
    followup_in_days: Optional[int] = Field(default=None, ge=1, le=365)
    next_session_goal: str = ""
    send_email: bool = False


class NestedSessionLogInput(BaseModel):
    session_index: Optional[int] = Field(default=None, ge=1)
    pre_vas: Optional[int] = Field(default=None, ge=0, le=10)
    post_vas: Optional[int] = Field(default=None, ge=0, le=10)
    rom_deg: Optional[float] = None
    session_notes: str = ""
    patient_adherence_note: str = ""


class PhysioAssessmentCreateRequest(BaseModel):
    booking_id: Optional[str] = None
    consultation_id: Optional[str] = None
    dispatch_request_id: Optional[str] = None
    patient_id: str
    session_number: int = Field(default=1, ge=1)
    series_id: Optional[str] = None
    chief_complaint: str = ""
    affected_region: str = Field(..., min_length=1, max_length=200)
    side: str = "unspecified"
    rom_measured_deg: Optional[float] = None
    rom_normal_deg: Optional[float] = None
    rom_motion: str = ""
    vas_pain_score: Optional[int] = Field(default=None, ge=0, le=10)
    mmt_grade: str = ""
    red_flags_screened: bool = False
    red_flags_notes: str = ""
    modalities_used: List[str] = Field(default_factory=list)
    functional_notes: str = ""
    precautions: str = ""
    assessment_type: str = "initial"
    exercise_plan: Optional[NestedExercisePlanInput] = None
    session_log: Optional[NestedSessionLogInput] = None


class PhysioAssessmentPatchRequest(BaseModel):
    chief_complaint: Optional[str] = None
    affected_region: Optional[str] = None
    side: Optional[str] = None
    rom_measured_deg: Optional[float] = None
    rom_normal_deg: Optional[float] = None
    rom_motion: Optional[str] = None
    vas_pain_score: Optional[int] = Field(default=None, ge=0, le=10)
    mmt_grade: Optional[str] = None
    red_flags_screened: Optional[bool] = None
    red_flags_notes: Optional[str] = None
    modalities_used: Optional[List[str]] = None
    functional_notes: Optional[str] = None
    precautions: Optional[str] = None
    assessment_type: Optional[str] = None


class PhysioExercisePlanCreateRequest(BaseModel):
    assessment_id: Optional[str] = None
    booking_id: Optional[str] = None
    consultation_id: Optional[str] = None
    patient_id: str
    title: str = Field(..., min_length=1, max_length=200)
    exercises: List[ExerciseItem] = Field(default_factory=list)
    home_care_advice: List[str] = Field(default_factory=list)
    followup_in_days: Optional[int] = Field(default=None, ge=1, le=365)
    next_session_goal: str = ""
    is_active: bool = True
    send_email: bool = False


class PhysioSessionCompleteRequest(BaseModel):
    pre_vas: Optional[int] = Field(default=None, ge=0, le=10)
    post_vas: Optional[int] = Field(default=None, ge=0, le=10)
    rom_deg: Optional[float] = None
    session_notes: str = ""
    patient_adherence_note: str = ""
    assessment_id: Optional[str] = None
    session_index: Optional[int] = Field(default=None, ge=1)
    cash_collected: bool = True


class PhysioRatingRequest(BaseModel):
    stars: int = Field(..., ge=1, le=5)
    comment: str = ""


def _physio_match_ids(user_id: str) -> List[str]:
    """Return [user_id, profile_id] so legacy records storing physiotherapists.id still match."""
    ids = [user_id]
    if not supabase or not user_id:
        return ids
    ident = _resolve_physio_identity(user_id)
    if ident:
        if ident[0] and ident[0] not in ids:
            ids.append(ident[0])
        if ident[1] and ident[1] not in ids:
            ids.append(ident[1])
    return ids


def _require_verified_physio_or_admin(current_user: dict) -> tuple[str, str]:
    role = (current_user.get("role") or "").lower()
    uid = current_user["sub"]
    if role == "admin":
        return uid, role
    if role != "physiotherapist":
        raise HTTPException(status_code=403, detail="Verified physiotherapists only.")
    if supabase:
        prof = _rows(
            supabase.table("physiotherapists")
            .select("id, user_id, verification_status")
            .eq("user_id", uid)
            .limit(1)
            .execute()
        )
        if not prof or (prof[0].get("verification_status") or "").lower() != "verified":
            raise HTTPException(status_code=403, detail="Your physiotherapist profile must be verified before issuing clinical records.")
    return uid, role


def _physio_has_patient_relationship(physio_user_id: str, patient_id: str) -> bool:
    if not supabase or not physio_user_id or not patient_id:
        return False
    match_ids = _physio_match_ids(physio_user_id)
    for table, col in (
        ("bookings", "provider_id"),
        ("consultations", "doctor_id"),
        ("dispatch_requests", "assigned_provider_id"),
        ("physio_assessments", "physio_user_id"),
    ):
        try:
            q = supabase.table(table).select("id").eq("patient_id", patient_id)
            q = q.in_(col, match_ids) if len(match_ids) > 1 else q.eq(col, physio_user_id)
            if _rows(q.limit(1).execute()):
                return True
        except Exception:
            pass
    return False


def _verify_link_ownership(
    *,
    caller_uid: str,
    caller_role: str,
    patient_id: str,
    booking_id: Optional[str] = None,
    consultation_id: Optional[str] = None,
    dispatch_request_id: Optional[str] = None,
) -> tuple[str, Optional[str]]:
    """Verify booking/consultation/dispatch links match patient_id and caller.

    Returns (owner_physio_user_id, series_id).
    """
    is_admin = caller_role == "admin"
    match_ids = set(_physio_match_ids(caller_uid))
    owner_physio_uid = caller_uid
    resolved_series_id: Optional[str] = None
    verified_any_link = False

    if booking_id:
        b_rows = _rows(supabase.table("bookings").select("*").eq("id", booking_id).limit(1).execute())
        if not b_rows:
            raise HTTPException(status_code=404, detail="Booking not found.")
        b = b_rows[0]
        if str(b.get("patient_id")) != str(patient_id):
            raise HTTPException(status_code=403, detail="patient_id does not match the specified booking.")
        b_prov = b.get("provider_id")
        if b_prov:
            ident = _resolve_physio_identity(b_prov)
            assigned_uid = ident[0] if ident else b_prov
            if not is_admin and b_prov not in match_ids and assigned_uid not in match_ids:
                raise HTTPException(status_code=403, detail="You are not the assigned physiotherapist for this booking.")
            if is_admin:
                owner_physio_uid = assigned_uid
        elif not is_admin:
            raise HTTPException(status_code=403, detail="No physiotherapist is assigned to this booking yet.")
        resolved_series_id = b.get("series_id") or resolved_series_id
        verified_any_link = True

    if consultation_id:
        c_rows = _rows(supabase.table("consultations").select("*").eq("id", consultation_id).limit(1).execute())
        if not c_rows:
            raise HTTPException(status_code=404, detail="Consultation not found.")
        c = c_rows[0]
        if str(c.get("patient_id")) != str(patient_id):
            raise HTTPException(status_code=403, detail="patient_id does not match the specified consultation.")
        c_prov = c.get("doctor_id")
        if c_prov:
            ident = _resolve_physio_identity(c_prov)
            assigned_uid = ident[0] if ident else c_prov
            if not is_admin and c_prov not in match_ids and assigned_uid not in match_ids:
                raise HTTPException(status_code=403, detail="You are not the assigned physiotherapist for this consultation.")
            if is_admin:
                owner_physio_uid = assigned_uid
        verified_any_link = True

    if dispatch_request_id:
        d_rows = _rows(supabase.table("dispatch_requests").select("*").eq("id", dispatch_request_id).limit(1).execute())
        if not d_rows:
            raise HTTPException(status_code=404, detail="Dispatch request not found.")
        d = d_rows[0]
        if str(d.get("patient_id")) != str(patient_id):
            raise HTTPException(status_code=403, detail="patient_id does not match the specified dispatch request.")
        d_prov = d.get("assigned_provider_id")
        if d_prov:
            ident = _resolve_physio_identity(d_prov)
            assigned_uid = ident[0] if ident else d_prov
            if not is_admin and d_prov not in match_ids and assigned_uid not in match_ids:
                raise HTTPException(status_code=403, detail="You are not the assigned physiotherapist for this dispatch.")
            if is_admin:
                owner_physio_uid = assigned_uid
        elif not is_admin:
            raise HTTPException(status_code=403, detail="No physiotherapist is assigned to this dispatch yet.")
        resolved_series_id = d.get("series_id") or resolved_series_id
        verified_any_link = True

    if not verified_any_link and not is_admin:
        if not _physio_has_patient_relationship(caller_uid, patient_id):
            raise HTTPException(
                status_code=403,
                detail="No active booking, consultation, or dispatch relationship with this patient.",
            )

    return owner_physio_uid, resolved_series_id


def _normalize_exercises(items: List[ExerciseItem]) -> List[Dict[str, Any]]:
    return [
        {
            "name": ex.name.strip(),
            "sets": ex.sets,
            "reps": ex.reps,
            "hold_seconds": ex.hold_seconds,
            "frequency_per_day": ex.frequency_per_day,
            "duration_weeks": ex.duration_weeks,
            "instructions": (ex.instructions or "").strip(),
            "precaution": (ex.precaution or "").strip(),
        }
        for ex in items
        if ex.name and ex.name.strip()
    ]


async def _dispatch_physio_plan_email(plan: Dict[str, Any]) -> Dict[str, Any]:
    """Send physiotherapy exercise protocol email + in_app/push notification & persist emailed_at."""
    plan_id = plan["id"]
    patient_id = plan["patient_id"]
    physio_uid = plan["physio_user_id"]

    patient_name = "Patient"
    patient_email = ""
    if supabase and patient_id:
        p_rows = _rows(supabase.table("users").select("full_name, email").eq("id", patient_id).limit(1).execute())
        if p_rows:
            patient_name = p_rows[0].get("full_name") or patient_name
            patient_email = (p_rows[0].get("email") or "").strip()

    physio_name = "Physiotherapist"
    physio_qual = ""
    physio_reg = ""
    clinic_name = ""
    if supabase and physio_uid:
        u_rows = _rows(supabase.table("users").select("full_name").eq("id", physio_uid).limit(1).execute())
        if u_rows and u_rows[0].get("full_name"):
            physio_name = u_rows[0]["full_name"]
        pt_rows = _rows(
            supabase.table("physiotherapists")
            .select("qualification, physio_license_number, clinic_center_name")
            .eq("user_id", physio_uid)
            .limit(1)
            .execute()
        )
        if pt_rows:
            physio_qual = pt_rows[0].get("qualification") or ""
            physio_reg = pt_rows[0].get("physio_license_number") or ""
            clinic_name = pt_rows[0].get("clinic_center_name") or ""

    assessment = None
    if supabase and plan.get("assessment_id"):
        a_rows = _rows(
            supabase.table("physio_assessments")
            .select("*")
            .eq("id", plan["assessment_id"])
            .limit(1)
            .execute()
        )
        assessment = a_rows[0] if a_rows else None

    email_sent = False
    emailed_at = None
    emailed_to = ""
    if patient_email and "@" in patient_email:
        email_sent = bool(EmailService.send_physio_protocol_email(
            to_email=patient_email,
            patient_name=patient_name,
            physio_name=physio_name,
            physio_qualification=physio_qual,
            physio_reg_number=physio_reg,
            clinic_center_name=clinic_name,
            plan_title=plan.get("title") or "Home Rehabilitation & Exercise Protocol",
            assessment=assessment,
            exercises=plan.get("exercises") or [],
            home_care_advice=plan.get("home_care_advice") or [],
            followup_in_days=plan.get("followup_in_days"),
            next_session_goal=plan.get("next_session_goal") or "",
            plan_id=plan_id,
        ))
        if email_sent and supabase:
            emailed_at = datetime.now(timezone.utc).isoformat()
            emailed_to = patient_email
            try:
                supabase.table("physio_exercise_plans").update({
                    "emailed_at": emailed_at,
                    "emailed_to": emailed_to,
                    "updated_at": emailed_at,
                }).eq("id", plan_id).execute()
            except Exception as ue:
                logger.warning(f"Could not persist emailed_at on exercise plan {plan_id}: {ue}")

    notification_sent = False
    try:
        from app.services.notification_engine import NotificationEngine
        from app.services.push import CHANNEL_APPOINTMENTS
        await NotificationEngine.send_multi(
            user_id=patient_id,
            channels=["in_app", "push"],
            title=f"Rehab Protocol Ready: {plan.get('title') or 'Exercise Plan'}",
            body=f"{physio_name} shared your home rehabilitation & exercise protocol. View it in Health Records.",
            data={
                "type": "physio_protocol_ready",
                "plan_id": plan_id,
                "assessment_id": plan.get("assessment_id") or "",
                "booking_id": plan.get("booking_id") or "",
                "action_url": "/dashboard/patient",
                "channel_id": CHANNEL_APPOINTMENTS,
            },
        )
        notification_sent = True
    except Exception as ne:
        logger.warning(f"Could not notify patient {patient_id} of rehab protocol {plan_id}: {ne}")

    return {
        "email_sent": email_sent,
        "emailed_at": emailed_at,
        "emailed_to": emailed_to or patient_email,
        "notification_sent": notification_sent,
    }


@router.post("/assessments")
async def create_physio_assessment(
    body: PhysioAssessmentCreateRequest,
    current_user: dict = Depends(get_current_user),
):
    """Create a persisted physiotherapy assessment (with optional atomic exercise plan & session log)."""
    if not supabase:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    caller_uid, caller_role = _require_verified_physio_or_admin(current_user)

    side = (body.side or "unspecified").strip().lower()
    if side not in VALID_SIDES:
        raise HTTPException(status_code=422, detail=f"Invalid side '{body.side}'. Use one of: {', '.join(sorted(VALID_SIDES))}.")
    atype = (body.assessment_type or "initial").strip().lower()
    if atype not in VALID_ASSESSMENT_TYPES:
        raise HTTPException(status_code=422, detail=f"Invalid assessment_type '{body.assessment_type}'.")
    affected_region = (body.affected_region or "").strip()
    if not affected_region:
        raise HTTPException(status_code=422, detail="affected_region is required.")

    owner_physio_uid, inferred_series_id = _verify_link_ownership(
        caller_uid=caller_uid,
        caller_role=caller_role,
        patient_id=body.patient_id,
        booking_id=body.booking_id,
        consultation_id=body.consultation_id,
        dispatch_request_id=body.dispatch_request_id,
    )

    now_iso = datetime.now(timezone.utc).isoformat()
    assessment_id = str(uuid.uuid4())
    assessment_row: Dict[str, Any] = {
        "id": assessment_id,
        "booking_id": body.booking_id,
        "consultation_id": body.consultation_id,
        "dispatch_request_id": body.dispatch_request_id,
        "patient_id": body.patient_id,
        "physio_user_id": owner_physio_uid,
        "session_number": body.session_number,
        "series_id": body.series_id or inferred_series_id,
        "chief_complaint": (body.chief_complaint or "").strip(),
        "affected_region": affected_region,
        "side": side,
        "rom_measured_deg": body.rom_measured_deg,
        "rom_normal_deg": body.rom_normal_deg,
        "rom_motion": (body.rom_motion or "").strip(),
        "vas_pain_score": body.vas_pain_score,
        "mmt_grade": (body.mmt_grade or "").strip(),
        "red_flags_screened": bool(body.red_flags_screened),
        "red_flags_notes": (body.red_flags_notes or "").strip(),
        "modalities_used": [m.strip() for m in (body.modalities_used or []) if m and m.strip()],
        "functional_notes": (body.functional_notes or "").strip(),
        "precautions": (body.precautions or "").strip(),
        "assessment_type": atype,
        "created_at": now_iso,
        "updated_at": now_iso,
    }

    created_plan: Optional[dict] = None
    created_log: Optional[dict] = None
    try:
        supabase.table("physio_assessments").insert(assessment_row).execute()

        if body.exercise_plan is not None:
            plan_id = str(uuid.uuid4())
            plan_row = {
                "id": plan_id,
                "assessment_id": assessment_id,
                "booking_id": body.booking_id,
                "consultation_id": body.consultation_id,
                "patient_id": body.patient_id,
                "physio_user_id": owner_physio_uid,
                "title": body.exercise_plan.title.strip(),
                "exercises": _normalize_exercises(body.exercise_plan.exercises),
                "home_care_advice": [a.strip() for a in body.exercise_plan.home_care_advice if a and a.strip()],
                "followup_in_days": body.exercise_plan.followup_in_days,
                "next_session_goal": (body.exercise_plan.next_session_goal or "").strip(),
                "is_active": True,
                "emailed_at": None,
                "emailed_to": "",
                "created_at": now_iso,
                "updated_at": now_iso,
            }
            supabase.table("physio_exercise_plans").insert(plan_row).execute()
            created_plan = plan_row

        if body.session_log is not None:
            log_id = str(uuid.uuid4())
            log_row = {
                "id": log_id,
                "series_id": body.series_id or inferred_series_id,
                "booking_id": body.booking_id,
                "assessment_id": assessment_id,
                "patient_id": body.patient_id,
                "physio_user_id": owner_physio_uid,
                "session_index": body.session_log.session_index or body.session_number,
                "pre_vas": body.session_log.pre_vas,
                "post_vas": body.session_log.post_vas,
                "rom_deg": body.session_log.rom_deg if body.session_log.rom_deg is not None else body.rom_measured_deg,
                "session_notes": (body.session_log.session_notes or "").strip(),
                "patient_adherence_note": (body.session_log.patient_adherence_note or "").strip(),
                "completed_at": now_iso,
                "created_at": now_iso,
            }
            supabase.table("physio_session_logs").insert(log_row).execute()
            created_log = log_row
    except Exception as e:
        # Atomic cleanup of child/parent rows created in this call
        if created_log and created_log.get("id"):
            try:
                supabase.table("physio_session_logs").delete().eq("id", created_log["id"]).execute()
            except Exception:
                pass
        if created_plan and created_plan.get("id"):
            try:
                supabase.table("physio_exercise_plans").delete().eq("id", created_plan["id"]).execute()
            except Exception:
                pass
        try:
            supabase.table("physio_assessments").delete().eq("id", assessment_id).execute()
        except Exception:
            pass
        logger.error(f"create_physio_assessment failed: {e}")
        raise HTTPException(status_code=500, detail="Could not save physiotherapy assessment.")

    email_result = None
    if created_plan and body.exercise_plan and body.exercise_plan.send_email:
        email_result = await _dispatch_physio_plan_email(created_plan)
        if email_result.get("emailed_at"):
            created_plan["emailed_at"] = email_result["emailed_at"]
            created_plan["emailed_to"] = email_result["emailed_to"]

    AuditService.log(
        action="physio_assessment.created",
        entity_type="physio_assessment",
        entity_id=assessment_id,
        actor_id=caller_uid,
        details={
            "patient_id": body.patient_id,
            "booking_id": body.booking_id,
            "consultation_id": body.consultation_id,
            "affected_region": affected_region,
            "vas_pain_score": body.vas_pain_score,
            "has_exercise_plan": bool(created_plan),
            "has_session_log": bool(created_log),
        },
    )

    return {
        "success": True,
        "assessment": assessment_row,
        "exercise_plan": created_plan,
        "session_log": created_log,
        "email_result": email_result,
    }


@router.get("/assessments")
async def list_physio_assessments(
    patient_id: Optional[str] = Query(None),
    booking_id: Optional[str] = Query(None),
    consultation_id: Optional[str] = Query(None),
    series_id: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    current_user: dict = Depends(get_current_user),
):
    """List persisted physiotherapy assessments with strict patient/physio tenant isolation."""
    if not supabase:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    role = (current_user.get("role") or "").lower()
    uid = current_user["sub"]

    q = supabase.table("physio_assessments").select("*")
    if role == "patient":
        if patient_id and patient_id != uid:
            raise HTTPException(status_code=403, detail="You can only view your own physiotherapy assessments.")
        q = q.eq("patient_id", uid)
    elif role == "physiotherapist":
        if patient_id:
            if not _physio_has_patient_relationship(uid, patient_id):
                raise HTTPException(status_code=403, detail="No clinical relationship with this patient.")
            q = q.eq("patient_id", patient_id)
        else:
            q = q.eq("physio_user_id", uid)
    elif role == "admin":
        if patient_id:
            q = q.eq("patient_id", patient_id)
    else:
        raise HTTPException(status_code=403, detail="Not authorized to access physiotherapy assessments.")

    if booking_id:
        q = q.eq("booking_id", booking_id)
    if consultation_id:
        q = q.eq("consultation_id", consultation_id)
    if series_id:
        q = q.eq("series_id", series_id)

    rows = _rows(q.order("created_at", desc=True).limit(limit).execute())
    return {"success": True, "assessments": rows, "count": len(rows)}


@router.get("/assessments/{assessment_id}")
async def get_physio_assessment(
    assessment_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Fetch a single physiotherapy assessment with linked exercise plans."""
    if not supabase:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    rows = _rows(supabase.table("physio_assessments").select("*").eq("id", assessment_id).limit(1).execute())
    if not rows:
        raise HTTPException(status_code=404, detail="Physiotherapy assessment not found.")
    assessment = rows[0]

    role = (current_user.get("role") or "").lower()
    uid = current_user["sub"]
    if role != "admin" and uid not in (assessment.get("patient_id"), assessment.get("physio_user_id")):
        raise HTTPException(status_code=403, detail="Access denied to this physiotherapy assessment.")

    plans = _rows(
        supabase.table("physio_exercise_plans")
        .select("*")
        .eq("assessment_id", assessment_id)
        .order("created_at", desc=True)
        .execute()
    )
    return {"success": True, "assessment": assessment, "exercise_plans": plans}


@router.patch("/assessments/{assessment_id}")
async def update_physio_assessment(
    assessment_id: str,
    body: PhysioAssessmentPatchRequest,
    current_user: dict = Depends(get_current_user),
):
    """Update a physiotherapy assessment (owner physiotherapist or admin only, audited)."""
    if not supabase:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    caller_uid, caller_role = _require_verified_physio_or_admin(current_user)

    rows = _rows(supabase.table("physio_assessments").select("*").eq("id", assessment_id).limit(1).execute())
    if not rows:
        raise HTTPException(status_code=404, detail="Physiotherapy assessment not found.")
    existing = rows[0]
    if caller_role != "admin" and existing.get("physio_user_id") != caller_uid:
        raise HTTPException(status_code=403, detail="Only the authoring physiotherapist can edit this assessment.")

    updates: Dict[str, Any] = {}
    data = body.model_dump(exclude_unset=True)
    if "side" in data and data["side"] is not None:
        s = data["side"].strip().lower()
        if s not in VALID_SIDES:
            raise HTTPException(status_code=422, detail=f"Invalid side '{data['side']}'.")
        updates["side"] = s
    if "assessment_type" in data and data["assessment_type"] is not None:
        at = data["assessment_type"].strip().lower()
        if at not in VALID_ASSESSMENT_TYPES:
            raise HTTPException(status_code=422, detail=f"Invalid assessment_type '{data['assessment_type']}'.")
        updates["assessment_type"] = at
    if "affected_region" in data and data["affected_region"] is not None:
        ar = data["affected_region"].strip()
        if not ar:
            raise HTTPException(status_code=422, detail="affected_region cannot be empty.")
        updates["affected_region"] = ar

    for field in (
        "chief_complaint", "rom_motion", "mmt_grade", "red_flags_notes",
        "functional_notes", "precautions",
    ):
        if field in data and data[field] is not None:
            updates[field] = str(data[field]).strip()
    for field in ("rom_measured_deg", "rom_normal_deg", "vas_pain_score", "red_flags_screened"):
        if field in data:
            updates[field] = data[field]
    if "modalities_used" in data and data["modalities_used"] is not None:
        updates["modalities_used"] = [m.strip() for m in data["modalities_used"] if m and m.strip()]

    if not updates:
        return {"success": True, "assessment": existing, "updated": False}

    updates["updated_at"] = datetime.now(timezone.utc).isoformat()
    res = supabase.table("physio_assessments").update(updates).eq("id", assessment_id).execute()
    updated_row = (getattr(res, "data", None) or [{**existing, **updates}])[0]

    AuditService.log(
        action="physio_assessment.updated",
        entity_type="physio_assessment",
        entity_id=assessment_id,
        actor_id=caller_uid,
        details={"updated_fields": sorted(updates.keys())},
    )
    return {"success": True, "assessment": updated_row, "updated": True}


@router.post("/exercise-plans")
async def create_physio_exercise_plan(
    body: PhysioExercisePlanCreateRequest,
    current_user: dict = Depends(get_current_user),
):
    """Create a physiotherapy home exercise & rehabilitation protocol (optionally emailed)."""
    if not supabase:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    caller_uid, caller_role = _require_verified_physio_or_admin(current_user)

    owner_physio_uid, _ = _verify_link_ownership(
        caller_uid=caller_uid,
        caller_role=caller_role,
        patient_id=body.patient_id,
        booking_id=body.booking_id,
        consultation_id=body.consultation_id,
    )

    if body.assessment_id:
        a_rows = _rows(
            supabase.table("physio_assessments")
            .select("id, patient_id, physio_user_id")
            .eq("id", body.assessment_id)
            .limit(1)
            .execute()
        )
        if not a_rows:
            raise HTTPException(status_code=404, detail="Linked assessment not found.")
        if str(a_rows[0].get("patient_id")) != str(body.patient_id):
            raise HTTPException(status_code=403, detail="Linked assessment belongs to a different patient.")
        if caller_role != "admin" and a_rows[0].get("physio_user_id") != caller_uid:
            raise HTTPException(status_code=403, detail="Linked assessment belongs to another physiotherapist.")

    now_iso = datetime.now(timezone.utc).isoformat()
    plan_id = str(uuid.uuid4())
    plan_row: Dict[str, Any] = {
        "id": plan_id,
        "assessment_id": body.assessment_id,
        "booking_id": body.booking_id,
        "consultation_id": body.consultation_id,
        "patient_id": body.patient_id,
        "physio_user_id": owner_physio_uid,
        "title": body.title.strip(),
        "exercises": _normalize_exercises(body.exercises),
        "home_care_advice": [a.strip() for a in body.home_care_advice if a and a.strip()],
        "followup_in_days": body.followup_in_days,
        "next_session_goal": (body.next_session_goal or "").strip(),
        "is_active": bool(body.is_active),
        "emailed_at": None,
        "emailed_to": "",
        "created_at": now_iso,
        "updated_at": now_iso,
    }
    supabase.table("physio_exercise_plans").insert(plan_row).execute()

    email_result = None
    if body.send_email:
        email_result = await _dispatch_physio_plan_email(plan_row)
        if email_result.get("emailed_at"):
            plan_row["emailed_at"] = email_result["emailed_at"]
            plan_row["emailed_to"] = email_result["emailed_to"]

    AuditService.log(
        action="physio_exercise_plan.created",
        entity_type="physio_exercise_plan",
        entity_id=plan_id,
        actor_id=caller_uid,
        details={
            "patient_id": body.patient_id,
            "assessment_id": body.assessment_id,
            "exercise_count": len(plan_row["exercises"]),
            "send_email": body.send_email,
        },
    )

    return {"success": True, "exercise_plan": plan_row, "email_result": email_result}


@router.get("/exercise-plans")
async def list_physio_exercise_plans(
    patient_id: Optional[str] = Query(None),
    booking_id: Optional[str] = Query(None),
    consultation_id: Optional[str] = Query(None),
    assessment_id: Optional[str] = Query(None),
    active_only: bool = Query(False),
    limit: int = Query(50, ge=1, le=200),
    current_user: dict = Depends(get_current_user),
):
    """List exercise plans strictly scoped to patient (own) or issuing physiotherapist."""
    if not supabase:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    role = (current_user.get("role") or "").lower()
    uid = current_user["sub"]

    q = supabase.table("physio_exercise_plans").select("*")
    if role == "patient":
        if patient_id and patient_id != uid:
            raise HTTPException(status_code=403, detail="You can only view your own exercise plans.")
        q = q.eq("patient_id", uid)
    elif role == "physiotherapist":
        if patient_id:
            if not _physio_has_patient_relationship(uid, patient_id):
                raise HTTPException(status_code=403, detail="No clinical relationship with this patient.")
            q = q.eq("patient_id", patient_id)
        else:
            q = q.eq("physio_user_id", uid)
    elif role == "admin":
        if patient_id:
            q = q.eq("patient_id", patient_id)
    else:
        raise HTTPException(status_code=403, detail="Not authorized to view exercise plans.")

    if booking_id:
        q = q.eq("booking_id", booking_id)
    if consultation_id:
        q = q.eq("consultation_id", consultation_id)
    if assessment_id:
        q = q.eq("assessment_id", assessment_id)
    if active_only:
        q = q.eq("is_active", True)

    rows = _rows(q.order("created_at", desc=True).limit(limit).execute())
    return {"success": True, "exercise_plans": rows, "count": len(rows)}


@router.post("/exercise-plans/{plan_id}/send-email")
async def send_physio_exercise_plan_email(
    plan_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Email a physiotherapy rehabilitation & exercise protocol (NOT an NMC drug Rx) and notify patient."""
    if not supabase:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    caller_uid, caller_role = _require_verified_physio_or_admin(current_user)

    rows = _rows(supabase.table("physio_exercise_plans").select("*").eq("id", plan_id).limit(1).execute())
    if not rows:
        raise HTTPException(status_code=404, detail="Exercise plan not found.")
    plan = rows[0]

    if caller_role != "admin" and plan.get("physio_user_id") != caller_uid:
        raise HTTPException(status_code=403, detail="Only the issuing physiotherapist can email this protocol.")

    res = await _dispatch_physio_plan_email(plan)
    AuditService.log(
        action="physio_exercise_plan.emailed",
        entity_type="physio_exercise_plan",
        entity_id=plan_id,
        actor_id=caller_uid,
        details={"email_sent": res["email_sent"], "emailed_to": res["emailed_to"]},
    )
    return {"success": True, "plan_id": plan_id, **res}


@router.get("/patients/{patient_id}/progress")
async def get_patient_rehab_progress(
    patient_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Longitudinal ROM (deg) & VAS (0-10) recovery curve plus session logs for a patient."""
    if not supabase:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    role = (current_user.get("role") or "").lower()
    uid = current_user["sub"]

    if role == "admin":
        pass
    elif role == "patient":
        if uid != patient_id:
            raise HTTPException(status_code=403, detail="You can only view your own rehabilitation progress.")
    elif role == "physiotherapist":
        if not _physio_has_patient_relationship(uid, patient_id):
            raise HTTPException(status_code=403, detail="No clinical relationship with this patient.")
    else:
        raise HTTPException(status_code=403, detail="Not authorized to view this patient's rehabilitation progress.")

    assessments = _rows(
        supabase.table("physio_assessments")
        .select("*")
        .eq("patient_id", patient_id)
        .order("created_at", desc=False)
        .execute()
    )
    session_logs = _rows(
        supabase.table("physio_session_logs")
        .select("*")
        .eq("patient_id", patient_id)
        .order("created_at", desc=False)
        .execute()
    )
    plans = _rows(
        supabase.table("physio_exercise_plans")
        .select("*")
        .eq("patient_id", patient_id)
        .order("created_at", desc=True)
        .limit(20)
        .execute()
    )

    recovery_curve: List[Dict[str, Any]] = []
    for a in assessments:
        rom_m = a.get("rom_measured_deg")
        rom_n = a.get("rom_normal_deg")
        rom_pct = round((float(rom_m) / float(rom_n)) * 100.0, 1) if (rom_m is not None and rom_n and float(rom_n) > 0) else None
        recovery_curve.append({
            "source": "assessment",
            "id": a.get("id"),
            "date": str(a.get("created_at") or "")[:10],
            "created_at": a.get("created_at"),
            "session_number": a.get("session_number"),
            "series_id": a.get("series_id"),
            "affected_region": a.get("affected_region"),
            "side": a.get("side"),
            "rom_motion": a.get("rom_motion") or "",
            "rom_measured_deg": rom_m,
            "rom_normal_deg": rom_n,
            "rom_pct": rom_pct,
            "vas_pain_score": a.get("vas_pain_score"),
            "pre_vas": None,
            "post_vas": None,
            "mmt_grade": a.get("mmt_grade") or "",
            "assessment_type": a.get("assessment_type"),
        })

    for lg in session_logs:
        if lg.get("assessment_id"):
            # Merge session VAS deltas onto the matching assessment point if present
            matched = next((pt for pt in recovery_curve if pt.get("id") == lg["assessment_id"]), None)
            if matched:
                matched["pre_vas"] = lg.get("pre_vas")
                matched["post_vas"] = lg.get("post_vas")
                continue
        recovery_curve.append({
            "source": "session_log",
            "id": lg.get("id"),
            "date": str(lg.get("completed_at") or lg.get("created_at") or "")[:10],
            "created_at": lg.get("completed_at") or lg.get("created_at"),
            "session_number": lg.get("session_index"),
            "series_id": lg.get("series_id"),
            "affected_region": "",
            "side": "",
            "rom_motion": "",
            "rom_measured_deg": lg.get("rom_deg"),
            "rom_normal_deg": None,
            "rom_pct": None,
            "vas_pain_score": lg.get("post_vas") if lg.get("post_vas") is not None else lg.get("pre_vas"),
            "pre_vas": lg.get("pre_vas"),
            "post_vas": lg.get("post_vas"),
            "mmt_grade": "",
            "assessment_type": "session_log",
        })

    recovery_curve.sort(key=lambda pt: str(pt.get("created_at") or ""))

    vas_vals = [pt["vas_pain_score"] for pt in recovery_curve if pt.get("vas_pain_score") is not None]
    rom_vals = [float(pt["rom_measured_deg"]) for pt in recovery_curve if pt.get("rom_measured_deg") is not None]

    return {
        "success": True,
        "patient_id": patient_id,
        "recovery_curve": recovery_curve,
        "assessments": assessments,
        "session_logs": session_logs,
        "exercise_plans": plans,
        "summary": {
            "total_assessments": len(assessments),
            "total_session_logs": len(session_logs),
            "active_plans_count": sum(1 for p in plans if p.get("is_active")),
            "baseline_vas": vas_vals[0] if vas_vals else None,
            "latest_vas": vas_vals[-1] if vas_vals else None,
            "vas_delta": (vas_vals[-1] - vas_vals[0]) if len(vas_vals) >= 2 else None,
            "baseline_rom_deg": rom_vals[0] if rom_vals else None,
            "latest_rom_deg": rom_vals[-1] if rom_vals else None,
            "rom_delta_deg": round(rom_vals[-1] - rom_vals[0], 1) if len(rom_vals) >= 2 else None,
        },
    }


@router.post("/sessions/{booking_id}/complete")
async def complete_physio_session(
    booking_id: str,
    body: Optional[PhysioSessionCompleteRequest] = None,
    current_user: dict = Depends(get_current_user),
):
    """Unified physiotherapy session completion (online, in_person, and verified home_visit).

    - Home visits require dispatch_requests.status in ('in_progress', 'completed') so OTP
      arrival proof cannot be bypassed.
    - Credits 80% provider share via idempotent WalletService.credit(..., reason='service_payout')
      ONLY for captured online payments (payment_status == 'paid').
    - For cash_on_visit bookings, NEVER fakes a wallet credit; records cash collection status
      and platform commission receivable explicitly.
    """
    if not supabase:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    caller_uid, caller_role = _require_verified_physio_or_admin(current_user)
    req = body or PhysioSessionCompleteRequest()

    b_rows = _rows(supabase.table("bookings").select("*").eq("id", booking_id).limit(1).execute())
    if not b_rows:
        raise HTTPException(status_code=404, detail="Booking not found.")
    booking = b_rows[0]

    if (booking.get("service_type") or "").lower() != "physiotherapy":
        raise HTTPException(status_code=400, detail="This endpoint is for physiotherapy sessions only.")

    # Ownership check
    raw_prov_id = booking.get("provider_id") or ""
    ident = _resolve_physio_identity(raw_prov_id) if raw_prov_id else None
    assigned_uid = ident[0] if ident else raw_prov_id
    if caller_role != "admin" and caller_uid not in _physio_match_ids(assigned_uid):
        raise HTTPException(status_code=403, detail="Only the assigned physiotherapist can complete this session.")
    if not assigned_uid:
        raise HTTPException(status_code=409, detail="No physiotherapist is assigned to this booking.")

    prev_status = (booking.get("status") or "").lower()
    if prev_status in ("cancelled", "expired", "slot_rejected"):
        raise HTTPException(status_code=409, detail=f"Cannot complete a {prev_status} booking.")

    from app.services.payment_controls import is_booking_payment_access_allowed
    pay_ok, pay_reason = is_booking_payment_access_allowed(booking)
    if not pay_ok:
        raise HTTPException(status_code=402, detail=pay_reason)

    # Enforce OTP arrival proof for home visits
    mode = (booking.get("consultation_mode") or "home_visit").lower()
    active_dispatch = None
    drs = _rows(
        supabase.table("dispatch_requests")
        .select("*")
        .eq("booking_id", booking_id)
        .order("created_at", desc=True)
        .execute()
    )
    if drs:
        active_dispatch = drs[0]

    if mode == "home_visit":
        otp_verified_ok = any(
            (d.get("status") or "").lower() in ("in_progress", "completed")
            for d in drs
        )
        if not otp_verified_ok:
            raise HTTPException(
                status_code=409,
                detail="Home visit cannot be completed before OTP arrival verification starts the session.",
            )

    now_iso = datetime.now(timezone.utc).isoformat()
    already_completed = (prev_status == "completed")

    # 1. Mark booking completed with optimistic status guard so concurrent requests
    #    cannot double-complete or double-credit wallet payouts.
    booking_updates: Dict[str, Any] = {"updated_at": now_iso}
    if not already_completed:
        booking_updates["status"] = "completed"

    pay_method = (booking.get("payment_method") or "online").lower()
    pay_status = (booking.get("payment_status") or "pending").lower()
    if pay_method == "cash_on_visit" or pay_status == "pay_on_visit":
        cash_status = "cash_collected" if req.cash_collected else "cash_pending"
        booking_updates["payment_status"] = cash_status
    else:
        cash_status = None

    if not already_completed:
        upd_res = (
            supabase.table("bookings")
            .update(booking_updates)
            .eq("id", booking_id)
            .neq("status", "completed")
            .execute()
        )
        updated_rows = _rows(upd_res)
        if not updated_rows:
            # Another concurrent request already completed this booking — re-read cleanly
            re_read = _rows(supabase.table("bookings").select("status").eq("id", booking_id).limit(1).execute())
            if re_read and (re_read[0].get("status") or "").lower() == "completed":
                already_completed = True
            else:
                raise HTTPException(status_code=409, detail="Booking status changed concurrently. Please refresh and retry.")
    else:
        supabase.table("bookings").update(booking_updates).eq("id", booking_id).execute()

    # 2. Mark linked consultation completed (if online tele-rehab)
    try:
        supabase.table("consultations").update({
            "status": "completed",
            "ended_at": now_iso,
            "updated_at": now_iso,
        }).eq("booking_id", booking_id).in_("status", ["scheduled", "waiting", "in_progress", "ended"]).execute()
    except Exception:
        pass

    # 3. Mark home visit dispatch completed if still in_progress
    if active_dispatch and (active_dispatch.get("status") or "").lower() == "in_progress":
        try:
            supabase.table("dispatch_requests").update({
                "status": "completed",
                "completed_at": now_iso,
                "updated_at": now_iso,
            }).eq("id", active_dispatch["id"]).execute()
        except Exception:
            pass

    # 4. Record optional physio_session_logs (idempotent: avoid duplicating on double-complete)
    created_log = None
    has_log_input = any([
        req.pre_vas is not None,
        req.post_vas is not None,
        req.rom_deg is not None,
        bool((req.session_notes or "").strip()),
        bool((req.patient_adherence_note or "").strip()),
    ])
    if has_log_input:
        existing_logs = _rows(
            supabase.table("physio_session_logs")
            .select("*")
            .eq("booking_id", booking_id)
            .limit(1)
            .execute()
        )
        if existing_logs:
            created_log = existing_logs[0]
        else:
            log_row = {
                "id": str(uuid.uuid4()),
                "series_id": booking.get("series_id"),
                "booking_id": booking_id,
                "assessment_id": req.assessment_id,
                "patient_id": booking.get("patient_id"),
                "physio_user_id": assigned_uid,
                "session_index": req.session_index or booking.get("series_day") or 1,
                "pre_vas": req.pre_vas,
                "post_vas": req.post_vas,
                "rom_deg": req.rom_deg,
                "session_notes": (req.session_notes or "").strip(),
                "patient_adherence_note": (req.patient_adherence_note or "").strip(),
                "completed_at": now_iso,
                "created_at": now_iso,
            }
            try:
                supabase.table("physio_session_logs").insert(log_row).execute()
                created_log = log_row
            except Exception as le:
                logger.warning(f"Could not save session log for booking {booking_id}: {le}")

    # 5. Server-side 80/20 settlement math (idempotent WalletService credit vs cash receivable)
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
    if pay_method == "cash_on_visit" or pay_status in ("pay_on_visit", "cash_collected", "cash_pending"):
        # NEVER credit CallMedex wallet for cash collected directly at the doorstep!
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
                "notes": f"Doorstep cash_on_visit commission receivable ({round(fee_pct, 2)}% of ₹{gross_amount:.2f})",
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
                    logger.warning(f"Could not insert provider_commission_receivables for {booking_id}: {recv_err}")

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
        AuditService.log(
            action="physio_session.cash_commission_receivable",
            entity_type="booking",
            entity_id=booking_id,
            actor_id=caller_uid,
            details=payout_summary,
        )
    elif pay_status == "qr_submitted_unverified":
        # Clinical session completed cleanly, but funds are NOT yet bank-verified.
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
    elif pay_status == "paid" and pay_method not in ("test_bypass", "waived") and gross_amount > 0:
        payment = PaymentService._find_captured_payment_for_booking(booking)
        # Re-check captured payment row if single-booking so server payment record stays authoritative
        if payment and not booking.get("series_id") and float(payment.get("amount") or 0) > 0:
            gross_amount = round(float(payment["amount"]), 2)
            platform_fee = round(gross_amount * (fee_pct / 100.0), 2)
            provider_share = round(gross_amount - platform_fee, 2)

        wallet_res = WalletService.credit(
            provider_user_id=assigned_uid,
            amount=provider_share,
            reason="service_payout",
            booking_id=booking_id,
            notes=f"Physiotherapy {mode} session payout ({round(100 - fee_pct, 2)}% of ₹{gross_amount:.2f})",
            created_by=caller_uid,
        )

        # Mark payment.wallet_credited = True (for series, only once all non-cancelled sessions are done)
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

    # 6. Notify patient once on completion to review rehab plan & rate session
    if not already_completed and booking.get("patient_id"):
        try:
            from app.services.notification_engine import NotificationEngine
            from app.services.push import CHANNEL_APPOINTMENTS
            await NotificationEngine.send_multi(
                user_id=booking["patient_id"],
                channels=["in_app", "push"],
                title="Physiotherapy Session Completed",
                body="Your session is complete! Review your rehab exercise plan and rate your physiotherapist in your dashboard.",
                data={
                    "type": "physio_session_completed",
                    "booking_id": booking_id,
                    "service_type": "physiotherapy",
                    "action_url": "/dashboard/patient",
                    "channel_id": CHANNEL_APPOINTMENTS,
                },
            )
        except Exception as ne:
            logger.warning(f"Completion notification failed for booking {booking_id}: {ne}")

        try:
            supabase.table("booking_history").insert({
                "id": str(uuid.uuid4()),
                "booking_id": booking_id,
                "old_status": prev_status,
                "new_status": "completed",
                "changed_by": caller_uid,
                "notes": f"Completed {mode} physiotherapy session.",
                "created_at": now_iso,
            }).execute()
        except Exception:
            pass

    return {
        "success": True,
        "booking_id": booking_id,
        "status": "completed",
        "already_completed": already_completed,
        "mode": mode,
        "session_log": created_log,
        "payout": payout_summary,
    }


@router.post("/bookings/{booking_id}/rate")
async def rate_physio_booking(
    booking_id: str,
    body: PhysioRatingRequest,
    current_user: dict = Depends(get_current_user),
):
    """Patient rates a completed physiotherapy booking (online, walk-in, or home visit)."""
    from app.services import ratings

    result = ratings.submit_booking_rating(
        booking_id=booking_id,
        patient_user_id=current_user["sub"],
        stars=body.stars,
        comment=body.comment,
    )
    if not result.get("success"):
        raise HTTPException(status_code=result.get("status", 400), detail=result.get("error", "Could not save rating."))

    return {
        "success": True,
        "booking_id": booking_id,
        "provider_user_id": result.get("provider_user_id"),
        "summary": result.get("summary"),
        "message": "Thanks — your rating has been recorded.",
    }


@router.get("/wallet")
async def get_physio_wallet(current_user: dict = Depends(get_current_user)):
    """Physiotherapist wallet balance, earned/paid totals, hold status, and ledger."""
    if (current_user.get("role") or "").lower() not in ("physiotherapist", "admin"):
        raise HTTPException(status_code=403, detail="Physiotherapists only.")
    from app.services.wallet import WalletLedgerError, WalletService

    try:
        summary = WalletService.get_summary(current_user["sub"])
    except WalletLedgerError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    return {"success": True, **summary}


@router.get("/commission-receivables")
async def get_physio_commission_receivables(current_user: dict = Depends(get_current_user)):
    """Return persisted cash_on_visit commission receivables for the signed-in physiotherapist."""
    role = (current_user.get("role") or "").lower()
    if role not in ("physiotherapist", "admin"):
        raise HTTPException(status_code=403, detail="Physiotherapists only.")
    if not supabase:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    try:
        q = supabase.table("provider_commission_receivables").select("*")
        if role != "admin":
            q = q.eq("provider_user_id", current_user["sub"])
        rows = _rows(q.order("created_at", desc=True).limit(100).execute())
    except Exception as exc:
        logger.error(f"Could not load commission receivables for {current_user['sub']}: {exc}")
        raise HTTPException(status_code=503, detail="Could not load commission receivables.")

    pending = [r for r in rows if (r.get("status") or "").lower() == "pending"]
    pending_total = round(sum(float(r.get("commission_amount") or 0) for r in pending), 2)
    return {
        "success": True,
        "receivables": rows,
        "pending_count": len(pending),
        "pending_total": pending_total,
    }
