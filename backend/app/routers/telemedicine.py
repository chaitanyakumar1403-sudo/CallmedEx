"""
Telemedicine Router (Phase 3 — Full Implementation)
Video consultation rooms, digital consent, e-prescription generation.
Endpoints for patients, doctors, and consultation lifecycle.
"""
import logging
from fastapi import APIRouter, HTTPException, Depends, Query
from pydantic import BaseModel
from typing import Optional, List
from datetime import datetime, timezone
from app.middleware.auth import get_current_user
from app.database import supabase
from app.services.telemedicine import TelemedicineService
from app.utils.db_helpers import _rows

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/telemed", tags=["Telemedicine"])


# ─── Request Models ──────────────────────────────────────────────────────

# Provider roles that may open a consultation room on a patient's behalf.
# Dietitians and physiotherapists consult over the same rooms as doctors.
CONSULTING_PROVIDER_ROLES = {"doctor", "dietitian", "physiotherapist", "admin"}


class StartConsultationRequest(BaseModel):
    doctor_id: str
    booking_id: Optional[str] = None
    # Set when a provider opens the room. The provider is the caller, so the
    # patient has to be named explicitly — otherwise create_consultation
    # records the provider as their own patient and the real patient is never
    # attached to the consultation at all.
    patient_id: Optional[str] = None
    consent_given: bool = True


class FinalizeConsultationRequest(BaseModel):
    consultation_id: str
    raw_transcript: str


class EndConsultationRequest(BaseModel):
    consultation_id: str


async def _resolve_consult_patient(req: "StartConsultationRequest") -> str:
    """Work out which patient a provider-opened consultation is for.

    The provider dashboard routes to /consult/<id>, where <id> is a booking id
    from the appointment list or a patient id from the patient list — the page
    cannot tell which, so it sends the same value in both fields and we resolve
    it here. Refusing outright beats guessing: a consultation filed against the
    wrong patient contaminates their record with someone else's prescription.
    """
    if req.booking_id and supabase:
        rows = _rows(
            supabase.table("bookings")
            .select("patient_id")
            .eq("id", req.booking_id)
            .limit(1)
            .execute()
        )
        if rows and rows[0].get("patient_id"):
            return rows[0]["patient_id"]

    if req.patient_id and supabase:
        rows = _rows(
            supabase.table("users")
            .select("id, role")
            .eq("id", req.patient_id)
            .limit(1)
            .execute()
        )
        if rows and rows[0].get("role") == "patient":
            return rows[0]["id"]

    raise HTTPException(
        status_code=400,
        detail="Select a patient (or an existing booking) before starting the consultation.",
    )


def _is_testing_mode_enabled() -> bool:
    """Return True when platform Admin has testing bypass enabled."""
    try:
        from app.services.payment_config import PaymentConfigService
        cfg = PaymentConfigService.get_public_config()
        return bool(cfg.get("testing_bypass_enabled", True))
    except Exception:
        return False


def _load_booking_for_consult(booking_id: Optional[str]) -> Optional[dict]:
    if not booking_id or not supabase:
        return None
    try:
        rows = _rows(
            supabase.table("bookings").select("*").eq("id", booking_id).limit(1).execute()
        )
        return rows[0] if rows else None
    except Exception:
        return None


async def _resolve_booking_context(booking_id: Optional[str], current_user: dict) -> Optional[dict]:
    """Fetch a booked appointment, verify caller access, and compute slot timing."""
    booking = _load_booking_for_consult(booking_id)
    if not booking:
        return None

    uid = current_user["sub"]
    role = current_user.get("role") or ""
    doctor_user_id = TelemedicineService._normalize_doctor_user_id(booking.get("provider_id") or "")
    patient_id = booking.get("patient_id") or ""

    if role != "admin" and uid not in (patient_id, doctor_user_id, booking.get("provider_id")):
        raise HTTPException(status_code=403, detail="Access denied to this consultation booking.")

    if booking.get("status") in ("cancelled", "slot_rejected", "expired"):
        raise HTTPException(
            status_code=400,
            detail=f"Cannot open video room for a {booking.get('status')} booking.",
        )

    existing_consult = await TelemedicineService.get_consultation_by_booking(booking_id)
    provider_present = bool(
        existing_consult and existing_consult.get("status") in ("waiting", "in_progress")
    )
    timing = TelemedicineService.get_booking_timing(
        booking,
        testing_bypass_enabled=_is_testing_mode_enabled(),
        provider_present=provider_present,
    )
    return {
        "booking": booking,
        "patient_id": patient_id,
        "doctor_user_id": doctor_user_id,
        "existing_consult": existing_consult,
        "timing": timing,
    }


async def _require_participant(consultation_id: str, current_user: dict) -> dict:
    """Load a consultation and assert the caller is its patient, its provider,
    or an admin. Returns the consultation row.

    Every write side of a consultation (pre-intake symptoms, transcript
    finalisation, ordering against the resulting prescription) previously took
    only a consultation_id, so any authenticated account could read back or
    overwrite someone else's clinical record by guessing one.
    """
    consultation = await TelemedicineService.get_consultation(consultation_id)
    if not consultation:
        raise HTTPException(status_code=404, detail="Consultation not found")
    if current_user.get("role") == "admin":
        return consultation
    doctor_uid = TelemedicineService._normalize_doctor_user_id(consultation.get("doctor_id") or "")
    if current_user["sub"] not in (
        consultation.get("patient_id"),
        consultation.get("doctor_id"),
        doctor_uid,
    ):
        raise HTTPException(status_code=403, detail="Access denied")
    return consultation


# ═══════════════════════════════════════════════════════════════════════════
# DOCTOR DISCOVERY
# ═══════════════════════════════════════════════════════════════════════════

@router.get("/doctors")
async def list_available_doctors(
    specialization: Optional[str] = Query(None, description="Filter by specialization"),
):
    """List doctors available for video consultation."""
    doctors = await TelemedicineService.get_available_doctors(specialization)

    # No invented doctors. This previously returned six fabricated
    # practitioners with names, qualifications, fees and ratings whenever the
    # database had none, so a patient could book a video consultation with a
    # doctor who does not exist. An empty list is honest and the client can say
    # so; a plausible fake is not recoverable once someone has booked against it.

    return {"success": True, "doctors": doctors, "count": len(doctors)}


# ═══════════════════════════════════════════════════════════════════════════
# CONSULTATION LIFECYCLE
# ═══════════════════════════════════════════════════════════════════════════

@router.post("/start")
async def start_consultation(
    req: StartConsultationRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    Patient starts a video consultation.
    1. Validates NMC 2026 digital consent
    2. Creates consultation record
    3. Generates secure Jitsi room
    4. Returns room URL for embedding
    """
    if not req.consent_given:
        raise HTTPException(
            status_code=400,
            detail="Digital consent is mandatory under NMC 2026 guidelines.",
        )

    # Resolve who the patient actually is. When a provider opens the room the
    # caller is NOT the patient, so taking current_user blindly filed the
    # consultation with the provider as their own patient and left the real
    # patient with no record of the consult at all.
    role = current_user.get("role") or ""
    caller_uid = current_user["sub"]
    booking_ctx = await _resolve_booking_context(req.booking_id, current_user)
    is_provider_caller = role in CONSULTING_PROVIDER_ROLES

    if booking_ctx:
        patient_id = booking_ctx["patient_id"]
        doctor_id = booking_ctx["doctor_user_id"] or req.doctor_id or caller_uid
        timing = booking_ctx["timing"]
        if not is_provider_caller and timing.get("window_status") == "too_early" and not timing.get("can_join_now"):
            raise HTTPException(
                status_code=409,
                detail=f"Video consultation opens 15 minutes before scheduled slot ({timing.get('slot_display_ist')}).",
            )
    elif is_provider_caller:
        patient_id = await _resolve_consult_patient(req)
        doctor_id = req.doctor_id or caller_uid
        timing = TelemedicineService.get_booking_timing(None)
    else:
        patient_id = caller_uid
        doctor_id = TelemedicineService._normalize_doctor_user_id(req.doctor_id or "")
        timing = TelemedicineService.get_booking_timing(None)

    if not doctor_id:
        raise HTTPException(status_code=400, detail="A provider must be selected for this consultation.")

    try:
        result = await TelemedicineService.create_consultation(
            patient_id=patient_id,
            doctor_id=doctor_id,
            booking_id=req.booking_id,
            notify_waiting=not is_provider_caller,
        )
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e))

    is_doctor = (caller_uid == doctor_id or role == "admin")
    caller_name = current_user.get("name") or ("Dr. Provider" if is_doctor else "Patient")
    meeting_token = await TelemedicineService.generate_daily_meeting_token(
        room_name=result["room_name"],
        user_name=caller_name,
        is_doctor=is_doctor,
    )

    return {
        "success": True,
        "consultation_id": result["consultation_id"],
        "video_url": result["video_url"],
        "room_name": result["room_name"],
        "provider": result.get("provider", "daily" if "daily.co" in (result.get("video_url") or "") else "jitsi"),
        "meeting_token": meeting_token,
        "is_doctor": is_doctor,
        "booking_id": req.booking_id,
        "timing": timing,
        "reused": result.get("reused", False),
        "message": "Digital consent captured. Video room ready.",
    }


@router.get("/booking/{booking_id}/context")
async def get_booking_consult_context(
    booking_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Return scheduled slot details, countdown timing, doctor/patient info, and active room if open."""
    ctx = await _resolve_booking_context(booking_id, current_user)
    if not ctx:
        raise HTTPException(status_code=404, detail="Booked consultation not found")

    booking = ctx["booking"]
    patient_id = ctx["patient_id"]
    doctor_user_id = ctx["doctor_user_id"]
    existing = ctx["existing_consult"]
    caller_uid = current_user["sub"]
    is_doctor = (caller_uid == doctor_user_id or current_user.get("role") == "admin")

    doctor_info = {"id": doctor_user_id, "name": "Doctor", "specialization": "General Medicine", "qualification": ""}
    patient_info = {"id": patient_id, "name": "Patient", "email": "", "mobile": ""}
    if supabase:
        try:
            d_u = _rows(supabase.table("users").select("id, full_name, email").eq("id", doctor_user_id).limit(1).execute())
            if d_u:
                doctor_info["name"] = d_u[0].get("full_name") or doctor_info["name"]
            d_p = _rows(supabase.table("doctors").select("specialization, qualification").eq("user_id", doctor_user_id).limit(1).execute())
            if d_p:
                doctor_info["specialization"] = d_p[0].get("specialization") or doctor_info["specialization"]
                doctor_info["qualification"] = d_p[0].get("qualification") or ""
        except Exception:
            pass
        try:
            p_u = _rows(supabase.table("users").select("id, full_name, email, mobile").eq("id", patient_id).limit(1).execute())
            if p_u:
                patient_info["name"] = p_u[0].get("full_name") or patient_info["name"]
                patient_info["email"] = p_u[0].get("email") or ""
                patient_info["mobile"] = p_u[0].get("mobile") or ""
        except Exception:
            pass

    active_room = None
    if existing:
        room_info = await TelemedicineService.ensure_room_active(existing)
        token = await TelemedicineService.generate_daily_meeting_token(
            room_name=room_info["room_name"],
            user_name=current_user.get("name") or (doctor_info["name"] if is_doctor else patient_info["name"]),
            is_doctor=is_doctor,
        )
        active_room = {
            "consultation_id": existing["id"],
            "video_url": room_info["room_url"],
            "room_name": room_info["room_name"],
            "provider": room_info["provider"],
            "meeting_token": token,
            "status": existing.get("status"),
        }

    return {
        "success": True,
        "booking": {
            "id": booking.get("id"),
            "status": booking.get("status"),
            "service_type": booking.get("service_type"),
            "consultation_mode": booking.get("consultation_mode"),
            "slot_start": booking.get("slot_start"),
            "slot_end": booking.get("slot_end"),
            "notes": booking.get("notes"),
            "total_price": booking.get("total_price") or booking.get("final_amount") or 0,
        },
        "doctor": doctor_info,
        "patient": patient_info,
        "timing": ctx["timing"],
        "testing_bypass_enabled": _is_testing_mode_enabled(),
        "active_room": active_room,
    }


@router.get("/room/{consultation_id}")
async def get_room_details(
    consultation_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Get video room details and caller-scoped Daily.co meeting token for an existing consultation."""
    consultation = await TelemedicineService.get_consultation(consultation_id)

    if not consultation:
        raise HTTPException(status_code=404, detail="Consultation not found")

    # Verify access
    user_id = current_user["sub"]
    doctor_uid = TelemedicineService._normalize_doctor_user_id(consultation.get("doctor_id") or "")
    if consultation.get("patient_id") != user_id and doctor_uid != user_id and consultation.get("doctor_id") != user_id:
        if current_user.get("role") != "admin":
            raise HTTPException(status_code=403, detail="Access denied")

    room_info = await TelemedicineService.ensure_room_active(consultation)
    is_doctor = (user_id == doctor_uid or user_id == consultation.get("doctor_id") or current_user.get("role") == "admin")
    meeting_token = await TelemedicineService.generate_daily_meeting_token(
        room_name=room_info["room_name"],
        user_name=current_user.get("name") or ("Dr. Provider" if is_doctor else "Patient"),
        is_doctor=is_doctor,
    )

    patient_name = "Patient"
    patient_email = ""
    patient_mobile = ""
    patient_id = consultation.get("patient_id")
    if patient_id and supabase:
        try:
            u_res = supabase.table("users").select("full_name, email, mobile").eq("id", patient_id).limit(1).execute()
            u_rows = _rows(u_res)
            if u_rows:
                patient_name = u_rows[0].get("full_name") or patient_name
                patient_email = u_rows[0].get("email") or ""
                patient_mobile = u_rows[0].get("mobile") or u_rows[0].get("phone") or ""
        except Exception:
            pass

    booking = _load_booking_for_consult(consultation.get("booking_id"))
    timing = TelemedicineService.get_booking_timing(
        booking,
        testing_bypass_enabled=_is_testing_mode_enabled(),
        provider_present=True,
    )

    return {
        "success": True,
        "consultation_id": consultation_id,
        "booking_id": consultation.get("booking_id"),
        "video_url": room_info["room_url"],
        "room_name": room_info["room_name"],
        "provider": room_info["provider"],
        "meeting_token": meeting_token,
        "is_doctor": is_doctor,
        "status": consultation.get("status"),
        "patient_id": consultation.get("patient_id"),
        "patient_name": patient_name,
        "patient_email": patient_email,
        "patient_mobile": patient_mobile,
        "doctor_id": doctor_uid or consultation.get("doctor_id"),
        "started_at": consultation.get("started_at"),
        "consent_timestamp": consultation.get("consent_timestamp"),
        "timing": timing,
    }


@router.post("/join/{consultation_id}")
async def join_consultation(
    consultation_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Mark that a user has joined the video room."""
    await _require_participant(consultation_id, current_user)
    result = await TelemedicineService.join_room(consultation_id, current_user["sub"])

    if not result.get("success"):
        raise HTTPException(status_code=400, detail=result.get("message"))

    return result


@router.post("/end")
async def end_consultation(
    req: EndConsultationRequest,
    current_user: dict = Depends(get_current_user),
):
    """End an active consultation. Only its doctor (or an admin) ends it; a
    patient leaving — or dropping off a flaky mobile connection — must not
    close the room on the doctor, so for the patient this is just "left"."""
    consultation = await _require_participant(req.consultation_id, current_user)
    doctor_uid = TelemedicineService._normalize_doctor_user_id(consultation.get("doctor_id") or "")
    is_doctor_side = current_user.get("role") == "admin" or current_user["sub"] in (
        consultation.get("doctor_id"), doctor_uid,
    )
    if not is_doctor_side:
        return {"success": True, "message": "You left the consultation. You can rejoin while it is open."}

    result = await TelemedicineService.end_consultation(
        consultation_id=req.consultation_id,
        ended_by=current_user["sub"],
    )

    if not result.get("success"):
        raise HTTPException(status_code=400, detail=result.get("message"))

    return result


@router.post("/finalize")
async def finalize_consultation(
    req: FinalizeConsultationRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    Doctor finalizes the call. AI generates the E-Prescription.
    This is called after the call ends, with the transcript.
    """
    # An e-prescription is a clinical artefact signed off by the treating
    # provider. Only that provider (or an admin) may generate one — the
    # patient must not be able to finalise their own consultation either.
    consultation = await _require_participant(req.consultation_id, current_user)
    doctor_uid = TelemedicineService._normalize_doctor_user_id(consultation.get("doctor_id") or "")
    if (
        current_user.get("role") != "admin"
        and current_user["sub"] not in (consultation.get("doctor_id"), doctor_uid)
    ):
        raise HTTPException(
            status_code=403,
            detail="Only the treating provider can finalize this consultation.",
        )

    try:
        result = await TelemedicineService.finalize_consultation(
            consultation_id=req.consultation_id,
            transcript=req.raw_transcript,
        )
    except RuntimeError as err:
        # AI unavailable: keep the doctor's notes and say so, instead of a bare 500.
        logger.error(f"AI summary unavailable for {req.consultation_id}: {err}")
        saved = False
        if supabase:
            try:
                saved = bool(_rows(
                    supabase.table("consultations")
                    .update({"transcript_text": req.raw_transcript})
                    .eq("id", req.consultation_id)
                    .execute()
                ))
            except Exception as save_err:
                logger.error(f"Could not save notes for {req.consultation_id}: {save_err}")
        raise HTTPException(
            status_code=503,
            detail=(
                "Call ended and your notes are saved. The AI summary is unavailable; review and send the prescription below."
                if saved else
                "Call ended, but your notes could not be saved. Send or print the prescription below before leaving."
            ),
        )

    return {
        "success": True,
        "message": "Consultation finalized and E-Prescription generated",
        **result,
    }


# ═══════════════════════════════════════════════════════════════════════════
# HISTORY & QUERIES
# ═══════════════════════════════════════════════════════════════════════════

@router.get("/history")
async def get_consultation_history(
    limit: int = Query(20, le=100),
    current_user: dict = Depends(get_current_user),
):
    """Get consultation history for the current user."""
    history = await TelemedicineService.get_consultation_history(
        user_id=current_user["sub"],
        role=current_user.get("role", "patient"),
        limit=limit,
    )
    return {"success": True, "consultations": history, "count": len(history)}


@router.get("/active")
async def get_active_consultations(
    current_user: dict = Depends(get_current_user),
):
    """Get active/waiting consultations for a consulting provider."""
    if current_user.get("role") not in CONSULTING_PROVIDER_ROLES:
        raise HTTPException(status_code=403, detail="Only consulting providers can view active consultations")

    consultations = await TelemedicineService.get_active_consultations(current_user["sub"])
    return {"success": True, "consultations": consultations, "count": len(consultations)}


@router.get("/{consultation_id}")
async def get_consultation_details(
    consultation_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Get full details of a consultation including AI analysis."""
    consultation = await TelemedicineService.get_consultation(consultation_id)

    if not consultation:
        raise HTTPException(status_code=404, detail="Consultation not found")

    user_id = current_user["sub"]
    if (
        consultation.get("patient_id") != user_id
        and consultation.get("doctor_id") != user_id
        and current_user.get("role") != "admin"
    ):
        raise HTTPException(status_code=403, detail="Access denied")

    return {"success": True, "consultation": consultation}


# ═══════════════════════════════════════════════════════════════════════════
# DAILY.CO MEETING TOKENS, PRE-INTAKE & 1-CLICK DISPATCH
# ═══════════════════════════════════════════════════════════════════════════

class PreIntakeRequest(BaseModel):
    consultation_id: str
    symptoms: str
    duration: str
    pain_score: int = 5
    active_medications: Optional[str] = ""
    allergies: Optional[str] = ""


class OrderPrescribedRequest(BaseModel):
    consultation_id: str
    action_type: str  # 'pharmacy' or 'diagnostics'
    address: Optional[str] = "Patient Default Address"


@router.get("/{consultation_id}/meeting-token")
async def get_daily_meeting_token(
    consultation_id: str,
    current_user: dict = Depends(get_current_user),
):
    """
    Returns a Daily.co meeting token.
    Doctors get moderator privileges (is_owner: True), patients get attendee privileges.
    """
    consultation = await TelemedicineService.get_consultation(consultation_id)
    if not consultation:
        raise HTTPException(status_code=404, detail="Consultation not found")

    # Same participant check as /room/{id} — a meeting token is a key to a live
    # medical consultation, so it must never be issued to a non-participant.
    user_id = current_user["sub"]
    if consultation.get("patient_id") != user_id and consultation.get("doctor_id") != user_id:
        if current_user.get("role") != "admin":
            raise HTTPException(status_code=403, detail="Access denied")

    # Moderator privileges follow THIS consultation's doctor, not the caller's
    # role — an unrelated doctor must not get owner rights on someone's call.
    is_doctor = (consultation.get("doctor_id") == user_id or current_user.get("role") == "admin")
    user_name = current_user.get("name") or ("Dr. Provider" if is_doctor else "Patient")
    room_name = consultation.get("video_room_name") or f"cmx-{consultation_id[:8]}"

    token = await TelemedicineService.generate_daily_meeting_token(
        room_name=room_name,
        user_name=user_name,
        is_doctor=is_doctor,
    )

    return {
        "success": True,
        "consultation_id": consultation_id,
        "room_name": room_name,
        "room_url": consultation.get("video_room_url"),
        "meeting_token": token,
        "is_doctor": is_doctor,
    }


@router.post("/pre-intake")
async def submit_pre_consultation_intake(
    req: PreIntakeRequest,
    current_user: dict = Depends(get_current_user),
):
    """Submit pre-call patient intake symptoms before video consultation."""
    await _require_participant(req.consultation_id, current_user)
    result = await TelemedicineService.submit_pre_intake(
        consultation_id=req.consultation_id,
        symptoms=req.symptoms,
        duration=req.duration,
        pain_score=req.pain_score,
        active_medications=req.active_medications or "",
        allergies=req.allergies or "",
    )
    return result


@router.post("/order-prescribed")
async def order_prescribed_actions(
    req: OrderPrescribedRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    1-Click Post-Consultation Action Dispatch:
    Order medicines directly to nearby pharmacy or dispatch phlebotomist for lab tests.
    """
    if req.action_type not in ("pharmacy", "diagnostics"):
        raise HTTPException(status_code=400, detail="action_type must be 'pharmacy' or 'diagnostics'.")

    # Order against the prescription on THIS consultation, for the patient it
    # was written for — not for whoever happens to hold the consultation id.
    consultation = await _require_participant(req.consultation_id, current_user)

    return await TelemedicineService.order_prescribed_actions(
        consultation_id=req.consultation_id,
        patient_id=consultation.get("patient_id") or current_user["sub"],
        action_type=req.action_type,
        address=req.address or "",
    )


class SendRxEmailRequest(BaseModel):
    patient_email: str
    patient_name: str
    # Prescriber identity is read from the authenticated provider's profile.
    # These are accepted for backward compatibility only; doctor_reg_number is
    # always ignored — a registration number typed by the client is not proof
    # of registration.
    doctor_name: Optional[str] = None
    doctor_qualification: Optional[str] = None
    doctor_reg_number: Optional[str] = None
    diagnosis: str
    medicines: List[dict]
    lab_tests: Optional[List[str]] = []
    clinical_notes: Optional[str] = ""
    consultation_id: Optional[str] = ""


# Where each consulting role keeps its registration number. Checked in order;
# the first non-empty value wins.
_PRESCRIBER_TABLES = {"doctor": "doctors", "dietitian": "dietitians", "physiotherapist": "physiotherapists"}
_REG_FIELDS = (
    "medical_license_number",
    "license_number",
    "dietitian_license_number",
    "physio_license_number",
    "registration_number",
)


def _prescriber_credentials(user_id: str, role: str) -> dict:
    """Name, qualification and registration number from the provider's own records."""
    creds = {"name": "", "qualification": "", "reg_number": ""}
    if not supabase:
        return creds
    merged: dict = {}
    try:
        u = supabase.table("users").select("*").eq("id", user_id).limit(1).execute()
        if u.data:
            merged.update(u.data[0])
        table = _PRESCRIBER_TABLES.get(role)
        if table:
            r = supabase.table(table).select("*").eq("user_id", user_id).limit(1).execute()
            if r.data:
                merged.update({k: v for k, v in r.data[0].items() if v not in (None, "")})
    except Exception:
        return creds

    name = str(merged.get("full_name") or "").strip()
    if name and role == "doctor" and not name.lower().startswith(("dr ", "dr.", "doctor ")):
        name = f"Dr. {name}"
    creds["name"] = name
    creds["qualification"] = str(merged.get("qualification") or "").strip()
    creds["reg_number"] = next(
        (str(merged[f]).strip() for f in _REG_FIELDS if str(merged.get(f) or "").strip()), ""
    )
    return creds


@router.post("/send-rx-email")
async def send_rx_email(
    req: SendRxEmailRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    Transmit an NMC-compliant digital e-Prescription directly to the patient's verified email.
    """
    role = current_user.get("role")
    if role not in CONSULTING_PROVIDER_ROLES:
        raise HTTPException(status_code=403, detail="Only verified practitioners can transmit e-prescriptions.")

    if not req.patient_email or "@" not in req.patient_email:
        raise HTTPException(status_code=400, detail="A valid patient email address is mandatory to transmit an e-prescription.")

    creds = _prescriber_credentials(current_user["sub"], role)
    if not creds["reg_number"]:
        # NMC Telemedicine Practice Guidelines require the prescriber's
        # registration number on every prescription. Never substitute one.
        raise HTTPException(
            status_code=400,
            detail="Your medical registration number is not on file. Add it under your profile before issuing e-prescriptions.",
        )

    from app.services.email import EmailService
    EmailService.send_eprescription_email(
        to_email=req.patient_email.strip(),
        patient_name=req.patient_name,
        doctor_name=creds["name"] or req.doctor_name or "",
        doctor_qualification=creds["qualification"] or req.doctor_qualification or "",
        doctor_reg_number=creds["reg_number"],
        diagnosis=req.diagnosis,
        medicines=req.medicines,
        lab_tests=req.lab_tests or [],
        clinical_notes=req.clinical_notes or "",
        consultation_id=req.consultation_id or "",
    )

    return {
        "success": True,
        "message": f"Digital e-Prescription successfully dispatched to {req.patient_email}",
        "recipient": req.patient_email,
    }


