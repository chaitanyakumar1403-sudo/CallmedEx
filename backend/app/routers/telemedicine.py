"""
Telemedicine Router (Phase 3 — Full Implementation)
Video consultation rooms, digital consent, e-prescription generation.
Endpoints for patients, doctors, and consultation lifecycle.
"""
import logging
from fastapi import APIRouter, HTTPException, Depends, Query, UploadFile, File, Form
from pydantic import BaseModel
from typing import Optional, List, Dict, Any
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
    raw_transcript: str = ""
    diagnosis: Optional[str] = None
    medicines: Optional[List[dict]] = None
    lab_tests: Optional[List[str]] = None
    clinical_notes: Optional[str] = None
    advice: Optional[List[str]] = None
    requires_followup: Optional[bool] = None
    followup_in_days: Optional[int] = None
    vitals_recorded: Optional[dict] = None
    send_email: bool = False
    patient_email: Optional[str] = None
    patient_name: Optional[str] = None


class ParseRxDraftRequest(BaseModel):
    text: str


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
    patient_info = {"id": patient_id, "name": "Patient", "email": "", "mobile": "", "age": None, "gender": ""}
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
            p_u = _rows(supabase.table("users").select("id, full_name, email, mobile, gender, date_of_birth, age").eq("id", patient_id).limit(1).execute())
            if p_u:
                patient_info["name"] = p_u[0].get("full_name") or patient_info["name"]
                patient_info["email"] = p_u[0].get("email") or ""
                patient_info["mobile"] = p_u[0].get("mobile") or ""
                patient_info["gender"] = p_u[0].get("gender") or ""
                if p_u[0].get("age"):
                    patient_info["age"] = p_u[0].get("age")
                elif p_u[0].get("date_of_birth"):
                    try:
                        patient_info["age"] = datetime.now(timezone.utc).year - int(str(p_u[0]["date_of_birth"])[:4])
                    except Exception:
                        pass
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

    consult_id_val = existing["id"] if existing else None
    intake_data = await TelemedicineService.get_intake_data(
        booking_id=booking_id, consultation_id=consult_id_val, patient_id=patient_id
    )
    attachments = await TelemedicineService.list_attachments(
        booking_id=booking_id, consultation_id=consult_id_val, patient_id=patient_id
    )
    ehr = await TelemedicineService.get_patient_ehr_summary(patient_id) if is_doctor else None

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
        "intake": intake_data,
        "attachments": attachments,
        "ehr": ehr,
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
    patient_gender = ""
    patient_age = None
    patient_id = consultation.get("patient_id")
    if patient_id and supabase:
        try:
            u_res = supabase.table("users").select("full_name, email, mobile, gender, date_of_birth, age").eq("id", patient_id).limit(1).execute()
            u_rows = _rows(u_res)
            if u_rows:
                patient_name = u_rows[0].get("full_name") or patient_name
                patient_email = u_rows[0].get("email") or ""
                patient_mobile = u_rows[0].get("mobile") or u_rows[0].get("phone") or ""
                patient_gender = u_rows[0].get("gender") or ""
                if u_rows[0].get("age"):
                    patient_age = u_rows[0].get("age")
                elif u_rows[0].get("date_of_birth"):
                    try:
                        patient_age = datetime.now(timezone.utc).year - int(str(u_rows[0]["date_of_birth"])[:4])
                    except Exception:
                        pass
        except Exception:
            pass

    booking = _load_booking_for_consult(consultation.get("booking_id"))
    timing = TelemedicineService.get_booking_timing(
        booking,
        testing_bypass_enabled=_is_testing_mode_enabled(),
        provider_present=True,
    )

    intake_data = await TelemedicineService.get_intake_data(
        booking_id=consultation.get("booking_id"),
        consultation_id=consultation_id,
        patient_id=patient_id,
    )
    attachments = await TelemedicineService.list_attachments(
        booking_id=consultation.get("booking_id"),
        consultation_id=consultation_id,
        patient_id=patient_id,
    )
    ehr = await TelemedicineService.get_patient_ehr_summary(patient_id) if (is_doctor and patient_id) else None
    prescription = TelemedicineService._extract_prescription_from_consultation(consultation)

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
        "patient_gender": patient_gender,
        "patient_age": patient_age,
        "doctor_id": doctor_uid or consultation.get("doctor_id"),
        "started_at": consultation.get("started_at"),
        "consent_timestamp": consultation.get("consent_timestamp"),
        "timing": timing,
        "intake": intake_data,
        "attachments": attachments,
        "ehr": ehr,
        "prescription": prescription,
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
    Doctor finalizes the call. Persists doctor-authored e-Prescription & clinical notes
    (enriched by AI when available) and marks consultation + booking completed.
    """
    consultation = await _require_participant(req.consultation_id, current_user)
    doctor_uid = TelemedicineService._normalize_doctor_user_id(consultation.get("doctor_id") or "")
    role = current_user.get("role") or ""
    if (
        role != "admin"
        and current_user["sub"] not in (consultation.get("doctor_id"), doctor_uid)
    ):
        raise HTTPException(
            status_code=403,
            detail="Only the treating provider can finalize this consultation.",
        )

    has_doctor_rx = any([
        bool((req.diagnosis or "").strip()),
        bool(req.medicines),
        bool(req.lab_tests),
        bool((req.clinical_notes or "").strip()),
        bool(req.advice),
        req.requires_followup is not None,
        req.followup_in_days is not None,
        bool(req.vitals_recorded),
    ])

    creds = _prescriber_credentials(current_user["sub"], role)
    p_name = req.patient_name or ""
    p_email = req.patient_email or ""
    if supabase and consultation.get("patient_id") and (not p_name or not p_email):
        try:
            u_rows = _rows(
                supabase.table("users")
                .select("full_name, email")
                .eq("id", consultation["patient_id"])
                .limit(1)
                .execute()
            )
            if u_rows:
                p_name = p_name or u_rows[0].get("full_name") or "Patient"
                p_email = p_email or u_rows[0].get("email") or ""
        except Exception:
            pass

    doctor_rx = None
    if has_doctor_rx:
        doctor_rx = {
            "diagnosis": req.diagnosis or "",
            "medicines": req.medicines or [],
            "lab_tests": req.lab_tests or [],
            "clinical_notes": req.clinical_notes or "",
            "advice": req.advice or [],
            "requires_followup": req.requires_followup,
            "followup_in_days": req.followup_in_days,
            "vitals_recorded": req.vitals_recorded or {},
            "doctor_name": creds.get("name") or current_user.get("name") or "Consulting Doctor",
            "doctor_qualification": creds.get("qualification") or "",
            "doctor_reg_number": creds.get("reg_number") or "",
            "patient_name": p_name or "Patient",
            "patient_email": p_email,
        }

    try:
        if doctor_rx is not None:
            result = await TelemedicineService.finalize_consultation(
                consultation_id=req.consultation_id,
                transcript=req.raw_transcript,
                doctor_rx=doctor_rx,
            )
        else:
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

    email_dispatched = False
    if req.send_email and p_email and "@" in p_email and creds.get("reg_number"):
        try:
            from app.services.email import EmailService
            rx_obj = result.get("prescription") or result.get("ai_analysis") or {}
            email_dispatched = bool(EmailService.send_eprescription_email(
                to_email=p_email.strip(),
                patient_name=p_name or "Patient",
                doctor_name=creds["name"] or current_user.get("name") or "",
                doctor_qualification=creds["qualification"] or "",
                doctor_reg_number=creds["reg_number"],
                diagnosis=rx_obj.get("diagnosis") or req.diagnosis or "",
                medicines=rx_obj.get("medicines") or [],
                lab_tests=rx_obj.get("lab_tests") or rx_obj.get("investigations") or [],
                clinical_notes=rx_obj.get("clinical_notes") or rx_obj.get("summary") or "",
                consultation_id=req.consultation_id,
                advice=rx_obj.get("advice") or [],
                followup_in_days=rx_obj.get("followup_in_days"),
            ))
            await TelemedicineService.persist_sent_prescription(
                doctor_user_id=current_user["sub"],
                doctor_name=creds["name"] or current_user.get("name") or "",
                doctor_qualification=creds["qualification"] or "",
                doctor_reg_number=creds["reg_number"],
                patient_email=p_email.strip(),
                patient_name=p_name or "Patient",
                diagnosis=rx_obj.get("diagnosis") or req.diagnosis or "",
                medicines=rx_obj.get("medicines") or [],
                lab_tests=rx_obj.get("lab_tests") or rx_obj.get("investigations") or [],
                clinical_notes=rx_obj.get("clinical_notes") or rx_obj.get("summary") or "",
                consultation_id=req.consultation_id,
                booking_id=consultation.get("booking_id"),
                advice=rx_obj.get("advice") or [],
                requires_followup=rx_obj.get("requires_followup"),
                followup_in_days=rx_obj.get("followup_in_days"),
                vitals_recorded=req.vitals_recorded,
                email_sent=email_dispatched,
            )
        except Exception as mail_err:
            logger.warning(f"Auto-send e-Rx email failed during finalize for {req.consultation_id}: {mail_err}")

    return {
        "success": True,
        "message": "Consultation finalized and E-Prescription generated",
        "email_dispatched": email_dispatched,
        **result,
    }


@router.post("/parse-rx-draft")
async def parse_rx_draft(
    req: ParseRxDraftRequest,
    current_user: dict = Depends(get_current_user),
):
    """Parse dictated or typed free-text prescription into structured medicines (incl. injections) & lab tests."""
    if current_user.get("role") not in CONSULTING_PROVIDER_ROLES:
        raise HTTPException(status_code=403, detail="Only consulting providers can parse clinical prescriptions.")
    parsed = await TelemedicineService.parse_rx_draft(req.text)
    return {"success": True, **parsed}


# ═══════════════════════════════════════════════════════════════════════════
# E-PRESCRIPTIONS, INTAKE & ATTACHMENTS (Declared BEFORE /{consultation_id})
# ═══════════════════════════════════════════════════════════════════════════

@router.get("/prescriptions")
async def list_my_prescriptions(
    limit: int = Query(50, le=100),
    current_user: dict = Depends(get_current_user),
):
    """List finalized/issued digital e-Prescriptions for the signed-in patient or provider."""
    prescriptions = await TelemedicineService.list_prescriptions(
        user_id=current_user["sub"],
        role=current_user.get("role", "patient"),
        limit=limit,
    )
    return {"success": True, "prescriptions": prescriptions, "count": len(prescriptions)}


@router.get("/prescriptions/{rx_id}")
async def get_single_prescription(
    rx_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Fetch a specific digital e-Prescription if caller is its patient, provider, or admin."""
    role = current_user.get("role", "patient")
    items = await TelemedicineService.list_prescriptions(user_id=current_user["sub"], role=role, limit=100)
    match = next(
        (p for p in items if p.get("id") == rx_id or p.get("consultation_id") == rx_id or p.get("booking_id") == rx_id),
        None,
    )
    if not match and role == "admin":
        c = await TelemedicineService.get_consultation(rx_id)
        if c:
            match = TelemedicineService._extract_prescription_from_consultation(c)
    if not match:
        raise HTTPException(status_code=404, detail="e-Prescription not found")
    return {"success": True, "prescription": match}


async def _require_booking_or_consult_participant(
    booking_id: Optional[str],
    consultation_id: Optional[str],
    current_user: dict,
) -> dict:
    """Resolve participant context from either consultation_id or booking_id."""
    if consultation_id:
        c = await _require_participant(consultation_id, current_user)
        return {
            "patient_id": c.get("patient_id") or current_user["sub"],
            "consultation_id": c.get("id"),
            "booking_id": c.get("booking_id") or booking_id,
        }
    if booking_id:
        ctx = await _resolve_booking_context(booking_id, current_user)
        if not ctx:
            raise HTTPException(status_code=404, detail="Booked consultation not found")
        existing = ctx.get("existing_consult")
        return {
            "patient_id": ctx["patient_id"],
            "consultation_id": existing["id"] if existing else None,
            "booking_id": booking_id,
        }
    raise HTTPException(status_code=400, detail="Either consultation_id or booking_id is required.")


@router.get("/intake")
async def get_consultation_intake(
    booking_id: Optional[str] = Query(None),
    consultation_id: Optional[str] = Query(None),
    current_user: dict = Depends(get_current_user),
):
    """Fetch patient pre-call concerns, uploaded documents, and (for doctors) patient EHR."""
    ctx = await _require_booking_or_consult_participant(booking_id, consultation_id, current_user)
    intake = await TelemedicineService.get_intake_data(
        booking_id=ctx["booking_id"],
        consultation_id=ctx["consultation_id"],
        patient_id=ctx["patient_id"],
    )
    attachments = await TelemedicineService.list_attachments(
        booking_id=ctx["booking_id"],
        consultation_id=ctx["consultation_id"],
        patient_id=ctx["patient_id"],
    )
    is_provider = current_user.get("role") in CONSULTING_PROVIDER_ROLES
    ehr = await TelemedicineService.get_patient_ehr_summary(ctx["patient_id"]) if is_provider else None
    return {
        "success": True,
        "intake": intake,
        "attachments": attachments,
        "ehr": ehr,
    }


@router.get("/attachments")
async def list_consultation_attachments(
    booking_id: Optional[str] = Query(None),
    consultation_id: Optional[str] = Query(None),
    current_user: dict = Depends(get_current_user),
):
    """List prescription photos, lab reports, and symptom photos attached to a consultation."""
    ctx = await _require_booking_or_consult_participant(booking_id, consultation_id, current_user)
    attachments = await TelemedicineService.list_attachments(
        booking_id=ctx["booking_id"],
        consultation_id=ctx["consultation_id"],
        patient_id=ctx["patient_id"],
    )
    return {"success": True, "attachments": attachments}


_ALLOWED_ATTACH_TYPES = {
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "application/pdf": "pdf",
}
_CANONICAL_ATTACH_MIME = {
    "jpg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
    "pdf": "application/pdf",
}
_MAX_ATTACH_BYTES = 10 * 1024 * 1024


@router.post("/attachments")
async def upload_consultation_attachment(
    file: UploadFile = File(...),
    booking_id: Optional[str] = Form(None),
    consultation_id: Optional[str] = Form(None),
    category: str = Form("prescription"),
    title: str = Form(""),
    notes: str = Form(""),
    current_user: dict = Depends(get_current_user),
):
    """Upload a photo/PDF of a prior prescription, lab report, or symptom photo before or during the video call."""
    ctx = await _require_booking_or_consult_participant(booking_id, consultation_id, current_user)

    ctype = (file.content_type or "").lower().split(";")[0].strip()
    ext = _ALLOWED_ATTACH_TYPES.get(ctype)
    if not ext and file.filename and "." in file.filename:
        cand = file.filename.rsplit(".", 1)[-1].lower()
        if cand in ("jpg", "jpeg", "png", "webp", "pdf"):
            ext = "jpg" if cand == "jpeg" else cand
    if not ext:
        raise HTTPException(
            status_code=400,
            detail="Unsupported file type. Upload a JPG, PNG, WebP photo or PDF document.",
        )

    file_bytes = await file.read()
    if not file_bytes:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    if len(file_bytes) > _MAX_ATTACH_BYTES:
        raise HTTPException(status_code=413, detail="File exceeds maximum allowed size of 10 MB.")

    from app.services.storage import validate_magic_bytes
    if not validate_magic_bytes(file_bytes, ext):
        raise HTTPException(status_code=400, detail="File contents do not match the declared image/PDF format.")

    try:
        resolved_mime = ctype if ctype in _ALLOWED_ATTACH_TYPES else _CANONICAL_ATTACH_MIME[ext]
        attachment = await TelemedicineService.add_attachment(
            patient_id=ctx["patient_id"],
            uploaded_by=current_user["sub"],
            file_bytes=file_bytes,
            ext=ext,
            mime_type=resolved_mime,
            category=category,
            title=title or (file.filename or "Uploaded Document"),
            notes=notes,
            booking_id=ctx["booking_id"],
            consultation_id=ctx["consultation_id"],
        )
    except RuntimeError as e:
        raise HTTPException(status_code=500, detail=str(e))

    return {"success": True, "attachment": attachment}


@router.delete("/attachments/{attachment_id}")
async def delete_consultation_attachment(
    attachment_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Remove a patient-uploaded attachment."""
    try:
        deleted = await TelemedicineService.delete_attachment(
            attachment_id=attachment_id,
            requester_id=current_user["sub"],
            is_admin=current_user.get("role") == "admin",
        )
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    if not deleted:
        raise HTTPException(status_code=404, detail="Attachment not found")
    return {"success": True, "message": "Attachment removed"}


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


@router.get("/patient/{patient_id}/context")
async def get_patient_consult_context(
    patient_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Fetch patient demographics, recent attachments, and real EHR for a consulting provider with a clinical relationship."""
    role = current_user.get("role") or ""
    if role not in CONSULTING_PROVIDER_ROLES:
        raise HTTPException(status_code=403, detail="Only consulting providers can access patient clinical context.")

    if supabase and role != "admin":
        uid = current_user["sub"]
        has_link = False
        try:
            b_chk = _rows(
                supabase.table("bookings")
                .select("id")
                .eq("patient_id", patient_id)
                .eq("provider_id", uid)
                .limit(1)
                .execute()
            )
            if b_chk:
                has_link = True
            else:
                c_chk = _rows(
                    supabase.table("consultations")
                    .select("id")
                    .eq("patient_id", patient_id)
                    .eq("doctor_id", uid)
                    .limit(1)
                    .execute()
                )
                if c_chk:
                    has_link = True
        except Exception:
            pass
        if not has_link:
            raise HTTPException(status_code=403, detail="No active consultation or booking relationship with this patient.")

    patient_info = {"id": patient_id, "name": "Patient", "email": "", "mobile": "", "age": None, "gender": ""}
    if supabase:
        u_rows = _rows(
            supabase.table("users")
            .select("id, full_name, email, mobile, phone, gender, date_of_birth, age, role")
            .eq("id", patient_id)
            .limit(1)
            .execute()
        )
        if not u_rows or u_rows[0].get("role") not in (None, "patient"):
            raise HTTPException(status_code=404, detail="Patient not found")
        u = u_rows[0]
        patient_info["name"] = u.get("full_name") or patient_info["name"]
        patient_info["email"] = u.get("email") or ""
        patient_info["mobile"] = u.get("mobile") or u.get("phone") or ""
        patient_info["gender"] = u.get("gender") or ""
        if u.get("age"):
            patient_info["age"] = u.get("age")
        elif u.get("date_of_birth"):
            try:
                patient_info["age"] = datetime.now(timezone.utc).year - int(str(u["date_of_birth"])[:4])
            except Exception:
                pass

    ehr = await TelemedicineService.get_patient_ehr_summary(patient_id)
    attachments = await TelemedicineService.list_attachments(patient_id=patient_id)
    return {
        "success": True,
        "patient": patient_info,
        "ehr": ehr,
        "attachments": attachments,
    }


@router.get("/{consultation_id}")
async def get_consultation_details(
    consultation_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Get full details of a consultation including AI analysis."""
    consultation = await _require_participant(consultation_id, current_user)
    return {"success": True, "consultation": consultation}


# ═══════════════════════════════════════════════════════════════════════════
# DAILY.CO MEETING TOKENS, PRE-INTAKE & 1-CLICK DISPATCH
# ═══════════════════════════════════════════════════════════════════════════

class PreIntakeRequest(BaseModel):
    consultation_id: Optional[str] = None
    booking_id: Optional[str] = None
    symptoms: str = ""
    duration: str = ""
    pain_score: int = 5
    active_medications: Optional[str] = ""
    allergies: Optional[str] = ""
    vitals: Optional[Dict[str, Any]] = None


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
    """Submit or update pre-call / in-call patient concerns, allergies, meds, and vitals."""
    ctx = await _require_booking_or_consult_participant(req.booking_id, req.consultation_id, current_user)
    result = await TelemedicineService.submit_pre_intake(
        consultation_id=ctx["consultation_id"],
        booking_id=ctx["booking_id"],
        patient_id=ctx["patient_id"],
        symptoms=req.symptoms,
        duration=req.duration,
        pain_score=req.pain_score,
        active_medications=req.active_medications or "",
        allergies=req.allergies or "",
        vitals=req.vitals,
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
    booking_id: Optional[str] = None
    advice: Optional[List[str]] = []
    requires_followup: Optional[bool] = None
    followup_in_days: Optional[int] = None
    vitals_recorded: Optional[Dict[str, Any]] = None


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
    resolved_doc_name = creds["name"] or req.doctor_name or ""
    resolved_doc_qual = creds["qualification"] or req.doctor_qualification or ""
    email_sent = bool(EmailService.send_eprescription_email(
        to_email=req.patient_email.strip(),
        patient_name=req.patient_name,
        doctor_name=resolved_doc_name,
        doctor_qualification=resolved_doc_qual,
        doctor_reg_number=creds["reg_number"],
        diagnosis=req.diagnosis,
        medicines=req.medicines,
        lab_tests=req.lab_tests or [],
        clinical_notes=req.clinical_notes or "",
        consultation_id=req.consultation_id or "",
        advice=req.advice or [],
        followup_in_days=req.followup_in_days,
    ))

    persisted = {"saved_to_ehr": False, "prescription_id": req.consultation_id or ""}
    try:
        persisted = await TelemedicineService.persist_sent_prescription(
            doctor_user_id=current_user["sub"],
            doctor_name=resolved_doc_name,
            doctor_qualification=resolved_doc_qual,
            doctor_reg_number=creds["reg_number"],
            patient_email=req.patient_email.strip(),
            patient_name=req.patient_name,
            diagnosis=req.diagnosis,
            medicines=req.medicines,
            lab_tests=req.lab_tests or [],
            clinical_notes=req.clinical_notes or "",
            consultation_id=req.consultation_id or "",
            booking_id=req.booking_id,
            advice=req.advice or [],
            requires_followup=req.requires_followup,
            followup_in_days=req.followup_in_days,
            vitals_recorded=req.vitals_recorded,
            email_sent=email_sent,
        )
    except Exception as persist_err:
        logger.warning(f"Non-fatal e-Rx persistence warning: {persist_err}")

    msg = (
        f"Digital e-Prescription successfully dispatched to {req.patient_email}"
        if email_sent
        else f"Digital e-Prescription saved to Patient Dashboard (email delivery to {req.patient_email} could not be confirmed)."
    )
    return {
        "success": True,
        "message": msg,
        "recipient": req.patient_email,
        "email_sent": email_sent,
        "saved_to_ehr": persisted.get("saved_to_ehr", False),
        "prescription_id": persisted.get("prescription_id", ""),
    }


