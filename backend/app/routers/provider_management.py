"""
Provider Management Router — Phase 6A
Post-registration management for Doctors and Organizations.
Doctors: set availability, manage slots, view appointments.
Organizations: add doctors, set services/fees, manage calendar.
"""
import uuid
import re
import json
import logging
from datetime import datetime, timezone, date, timedelta, time
from typing import Any, Optional, List
from fastapi import APIRouter, HTTPException, Depends, Query, UploadFile, File
from pydantic import BaseModel, Field
from app.middleware.auth import get_current_user, get_optional_current_user
from app.database import supabase
from app.utils.slot_time import slot_date_ist, slot_hhmm_ist
from app.models.schemas import APIResponse
from app.services import provider_modes
from app.services.doctor_branches import resolve_branch, doctor_branch_shifts
from app.services.storage import StorageService
from app.utils.db_helpers import _rows
from app.services.scope_catalogs import (
    is_allowed_diagnostic_center_service,
    get_diagnostic_center_scope,
)

from app.utils.personas import is_test_persona

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/providers", tags=["Provider Management"])


# ─── Request Models ───────────────────────────────────────────────────────

DAY_NAMES = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]


# Roles that publish a bookable schedule of their own (as opposed to
# organizations, which publish opening hours).
SCHEDULING_PROVIDER_ROLES = ("doctor", "physiotherapist", "dietitian", "nurse", "dentist", "admin")


class AvailabilityCreate(BaseModel):
    day_of_week: int = Field(..., ge=0, le=6, description="0=Sunday, 6=Saturday")
    start_time: str = Field(..., description="HH:MM format, e.g. '09:00'")
    end_time: str = Field(..., description="HH:MM format, e.g. '13:00'")
    slot_duration_minutes: int = Field(30, ge=10, le=120)
    consultation_mode: str = Field("in_person")
    max_patients_per_slot: int = Field(1, ge=1, le=10)
    location_name: Optional[str] = ""
    location_address: Optional[str] = ""
    organization_id: Optional[str] = None
    # Write the same block to all seven days, linked by one template_group_id so
    # it can later be edited or removed as a unit. Doctors keep the same clinic
    # hours most days; entering them seven times is pure friction.
    apply_to_all_days: bool = False
    # Explicit list of days [0..6] to apply hours to (e.g. Mon-Sat without Sun)
    days: Optional[List[int]] = None
    # With apply_to_all_days or days, replace any existing blocks on the days covered
    # instead of stacking a second one on top.
    replace_existing: bool = False


class ShiftScheduleCreate(BaseModel):
    consultation_mode: str = Field("in_person", description="'in_person', 'online', or 'home_visit'")
    slot_duration_minutes: int = Field(30, ge=10, le=120)
    selected_days: List[int] = Field(default=[1, 2, 3, 4, 5, 6], description="0=Sun, 6=Sat")
    morning_shift_enabled: bool = True
    morning_start: str = Field("09:00", description="HH:MM format")
    morning_end: str = Field("12:00", description="HH:MM format")
    evening_shift_enabled: bool = True
    evening_start: str = Field("17:00", description="HH:MM format")
    evening_end: str = Field("19:00", description="HH:MM format")
    location_name: Optional[str] = ""
    location_address: Optional[str] = ""
    replace_existing: bool = True
    # Walk-in shifts at a linked organisation: which organisation and which of
    # its branches ("main" = main facility). Omitted = the doctor's own clinic.
    organization_id: Optional[str] = None
    branch_id: Optional[str] = None


class AvailabilityUpdate(BaseModel):
    start_time: Optional[str] = None
    end_time: Optional[str] = None
    slot_duration_minutes: Optional[int] = None
    consultation_mode: Optional[str] = None
    max_patients_per_slot: Optional[int] = None
    is_active: Optional[bool] = None
    location_name: Optional[str] = None
    location_address: Optional[str] = None


class BlockedDateCreate(BaseModel):
    blocked_date: str = Field(..., description="YYYY-MM-DD")
    reason: Optional[str] = ""


class FeeCreate(BaseModel):
    fee_type: str = Field("in_person", description="in_person, online, or home_visit")
    amount: float = Field(..., gt=0)
    organization_id: Optional[str] = None


class OrgDoctorAdd(BaseModel):
    doctor_email: str = Field(..., description="Email of an existing doctor on CallMedex")
    specialization: Optional[str] = ""
    consultation_fee: Optional[float] = 0


class OrgBranchCreate(BaseModel):
    name: str = Field(..., description="Branch name, e.g. 'MVP Colony Branch'")
    address: str = Field(..., description="Physical street address")
    city: Optional[str] = Field("Visakhapatnam", description="City")
    phone: Optional[str] = Field("", description="Phone contact or operating hours")
    lat: Optional[float] = None
    lng: Optional[float] = None


class OrgBranchUpdate(BaseModel):
    name: Optional[str] = None
    address: Optional[str] = None
    city: Optional[str] = None
    phone: Optional[str] = None
    lat: Optional[float] = None
    lng: Optional[float] = None
    is_active: Optional[bool] = None


class OrgDoctorShift(BaseModel):
    day_of_week: Optional[int] = Field(None, ge=0, le=6, description="0=Sunday, 6=Saturday")
    days_of_week: Optional[List[int]] = Field(default=None, description="0=Sunday, 6=Saturday list")
    start_time: str = Field(..., description="HH:MM format, e.g. '09:30'")
    end_time: str = Field(..., description="HH:MM format, e.g. '12:00'")
    slot_duration_minutes: Optional[int] = Field(10, ge=5, le=120)
    branch_id: Optional[str] = Field(None, description="Branch UUID for this shift")
    branch_name: Optional[str] = Field(None, description="Branch Name for this shift")


class OrgDoctorScheduleUpdate(BaseModel):
    shifts: List[OrgDoctorShift]
    slot_duration_minutes: Optional[int] = Field(10, ge=5, le=120)
    consultation_fee: Optional[float] = None
    specialization: Optional[str] = None


class OrgServiceCreate(BaseModel):
    service_type: str = Field("lab_test")
    name: str
    description: Optional[str] = ""
    price: float = Field(..., gt=0)
    included_tests: Optional[List[str]] = []
    home_collection_available: Optional[bool] = False
    home_collection_surcharge: Optional[float] = 0


class OrgPackageCreate(BaseModel):
    name: str
    description: Optional[str] = ""
    tests_included: List[str]
    price: float = Field(..., gt=0)


class OrgTimingsUpdate(BaseModel):
    day_of_week: int = Field(..., ge=0, le=6)
    is_open: bool
    open_time: Optional[str] = None
    close_time: Optional[str] = None


class ProviderProfileUpdate(BaseModel):
    full_name: Optional[str] = None
    mobile: Optional[str] = None
    specialization: Optional[str] = None
    qualification: Optional[str] = None
    hospital_clinic_name: Optional[str] = None
    years_of_experience: Optional[int] = None
    medical_license_number: Optional[str] = None
    certification_number: Optional[str] = None
    bio: Optional[str] = None
    fee_justification: Optional[str] = None
    languages_spoken: Optional[List[str]] = None
    urgent_home_visit_fee: Optional[float] = None
    normal_home_visit_fee: Optional[float] = None
    # Pharmacy operational details (pharmacies table). Licence, drug licence
    # and GST numbers are verification-bound and deliberately not editable.
    pharmacy_name: Optional[str] = None
    pharmacist_in_charge: Optional[str] = None
    operating_hours: Optional[str] = None
    home_delivery: Optional[bool] = None
    available_24x7: Optional[bool] = None
    service_radius_km: Optional[float] = Field(None, gt=0, le=50)
    nurse_type: Optional[str] = None
    phleb_type: Optional[str] = None
    specializations: Optional[List[str]] = None
    consultation_fee: Optional[float] = Field(None, ge=0, le=100000)
    walkin_fee: Optional[float] = Field(None, ge=0, le=100000)
    home_visit_fee: Optional[float] = Field(None, ge=0, le=100000)
    available_for_online: Optional[bool] = None
    available_for_home_visit: Optional[bool] = None
    consultation_mode: Optional[str] = None


# ═══════════════════════════════════════════════════════════════════════════
# DOCTOR ENDPOINTS
# ═══════════════════════════════════════════════════════════════════════════

@router.get("/my-availability")
async def get_my_availability(current_user: dict = Depends(get_current_user)):
    """Doctor views their weekly availability schedule."""
    if not supabase:
        raise HTTPException(500, "Database not configured")

    try:
        result = (
            supabase.table("doctor_availability")
            .select("*")
            .eq("doctor_id", current_user["sub"])
            .order("day_of_week")
            .order("start_time")
            .execute()
        )
        return {"success": True, "availability": result.data or []}
    except Exception as e:
        logger.error(f"Error fetching availability: {e}")
        raise HTTPException(500, "Failed to fetch availability")


@router.get("/my-linked-branches")
async def get_my_linked_branches(current_user: dict = Depends(get_current_user)):
    """Every real branch of every organisation this doctor is linked to.

    The doctor's shift builder used to seed two invented branches from
    localStorage and make the doctor retype their clinic's name by hand, so
    shifts never carried the organisation or branch they were at.
    """
    if not supabase:
        return {"success": True, "branches": []}
    try:
        links = _rows(
            supabase.table("organization_doctors")
            .select("organization_id, is_active")
            .eq("doctor_user_id", current_user["sub"])
            .execute()
        )
        org_ids = [l["organization_id"] for l in links if l.get("organization_id") and l.get("is_active") is not False]
        # Also include multi-disciplinary organizations (e.g. physiotherapy_center)
        # linked through organization_members.
        try:
            member_links = _rows(
                supabase.table("organization_members")
                .select("organization_id, is_active")
                .eq("member_user_id", current_user["sub"])
                .execute()
            )
            for ml in member_links:
                if ml.get("organization_id") and ml.get("is_active") is not False and ml["organization_id"] not in org_ids:
                    org_ids.append(ml["organization_id"])
        except Exception:
            pass
        if not org_ids:
            return {"success": True, "branches": []}
        orgs = _rows(
            supabase.table("organizations")
            .select("id, user_id, organization_name, verification_status")
            .in_("id", org_ids)
            .execute()
        )
        owner_ids = [o["user_id"] for o in orgs if o.get("user_id")]
        addresses = {
            u["id"]: u for u in _rows(
                supabase.table("users").select("id, address, city").in_("id", owner_ids).execute()
            )
        } if owner_ids else {}
        by_owner: dict = {}
        if owner_ids:
            for b in _rows(
                supabase.table("provider_branches")
                .select("id, provider_user_id, name, address, city")
                .in_("provider_user_id", owner_ids)
                .eq("is_active", True)
                .order("created_at")
                .execute()
            ):
                by_owner.setdefault(b["provider_user_id"], []).append(b)

        out = []
        for o in orgs:
            name = o.get("organization_name") or "Clinic"
            owner = addresses.get(o.get("user_id"), {})
            out.append({
                "organization_id": o["id"],
                "organization_name": name,
                "branch_id": "main",
                "name": f"{name} (Main Facility)",
                "address": ", ".join(p for p in [owner.get("address"), owner.get("city")] if p),
                "is_main_branch": True,
            })
            for b in by_owner.get(o.get("user_id"), []):
                if b.get("name") == f"{name} (Main Facility)":
                    continue
                out.append({
                    "organization_id": o["id"],
                    "organization_name": name,
                    "branch_id": str(b["id"]),
                    "name": b.get("name") or "",
                    "address": ", ".join(p for p in [b.get("address"), b.get("city")] if p),
                    "is_main_branch": False,
                })
        return {"success": True, "branches": out}
    except Exception as e:
        logger.error(f"Error loading linked branches: {e}")
        raise HTTPException(500, "Could not load your clinic branches")


@router.post("/availability")
async def create_availability(
    body: AvailabilityCreate,
    current_user: dict = Depends(get_current_user),
):
    """Doctor creates a recurring availability block (e.g., every Monday 9:00-13:00)."""
    if current_user.get("role") not in SCHEDULING_PROVIDER_ROLES:
        raise HTTPException(403, "This account type cannot publish an availability schedule")

    if not supabase:
        raise HTTPException(500, "Database not configured")

    # Validate time format
    try:
        start = datetime.strptime(body.start_time, "%H:%M").time()
        end = datetime.strptime(body.end_time, "%H:%M").time()
        if start >= end:
            raise HTTPException(400, "Start time must be before end time")
    except ValueError:
        raise HTTPException(400, "Invalid time format. Use HH:MM (e.g., '09:00')")

    record = {
        "id": str(uuid.uuid4()),
        "doctor_id": current_user["sub"],
        "day_of_week": body.day_of_week,
        "start_time": body.start_time,
        "end_time": body.end_time,
        "slot_duration_minutes": body.slot_duration_minutes,
        "consultation_mode": body.consultation_mode,
        "max_patients_per_slot": body.max_patients_per_slot,
        "location_name": body.location_name or "",
        "location_address": body.location_address or "",
        "organization_id": body.organization_id,
        "is_active": True,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }

    if body.days:
        days = [int(d) for d in body.days if 0 <= int(d) <= 6]
        if not days:
            days = [body.day_of_week]
    elif body.apply_to_all_days:
        days = list(range(7))
    else:
        days = [body.day_of_week]

    group_id = str(uuid.uuid4()) if (body.apply_to_all_days or (body.days and len(days) > 1)) else None

    try:
        existing = (
            supabase.table("doctor_availability")
            .select("id, day_of_week, start_time, end_time")
            .eq("doctor_id", current_user["sub"])
            .eq("is_active", True)
            .execute()
        ).data or []
    except Exception as e:
        logger.error(f"Error reading existing availability: {e}")
        existing = []

    if body.replace_existing and (body.apply_to_all_days or body.days):
        try:
            if body.apply_to_all_days:
                supabase.table("doctor_availability").delete().eq(
                    "doctor_id", current_user["sub"]
                ).execute()
                existing = []
            elif body.days:
                for d in days:
                    supabase.table("doctor_availability").delete().eq(
                        "doctor_id", current_user["sub"]
                    ).eq("day_of_week", d).execute()
                existing = [row for row in existing if row.get("day_of_week") not in days]
        except Exception as e:
            logger.error(f"Error clearing availability: {e}")

    def overlaps(day: int) -> bool:
        """Two blocks on the same day overlap if each starts before the other ends."""
        for row in existing:
            if row.get("day_of_week") != day:
                continue
            if str(row.get("start_time", ""))[:5] < body.end_time and \
               body.start_time < str(row.get("end_time", ""))[:5]:
                return True
        return False

    records, skipped = [], []
    for day in days:
        if overlaps(day):
            # Overlapping availability produces double-booked slots, so a clash
            # is reported rather than written. Skipping only the clashing day
            # keeps the rest of an "apply to all" usable.
            skipped.append(day)
            continue
        records.append({**record, "id": str(uuid.uuid4()), "day_of_week": day,
                        "template_group_id": group_id})

    if not records:
        raise HTTPException(
            409,
            "That time already overlaps an existing block on "
            + ("every day" if body.apply_to_all_days else "that day"),
        )

    try:
        supabase.table("doctor_availability").insert(records).execute()
    except Exception as e:
        logger.error(f"Error creating availability: {e}")
        raise HTTPException(500, "Failed to create availability")

    message = f"Availability added for {len(records)} day(s)"
    if skipped:
        names = ", ".join(DAY_NAMES[d] for d in skipped)
        message += f". Skipped {names} — an existing block already covers that time."

    return {
        "success": True,
        "message": message,
        "created": len(records),
        "skipped_days": skipped,
        "template_group_id": group_id,
        "availability": records,
    }


@router.post("/availability/shifts")
async def create_shift_availability(
    body: ShiftScheduleCreate,
    current_user: dict = Depends(get_current_user),
):
    """
    Publish shift-based availability (Morning & Evening Shifts) across selected days
    with custom slot durations (starting from 10 minutes).
    Matches enterprise clinical workstation standards.
    """
    if current_user.get("role") not in SCHEDULING_PROVIDER_ROLES:
        raise HTTPException(403, "This account type cannot publish availability shifts")

    if not supabase:
        raise HTTPException(500, "Database not configured")

    if not body.morning_shift_enabled and not body.evening_shift_enabled:
        raise HTTPException(400, "At least one shift (Morning or Evening) must be enabled.")

    selected_days = [int(d) for d in body.selected_days if 0 <= int(d) <= 6]
    if not selected_days:
        raise HTTPException(400, "Please select at least one day of the week.")

    # Validate shift times
    shifts_to_create = []
    if body.morning_shift_enabled:
        try:
            m_start = datetime.strptime(body.morning_start, "%H:%M").time()
            m_end = datetime.strptime(body.morning_end, "%H:%M").time()
            if m_start >= m_end:
                raise HTTPException(400, "Morning shift start time must be before end time")
            shifts_to_create.append({"name": "Morning Shift", "start": body.morning_start, "end": body.morning_end})
        except ValueError:
            raise HTTPException(400, "Invalid morning shift time format (use HH:MM)")

    if body.evening_shift_enabled:
        try:
            e_start = datetime.strptime(body.evening_start, "%H:%M").time()
            e_end = datetime.strptime(body.evening_end, "%H:%M").time()
            if e_start >= e_end:
                raise HTTPException(400, "Evening shift start time must be before end time")
            shifts_to_create.append({"name": "Evening Shift", "start": body.evening_start, "end": body.evening_end})
        except ValueError:
            raise HTTPException(400, "Invalid evening shift time format (use HH:MM)")

    # Overlap check between morning and evening if both enabled
    if body.morning_shift_enabled and body.evening_shift_enabled:
        if body.morning_end > body.evening_start:
            raise HTTPException(400, "Morning shift cannot overlap with evening shift")

    doctor_id = current_user["sub"]
    walkin = body.consultation_mode == "in_person"
    org_id = body.organization_id if walkin and body.organization_id else None
    branch_key = None          # "main" or a provider_branches id, for org shifts
    org_name = ""
    resolver_branches: list = []
    location_name = (body.location_name or "").strip()
    location_address = (body.location_address or "").strip()

    if org_id:
        link = _rows(
            supabase.table("organization_doctors").select("is_active")
            .eq("organization_id", org_id).eq("doctor_user_id", doctor_id).execute()
        )
        if not link or link[0].get("is_active") is False:
            raise HTTPException(403, "You are not linked to that organisation")
        org = _rows(supabase.table("organizations").select("id, user_id, organization_name").eq("id", org_id).limit(1).execute())
        if not org:
            raise HTTPException(404, "Organisation not found")
        org_name = org[0].get("organization_name") or "Clinic"
        branch_rows = _rows(
            supabase.table("provider_branches").select("id, name, address, city")
            .eq("provider_user_id", org[0].get("user_id")).eq("is_active", True).execute()
        )
        resolver_branches = [{"id": "main", "name": f"{org_name} (Main Facility)"}] + [
            {"id": str(b["id"]), "name": b.get("name")} for b in branch_rows
        ]
        branch_key = body.branch_id if body.branch_id and body.branch_id not in ("undefined", "null", "") else "main"
        if branch_key == "main":
            owner = _rows(supabase.table("users").select("address, city").eq("id", org[0].get("user_id")).limit(1).execute())
            location_name = f"{org_name} (Main Facility)"
            location_address = ", ".join(p for p in [(owner[0] if owner else {}).get("address"), (owner[0] if owner else {}).get("city")] if p)
        else:
            match = next((b for b in branch_rows if str(b["id"]) == branch_key), None)
            if not match:
                raise HTTPException(400, f"That branch is not an active branch of {org_name}")
            location_name = match.get("name") or ""
            location_address = ", ".join(p for p in [match.get("address"), match.get("city")] if p)
    elif walkin and not location_name:
        raise HTTPException(400, "Choose the clinic or branch these walk-in hours are at")

    def _same_place(row: dict) -> bool:
        """Is an existing row at the location this publish is for?"""
        if not walkin:
            return True
        if org_id:
            return resolve_branch(row, org_id, org_name, resolver_branches) == branch_key
        return not row.get("organization_id") and " ".join((row.get("location_name") or "").lower().split()) == " ".join(location_name.lower().split())

    existing = _rows(
        supabase.table("doctor_availability")
        .select("id, day_of_week, start_time, end_time, consultation_mode, organization_id, template_group_id, location_name, is_active")
        .eq("doctor_id", doctor_id)
        .execute()
    )
    # Replacing is scoped to the same mode, day AND place. It used to clear the
    # whole day for the mode, so publishing a branch's afternoon hours silently
    # wiped the doctor's morning hours at every other branch.
    replaced = [
        r["id"] for r in existing
        if body.replace_existing and r.get("consultation_mode") == body.consultation_mode
        and r.get("day_of_week") in selected_days and _same_place(r)
    ]
    is_multimodal_role = current_user.get("role") in ("physiotherapist", "dietitian")
    if walkin or is_multimodal_role:
        others = [
            r for r in existing
            if r["id"] not in replaced
            and r.get("is_active", True)
            and r.get("day_of_week") in selected_days
            and (is_multimodal_role or r.get("consultation_mode") == "in_person")
        ]
        for s in shifts_to_create:
            for r in others:
                if str(r.get("start_time"))[:5] < s["end"] and s["start"] < str(r.get("end_time"))[:5]:
                    other_label = (
                        r.get("location_name") or r.get("consultation_mode") or "another shift"
                    )
                    raise HTTPException(
                        409,
                        f"{DAY_NAMES[r['day_of_week']]} {s['start']}–{s['end']} overlaps your existing "
                        f"{other_label} hours ({str(r['start_time'])[:5]}–{str(r['end_time'])[:5]}).",
                    )

    # Build shift records
    records = []
    group_id = str(uuid.uuid4())
    now_iso = datetime.now(timezone.utc).isoformat()

    for day in selected_days:
        for s in shifts_to_create:
            records.append({
                "id": str(uuid.uuid4()),
                "doctor_id": current_user["sub"],
                "day_of_week": day,
                "start_time": s["start"],
                "end_time": s["end"],
                "slot_duration_minutes": body.slot_duration_minutes,
                "consultation_mode": body.consultation_mode,
                "max_patients_per_slot": 1,
                "location_name": location_name if walkin else (body.location_name or ""),
                "location_address": location_address if walkin else (body.location_address or ""),
                "organization_id": org_id,
                "is_active": True,
                # At an organisation's branch the branch UUID goes here — the
                # convention every reader (doctor_branches.resolve_branch) and
                # the organisation's own schedule modal share.
                "template_group_id": branch_key if org_id and branch_key != "main" else group_id,
                "created_at": now_iso,
                "updated_at": now_iso,
            })

    if not records:
        raise HTTPException(400, "No shift records to publish")

    # Insert first, then retire the replaced rows, so a failure never leaves
    # the doctor with no hours.
    try:
        supabase.table("doctor_availability").insert(records).execute()
    except Exception as e:
        logger.error(f"Error inserting shifts: {e}")
        raise HTTPException(500, "Failed to publish shift availability")
    if replaced:
        try:
            supabase.table("doctor_availability").delete().in_("id", replaced).execute()
        except Exception as e:
            logger.error(f"Error retiring replaced shifts: {e}")
            try:
                supabase.table("doctor_availability").delete().in_("id", [r["id"] for r in records]).execute()
            except Exception:
                pass
            raise HTTPException(500, "Could not replace your existing hours. Nothing was changed.")

    # Calculate estimated slots per day and week
    total_daily_mins = 0
    for s in shifts_to_create:
        st = datetime.strptime(s["start"], "%H:%M")
        et = datetime.strptime(s["end"], "%H:%M")
        total_daily_mins += int((et - st).total_seconds() / 60)

    slots_per_day = total_daily_mins // body.slot_duration_minutes
    total_slots_week = slots_per_day * len(selected_days)

    return {
        "success": True,
        "message": f"Successfully published {len(records)} shift block(s) across {len(selected_days)} day(s).",
        "days_count": len(selected_days),
        "shifts_per_day": len(shifts_to_create),
        "slots_per_day": slots_per_day,
        "total_slots_week": total_slots_week,
        "template_group_id": group_id,
        "created_records_count": len(records),
    }


@router.put("/availability/{availability_id}")
async def update_availability(
    availability_id: str,
    body: AvailabilityUpdate,
    current_user: dict = Depends(get_current_user),
):
    """Doctor updates an existing availability block."""
    if not supabase:
        raise HTTPException(500, "Database not configured")

    updates = {k: v for k, v in body.model_dump().items() if v is not None}
    if not updates:
        raise HTTPException(400, "No fields to update")

    updates["updated_at"] = datetime.now(timezone.utc).isoformat()

    # Editing a single day of an "all days" template detaches that day from the
    # group. Otherwise a later group-wide edit would silently overwrite the
    # exception the doctor deliberately made — the classic recurring-event trap.
    updates["template_group_id"] = None

    try:
        result = (
            supabase.table("doctor_availability")
            .update(updates)
            .eq("id", availability_id)
            .eq("doctor_id", current_user["sub"])
            .execute()
        )
        if not result.data:
            raise HTTPException(404, "Availability not found or not yours")
        return {
            "success": True,
            "message": "Availability updated for this day only",
            "detached_from_group": True,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error updating availability: {e}")
        raise HTTPException(500, "Failed to update availability")


@router.put("/availability/group/{group_id}")
async def update_availability_group(
    group_id: str,
    body: AvailabilityUpdate,
    current_user: dict = Depends(get_current_user),
):
    """
    Edit every day of an "apply to all days" template at once.

    Days the doctor has since edited individually are already detached from the
    group, so they keep their exception rather than being pulled back in.
    """
    if not supabase:
        raise HTTPException(500, "Database not configured")

    updates = {k: v for k, v in body.model_dump().items() if v is not None}
    if not updates:
        raise HTTPException(400, "No fields to update")
    updates["updated_at"] = datetime.now(timezone.utc).isoformat()

    try:
        result = (
            supabase.table("doctor_availability")
            .update(updates)
            .eq("template_group_id", group_id)
            .eq("doctor_id", current_user["sub"])
            .execute()
        )
        rows = result.data or []
        if not rows:
            raise HTTPException(404, "No availability found for that schedule")
        return {
            "success": True,
            "message": f"Updated {len(rows)} day(s)",
            "updated": len(rows),
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error updating availability group: {e}")
        raise HTTPException(500, "Failed to update schedule")


@router.delete("/availability/group/{group_id}")
async def delete_availability_group(
    group_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Remove every day of an "apply to all days" template in one action."""
    if not supabase:
        raise HTTPException(500, "Database not configured")

    try:
        result = (
            supabase.table("doctor_availability")
            .delete()
            .eq("template_group_id", group_id)
            .eq("doctor_id", current_user["sub"])
            .execute()
        )
        removed = len(result.data or [])
        return {
            "success": True,
            "message": f"Removed {removed} day(s)",
            "removed": removed,
        }
    except Exception as e:
        logger.error(f"Error deleting availability group: {e}")
        raise HTTPException(500, "Failed to remove schedule")


@router.delete("/availability/{availability_id}")
async def delete_availability(
    availability_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Doctor deletes an availability block."""
    if not supabase:
        raise HTTPException(500, "Database not configured")

    try:
        result = (
            supabase.table("doctor_availability")
            .delete()
            .eq("id", availability_id)
            .eq("doctor_id", current_user["sub"])
            .execute()
        )
        return {"success": True, "message": "Availability deleted"}
    except Exception as e:
        logger.error(f"Error deleting availability: {e}")
        raise HTTPException(500, "Failed to delete availability")


# ─── Blocked Dates ────────────────────────────────────────────────────────

@router.get("/my-blocked-dates")
async def get_my_blocked_dates(current_user: dict = Depends(get_current_user)):
    """Doctor views their blocked dates (holidays, leave)."""
    if not supabase:
        return {"success": True, "blocked_dates": []}

    try:
        result = (
            supabase.table("doctor_blocked_dates")
            .select("*")
            .eq("doctor_id", current_user["sub"])
            .gte("blocked_date", (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)).date().isoformat())
            .order("blocked_date")
            .execute()
        )
        return {"success": True, "blocked_dates": result.data or []}
    except Exception as e:
        logger.error(f"Error fetching blocked dates: {e}")
        return {"success": True, "blocked_dates": []}


@router.post("/blocked-dates")
async def add_blocked_date(
    body: BlockedDateCreate,
    current_user: dict = Depends(get_current_user),
):
    """Doctor blocks a specific date (holiday, leave)."""
    if not supabase:
        raise HTTPException(500, "Database not configured")

    try:
        record = {
            "id": str(uuid.uuid4()),
            "doctor_id": current_user["sub"],
            "blocked_date": body.blocked_date,
            "reason": body.reason or "",
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        supabase.table("doctor_blocked_dates").insert(record).execute()
        return {"success": True, "message": f"Date {body.blocked_date} blocked"}
    except Exception as e:
        logger.error(f"Error blocking date: {e}")
        raise HTTPException(500, "Failed to block date")


@router.delete("/blocked-dates/{blocked_date_id}")
async def remove_blocked_date(
    blocked_date_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Doctor removes a blocked date."""
    if not supabase:
        raise HTTPException(500, "Database not configured")

    try:
        supabase.table("doctor_blocked_dates").delete().eq("id", blocked_date_id).eq("doctor_id", current_user["sub"]).execute()
        return {"success": True, "message": "Blocked date removed"}
    except Exception as e:
        logger.error(f"Error removing blocked date: {e}")
        raise HTTPException(500, "Failed to remove blocked date")


# ─── Consultation Fees ────────────────────────────────────────────────────

@router.get("/my-fees")
async def get_my_fees(current_user: dict = Depends(get_current_user)):
    """Doctor views their consultation fees."""
    if not supabase:
        return {"success": True, "fees": []}

    try:
        result = (
            supabase.table("consultation_fees")
            .select("*")
            .eq("doctor_id", current_user["sub"])
            .eq("is_active", True)
            .execute()
        )
        return {"success": True, "fees": result.data or []}
    except Exception as e:
        logger.error(f"Error fetching fees: {e}")
        return {"success": True, "fees": []}


@router.post("/fees")
async def set_fee(
    body: FeeCreate,
    current_user: dict = Depends(get_current_user),
):
    """Doctor sets a consultation fee for a given mode."""
    if current_user.get("role") not in SCHEDULING_PROVIDER_ROLES:
        raise HTTPException(403, "This account type cannot set consultation fees")

    if not supabase:
        raise HTTPException(500, "Database not configured")

    record = {
        "id": str(uuid.uuid4()),
        "doctor_id": current_user["sub"],
        "organization_id": body.organization_id,
        "fee_type": body.fee_type,
        "amount": body.amount,
        "currency": "INR",
        "is_active": True,
        "set_by": "doctor",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }

    try:
        # Upsert: update if exists, insert if not
        existing = (
            supabase.table("consultation_fees")
            .select("id")
            .eq("doctor_id", current_user["sub"])
            .eq("fee_type", body.fee_type)
            .is_("organization_id", "null" if not body.organization_id else None)
            .execute()
        )

        if body.organization_id:
            existing = (
                supabase.table("consultation_fees")
                .select("id")
                .eq("doctor_id", current_user["sub"])
                .eq("fee_type", body.fee_type)
                .eq("organization_id", body.organization_id)
                .execute()
            )

        if existing.data:
            supabase.table("consultation_fees").update({
                "amount": body.amount,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }).eq("id", existing.data[0]["id"]).execute()
            return {"success": True, "message": f"Fee updated: ₹{body.amount} for {body.fee_type}"}
        else:
            supabase.table("consultation_fees").insert(record).execute()
            return {"success": True, "message": f"Fee set: ₹{body.amount} for {body.fee_type}"}
    except Exception as e:
        logger.error(f"Error setting fee: {e}")
        raise HTTPException(500, "Failed to set fee")


@router.post("/fees/apply-standard")
async def apply_standard_tariffs(
    current_user: dict = Depends(get_current_user),
):
    """
    Apply official CallMedex MOU benchmark prices in 1-click:
    - In-Person Clinic Consultation: ₹500 (Doctor net: ₹400)
    - Online Teleconsultation: ₹400 (Doctor net: ₹320)
    - Doorstep Home Clinical Visit: ₹800 (Doctor net: ₹640)
    """
    if current_user.get("role") not in SCHEDULING_PROVIDER_ROLES:
        raise HTTPException(403, "This account type cannot set consultation fees")

    if not supabase:
        raise HTTPException(500, "Database not configured")

    standard_tariffs = [
        {"fee_type": "in_person", "amount": 500},
        {"fee_type": "online", "amount": 400},
        {"fee_type": "home_visit", "amount": 800},
    ]

    now_iso = datetime.now(timezone.utc).isoformat()
    saved = []

    for t in standard_tariffs:
        try:
            existing = (
                supabase.table("consultation_fees")
                .select("id")
                .eq("doctor_id", current_user["sub"])
                .eq("fee_type", t["fee_type"])
                .execute()
            )
            if existing.data:
                supabase.table("consultation_fees").update({
                    "amount": t["amount"],
                    "updated_at": now_iso,
                }).eq("id", existing.data[0]["id"]).execute()
            else:
                supabase.table("consultation_fees").insert({
                    "id": str(uuid.uuid4()),
                    "doctor_id": current_user["sub"],
                    "fee_type": t["fee_type"],
                    "amount": t["amount"],
                    "currency": "INR",
                    "is_active": True,
                    "set_by": "mou_standard",
                    "created_at": now_iso,
                    "updated_at": now_iso,
                }).execute()
            saved.append(t)
        except Exception as e:
            logger.error(f"Error applying standard fee for {t['fee_type']}: {e}")

    return {
        "success": True,
        "message": "CallMedex official MOU standard tariffs successfully applied.",
        "fees": saved,
    }


# ─── Provider MOU & Legal Agreement Viewer ───────────────────────────────────

def _provider_mou(current_user: dict) -> dict:
    """
    The original agreement(s) this provider accepted, plus the acceptance record.

    When the acceptance row names the documents, those exact keys are shown —
    what the partner signed, even if their organization type changed since.
    Accounts that accepted before documents were fingerprinted fall back to the
    originals for their role and current subtype.
    """
    from app.services.legal import LegalService
    user_id = current_user["sub"]
    role = current_user.get("role", "doctor")

    acceptance = None
    if supabase:
        try:
            acc_res = (
                supabase.table("legal_acceptances")
                .select("status,accepted_at,ip_address,device_info")
                .eq("user_id", user_id)
                .eq("status", "accepted")
                .order("created_at", desc=True)
                .limit(1)
                .execute()
            )
            if acc_res.data:
                acceptance = acc_res.data[0]
        except Exception as e:
            logger.warning(f"Could not read legal acceptance for user {user_id}: {e}")

    accepted_docs = ((acceptance or {}).get("device_info") or {}).get("documents") or []
    accepted_keys = [d.get("key") for d in accepted_docs if d.get("key")]

    phleb_type = organization_type = None
    if not accepted_keys and supabase and role in ("phlebotomist", "organization"):
        table, column = ("phlebotomists", "phleb_type") if role == "phlebotomist" else ("organizations", "organization_type")
        try:
            prof = supabase.table(table).select(column).eq("user_id", user_id).limit(1).execute()
            value = prof.data[0].get(column) if prof.data else None
            phleb_type, organization_type = (value, None) if role == "phlebotomist" else (None, value)
        except Exception as e:
            logger.warning(f"Could not read {column} for MOU of user {user_id}: {e}")

    mou = LegalService.get_partner_mou(
        role, phleb_type=phleb_type, organization_type=organization_type, document_keys=accepted_keys or None,
    )
    accepted_hashes = {d.get("key"): d.get("sha256") for d in accepted_docs}
    documents = [
        {**doc, "matches_accepted_version": (accepted_hashes[doc["key"]] == doc["sha256"]) if doc["key"] in accepted_hashes else None}
        for doc in mou["documents"]
    ]
    return {"role": role, "acceptance": acceptance, "document": mou["document"], "documents": documents}


@router.get("/mou")
async def get_provider_mou(current_user: dict = Depends(get_current_user)):
    """
    The authenticated provider's MOU: the original agreement(s) rendered word
    for word, the legacy single-document view, and the acceptance record.
    """
    from app.services.mou_loader import MouDocumentError
    try:
        mou = _provider_mou(current_user)
    except MouDocumentError as e:
        logger.error(f"Provider MOU could not render the original agreement: {e}")
        raise HTTPException(status_code=503, detail="The agreement document is temporarily unavailable.")
    return {"success": True, **mou}


@router.get("/mou/documents/{key}/download")
async def download_provider_mou(key: str, current_user: dict = Depends(get_current_user)):
    """The untouched original .docx — only one of this provider's own agreements."""
    from app.routers.auth import mou_download_response
    from app.services.mou_loader import MouDocumentError
    try:
        mou = _provider_mou(current_user)
        if key not in {d["key"] for d in mou["documents"]}:
            raise HTTPException(status_code=404, detail="Document not found")
        return mou_download_response(key)
    except MouDocumentError as e:
        logger.error(f"Provider MOU download failed for {key}: {e}")
        raise HTTPException(status_code=503, detail="The agreement document is temporarily unavailable.")


# ─── Provider Profile & Presentation Editor ──────────────────────────────────

@router.put("/profile")
async def update_provider_profile(
    body: ProviderProfileUpdate,
    current_user: dict = Depends(get_current_user),
):
    """
    Update provider's profile, bio, fee justification, and clinical presentation.
    Persists credentials to role table (doctors/nurses/etc) and presentation to documents store.
    """
    user_id = current_user["sub"]
    role = current_user.get("role", "doctor")

    user_updates = {}
    if body.full_name is not None:
        user_updates["full_name"] = body.full_name
    if body.mobile is not None:
        user_updates["mobile"] = body.mobile

    if user_updates and supabase:
        try:
            supabase.table("users").update(user_updates).eq("id", user_id).execute()
        except Exception as e:
            logger.error(f"Failed to update users table: {e}")

    # Role table updates
    from app.routers.auth import ROLE_TABLE_MAP
    role_table = None
    for r_enum, t_name in ROLE_TABLE_MAP.items():
        if (isinstance(r_enum, str) and r_enum == role) or (hasattr(r_enum, "value") and r_enum.value == role):
            role_table = t_name
            break

    if not role_table:
        role_table = "doctors" if role == "doctor" else None

    role_updates = {}
    if role == "pharmacy":
        # A pharmacy row has none of the practitioner columns below; sending
        # them made every pharmacy profile save fail at the database.
        for col in ("pharmacy_name", "pharmacist_in_charge", "operating_hours",
                    "home_delivery", "available_24x7", "service_radius_km"):
            val = getattr(body, col)
            if val is not None:
                role_updates[col] = val.strip() if isinstance(val, str) else val
        if role_updates and supabase:
            try:
                supabase.table("pharmacies").update(role_updates).eq("user_id", user_id).execute()
            except Exception as e:
                logger.error(f"Failed to update pharmacy profile: {e}")
                raise HTTPException(500, "Could not save your pharmacy details")
        return {"success": True, "message": "Pharmacy profile saved.", "data": {**user_updates, **role_updates}}

    if role == "phlebotomist":
        cert_val = (body.certification_number or body.medical_license_number or "").strip()
        if cert_val:
            role_updates["certification_number"] = cert_val
        if body.qualification is not None:
            role_updates["qualification"] = body.qualification
        if body.specialization is not None:
            role_updates["specialization"] = body.specialization
        if body.years_of_experience is not None:
            role_updates["years_of_experience"] = body.years_of_experience
    elif role == "nurse":
        lic_val = (body.medical_license_number or "").strip()
        if lic_val:
            role_updates["nursing_license_number"] = lic_val
        if body.qualification is not None:
            role_updates["qualification"] = body.qualification
        if body.years_of_experience is not None:
            role_updates["years_of_experience"] = body.years_of_experience
        if body.nurse_type in ("full_time", "part_time"):
            role_updates["nurse_type"] = body.nurse_type
        if body.service_radius_km is not None:
            role_updates["service_radius_km"] = body.service_radius_km
    elif role == "dentist":
        lic_val = (body.medical_license_number or "").strip()
        if lic_val:
            role_updates["dental_license_number"] = lic_val
            role_updates["license_number"] = lic_val
        if body.qualification is not None:
            role_updates["qualification"] = body.qualification
        if body.specialization is not None:
            role_updates["specialization"] = body.specialization
        if body.hospital_clinic_name is not None:
            role_updates["clinic_name"] = body.hospital_clinic_name
            role_updates["hospital_clinic_name"] = body.hospital_clinic_name
        if body.years_of_experience is not None:
            role_updates["years_of_experience"] = body.years_of_experience
    elif role == "physiotherapist":
        import math
        lic_val = (body.medical_license_number or "").strip()
        if lic_val:
            role_updates["physio_license_number"] = lic_val
        if body.qualification is not None:
            role_updates["qualification"] = body.qualification
        if body.specializations is not None:
            role_updates["specializations"] = [
                s.strip() for s in body.specializations if isinstance(s, str) and s.strip()
            ]
        elif body.specialization is not None:
            role_updates["specializations"] = [
                s.strip() for s in body.specialization.split(",") if s.strip()
            ]
        if body.hospital_clinic_name is not None:
            role_updates["clinic_center_name"] = body.hospital_clinic_name
        if body.years_of_experience is not None:
            role_updates["years_of_experience"] = body.years_of_experience
        if body.consultation_fee is not None:
            if not math.isfinite(float(body.consultation_fee)):
                raise HTTPException(400, "consultation_fee must be a finite number")
            role_updates["consultation_fee"] = round(float(body.consultation_fee), 2)
        if body.walkin_fee is not None:
            if not math.isfinite(float(body.walkin_fee)):
                raise HTTPException(400, "walkin_fee must be a finite number")
            role_updates["walkin_fee"] = round(float(body.walkin_fee), 2)
        if body.home_visit_fee is not None:
            if not math.isfinite(float(body.home_visit_fee)):
                raise HTTPException(400, "home_visit_fee must be a finite number")
            role_updates["home_visit_fee"] = round(float(body.home_visit_fee), 2)
        if body.service_radius_km is not None:
            if not math.isfinite(float(body.service_radius_km)) or body.service_radius_km < 1 or body.service_radius_km > 50:
                raise HTTPException(400, "service_radius_km must be between 1 and 50 km")
            role_updates["service_radius_km"] = round(float(body.service_radius_km), 2)
        if body.available_for_online is not None:
            role_updates["available_for_online"] = bool(body.available_for_online)
        if body.available_for_home_visit is not None:
            role_updates["available_for_home_visit"] = bool(body.available_for_home_visit)
        if body.consultation_mode is not None:
            cm = body.consultation_mode.strip().lower()
            if cm not in ("online", "clinic", "both", "home_visit"):
                raise HTTPException(400, "consultation_mode must be one of: online, clinic, both, home_visit")
            role_updates["consultation_mode"] = cm
    elif role == "dietitian":
        lic_val = (body.medical_license_number or "").strip()
        if lic_val:
            role_updates["dietitian_license_number"] = lic_val
            role_updates["license_number"] = lic_val
        if body.qualification is not None:
            role_updates["qualification"] = body.qualification
        if body.specialization is not None:
            role_updates["specialization"] = body.specialization
        if body.hospital_clinic_name is not None:
            role_updates["hospital_clinic_name"] = body.hospital_clinic_name
            role_updates["clinic_center_name"] = body.hospital_clinic_name
        if body.years_of_experience is not None:
            role_updates["years_of_experience"] = body.years_of_experience
    else: # doctor and default roles
        if body.specialization is not None:
            role_updates["specialization"] = body.specialization
        if body.qualification is not None:
            role_updates["qualification"] = body.qualification
        if body.hospital_clinic_name is not None:
            role_updates["hospital_clinic_name"] = body.hospital_clinic_name
        if body.years_of_experience is not None:
            role_updates["years_of_experience"] = body.years_of_experience
        if body.medical_license_number is not None:
            role_updates["medical_license_number"] = body.medical_license_number
        if body.languages_spoken is not None:
            role_updates["languages_spoken"] = body.languages_spoken

    existing_verification_status = "pending"
    if role_table and supabase:
        try:
            st_rows = _rows(
                supabase.table(role_table)
                .select("verification_status")
                .eq("user_id", user_id)
                .limit(1)
                .execute()
            )
            if st_rows and st_rows[0].get("verification_status"):
                existing_verification_status = str(st_rows[0]["verification_status"]).lower()
        except Exception:
            pass

    if role_table and role_updates and supabase:
        from app.routers.auth import _unknown_column
        payload = dict(role_updates)
        for _ in range(len(payload) + 1):
            try:
                up_res = supabase.table(role_table).update(payload).eq("user_id", user_id).execute()
                if not up_res.data:
                    insert_payload = {**payload, "id": str(uuid.uuid4()), "user_id": user_id}
                    supabase.table(role_table).insert(insert_payload).execute()
                break
            except Exception as e:
                bad = _unknown_column(str(e), payload)
                if bad:
                    logger.warning(f"Dropping unknown column {bad!r} while updating {role_table}")
                    payload.pop(bad, None)
                    if not payload:
                        break
                else:
                    logger.error(f"Failed to update role table {role_table}: {e}")
                    break

    # ─── Automatic Structural Verification Check on Profile Save ──────────────
    valid_verif_statuses = {"verified", "flagged", "rejected", "pending"}
    verification_status = existing_verification_status or "pending"
    try:
        from app.services.verification import VerificationService
        verif_res = await VerificationService.run_verification(user_id=user_id, role=role)
        cand_status = (verif_res.get("status") or "").lower()
        if cand_status in valid_verif_statuses:
            if existing_verification_status == "verified" and cand_status == "pending":
                verification_status = "verified"
            else:
                verification_status = cand_status
    except Exception as ve:
        logger.warning(f"Auto-verification check on profile save failed: {ve}")

    # Bio and Fee Justification Presentation Storage
    presentation_data = {}
    if body.bio is not None:
        presentation_data["bio"] = body.bio
    if body.fee_justification is not None:
        presentation_data["fee_justification"] = body.fee_justification
    if body.urgent_home_visit_fee is not None:
        presentation_data["urgent_home_visit_fee"] = body.urgent_home_visit_fee
    if body.normal_home_visit_fee is not None:
        presentation_data["normal_home_visit_fee"] = body.normal_home_visit_fee

    if (body.bio is not None or body.fee_justification is not None or body.urgent_home_visit_fee is not None or body.normal_home_visit_fee is not None) and supabase:
        try:
            # Check for existing presentation doc
            existing = (
                supabase.table("documents")
                .select("id, verification_notes")
                .eq("user_id", user_id)
                .eq("document_type", "provider_presentation")
                .order("uploaded_at", desc=True)
                .limit(1)
                .execute()
            )
            merged_notes = {}
            if existing.data and existing.data[0].get("verification_notes"):
                try:
                    merged_notes = json.loads(existing.data[0]["verification_notes"])
                except Exception:
                    merged_notes = {}
            merged_notes.update(presentation_data)

            if existing.data:
                supabase.table("documents").update({
                    "verification_notes": json.dumps(merged_notes),
                }).eq("id", existing.data[0]["id"]).execute()
            else:
                supabase.table("documents").insert({
                    "id": str(uuid.uuid4()),
                    "user_id": user_id,
                    "document_type": "provider_presentation",
                    "file_name": "presentation.json",
                    "file_url": "internal://presentation",
                    "verification_notes": json.dumps(merged_notes),
                    "verification_status": "verified",
                }).execute()
        except Exception as pe:
            logger.error(f"Failed to store presentation document: {pe}")

    return {
        "success": True,
        "message": "Provider profile, presentation, and fee justification saved successfully.",
        "verification_status": verification_status,
        "data": {
            **user_updates,
            **role_updates,
            **presentation_data,
            "verification_status": verification_status,
        },
    }


# ─── Doctor Profile Photo Pipeline ──────────────────────────────────────────

@router.post("/profile-photo")
async def upload_profile_photo(
    file: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
):
    """
    Upload and verify doctor/provider profile photo (< 4MB JPEG/PNG/WebP).
    Stores publicly in Supabase 'profile-photos' bucket and updates documents store.
    """
    if not supabase:
        raise HTTPException(500, "Database service not configured.")

    user_id = current_user["sub"]
    role = current_user.get("role", "doctor")
    if role not in SCHEDULING_PROVIDER_ROLES and role not in ("doctor", "dentist", "physiotherapist", "dietitian", "nurse", "phlebotomist"):
        raise HTTPException(403, "Only registered healthcare providers can upload a practitioner profile photo.")

    filename = file.filename or "profile.jpg"
    ext = filename.split(".")[-1].lower() if "." in filename else "jpg"
    if ext not in ("jpg", "jpeg", "png", "webp"):
        raise HTTPException(400, "Unsupported image format. Please upload JPEG, PNG, or WebP.")

    contents = await file.read()
    if len(contents) > 4 * 1024 * 1024:
        raise HTTPException(400, "Profile photo size must be less than 4MB.")
    if len(contents) < 100:
        raise HTTPException(400, "Uploaded file is too small or corrupt.")

    photo_url = StorageService.upload_profile_photo(user_id, contents, ext)
    if not photo_url:
        raise HTTPException(400, "Failed to process photo. Please verify image file integrity.")

    now_iso = datetime.now(timezone.utc).isoformat()

    # 1. Upsert into documents table with document_type='profile_photo'
    try:
        existing_doc = (
            supabase.table("documents")
            .select("id")
            .eq("user_id", user_id)
            .eq("document_type", "profile_photo")
            .limit(1)
            .execute()
        )
        if existing_doc.data:
            doc_id = existing_doc.data[0]["id"]
            supabase.table("documents").update({
                "file_url": photo_url,
                "file_name": filename,
                "verification_status": "verified",
                "uploaded_at": now_iso,
            }).eq("id", doc_id).execute()
        else:
            supabase.table("documents").insert({
                "id": str(uuid.uuid4()),
                "user_id": user_id,
                "document_type": "profile_photo",
                "file_name": filename,
                "file_url": photo_url,
                "verification_status": "verified",
                "uploaded_at": now_iso,
            }).execute()
    except Exception as de:
        logger.error(f"Error registering profile photo in documents: {de}")

    # 2. Sync profile_photo_url into provider_presentation verification_notes
    try:
        pres_doc = (
            supabase.table("documents")
            .select("id, verification_notes")
            .eq("user_id", user_id)
            .eq("document_type", "provider_presentation")
            .limit(1)
            .execute()
        )
        if pres_doc.data:
            notes = {}
            if pres_doc.data[0].get("verification_notes"):
                try:
                    notes = json.loads(pres_doc.data[0]["verification_notes"])
                except Exception:
                    notes = {}
            notes["profile_photo_url"] = photo_url
            supabase.table("documents").update({
                "verification_notes": json.dumps(notes),
            }).eq("id", pres_doc.data[0]["id"]).execute()
    except Exception as pe:
        logger.warning(f"Failed to sync profile photo to presentation notes: {pe}")

    return {
        "success": True,
        "profile_photo_url": photo_url,
        "message": "Practitioner profile photo uploaded and verified successfully.",
    }


@router.delete("/profile-photo")
async def delete_profile_photo(
    current_user: dict = Depends(get_current_user),
):
    """Delete practitioner profile photo."""
    if not supabase:
        raise HTTPException(500, "Database service not configured.")

    user_id = current_user["sub"]
    try:
        supabase.table("documents").delete().eq("user_id", user_id).eq("document_type", "profile_photo").execute()

        # Clean from presentation notes
        pres_doc = (
            supabase.table("documents")
            .select("id, verification_notes")
            .eq("user_id", user_id)
            .eq("document_type", "provider_presentation")
            .limit(1)
            .execute()
        )
        if pres_doc.data and pres_doc.data[0].get("verification_notes"):
            try:
                notes = json.loads(pres_doc.data[0]["verification_notes"])
                if "profile_photo_url" in notes:
                    del notes["profile_photo_url"]
                    supabase.table("documents").update({
                        "verification_notes": json.dumps(notes),
                    }).eq("id", pres_doc.data[0]["id"]).execute()
            except Exception:
                pass
    except Exception as e:
        logger.error(f"Error removing profile photo: {e}")
        raise HTTPException(500, "Failed to remove profile photo.")

    return {"success": True, "message": "Profile photo removed successfully."}


@router.get("/my-profile-photo")
async def get_my_profile_photo(
    current_user: dict = Depends(get_current_user),
):
    """Fetch authenticated provider's current profile photo URL."""
    if not supabase:
        return {"success": True, "profile_photo_url": ""}

    user_id = current_user["sub"]
    try:
        res = (
            supabase.table("documents")
            .select("file_url")
            .eq("user_id", user_id)
            .eq("document_type", "profile_photo")
            .limit(1)
            .execute()
        )
        url = res.data[0]["file_url"] if res.data else ""
        return {"success": True, "profile_photo_url": url}
    except Exception as e:
        logger.warning(f"Error fetching profile photo: {e}")
        return {"success": True, "profile_photo_url": ""}



# ─── Generate Bookable Slots for a Date ───────────────────────────────────

@router.get("/slots")
async def get_available_slots(
    provider_id: str = Query(..., description="Provider user ID"),
    target_date: str = Query(..., description="YYYY-MM-DD"),
    mode: Optional[str] = Query(
        None,
        description="Filter to one consultation mode: in_person, online or home_visit",
    ),
    branch_id: Optional[str] = Query(
        None,
        description="Optional branch UUID to filter shifts/slots specific to that physical branch",
    ),
    org_id: Optional[str] = Query(
        None,
        description="Organisation (organizations.id or its users.id) the walk-in visit is at; "
                    "with branch_id (default 'main') only that branch's shifts produce slots",
    ),
    current_user: Optional[dict] = Depends(get_optional_current_user),
):
    """
    Generate bookable slots for a provider (doctor, physiotherapist, dietitian
    or nurse) on a specific date. Reads their weekly availability, checks for
    blocked dates, and removes already-booked slots.

    `mode` matters for providers who work more than one way: a physiotherapist
    publishes walk-in centre hours AND online consultation hours, and a patient
    booking a walk-in appointment must not be shown the teleconsult slots.
    """
    if not supabase:
        raise HTTPException(500, "Database not configured")

    # Called directly (other routers, tests) the optional params arrive as their
    # Query(None) defaults, which are truthy objects — filtering on them emptied
    # every result.
    mode = mode if isinstance(mode, str) else None
    branch_id = branch_id if isinstance(branch_id, str) else None
    org_id = org_id if isinstance(org_id, str) else None

    try:
        target = datetime.strptime(target_date, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(400, "Invalid date format. Use YYYY-MM-DD")

    # Everything here is IST wall-clock: slot times are stored that way and the
    # patient is in India. The server runs UTC in production.
    ist_now = datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)
    ist_today = ist_now.date()

    # Don't allow booking in the past
    if target < ist_today:
        return {"success": True, "slots": [], "message": "Cannot book past dates"}

    # Resolve provider IDs across doctors and physiotherapists (supports both profile.id and users.id)
    doc_ids = [provider_id]
    resolved_user_id = provider_id
    provider_profile_row: Optional[dict] = None
    provider_role_hint: Optional[str] = None
    for tbl, r_name in (("doctors", "doctor"), ("physiotherapists", "physiotherapist"), ("dietitians", "dietitian"), ("nurses", "nurse")):
        try:
            q_match = (
                supabase.table(tbl)
                .select("*")
                .or_(f"id.eq.{provider_id},user_id.eq.{provider_id}")
                .limit(1)
                .execute()
            )
            if q_match.data:
                p_row = q_match.data[0]
                provider_profile_row = p_row
                provider_role_hint = r_name
                if p_row.get("id"):
                    doc_ids.append(p_row["id"])
                if p_row.get("user_id"):
                    doc_ids.append(p_row["user_id"])
                    resolved_user_id = p_row["user_id"]
                break
        except Exception:
            pass
    doc_ids = list(dict.fromkeys(doc_ids))

    # Gate slots for public/patient callers: hide test personas and unverified providers.
    caller_dict = current_user if isinstance(current_user, dict) else {}
    caller_uid = caller_dict.get("sub")
    caller_role = (caller_dict.get("role") or "").lower()
    is_self_or_admin = bool(caller_role == "admin" or (caller_uid and caller_uid in doc_ids))
    if not is_self_or_admin:
        from app.utils.personas import is_test_persona
        try:
            u_match = (
                supabase.table("users")
                .select("id, email, owner_email, registrant_role, role, is_active, registration_status")
                .eq("id", resolved_user_id)
                .limit(1)
                .execute()
            )
            u_row = (u_match.data or [None])[0]
        except Exception as ue:
            logger.error(f"Failed to verify provider user status for slots ({provider_id}): {ue}")
            raise HTTPException(503, "Could not verify provider availability")

        if u_row is None and provider_profile_row is None:
            raise HTTPException(404, "Provider not found")
        if u_row is not None:
            if u_row.get("is_active") is False or (u_row.get("registration_status") or "").lower() == "suspended":
                return {"success": True, "slots": [], "message": "Provider is currently unavailable"}
            if is_test_persona(u_row):
                raise HTTPException(404, "Provider not found")
        if provider_profile_row is not None:
            v_stat = provider_profile_row.get("verification_status")
            if v_stat is not None and str(v_stat).lower() != "verified":
                return {"success": True, "slots": [], "message": "Provider is not verified for bookings"}
            # Also honor provider_settings.is_listed=False for real patients
            try:
                ps_rows = _rows(
                    supabase.table("provider_settings")
                    .select("provider_user_id, is_listed")
                    .eq("provider_user_id", resolved_user_id)
                    .limit(1)
                    .execute()
                )
                if ps_rows and ps_rows[0].get("is_listed") is False:
                    raise HTTPException(404, "Provider not found")
            except HTTPException:
                raise
            except Exception as pse:
                logger.warning(f"provider_settings check failed on slots for {resolved_user_id}: {pse}")

    # Check if date is blocked
    try:
        blocked_query = supabase.table("doctor_blocked_dates").select("id")
        if len(doc_ids) > 1 and hasattr(blocked_query, "in_"):
            blocked = blocked_query.in_("doctor_id", doc_ids).eq("blocked_date", target_date).execute()
        else:
            blocked = blocked_query.eq("doctor_id", doc_ids[0]).eq("blocked_date", target_date).execute()
        if blocked.data:
            return {"success": True, "slots": [], "message": "Doctor is not available on this date"}
    except Exception:
        pass

    # Get availability for this day of week
    day_of_week = target.weekday()  # Python: 0=Mon, 6=Sun
    # Convert to our schema: 0=Sun, 6=Sat
    db_day = (day_of_week + 1) % 7

    try:
        avail_base = supabase.table("doctor_availability").select("*")
        if len(doc_ids) > 1 and hasattr(avail_base, "in_"):
            avail_query = avail_base.in_("doctor_id", doc_ids)
        else:
            avail_query = avail_base.eq("doctor_id", doc_ids[0])
        avail_query = avail_query.eq("day_of_week", db_day).eq("is_active", True)
        avail_result = avail_query.execute()

        if mode:
            allowed_modes = (
                ("online", "teleconsultation", "both")
                if mode in ("online", "teleconsultation")
                else ("in_person", "both")
                if mode == "in_person"
                else (mode,)
            )
            avail_result.data = [
                a for a in (avail_result.data or [])
                if (a.get("consultation_mode") or "in_person") in allowed_modes
            ]

        # Branch-specific shift filtering applies only to physical in-person OP shifts
        if mode in (None, "in_person", "both"):
            if org_id and org_id not in ("undefined", "null"):
                want = branch_id if branch_id and branch_id not in ("all", "undefined", "null", "") else "main"
                org_row = _rows(
                    supabase.table("organizations").select("id, user_id, organization_name")
                    .or_(f"id.eq.{org_id},user_id.eq.{org_id}").limit(1).execute()
                )
                if not org_row:
                    return {"success": True, "slots": [], "message": "Facility not found"}
                o = org_row[0]
                o_branches = [{"id": "main", "name": f"{o.get('organization_name') or ''} (Main Facility)"}] + [
                    {"id": str(b["id"]), "name": b.get("name")}
                    for b in _rows(supabase.table("provider_branches").select("id, name")
                                   .eq("provider_user_id", o.get("user_id")).eq("is_active", True).execute())
                ]
                avail_result.data = [
                    a for a in (avail_result.data or [])
                    if a.get("consultation_mode") in ("in_person", "both")
                    and resolve_branch(a, o["id"], o.get("organization_name"), o_branches) == want
                ]
            elif branch_id and branch_id not in ("all", "undefined", "null", ""):
                raw_avail = avail_result.data or []
                if branch_id == "main":
                    filtered_avail = [
                        a for a in raw_avail
                        if not a.get("template_group_id") or "main" in (a.get("location_name") or "").lower()
                    ]
                else:
                    filtered_avail = [
                        a for a in raw_avail
                        if a.get("template_group_id") == branch_id
                    ]
                if filtered_avail or branch_id != "main":
                    avail_result.data = filtered_avail
    except Exception as e:
        logger.error(f"Error fetching availability: {e}")
        raise HTTPException(500, "Failed to fetch availability")

    if not avail_result.data:
        return {"success": True, "slots": [], "message": "No availability on this day"}

    # Get existing bookings for this date and build [start_min, end_min) intervals
    # so overlapping durations (e.g. 60-min home visit vs 30-min slot grid) block
    # accurately across all modes while still honoring max_patients_per_slot.
    booked_intervals: List[tuple] = []
    try:
        bookings_result = (
            supabase.table("bookings")
            .select("slot_id, slot_start, slot_end, status")
            .in_("provider_id", doc_ids)
            .not_.in_("status", ["cancelled", "slot_rejected", "expired", "no_show"])
            .gte("slot_start", f"{target_date}T00:00:00+05:30")
            .lte("slot_start", f"{target_date}T23:59:59+05:30")
            .execute()
        )
        ist_tz = timezone(timedelta(hours=5, minutes=30))
        for b in (bookings_result.data or []):
            if (b.get("status") or "").lower() in ("cancelled", "slot_rejected", "expired", "no_show"):
                continue
            if slot_date_ist(b) != target_date:
                continue
            hhmm = slot_hhmm_ist(b)
            if not hhmm:
                continue
            parts = hhmm.split(":")
            b_start_min = int(parts[0]) * 60 + int(parts[1])
            b_dur = 30
            if b.get("slot_start") and b.get("slot_end"):
                try:
                    sd = datetime.fromisoformat(str(b["slot_start"]).replace("Z", "+00:00"))
                    ed = datetime.fromisoformat(str(b["slot_end"]).replace("Z", "+00:00"))
                    if sd.tzinfo is None:
                        sd = sd.replace(tzinfo=ist_tz)
                    if ed.tzinfo is None:
                        ed = ed.replace(tzinfo=ist_tz)
                    if ed > sd:
                        b_dur = max(10, int((ed - sd).total_seconds() // 60))
                except Exception:
                    pass
            booked_intervals.append((b_start_min, b_start_min + b_dur))
    except Exception as e:
        logger.warning(f"Could not read booked slots for {provider_id} on {target_date}: {e}")

    # Configurable same-day lead time for home visits (default 60 min in IST).
    home_visit_lead_minutes = 60
    if provider_profile_row and provider_profile_row.get("home_visit_lead_minutes") is not None:
        try:
            cand_lead = int(provider_profile_row["home_visit_lead_minutes"])
            if cand_lead >= 0:
                home_visit_lead_minutes = cand_lead
        except (TypeError, ValueError):
            pass

    # Generate slots
    all_slots = []
    seen_slot_keys = set()
    for avail in avail_result.data:
        start_str = avail["start_time"]
        end_str = avail["end_time"]
        duration = avail.get("slot_duration_minutes", 30)
        slot_mode = avail.get("consultation_mode", "in_person")
        max_patients = max(1, int(avail.get("max_patients_per_slot") or 1))
        location = avail.get("location_name", "") or ""

        # Parse times (handle both HH:MM and HH:MM:SS formats)
        start_parts = start_str.split(":")
        end_parts = end_str.split(":")
        start_time = time(int(start_parts[0]), int(start_parts[1]))
        end_time = time(int(end_parts[0]), int(end_parts[1]))

        # Generate individual slots
        current = datetime.combine(target, start_time)
        slot_end = datetime.combine(target, end_time)

        while current + timedelta(minutes=duration) <= slot_end:
            slot_time_str = current.strftime("%H:%M")
            slot_end_str = (current + timedelta(minutes=duration)).strftime("%H:%M")

            cand_start_min = current.hour * 60 + current.minute
            cand_end_min = cand_start_min + int(duration)
            overlap_count = sum(
                1 for bs, be in booked_intervals
                if cand_start_min < be and bs < cand_end_min
            )
            is_booked = overlap_count >= max_patients

            # For today, skip slots that have already passed (or are inside the
            # same-day home-visit travel lead window), comparing in IST on both sides.
            if target == ist_today:
                cutoff_dt = ist_now.replace(tzinfo=None)
                if slot_mode == "home_visit" or mode == "home_visit":
                    cutoff_dt = cutoff_dt + timedelta(minutes=home_visit_lead_minutes)
                if current <= cutoff_dt:
                    current += timedelta(minutes=duration)
                    continue

            dedup_key = (slot_time_str, slot_mode, location.strip().lower())
            if dedup_key in seen_slot_keys:
                current += timedelta(minutes=duration)
                continue
            seen_slot_keys.add(dedup_key)

            all_slots.append({
                "time": slot_time_str,
                "end_time": slot_end_str,
                # %-I is a glibc extension that raises ValueError on Windows.
                "display": f"{(current.hour % 12) or 12}:{current.minute:02d} {'AM' if current.hour < 12 else 'PM'}",
                "consultation_mode": slot_mode,
                "max_patients": max_patients,
                "is_available": not is_booked,
                "location": location,
                "location_address": avail.get("location_address", ""),
                "availability_id": avail["id"],
            })
            current += timedelta(minutes=duration)

    # Sort by time
    all_slots.sort(key=lambda x: x["time"])

    return {"success": True, "slots": all_slots, "date": target_date, "provider_id": provider_id}


# ═══════════════════════════════════════════════════════════════════════════
# ORGANIZATION ENDPOINTS
# ═══════════════════════════════════════════════════════════════════════════

@router.post("/org/add-doctor")
async def org_add_doctor(
    body: OrgDoctorAdd,
    current_user: dict = Depends(get_current_user),
):
    """Organization adds a doctor by their email."""
    if current_user.get("role") not in ("organization", "admin", "processing_center"):
        raise HTTPException(403, "Only organizations can add doctors")

    if not supabase:
        raise HTTPException(500, "Database not configured")

    # Find the doctor by email
    try:
        doctor_result = (
            supabase.table("users")
            .select("id, full_name, email")
            .eq("email", body.doctor_email.strip())
            .eq("role", "doctor")
            .execute()
        )
        if not doctor_result.data:
            raise HTTPException(404, f"No registered doctor found with email: {body.doctor_email}")

        doctor = doctor_result.data[0]
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error finding doctor: {e}")
        raise HTTPException(500, "Failed to find doctor")

    # Get organization ID
    try:
        org_result = (
            supabase.table("organizations")
            .select("id, organization_name")
            .eq("user_id", current_user["sub"])
            .execute()
        )
        if not org_result.data:
            raise HTTPException(404, "Organization profile not found. Complete registration first.")
        org_row = org_result.data[0]
        org_id = org_row["id"]
        org_name = org_row.get("organization_name", "")
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error finding org: {e}")
        raise HTTPException(500, "Failed to find organization")

    # Auto-populate specialization and fee if not explicitly passed
    spec = (body.specialization or "").strip()
    fee = body.consultation_fee or 0
    try:
        doc_prof = supabase.table("doctors").select("specialization, consultation_fee").eq("user_id", doctor["id"]).limit(1).execute()
        if doc_prof.data:
            if not spec:
                spec = doc_prof.data[0].get("specialization") or ""
            if not fee:
                fee = doc_prof.data[0].get("consultation_fee") or 0
    except Exception as e:
        logger.warning(f"Could not load doctor profile for defaults: {e}")

    # Link doctor
    record = {
        "id": str(uuid.uuid4()),
        "organization_id": org_id,
        "doctor_user_id": doctor["id"],
        "specialization": spec,
        "consultation_fee": fee,
        "is_active": True,
        "joined_at": datetime.now(timezone.utc).isoformat(),
    }

    try:
        # Upsert or update existing record if deactivated
        existing_link = (
            supabase.table("organization_doctors")
            .select("id")
            .eq("organization_id", org_id)
            .eq("doctor_user_id", doctor["id"])
            .execute()
        )
        if existing_link.data:
            supabase.table("organization_doctors").update({
                "is_active": True,
                "specialization": spec,
                "consultation_fee": fee,
            }).eq("id", existing_link.data[0]["id"]).execute()
        else:
            supabase.table("organization_doctors").insert(record).execute()

        # Seamlessly associate any doctor availability blocks matching this org name
        if org_name:
            try:
                supabase.table("doctor_availability").update({
                    "organization_id": org_id,
                }).eq("doctor_id", doctor["id"]).ilike("location_name", f"%{org_name}%").execute()
            except Exception as e:
                logger.warning(f"Could not update doctor availability organization_id: {e}")

        return {
            "success": True,
            "message": f"Dr. {doctor['full_name']} added to your organization",
            "doctor": {
                "id": doctor["id"],
                "name": doctor["full_name"],
                "email": doctor["email"],
                "specialization": spec,
                "fee": fee,
            },
        }
    except Exception as e:
        if "duplicate" in str(e).lower() or "unique" in str(e).lower():
            raise HTTPException(409, "This doctor is already linked to your organization")
        logger.error(f"Error adding doctor to org: {e}")
        raise HTTPException(500, "Failed to add doctor")


@router.get("/org/doctors")
async def org_list_doctors(current_user: dict = Depends(get_current_user)):
    """Organization lists all their linked doctors enriched with live schedules and credentials."""
    if not supabase:
        return {"success": True, "doctors": []}

    try:
        org_result = (
            supabase.table("organizations")
            .select("id, organization_name")
            .eq("user_id", current_user["sub"])
            .execute()
        )
        if not org_result.data:
            return {"success": True, "doctors": []}

        org_id = org_result.data[0]["id"]
        org_name = org_result.data[0].get("organization_name", "")

        result = (
            supabase.table("organization_doctors")
            .select("*, users!doctor_user_id(id, full_name, email, mobile)")
            .eq("organization_id", org_id)
            .eq("is_active", True)
            .execute()
        )
        raw_doctors = result.data or []
        doc_user_ids = [d.get("doctor_user_id") for d in raw_doctors if d.get("doctor_user_id")]

        # Enrich with doctor profile (qualifications, years of experience, NMC status)
        doc_profiles = {}
        if doc_user_ids:
            try:
                dp_res = (
                    supabase.table("doctors")
                    .select("user_id, qualification, years_of_experience, verification_status, hospital_clinic_name")
                    .in_("user_id", doc_user_ids)
                    .execute()
                )
                for dp in (dp_res.data or []):
                    doc_profiles[dp["user_id"]] = dp
            except Exception as e:
                logger.warning(f"Could not load doctor profiles for org: {e}")

        # This organisation's branches, to tell which of a doctor's shifts are
        # here (and at which branch) and which are at their own clinic.
        resolver_branches = [{"id": "main", "name": f"{org_name} (Main Facility)"}]
        try:
            resolver_branches += [
                {"id": str(b["id"]), "name": b.get("name")}
                for b in (supabase.table("provider_branches").select("id, name")
                          .eq("provider_user_id", current_user["sub"]).eq("is_active", True)
                          .execute().data or [])
            ]
        except Exception as e:
            logger.warning(f"Could not load org branches for doctor list: {e}")

        # Enrich with live doctor_availability blocks updated by the doctor
        doc_avails = {}
        if doc_user_ids:
            try:
                av_res = (
                    supabase.table("doctor_availability")
                    .select("id, doctor_id, day_of_week, start_time, end_time, consultation_mode, location_name, location_address, slot_duration_minutes, is_active, organization_id, template_group_id")
                    .in_("doctor_id", doc_user_ids)
                    .eq("is_active", True)
                    .order("day_of_week")
                    .order("start_time")
                    .execute()
                )
                for av in (av_res.data or []):
                    branch_id = (
                        resolve_branch(av, org_id, org_name, resolver_branches)
                        if av.get("consultation_mode") == "in_person" else None
                    )
                    doc_avails.setdefault(av["doctor_id"], []).append({
                        "id": av.get("id"),
                        "day_of_week": av.get("day_of_week"),
                        "start_time": str(av.get("start_time", ""))[:5],
                        "end_time": str(av.get("end_time", ""))[:5],
                        "consultation_mode": av.get("consultation_mode"),
                        "slot_duration_minutes": av.get("slot_duration_minutes", 15),
                        "location_name": av.get("location_name", ""),
                        "location_address": av.get("location_address", ""),
                        # Set only for walk-in shifts at THIS organisation.
                        "branch_id": branch_id,
                        "at_this_org": branch_id is not None,
                    })
            except Exception as e:
                logger.warning(f"Could not load doctor availability for org: {e}")

        enriched = []
        for d in raw_doctors:
            uid = d.get("doctor_user_id")
            prof = doc_profiles.get(uid, {})
            all_av = doc_avails.get(uid, [])
            # Walk-in blocks at this organisation only. Listing every in-person
            # block the doctor had anywhere let the org's schedule modal load
            # the doctor's private-clinic hours and re-save them as this org's.
            walkin_blocks = [a for a in all_av if a.get("at_this_org")]
            enriched.append({
                **d,
                "qualification": prof.get("qualification", ""),
                "experience_years": prof.get("years_of_experience", 0),
                "verification_status": prof.get("verification_status", "verified"),
                "hospital_clinic_name": prof.get("hospital_clinic_name") or org_name,
                "availability": all_av,
                "walkin_availability": walkin_blocks,
                "has_active_walkin": len(walkin_blocks) > 0,
                "walkin_blocks_count": len(walkin_blocks),
            })

        return {"success": True, "doctors": enriched}
    except Exception as e:
        logger.error(f"Error listing org doctors: {e}")
        return {"success": True, "doctors": []}


@router.delete("/org/doctor/{doctor_user_id}")
async def org_remove_doctor(
    doctor_user_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Organization removes a linked doctor."""
    if not supabase:
        raise HTTPException(500, "Database not configured")

    try:
        org_result = (
            supabase.table("organizations")
            .select("id")
            .eq("user_id", current_user["sub"])
            .execute()
        )
        if not org_result.data:
            raise HTTPException(404, "Organization not found")

        org_id = org_result.data[0]["id"]
        supabase.table("organization_doctors").update({"is_active": False}).eq("organization_id", org_id).eq("doctor_user_id", doctor_user_id).execute()
        return {"success": True, "message": "Doctor removed from organization"}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error removing doctor: {e}")
        raise HTTPException(500, "Failed to remove doctor")


# ─── Multi-Disciplinary Organization Members (Physio / Dietitian / Dentist / Doctor) ─

ORG_MEMBER_ROLE_TABLES = {
    "doctor": "doctors",
    "physiotherapist": "physiotherapists",
    "dietitian": "dietitians",
    "dentist": "dentists",
}


class OrgMemberAdd(BaseModel):
    organization_id: Optional[str] = None
    member_email: Optional[str] = None
    member_user_id: Optional[str] = None
    member_role: str = Field(..., description="doctor | physiotherapist | dietitian | dentist")
    specialization: Optional[str] = ""
    consultation_fee: Optional[float] = None
    walkin_fee: Optional[float] = None
    home_visit_fee: Optional[float] = None


@router.post("/org/add-member")
async def org_add_member(
    body: OrgMemberAdd,
    current_user: dict = Depends(get_current_user),
):
    """Link a verified doctor, physiotherapist, dietitian, or dentist via organization_members."""
    if current_user.get("role") not in ("organization", "admin", "processing_center"):
        raise HTTPException(403, "Only organizations can add team members.")
    if not supabase:
        raise HTTPException(503, "Database not configured")

    m_role = (body.member_role or "").strip().lower()
    role_tbl = ORG_MEMBER_ROLE_TABLES.get(m_role)
    if not role_tbl:
        raise HTTPException(422, f"member_role must be one of: {', '.join(sorted(ORG_MEMBER_ROLE_TABLES))}")
    if not (body.member_user_id or (body.member_email and body.member_email.strip())):
        raise HTTPException(422, "Provide member_user_id or member_email.")

    # Resolve caller's organization (admins may explicitly specify organization_id)
    org_q = supabase.table("organizations").select("id, organization_name, organization_type")
    if current_user.get("role") == "admin" and body.organization_id:
        org_q = org_q.eq("id", body.organization_id.strip())
    else:
        org_q = org_q.eq("user_id", current_user["sub"])
    org_result = org_q.execute()
    if not org_result.data:
        raise HTTPException(404, "Organization profile not found. Complete registration first.")
    org_row = org_result.data[0]
    org_id = org_row["id"]
    org_name = org_row.get("organization_name", "")

    # Lookup target user
    u_query = supabase.table("users").select(
        "id, full_name, email, owner_email, registrant_role, role, is_active, registration_status"
    )
    if body.member_user_id:
        u_query = u_query.eq("id", body.member_user_id.strip())
    else:
        u_query = u_query.eq("email", body.member_email.strip())
    u_rows = _rows(u_query.limit(1).execute())
    if not u_rows:
        raise HTTPException(404, "Registered member account not found.")
    target_user = u_rows[0]

    if (target_user.get("role") or "").lower() != m_role:
        raise HTTPException(422, f"Target account role '{target_user.get('role')}' does not match '{m_role}'.")
    if target_user.get("is_active") is False or (target_user.get("registration_status") or "").lower() == "suspended":
        raise HTTPException(422, "Cannot link an inactive or suspended account.")
    if is_test_persona(target_user):
        raise HTTPException(422, "Test persona accounts cannot be linked to a live organization.")

    # Verify target has a verified role profile (and is not a test persona)
    p_rows = _rows(
        supabase.table(role_tbl)
        .select("*")
        .eq("user_id", target_user["id"])
        .limit(1)
        .execute()
    )
    if not p_rows:
        raise HTTPException(404, f"No {m_role} profile found for this user.")
    prof = p_rows[0]
    if is_test_persona(prof):
        raise HTTPException(422, "Test persona profiles cannot be linked to a live organization.")
    if (prof.get("verification_status") or "").lower() != "verified":
        raise HTTPException(422, f"Only verified {m_role} accounts can be added to an organization.")

    spec = (body.specialization or "").strip()
    if not spec:
        spec = prof.get("specialization") or ", ".join(prof.get("specializations") or []) or ""
    c_fee = float(body.consultation_fee) if body.consultation_fee is not None else float(prof.get("consultation_fee") or 0)
    w_fee = float(body.walkin_fee) if body.walkin_fee is not None else (float(prof["walkin_fee"]) if prof.get("walkin_fee") is not None else None)
    h_fee = float(body.home_visit_fee) if body.home_visit_fee is not None else (float(prof["home_visit_fee"]) if prof.get("home_visit_fee") is not None else None)
    now_iso = datetime.now(timezone.utc).isoformat()

    existing = _rows(
        supabase.table("organization_members")
        .select("id")
        .eq("organization_id", org_id)
        .eq("member_user_id", target_user["id"])
        .limit(1)
        .execute()
    )
    payload = {
        "member_role": m_role,
        "specialization": spec,
        "consultation_fee": c_fee,
        "walkin_fee": w_fee,
        "home_visit_fee": h_fee,
        "is_active": True,
        "updated_at": now_iso,
    }
    if existing:
        supabase.table("organization_members").update(payload).eq("id", existing[0]["id"]).execute()
    else:
        supabase.table("organization_members").insert({
            "id": str(uuid.uuid4()),
            "organization_id": org_id,
            "member_user_id": target_user["id"],
            "joined_at": now_iso,
            **payload,
        }).execute()

    if org_name:
        try:
            supabase.table("doctor_availability").update({
                "organization_id": org_id,
            }).eq("doctor_id", target_user["id"]).ilike("location_name", f"%{org_name}%").execute()
        except Exception as av_err:
            logger.debug(f"Org member availability link note: {av_err}")

    return {
        "success": True,
        "message": f"{target_user.get('full_name') or m_role.title()} added to your organization.",
        "member": {
            "user_id": target_user["id"],
            "name": target_user.get("full_name") or "",
            "email": target_user.get("email") or "",
            "member_role": m_role,
            "specialization": spec,
            "consultation_fee": c_fee,
            "walkin_fee": w_fee,
            "home_visit_fee": h_fee,
            "is_active": True,
        },
    }


@router.get("/org/members")
async def org_list_members(
    role: Optional[str] = Query(None, description="Optional filter: doctor|physiotherapist|dietitian|dentist"),
    organization_id: Optional[str] = Query(None, description="Admin-only explicit organization UUID"),
    current_user: dict = Depends(get_current_user),
):
    """List active multi-disciplinary members linked to caller's organization."""
    if current_user.get("role") not in ("organization", "admin", "processing_center"):
        raise HTTPException(403, "Only organizations can list team members.")
    if not supabase:
        return {"success": True, "members": []}

    org_q = supabase.table("organizations").select("id, organization_name, organization_type")
    if current_user.get("role") == "admin" and organization_id:
        org_q = org_q.eq("id", organization_id.strip())
    else:
        org_q = org_q.eq("user_id", current_user["sub"])
    org_result = org_q.execute()
    if not org_result.data:
        return {"success": True, "members": []}
    org_id = org_result.data[0]["id"]

    q = (
        supabase.table("organization_members")
        .select("*")
        .eq("organization_id", org_id)
        .eq("is_active", True)
    )
    if role:
        q = q.eq("member_role", role.strip().lower())
    members = _rows(q.execute())
    if not members:
        return {"success": True, "members": [], "count": 0}

    m_uids = list({m["member_user_id"] for m in members if m.get("member_user_id")})
    u_map = {}
    if m_uids:
        for u in _rows(
            supabase.table("users")
            .select("id, full_name, email, mobile, city, district")
            .in_("id", m_uids)
            .execute()
        ):
            u_map[u["id"]] = u

    enriched = []
    for m in members:
        uid = m.get("member_user_id")
        u = u_map.get(uid) or {}
        enriched.append({
            **m,
            "name": u.get("full_name") or "",
            "email": u.get("email") or "",
            "city": u.get("city") or "",
            "district": u.get("district") or "",
        })
    return {"success": True, "members": enriched, "count": len(enriched)}


@router.delete("/org/members/{user_id}")
async def org_remove_member(
    user_id: str,
    organization_id: Optional[str] = Query(None, description="Admin-only explicit organization UUID"),
    current_user: dict = Depends(get_current_user),
):
    """Soft-remove a linked member scoped strictly to caller's organization."""
    if current_user.get("role") not in ("organization", "admin", "processing_center"):
        raise HTTPException(403, "Only organizations can remove team members.")
    if not supabase:
        raise HTTPException(503, "Database not configured")

    org_q = supabase.table("organizations").select("id")
    if current_user.get("role") == "admin" and organization_id:
        org_q = org_q.eq("id", organization_id.strip())
    else:
        org_q = org_q.eq("user_id", current_user["sub"])
    org_result = org_q.execute()
    if not org_result.data:
        raise HTTPException(404, "Organization not found")
    org_id = org_result.data[0]["id"]

    existing = _rows(
        supabase.table("organization_members")
        .select("id")
        .eq("organization_id", org_id)
        .eq("member_user_id", user_id)
        .limit(1)
        .execute()
    )
    if not existing:
        raise HTTPException(404, "Member not found in your organization.")

    supabase.table("organization_members").update({
        "is_active": False,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }).eq("organization_id", org_id).eq("member_user_id", user_id).execute()
    return {"success": True, "message": "Member removed from organization.", "member_user_id": user_id}

# ─── Organization Doctor Schedule Configuration ────────────────────────────
# Note: The canonical route handler update_org_doctor_schedule is registered at /org/doctor/{doctor_user_id}/schedule.
# org_update_doctor_schedule is preserved as an unrouted compatibility alias below to avoid duplicate route collisions.


# ─── Organization Services ────────────────────────────────────────────────

@router.post("/org/services")
async def org_add_service(
    body: OrgServiceCreate,
    current_user: dict = Depends(get_current_user),
):
    """Organization adds a lab test, health package, or imaging service."""
    if current_user.get("role") not in ("organization", "admin"):
        raise HTTPException(403, "Only organizations can add services")

    if not supabase:
        raise HTTPException(500, "Database not configured")

    try:
        org_result = (
            supabase.table("organizations")
            .select("id, organization_type")
            .eq("user_id", current_user["sub"])
            .execute()
        )
        if not org_result.data:
            raise HTTPException(404, "Organization not found")

        org_id = org_result.data[0]["id"]
        org_type = org_result.data[0].get("organization_type")

        # Strict Diagnostic Center Scope Enforcement
        if org_type == "diagnostic_center":
            if body.service_type == "health_package":
                raise HTTPException(
                    403,
                    "Diagnostic centers cannot offer health packages. Packages are managed centrally by CallMedex.",
                )
            if not is_allowed_diagnostic_center_service(body.name, body.service_type):
                raise HTTPException(
                    400,
                    f"Service '{body.name}' is outside Diagnostic Center Scope. Diagnostic centers can strictly only provide MRI, CT Scans, specialized scans, and CBC/Cultures. Arbitrary blood tests and health packages are prohibited.",
                )

        record = {
            "id": str(uuid.uuid4()),
            "organization_id": org_id,
            "service_type": body.service_type,
            "name": body.name,
            "description": body.description or "",
            "price": body.price,
            "included_tests": body.included_tests or [],
            "home_collection_available": body.home_collection_available,
            "home_collection_surcharge": body.home_collection_surcharge or 0,
            "is_active": True,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }

        supabase.table("organization_services").insert(record).execute()

        # ── Best-effort dual-write to provider_services ────────────────────
        # The marketplace reads provider_services, not organization_services,
        # so every org service must also appear in the marketplace table for
        # patients to find it. This is best-effort: never fail the main write.
        try:
            provider_user_id = current_user["sub"]
            slug = re.sub(r"[^a-z0-9]+", "-", body.name.lower()).strip("-")
            # First try exact slug match, then parameterised name ILIKE.
            # Do NOT use .or_() with inline name — comma in the name breaks
            # PostgREST or-filter parsing.
            catalog = _rows(
                supabase.table("service_catalog")
                .select("id, name")
                .eq("slug", slug)
                .limit(1).execute()
            )
            if not catalog:
                catalog = _rows(
                    supabase.table("service_catalog")
                    .select("id, name")
                    .ilike("name", f"%{body.name}%")
                    .limit(1).execute()
                )
            if catalog:
                cat_id = catalog[0]["id"]
                # Check existing row to decide insert vs update
                existing = _rows(
                    supabase.table("provider_services")
                    .select("id")
                    .eq("provider_user_id", provider_user_id)
                    .eq("catalog_id", cat_id)
                    .limit(1).execute()
                )
                mrp = body.price  # org's price is the MRP
                # provider_services DDL columns (layer0_foundation.sql + phase1 ALTERs):
                #   id, provider_user_id, branch_id, name, category, base_price,
                #   home_available, is_active, created_at, mrp, urgent_available,
                #   catalog_id, turnaround_hours
                # NO updated_at column — see layer0_foundation.sql:47-57.
                if existing:
                    supabase.table("provider_services").update({
                        "provider_user_id": provider_user_id,
                        "catalog_id": cat_id,
                        "name": body.name,
                        "category": body.service_type,
                        "base_price": body.price,
                        "mrp": mrp,
                        "home_available": bool(body.home_collection_available),
                        "is_active": True,
                    }).eq("id", existing[0]["id"]).execute()
                else:
                    supabase.table("provider_services").insert({
                        "id": str(uuid.uuid4()),
                        "provider_user_id": provider_user_id,
                        "catalog_id": cat_id,
                        "name": body.name,
                        "category": body.service_type,
                        "base_price": body.price,
                        "mrp": mrp,
                        "home_available": bool(body.home_collection_available),
                        "is_active": True,
                        "created_at": datetime.now(timezone.utc).isoformat(),
                    }).execute()
                logger.info("dual-wrote service '%s' to provider_services (catalog=%s)", body.name, cat_id)
            else:
                logger.info("no catalog match for '%s' — skipping dual-write (org-local only)", body.name)
        except Exception as dw_err:
            logger.warning("dual-write to provider_services failed for '%s': %s", body.name, dw_err)

        return {"success": True, "message": f"Service '{body.name}' added", "service": record}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error adding service: {e}")
        raise HTTPException(500, "Failed to add service")


@router.get("/org/services")
async def org_list_services(current_user: dict = Depends(get_current_user)):
    """Organization lists their services."""
    if not supabase:
        return {"success": True, "services": []}

    try:
        org_result = (
            supabase.table("organizations")
            .select("id")
            .eq("user_id", current_user["sub"])
            .execute()
        )
        if not org_result.data:
            return {"success": True, "services": []}

        result = (
            supabase.table("organization_services")
            .select("*")
            .eq("organization_id", org_result.data[0]["id"])
            .eq("is_active", True)
            .order("service_type")
            .execute()
        )
        return {"success": True, "services": result.data or []}
    except Exception as e:
        logger.error(f"Error listing services: {e}")
        return {"success": True, "services": []}


@router.get("/org/{org_id}/services")
async def get_organization_public_services(org_id: str):
    """Public endpoint for patients to view active services offered by a diagnostic centre/hospital."""
    if not supabase:
        return {"success": True, "services": []}
    try:
        org_result = (
            supabase.table("organizations")
            .select("id")
            .or_(f"id.eq.{org_id},user_id.eq.{org_id}")
            .execute()
        )
        target_org_id = org_result.data[0]["id"] if org_result.data else org_id

        result = (
            supabase.table("organization_services")
            .select("*")
            .eq("organization_id", target_org_id)
            .eq("is_active", True)
            .order("service_type")
            .execute()
        )
        return {"success": True, "services": result.data or []}
    except Exception as e:
        logger.error(f"Error fetching public org services: {e}")
        return {"success": True, "services": []}


@router.delete("/org/services/{service_id}")
async def org_remove_service(
    service_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Organization removes a service."""
    if not supabase:
        raise HTTPException(500, "Database not configured")

    try:
        org_result = (
            supabase.table("organizations")
            .select("id")
            .eq("user_id", current_user["sub"])
            .execute()
        )
        if not org_result.data:
            raise HTTPException(404, "Organization not found")

        supabase.table("organization_services").update({"is_active": False}).eq("id", service_id).eq("organization_id", org_result.data[0]["id"]).execute()
        return {"success": True, "message": "Service removed"}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error removing service: {e}")
        raise HTTPException(500, "Failed to remove service")


@router.get("/org/diagnostic-scope")
async def get_org_diagnostic_scope():
    """Returns the canonical Diagnostic Center Scope (MRI, CT, Scans, CBC, Cultures) with benchmark MRPs."""
    return {
        "success": True,
        "scope": get_diagnostic_center_scope(),
    }


@router.put("/org/services/{service_id}")
async def update_org_service(
    service_id: str,
    body: OrgServiceCreate,
    current_user: dict = Depends(get_current_user),
):
    """Organization updates a service."""
    if not supabase:
        raise HTTPException(500, "Database not configured")

    try:
        org_result = supabase.table("organizations").select("id, organization_type").eq("user_id", current_user["sub"]).execute()
        if not org_result.data:
            raise HTTPException(404, "Organization not found")

        org_type = org_result.data[0].get("organization_type")
        if org_type == "diagnostic_center":
            if body.service_type == "health_package":
                raise HTTPException(
                    403,
                    "Diagnostic centers cannot offer health packages. Packages are managed centrally by CallMedex.",
                )
            if not is_allowed_diagnostic_center_service(body.name, body.service_type):
                raise HTTPException(
                    400,
                    f"Service '{body.name}' is outside Diagnostic Center Scope. Diagnostic centers can strictly only provide MRI, CT Scans, specialized scans, and CBC/Cultures.",
                )

        update_data = {
            "name": body.name,
            "description": body.description,
            "price": body.price,
            "included_tests": body.included_tests,
            "home_collection_available": body.home_collection_available,
            "home_collection_surcharge": body.home_collection_surcharge,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        supabase.table("organization_services").update(update_data).eq("id", service_id).eq("organization_id", org_result.data[0]["id"]).execute()
        return {"success": True, "message": "Service updated successfully"}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error updating service: {e}")
        raise HTTPException(500, "Failed to update service")


@router.post("/org/packages")
async def add_org_package(
    body: OrgPackageCreate,
    current_user: dict = Depends(get_current_user),
):
    """Organization adds a test package."""
    if not supabase:
        raise HTTPException(500, "Database not configured")

    try:
        org_result = supabase.table("organizations").select("id, organization_name, organization_type").eq("user_id", current_user["sub"]).execute()
        if not org_result.data:
            raise HTTPException(404, "Organization not found")

        org_type = org_result.data[0].get("organization_type")
        if org_type == "diagnostic_center":
            raise HTTPException(
                403,
                "Diagnostic centers cannot create health packages. Health packages are managed centrally by CallMedex.",
            )

        package_record = {
            "id": str(uuid.uuid4()),
            "organization_id": org_result.data[0]["id"],
            "organization_name": org_result.data[0]["organization_name"],
            "name": body.name,
            "description": body.description,
            "tests_included": body.tests_included,
            "price": body.price,
            "is_active": True,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        supabase.table("organization_packages").insert(package_record).execute()
        return {"success": True, "message": "Package added successfully"}
    except Exception as e:
        logger.error(f"Error adding package: {e}")
        raise HTTPException(500, "Failed to add package")


@router.get("/org/packages")
async def get_org_packages(current_user: dict = Depends(get_current_user)):
    """Organization retrieves their test packages."""
    if not supabase:
        raise HTTPException(500, "Database not configured")

    try:
        org_result = supabase.table("organizations").select("id").eq("user_id", current_user["sub"]).execute()
        if not org_result.data:
            return {"success": True, "packages": []}

        result = supabase.table("organization_packages").select("*").eq("organization_id", org_result.data[0]["id"]).eq("is_active", True).execute()
        return {"success": True, "packages": result.data or []}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error fetching packages: {e}")
        return {"success": True, "packages": []}


@router.delete("/org/packages/{package_id}")
async def remove_org_package(package_id: str, current_user: dict = Depends(get_current_user)):
    """Organization removes a package."""
    if not supabase:
        raise HTTPException(500, "Database not configured")
    try:
        org_result = supabase.table("organizations").select("id").eq("user_id", current_user["sub"]).execute()
        if not org_result.data:
            raise HTTPException(404, "Organization not found")

        supabase.table("organization_packages").update({"is_active": False}).eq("id", package_id).eq("organization_id", org_result.data[0]["id"]).execute()
        return {"success": True, "message": "Package removed"}
    except Exception as e:
        logger.error(f"Error removing package: {e}")
        raise HTTPException(500, "Failed to remove package")


@router.get("/org/timings")
async def get_org_timings(current_user: dict = Depends(get_current_user)):
    """Get organization operating hours."""
    if not supabase:
        raise HTTPException(500, "Database not configured")

    try:
        org_result = supabase.table("organizations").select("id").eq("user_id", current_user["sub"]).execute()
        if not org_result.data:
            return {"success": True, "timings": []}

        result = supabase.table("organization_timings").select("*").eq("organization_id", org_result.data[0]["id"]).order("day_of_week").execute()
        return {"success": True, "timings": result.data or []}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error fetching org timings: {e}")
        return {"success": True, "timings": []}


@router.post("/org/timings")
async def set_org_timings(body: OrgTimingsUpdate, current_user: dict = Depends(get_current_user)):
    """Set or update organization operating hours."""
    if not supabase:
        raise HTTPException(500, "Database not configured")

    try:
        org_result = supabase.table("organizations").select("id").eq("user_id", current_user["sub"]).execute()
        if not org_result.data:
            raise HTTPException(404, "Organization not found")

        org_id = org_result.data[0]["id"]
        
        # Upsert timing
        existing = supabase.table("organization_timings").select("id").eq("organization_id", org_id).eq("day_of_week", body.day_of_week).execute()
        
        record = {
            "organization_id": org_id,
            "day_of_week": body.day_of_week,
            "is_open": body.is_open,
            "open_time": body.open_time,
            "close_time": body.close_time,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }

        if existing.data:
            supabase.table("organization_timings").update(record).eq("id", existing.data[0]["id"]).execute()
        else:
            record["id"] = str(uuid.uuid4())
            record["created_at"] = datetime.now(timezone.utc).isoformat()
            supabase.table("organization_timings").insert(record).execute()

        return {"success": True, "message": "Timings updated successfully"}
    except Exception as e:
        logger.error(f"Error updating timings: {e}")
        raise HTTPException(500, "Failed to update timings")


# ─── Organization Branches CRUD ──────────────────────────────────────────

@router.get("/org/branches")
async def get_org_branches(current_user: dict = Depends(get_current_user)):
    """List all branches of the organization, with main facility fallback."""
    if not supabase:
        raise HTTPException(500, "Database not configured")
    try:
        user_id = current_user["sub"]

        # 1. Fetch organization and user profile to establish the main facility
        org_res = supabase.table("organizations").select("id, organization_name, operating_hours, emergency_phone").or_(f"user_id.eq.{user_id},id.eq.{user_id}").limit(1).execute()
        org_name = "Main Facility"
        org_hours = "08:00 - 21:00"
        emergency_phone = ""
        if org_res.data:
            org_name = org_res.data[0].get("organization_name") or org_name
            org_hours = org_res.data[0].get("operating_hours") or org_hours
            emergency_phone = org_res.data[0].get("emergency_phone") or ""

        u_res = supabase.table("users").select("address, city, mobile, email").eq("id", user_id).limit(1).execute()
        u_address = ""
        u_city = "Visakhapatnam"
        u_phone = emergency_phone
        if u_res.data:
            u_address = u_res.data[0].get("address") or ""
            u_city = u_res.data[0].get("city") or "Visakhapatnam"
            u_phone = u_res.data[0].get("mobile") or emergency_phone

        # 2. Fetch all active provider_branches for this organization
        b_res = (
            supabase.table("provider_branches")
            .select("*")
            .eq("provider_user_id", user_id)
            .eq("is_active", True)
            .order("created_at")
            .execute()
        )
        branches = b_res.data or []

        # 3. Always ensure a synthesized or actual main branch is available
        main_branch = {
            "id": "main",
            "name": f"{org_name} (Main Facility)",
            "address": u_address,
            "city": u_city,
            "phone": u_phone,
            "operating_hours": org_hours,
            "is_main_branch": True,
        }

        # Combine main branch with custom branches
        all_branches = [main_branch] + [b for b in branches if b.get("name") != main_branch["name"]]

        return {
            "success": True,
            "branches": all_branches,
            "custom_branches": branches,
            "main_branch": main_branch,
        }
    except Exception as e:
        logger.error(f"Error fetching org branches: {e}")
        raise HTTPException(500, "Failed to fetch branches")


@router.post("/org/branches")
async def create_org_branch(
    body: OrgBranchCreate,
    current_user: dict = Depends(get_current_user),
):
    """Add a new physical branch for the organization."""
    if current_user.get("role") not in ("organization", "admin"):
        raise HTTPException(403, "Only organizations can add branches")
    if not supabase:
        raise HTTPException(500, "Database not configured")

    try:
        user_id = current_user["sub"]
        branch_id = str(uuid.uuid4())
        record = {
            "id": branch_id,
            "provider_user_id": user_id,
            "name": body.name.strip(),
            "address": body.address.strip(),
            "city": (body.city or "Visakhapatnam").strip(),
            "phone": (body.phone or "").strip(),
            "lat": body.lat,
            "lng": body.lng,
            "is_active": True,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        res = supabase.table("provider_branches").insert(record).execute()

        # Update total_branches count in organizations
        try:
            cnt_res = supabase.table("provider_branches").select("id", count="exact").eq("provider_user_id", user_id).eq("is_active", True).execute()
            total_b = (cnt_res.count or 0) + 1  # include main facility
            supabase.table("organizations").update({"total_branches": total_b}).eq("user_id", user_id).execute()
        except Exception:
            pass

        return {"success": True, "message": "Branch created successfully", "branch": res.data[0] if res.data else record}
    except Exception as e:
        logger.error(f"Error creating branch: {e}")
        raise HTTPException(500, "Failed to create branch")


@router.put("/org/branches/{branch_id}")
async def update_org_branch(
    branch_id: str,
    body: OrgBranchUpdate,
    current_user: dict = Depends(get_current_user),
):
    """Update a physical branch."""
    if not supabase:
        raise HTTPException(500, "Database not configured")
    try:
        user_id = current_user["sub"]
        updates = {}
        if body.name is not None: updates["name"] = body.name.strip()
        if body.address is not None: updates["address"] = body.address.strip()
        if body.city is not None: updates["city"] = body.city.strip()
        if body.phone is not None: updates["phone"] = body.phone.strip()
        if body.lat is not None: updates["lat"] = body.lat
        if body.lng is not None: updates["lng"] = body.lng
        if body.is_active is not None: updates["is_active"] = body.is_active

        if not updates:
            return {"success": True, "message": "No changes provided"}

        res = supabase.table("provider_branches").update(updates).eq("id", branch_id).eq("provider_user_id", user_id).execute()
        return {"success": True, "message": "Branch updated successfully", "data": res.data}
    except Exception as e:
        logger.error(f"Error updating branch: {e}")
        raise HTTPException(500, "Failed to update branch")


@router.delete("/org/branches/{branch_id}")
async def delete_org_branch(
    branch_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Deactivate a physical branch."""
    if not supabase:
        raise HTTPException(500, "Database not configured")
    try:
        user_id = current_user["sub"]
        supabase.table("provider_branches").update({"is_active": False}).eq("id", branch_id).eq("provider_user_id", user_id).execute()
        return {"success": True, "message": "Branch removed successfully"}
    except Exception as e:
        logger.error(f"Error removing branch: {e}")
        raise HTTPException(500, "Failed to remove branch")


@router.get("/org/stats")
async def get_org_stats(current_user: dict = Depends(get_current_user)):
    """Get dashboard stats for organization."""
    if not supabase:
        raise HTTPException(500, "Database not configured")
    try:
        org_result = supabase.table("organizations").select("id").eq("user_id", current_user["sub"]).execute()
        if not org_result.data:
            return {
                "success": True,
                "stats": {
                    "total_bookings": 0,
                    "total_revenue": 0,
                    "total_patients": 0,
                    "total_doctors": 0,
                    "total_services": 0,
                }
            }
        org_id = org_result.data[0]["id"]

        # Fetch bookings
        bookings_result = supabase.table("bookings").select("id, total_price, patient_id").eq("provider_id", org_id).execute()
        bookings = bookings_result.data or []
        
        # Calculate stats
        total_bookings = len(bookings)
        total_revenue = sum(b.get("total_price") or 0 for b in bookings)
        total_patients = len(set(b["patient_id"] for b in bookings))

        # Fetch doctors count
        docs_res = supabase.table("organization_doctors").select("id", count="exact").eq("organization_id", org_id).eq("is_active", True).execute()
        total_doctors = docs_res.count or 0

        # Fetch services count
        svcs_res = supabase.table("organization_services").select("id", count="exact").eq("organization_id", org_id).eq("is_active", True).execute()
        total_services = svcs_res.count or 0

        return {
            "success": True,
            "stats": {
                "total_bookings": total_bookings,
                "total_revenue": total_revenue,
                "total_patients": total_patients,
                "total_doctors": total_doctors,
                "total_services": total_services,
            }
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error fetching org stats: {e}")
        return {
            "success": True,
            "stats": {
                "total_bookings": 0,
                "total_revenue": 0,
                "total_patients": 0,
                "total_doctors": 0,
                "total_services": 0,
            }
        }


# ═══════════════════════════════════════════════════════════════════════════
# PUBLIC SEARCH ENDPOINTS (for Patient Booking Page)
# ═══════════════════════════════════════════════════════════════════════════

def _matches_location(
    user: dict, district: Optional[str], state: Optional[str]
) -> bool:
    """District/state match for location-bound discovery.

    "Visakhapatnam" is both a city and a district and signup collected both as
    free text, so one place exists in the data as 'Vizag', 'VISAKHAPATNAM' and
    'Visakhapatnam'. Compare on a normalised key and accept either column, so a
    doctor is not hidden from their own district over a spelling.
    """
    def key(value: Optional[str]) -> str:
        return "".join(ch for ch in (value or "").lower() if ch.isalnum())

    if state:
        s = key(user.get("state"))
        if s and s != key(state):
            return False
    if district:
        want = key(district)
        candidates = {key(user.get("district")), key(user.get("city"))} - {""}
        if candidates and not any(
            c == want or c in want or want in c for c in candidates
        ):
            return False
    return True


SPECIALTY_ALIASES: dict[str, list[str]] = {
    "cardiology": ["cardio", "cardiac", "heart", "pgdcc", "cardiologist"],
    "general medicine": ["general", "physician", "internal medicine", "family medicine", "gp", "mbbs"],
    "dermatology": ["derma", "skin", "dermatologist"],
    "pediatrics": ["pediatric", "paediatric", "child", "pediatrician"],
    "gynecology": ["gynec", "gynaec", "obgyn", "obstetric", "women", "gynecologist"],
    "orthopedics": ["orthopedic", "orthopaedic", "ortho", "bone", "joint", "orthopedist"],
    "ent": ["ent", "ear", "nose", "throat", "otolaryngol"],
    "neurology": ["neuro", "brain", "neurologist"],
    "psychiatry": ["psych", "mental", "psychiatrist"],
    "dentistry": ["dent", "oral", "dentist"],
    "ophthalmology": ["ophthal", "eye", "vision", "ophthalmologist"],
    "pulmonology": ["pulmo", "chest", "respiratory", "lung", "pulmonologist"],
}


def matches_specialty(doc_spec: str, requested: Optional[str]) -> bool:
    """Semantic match between a doctor's specialization and user requested filter."""
    if not requested or requested.strip().lower() in ("all", ""):
        return True
    req = "".join(ch for ch in requested.lower() if ch.isalnum())
    doc = "".join(ch for ch in (doc_spec or "").lower() if ch.isalnum())
    if not doc:
        return False
    if req in doc or doc in req:
        return True

    # Match aliases/synonyms
    for cat_name, aliases in SPECIALTY_ALIASES.items():
        cat_key = "".join(ch for ch in cat_name if ch.isalnum())
        # Check if the requested filter targets this category
        if cat_key in req or req in cat_key or any(a in req for a in aliases):
            if any(a in doc for a in aliases) or cat_key in doc:
                return True
    return False


@router.get("/search/doctors")
async def search_doctors(
    specialization: Optional[str] = None,
    city: Optional[str] = None,
    district: Optional[str] = None,
    state: Optional[str] = None,
    consultation_mode: Optional[str] = None,
    q: Optional[str] = None,
    limit: int = Query(20, le=50),
):
    """
    Public endpoint: search for doctors.
    Used by the patient booking page to find real providers.

    `consultation_mode` is matched against what the doctor actually published
    (availability blocks + tariffs), not the single legacy enum column — see
    app/services/provider_modes. `district`/`state` scope in-person and
    home-visit discovery to where the doctor can physically go; video
    consultation is deliberately nationwide and passes neither.
    """
    if not supabase:
        return {"success": True, "doctors": []}

    try:
        query = (
            supabase.table("doctors")
            .select("*, users!inner(id, full_name, email, city, district, state, owner_email, registrant_role)")
            .eq("verification_status", "verified")
        )

        if city:
            query = query.ilike("users.city", f"%{city}%")

        # Over-fetch so Python semantic specialization and mode resolution
        # do not drop valid matches through rigid SQL substrings.
        result = query.limit(200 if (consultation_mode or specialization) else limit).execute()
        doctors = [d for d in (result.data or []) if not is_test_persona(d.get("users") or {})]

        if specialization:
            doctors = [d for d in doctors if matches_specialty(d.get("specialization", ""), specialization)]

        if consultation_mode:
            published = provider_modes.resolve_modes(
                [d.get("user_id") for d in doctors]
            )
            doctors = [
                d for d in doctors
                if provider_modes.offers_mode(
                    published.get(d.get("user_id"), set()),
                    d.get("consultation_mode"),
                    consultation_mode,
                )
            ]

        if district or state:
            doctors = [d for d in doctors if _matches_location(d.get("users") or {}, district, state)]

        doctors = doctors[:limit]

        # Batch-fetch presentation data (bio, fee justification, profile photo) from documents
        doc_user_ids = [d.get("user_id") for d in doctors if d.get("user_id")]
        presentation_map: dict[str, dict[str, str]] = {}
        photo_map: dict[str, str] = {}
        if doc_user_ids:
            try:
                pres_res = (
                    supabase.table("documents")
                    .select("user_id, document_type, file_url, verification_notes")
                    .in_("user_id", doc_user_ids)
                    .in_("document_type", ["provider_presentation", "profile_photo"])
                    .execute()
                )
                for row in (pres_res.data or []):
                    uid = row.get("user_id")
                    dtype = row.get("document_type")
                    if dtype == "profile_photo" and row.get("file_url"):
                        photo_map[uid] = row["file_url"]
                    elif dtype == "provider_presentation":
                        try:
                            notes = json.loads(row.get("verification_notes") or "{}")
                            presentation_map[uid] = {
                                "bio": notes.get("bio", ""),
                                "fee_justification": notes.get("fee_justification", ""),
                                "profile_photo_url": notes.get("profile_photo_url", ""),
                            }
                        except Exception:
                            pass
            except Exception as e:
                logger.warning(f"Could not load provider presentations/photos: {e}")

        # Enrich with fees and presentation
        enriched = []
        for doc in doctors:
            user: Any = doc.get("users", {})
            doc_user_id = user.get("id", doc.get("user_id", ""))

            # Get fees
            fees = {}
            try:
                fees_result = (
                    supabase.table("consultation_fees")
                    .select("fee_type, amount")
                    .eq("doctor_id", doc_user_id)
                    .eq("is_active", True)
                    .execute()
                )
                for f in (fees_result.data or []):
                    fees[f["fee_type"]] = f["amount"]
            except Exception:
                pass

            # Fallback to doctor table fee
            if not fees and doc.get("consultation_fee"):
                fees["in_person"] = doc["consultation_fee"]

            pres = presentation_map.get(doc_user_id, {})
            photo_url = photo_map.get(doc_user_id) or pres.get("profile_photo_url") or ""

            enriched.append({
                "id": doc_user_id,
                "name": user.get("full_name", ""),
                "specialization": doc.get("specialization", ""),
                "qualification": doc.get("qualification", ""),
                "experience_years": doc.get("years_of_experience", 0),
                "consultation_mode": doc.get("consultation_mode", "both"),
                "consultation_modes": sorted(
                    provider_modes.resolve_modes([doc_user_id]).get(doc_user_id)
                    or provider_modes.normalise_mode(doc.get("consultation_mode"))
                ),
                "hospital_clinic_name": doc.get("hospital_clinic_name") or "",
                "bio": pres.get("bio") or doc.get("bio") or "",
                "fee_justification": pres.get("fee_justification") or doc.get("fee_justification") or "",
                "profile_photo_url": photo_url,
                "verification_status": doc.get("verification_status") or "verified",
                "city": user.get("city", ""),
                "district": user.get("district", ""),
                "state": user.get("state", ""),
                "fees": fees,
                "consultation_fee": (fees.get("home_visit") if consultation_mode == "home_visit" else None) or fees.get("in_person") or fees.get("online") or doc.get("consultation_fee") or 500,
                "home_visit_fee": fees.get("home_visit") or doc.get("home_visit_fee"),
                "in_person_fee": fees.get("in_person") or doc.get("consultation_fee") or 500,
                "online_fee": fees.get("online") or fees.get("teleconsultation") or doc.get("consultation_fee") or 500,  # same fallback bookings charges
                "languages": doc.get("languages_spoken", ["English"]),
            })

        return {"success": True, "doctors": enriched}
    except Exception as e:
        logger.error(f"Error searching doctors: {e}")
        return {"success": True, "doctors": []}


@router.get("/doctor/{doctor_id}/presentation")
async def get_doctor_presentation(doctor_id: str):
    """Public endpoint to fetch doctor professional presentation, profile photo, and fee justification."""
    if not supabase:
        raise HTTPException(500, "Database not configured")
    try:
        # Match either by user_id or doctor id
        doc_res = (
            supabase.table("doctors")
            .select("*, users!inner(id, full_name, email, city, district, state, owner_email, registrant_role)")
            .or_(f"user_id.eq.{doctor_id},id.eq.{doctor_id}")
            .limit(1)
            .execute()
        )
        if not doc_res.data:
            raise HTTPException(404, "Doctor not found")

        doc = doc_res.data[0]
        user = doc.get("users", {})
        if is_test_persona(user):
            raise HTTPException(404, "Doctor not found")

        uid = user.get("id") or doc.get("user_id")

        # Fetch fees
        fees = {}
        try:
            fees_res = (
                supabase.table("consultation_fees")
                .select("fee_type, amount")
                .eq("doctor_id", uid)
                .eq("is_active", True)
                .execute()
            )
            for f in (fees_res.data or []):
                fees[f["fee_type"]] = f["amount"]
        except Exception:
            pass

        if not fees and doc.get("consultation_fee"):
            fees["in_person"] = doc["consultation_fee"]

        # Fetch presentation notes and profile photo from documents
        bio = ""
        fee_justification = ""
        photo_url = ""
        try:
            docs_res = (
                supabase.table("documents")
                .select("document_type, file_url, verification_notes")
                .eq("user_id", uid)
                .in_("document_type", ["provider_presentation", "profile_photo"])
                .execute()
            )
            for d_row in (docs_res.data or []):
                if d_row.get("document_type") == "profile_photo" and d_row.get("file_url"):
                    photo_url = d_row["file_url"]
                elif d_row.get("document_type") == "provider_presentation" and d_row.get("verification_notes"):
                    try:
                        notes = json.loads(d_row["verification_notes"])
                        bio = notes.get("bio", "")
                        fee_justification = notes.get("fee_justification", "")
                        if not photo_url and notes.get("profile_photo_url"):
                            photo_url = notes["profile_photo_url"]
                    except Exception:
                        pass
        except Exception:
            pass

        # Fetch availability blocks
        av_res = (
            supabase.table("doctor_availability")
            .select("day_of_week, start_time, end_time, consultation_mode, location_name, location_address, slot_duration_minutes")
            .eq("doctor_id", uid)
            .eq("is_active", True)
            .order("day_of_week")
            .order("start_time")
            .execute()
        )

        return {
            "success": True,
            "doctor": {
                "id": uid,
                "name": user.get("full_name", ""),
                "specialization": doc.get("specialization", ""),
                "qualification": doc.get("qualification", ""),
                "experience_years": doc.get("years_of_experience", 0),
                "hospital_clinic_name": doc.get("hospital_clinic_name") or "",
                "bio": bio,
                "fee_justification": fee_justification,
                "profile_photo_url": photo_url,
                "fees": fees,
                "consultation_fee": fees.get("in_person") or doc.get("consultation_fee") or 500,
                "home_visit_fee": fees.get("home_visit") or doc.get("home_visit_fee"),
                "in_person_fee": fees.get("in_person") or doc.get("consultation_fee") or 500,
                "online_fee": fees.get("online") or fees.get("teleconsultation") or doc.get("consultation_fee") or 500,  # same fallback bookings charges
                "verification_status": doc.get("verification_status", "verified"),
                "city": user.get("city", ""),
                "district": user.get("district", ""),
                "state": user.get("state", ""),
                "availability": av_res.data or [],
            }
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error fetching doctor presentation: {e}")
        raise HTTPException(500, "Failed to fetch doctor presentation")


@router.get("/nri-doctors")
async def get_nri_doctors(
    country: Optional[str] = Query(None, description="Filter by country e.g. USA, UK, UAE"),
    specialization: Optional[str] = Query(None, description="Filter by specialization"),
):
    """
    Public endpoint: list verified NRI (overseas) doctors available for teleconsultation.
    Returns doctor profile photo, country, qualifications, bio, and tariffs.
    """
    if not supabase:
        return {"success": True, "doctors": []}

    try:
        query = (
            supabase.table("doctors")
            .select("*, users!inner(id, full_name, email, city, district, state, country, owner_email, registrant_role)")
            .eq("verification_status", "verified")
        )
        res = query.limit(100).execute()
        raw_doctors = [d for d in (res.data or []) if not is_test_persona(d.get("users") or {})]

        # Batch-fetch presentation data and profile photos
        doc_user_ids = [d.get("user_id") for d in raw_doctors if d.get("user_id")]
        presentation_map: dict[str, dict[str, Any]] = {}
        photo_map: dict[str, str] = {}
        if doc_user_ids:
            try:
                pres_res = (
                    supabase.table("documents")
                    .select("user_id, document_type, file_url, verification_notes")
                    .in_("user_id", doc_user_ids)
                    .in_("document_type", ["provider_presentation", "profile_photo"])
                    .execute()
                )
                for row in (pres_res.data or []):
                    uid = row.get("user_id")
                    dtype = row.get("document_type")
                    if dtype == "profile_photo" and row.get("file_url"):
                        photo_map[uid] = row["file_url"]
                    elif dtype == "provider_presentation":
                        try:
                            notes = json.loads(row.get("verification_notes") or "{}")
                            presentation_map[uid] = notes
                        except Exception:
                            pass
            except Exception as e:
                logger.warning(f"Could not load NRI presentations: {e}")

        # The real online tariff and whether any online hours are published.
        # Every doctor used to be marked available with an 800 fallback fee, so
        # a patient could "book" someone who had never opened a teleconsult slot.
        online_fee_map: dict = {}
        online_ids: set = set()
        if doc_user_ids:
            try:
                for f in (supabase.table("consultation_fees").select("doctor_id, fee_type, amount")
                          .in_("doctor_id", doc_user_ids).eq("is_active", True).execute().data or []):
                    if f.get("fee_type") in ("online", "teleconsultation") and f.get("amount"):
                        online_fee_map[f["doctor_id"]] = f["amount"]
            except Exception as e:
                logger.warning(f"Could not load NRI online fees: {e}")
            try:
                for a in (supabase.table("doctor_availability").select("doctor_id, consultation_mode")
                          .in_("doctor_id", doc_user_ids).eq("is_active", True).execute().data or []):
                    if a.get("consultation_mode") in ("online", "both"):
                        online_ids.add(a["doctor_id"])
            except Exception as e:
                logger.warning(f"Could not load NRI online availability: {e}")

        nri_doctors = []
        for doc in raw_doctors:
            user = doc.get("users", {})
            uid = user.get("id", doc.get("user_id", ""))
            user_country = (user.get("country") or "").strip()
            pres = presentation_map.get(uid, {})

            is_nri = bool(
                pres.get("is_nri")
                or (user_country and user_country.lower() not in ("india", "in", ""))
            )
            if not is_nri:
                continue

            doc_country = pres.get("nri_country") or user_country or "Overseas"
            if country and country.lower() != "all" and country.lower() not in doc_country.lower():
                continue

            if specialization and not matches_specialty(doc.get("specialization", ""), specialization):
                continue

            fee = online_fee_map.get(uid) or doc.get("consultation_fee") or None
            photo_url = photo_map.get(uid) or pres.get("profile_photo_url") or ""

            nri_doctors.append({
                "id": uid,
                "name": user.get("full_name", ""),
                "specialization": doc.get("specialization", ""),
                "qualification": doc.get("qualification", ""),
                "experience_years": doc.get("years_of_experience", 0),
                "country": doc_country,
                "timezone": pres.get("nri_timezone") or "",
                "license_body": pres.get("nri_license_body") or doc.get("medical_license_number") or "",
                "hospital_clinic_name": doc.get("hospital_clinic_name") or "",
                "bio": pres.get("bio") or doc.get("bio") or "",
                "fee_justification": pres.get("fee_justification") or doc.get("fee_justification") or "",
                "consultation_fee": fee,
                "online_fee": fee,
                "profile_photo_url": photo_url,
                "languages": doc.get("languages_spoken") or ["English"],
                # Bookable only with published online hours and a tariff.
                "available": uid in online_ids and bool(fee),
            })

        return {"success": True, "doctors": nri_doctors, "count": len(nri_doctors)}
    except Exception as e:
        logger.error(f"Error fetching NRI doctors: {e}")
        return {"success": True, "doctors": [], "count": 0}


@router.get("/search/providers")
async def search_providers(
    type: Optional[str] = None,
    city: Optional[str] = None,
    home_service: Optional[bool] = None,
    q: Optional[str] = None,
    limit: int = Query(50, le=100),
):
    """Marketplace search — verified + listed providers only, from provider_directory."""
    if not supabase:
        return {"success": True, "providers": []}
    try:
        query = (supabase.table("provider_directory").select("*")
                 .eq("verification_status", "verified").eq("is_listed", True))
        if type:
            t = "diagnostic_center" if type in ("lab", "diagnostic") else type
            query = query.eq("subtype", t) if t in (
            "diagnostic_center", "hospital", "clinic", "poly_clinic", "polyclinic",
            "dental_clinic", "physiotherapy_center", "nursing_home",
        ) else query.eq("provider_type", t)
        raw_rows = query.limit(100).execute().data or []
        provider_uids = [r.get("provider_user_id") for r in raw_rows if r.get("provider_user_id")]
        user_meta_map = {}
        if provider_uids and supabase:
            try:
                um_rows = supabase.table("users").select("id, email, owner_email, registrant_role, role").in_("id", provider_uids).execute().data or []
                user_meta_map = {u["id"]: u for u in um_rows}
            except Exception as ue:
                logger.warning(f"Failed to fetch user metadata for persona filtering: {ue}")

        rows = [
            r for r in raw_rows
            if not is_test_persona(user_meta_map.get(r.get("provider_user_id"), r))
        ]

        out = []
        for r in rows:
            if city and city.strip().lower() not in f"{r.get('city','')} {r.get('state','')}".lower():
                continue
            if q and q.strip().lower() not in f"{r.get('display_name','')} {r.get('subtype','')} {r.get('city','')}".lower():
                continue
            # min price rollup (per-row isolated — one bad row must not blank the whole page)
            min_price = None
            try:
                svc = (supabase.table("provider_services").select("base_price")
                       .eq("provider_user_id", r["provider_user_id"]).eq("is_active", True)
                       .order("base_price").limit(1).execute()).data
                if svc:
                    min_price = float(svc[0]["base_price"])
            except Exception:
                min_price = None
            out.append({**r, "min_price": min_price})
            max_limit = limit if isinstance(limit, int) else 50
            if len(out) >= max_limit:
                break
        return {"success": True, "providers": out}
    except Exception as e:
        logger.error(f"search_providers error: {e}")
        return {"success": True, "providers": []}


@router.get("/{provider_user_id}/catalog")
async def provider_catalog(provider_user_id: str):
    """Public: a provider's bookable services + packages from the canonical
    marketplace tables (provider_services / provider_packages), keyed by users.id —
    the id the marketplace search returns."""
    if not supabase:
        return {"success": True, "services": [], "packages": []}
    services, packages = [], []
    try:
        services = (
            supabase.table("provider_services").select("*")
            .eq("provider_user_id", provider_user_id).eq("is_active", True)
            .order("base_price").execute()
        ).data or []
    except Exception as e:
        logger.error(f"provider_catalog services error: {e}")
    try:
        packages = (
            supabase.table("provider_packages").select("*")
            .eq("provider_user_id", provider_user_id).eq("is_active", True)
            .eq("status", "approved").execute()
        ).data or []
    except Exception as e:
        logger.error(f"provider_catalog packages error: {e}")
    return {"success": True, "services": services, "packages": packages}


@router.get("/search/organizations")
async def search_organizations(org_type: Optional[str] = None, city: Optional[str] = None,
                               q: Optional[str] = None, limit: int = 50,
                               exclude_diagnostic: Optional[bool] = None):
    """Verified clinical facilities (hospitals, polyclinics, clinics) from provider_directory.
    
    Pass exclude_diagnostic=true to strictly omit diagnostic_center and laboratory
    types — ensuring patients only see walk-in consultation facilities with full
    physical street addresses and their registered specialist doctors.
    """
    res = await search_providers(type=org_type or "organization", city=city, q=q, limit=limit)
    DIAGNOSTIC_SUBTYPES = {"diagnostic_center", "diagnostic", "laboratory"}
    
    raw_providers = [
        p for p in res["providers"]
        if (p["provider_type"] == "organization" or (org_type and org_type != "doctor"))
        and (not exclude_diagnostic or p.get("subtype", "") not in DIAGNOSTIC_SUBTYPES)
        and p.get("verification_status") == "verified"
        and not is_test_persona(p)
    ]

    # Enrich with physical street address and organization details
    user_ids = [p["provider_user_id"] for p in raw_providers if p.get("provider_user_id")]
    user_map = {}
    org_map = {}
    docs_by_org = {}
    physios_by_org = {}
    member_counts_by_org = {}

    if supabase and user_ids:
        try:
            u_rows = (
                supabase.table("users")
                .select("id, address, pincode, mobile, email, owner_email, registrant_role, role")
                .in_("id", user_ids)
                .execute()
            ).data or []
            for u in u_rows:
                user_map[u["id"]] = u
        except Exception as e:
            logger.warning(f"Failed to fetch user addresses for org search: {e}")

        try:
            o_rows = (
                supabase.table("organizations")
                .select("id, user_id, organization_name, organization_type, license_number, establishment_year, head_of_institution, operating_hours, emergency_phone, verification_status")
                .in_("user_id", user_ids)
                .execute()
            ).data or []
            for o in o_rows:
                org_map[o["user_id"]] = o
            
            org_internal_ids = [o["id"] for o in o_rows if o.get("id")]
            if org_internal_ids:
                od_rows = (
                    supabase.table("organization_doctors")
                    .select("id, organization_id, doctor_user_id, specialization, consultation_fee, is_active, users!doctor_user_id(id, full_name, email)")
                    .in_("organization_id", org_internal_ids)
                    .eq("is_active", True)
                    .execute()
                ).data or []

                # Also fetch qualifications & experience for these doctors
                doc_uids = [od["doctor_user_id"] for od in od_rows if od.get("doctor_user_id")]
                prof_map = {}
                avail_map = {}
                if doc_uids:
                    try:
                        p_rows = supabase.table("doctors").select("user_id, qualification, years_of_experience, verification_status").in_("user_id", doc_uids).execute().data or []
                        for pr in p_rows:
                            prof_map[pr["user_id"]] = pr
                    except Exception as pe:
                        logger.warning(f"Failed to fetch doctor profiles in search_organizations: {pe}")

                    try:
                        av_rows = (
                            supabase.table("doctor_availability")
                            .select("doctor_id, day_of_week, start_time, end_time, slot_duration_minutes, consultation_mode, organization_id, template_group_id, location_name, location_address")
                            .in_("doctor_id", doc_uids)
                            .eq("consultation_mode", "in_person")
                            .eq("is_active", True)
                            .execute()
                        ).data or []
                        for av in av_rows:
                            avail_map.setdefault(av["doctor_id"], []).append(av)
                    except Exception as ae:
                        logger.warning(f"Failed to fetch availability in search_organizations: {ae}")

                for od in od_rows:
                    o_id = od.get("organization_id")
                    d_uid = od.get("doctor_user_id")
                    u_info = od.get("users") or {}
                    p_info = prof_map.get(d_uid, {})
                    d_avails = avail_map.get(d_uid, [])

                    # assigned_branches / branch_shifts are resolved per
                    # organisation below, once its branch list is known.
                    docs_by_org.setdefault(o_id, []).append({
                        "id": d_uid,
                        "doctor_id": d_uid,
                        "doctor_user_id": d_uid,
                        "name": u_info.get("full_name", "Specialist Physician"),
                        "specialization": od.get("specialization") or "Medical Specialist",
                        "qualification": p_info.get("qualification", "MBBS"),
                        "experience_years": p_info.get("years_of_experience", 0),
                        "consultation_fee": od.get("consultation_fee", 500),
                        "verification_status": p_info.get("verification_status", "verified"),
                        "availability": d_avails,
                        "assigned_branches": [],
                        "branch_shifts": [],
                        "slot_duration_minutes": d_avails[0].get("slot_duration_minutes", 10) if d_avails else 10,
                    })

                # Also load multi-disciplinary members (e.g. physiotherapy_center linked_physios)
                try:
                    om_rows = (
                        supabase.table("organization_members")
                        .select("id, organization_id, member_user_id, member_role, specialization, consultation_fee, walkin_fee, home_visit_fee, is_active")
                        .in_("organization_id", org_internal_ids)
                        .eq("is_active", True)
                        .execute()
                    ).data or []
                    if om_rows:
                        om_uids = list({om["member_user_id"] for om in om_rows if om.get("member_user_id")})
                        om_users = {
                            u["id"]: u
                            for u in (
                                supabase.table("users")
                                .select("id, full_name, email, owner_email, registrant_role, role, is_active")
                                .in_("id", om_uids)
                                .execute()
                            ).data or []
                        } if om_uids else {}
                        om_pt_uids = list({om["member_user_id"] for om in om_rows if om.get("member_role") == "physiotherapist" and om.get("member_user_id")})
                        om_pt_profs = {}
                        if om_pt_uids:
                            try:
                                om_pt_profs = {
                                    pr["user_id"]: pr
                                    for pr in (
                                        supabase.table("physiotherapists")
                                        .select("user_id, qualification, years_of_experience, verification_status, specializations, consultation_fee, walkin_fee, home_visit_fee")
                                        .in_("user_id", om_pt_uids)
                                        .execute()
                                    ).data or []
                                }
                            except Exception:
                                pass
                        for om in om_rows:
                            oid = om.get("organization_id")
                            muid = om.get("member_user_id")
                            mrole = (om.get("member_role") or "").lower()
                            mu = om_users.get(muid) or {}
                            if mu.get("is_active") is False or is_test_persona(mu):
                                continue
                            member_counts_by_org[oid] = member_counts_by_org.get(oid, 0) + 1
                            if mrole == "physiotherapist":
                                pp = om_pt_profs.get(muid) or {}
                                if pp.get("verification_status") and str(pp["verification_status"]).lower() != "verified":
                                    continue
                                physios_by_org.setdefault(oid, []).append({
                                    "id": muid,
                                    "user_id": muid,
                                    "name": mu.get("full_name") or "Physiotherapist",
                                    "specialization": om.get("specialization") or ", ".join(pp.get("specializations") or []) or "Physiotherapy",
                                    "qualification": pp.get("qualification") or "BPT / MPT",
                                    "experience_years": pp.get("years_of_experience") or 0,
                                    "consultation_fee": om.get("consultation_fee") if om.get("consultation_fee") is not None else pp.get("consultation_fee"),
                                    "walkin_fee": om.get("walkin_fee") if om.get("walkin_fee") is not None else pp.get("walkin_fee"),
                                    "home_visit_fee": om.get("home_visit_fee") if om.get("home_visit_fee") is not None else pp.get("home_visit_fee"),
                                    "verification_status": pp.get("verification_status") or "verified",
                                })
                except Exception as ome:
                    logger.debug(f"organization_members enrichment skipped in search_organizations: {ome}")
        except Exception as e:
            logger.warning(f"Failed to fetch org details and linked doctors for org search: {e}")

    # Fetch branches for organizations
    branches_by_org = {}
    if supabase and user_ids:
        try:
            b_rows = (
                supabase.table("provider_branches")
                .select("id, provider_user_id, name, address, city, phone, is_active")
                .in_("provider_user_id", user_ids)
                .eq("is_active", True)
                .order("created_at")
                .execute()
            ).data or []
            for b in b_rows:
                branches_by_org.setdefault(b["provider_user_id"], []).append({
                    "id": b["id"],
                    "branch_id": b["id"],
                    "name": b["name"],
                    "address": b["address"],
                    "city": b["city"],
                    "phone": b.get("phone", ""),
                    "is_main_branch": False,
                })
        except Exception as be:
            logger.warning(f"Failed to fetch branches in search_organizations: {be}")

    orgs = []
    for p in raw_providers:
        uid = p["provider_user_id"]
        u_info = user_map.get(uid, {})
        if is_test_persona(u_info):
            continue
        o_info = org_map.get(uid, {})
        internal_org_id = o_info.get("id") or uid
        linked_docs = docs_by_org.get(internal_org_id, [])

        # Build clean address
        street_address = u_info.get("address") or ""
        city_str = p.get("city") or ""
        state_str = p.get("state") or ""
        pincode_str = u_info.get("pincode") or ""
        full_address_parts = [street_address, city_str, state_str, pincode_str]
        full_address = ", ".join([part for part in full_address_parts if part])

        # Branches list: primary facility plus any custom branches
        custom_b = branches_by_org.get(uid, [])
        main_b = {
            "id": "main",
            "branch_id": "main",
            "name": f"{p.get('display_name') or p.get('name') or 'Facility'} (Main Facility)",
            "address": street_address or full_address,
            "city": city_str,
            "phone": o_info.get("emergency_phone") or u_info.get("mobile") or "",
            "operating_hours": o_info.get("operating_hours") or "",
            "is_main_branch": True,
        }
        all_b = [main_b] + [cb for cb in custom_b if cb.get("name") != main_b["name"]]

        # Which branch each linked doctor actually works at, and when. A doctor
        # with no walk-in shift here gets no branch — the patient is told no
        # doctor is available rather than offered a slot nobody will staff.
        org_display = o_info.get("organization_name") or p.get("display_name") or p.get("name") or ""
        for ld in linked_docs:
            ld["assigned_branches"], ld["branch_shifts"] = doctor_branch_shifts(
                ld.get("availability") or [], o_info.get("id"), org_display, all_b,
            )

        orgs.append({
            "id": uid,
            "user_id": uid,
            "organization_id": internal_org_id,
            "name": p.get("display_name") or p.get("name") or "Facility",
            "organization_name": p.get("display_name") or p.get("name") or "Facility",
            "type": p.get("subtype") or "clinic",
            "organization_type": p.get("subtype") or "clinic",
            "city": city_str,
            "state": state_str,
            "district": p.get("district", ""),
            "address": street_address or full_address,
            "full_address": full_address,
            "pincode": pincode_str,
            "lat": u_info.get("lat") or p.get("lat"),
            "lng": u_info.get("lng") or p.get("lng"),
            "emergency_phone": o_info.get("emergency_phone") or u_info.get("mobile") or "",
            "operating_hours": o_info.get("operating_hours") or "",
            "head_of_institution": o_info.get("head_of_institution") or "",
            "license_number": o_info.get("license_number") or "",
            "establishment_year": o_info.get("establishment_year"),
            "verification_status": p["verification_status"],
            "min_price": p.get("min_price"),
            "branches": all_b,
            "branch_count": len(all_b),
            "linked_doctors": linked_docs,
            "doctors_count": len(linked_docs),
            "linked_physios": physios_by_org.get(internal_org_id, []),
            "physios_count": len(physios_by_org.get(internal_org_id, [])),
            "members_count": member_counts_by_org.get(internal_org_id, 0) + len(linked_docs),
        })

    return {"success": True, "organizations": orgs}


@router.get("/search/packages")
async def search_packages(limit: int = Query(50, le=100)):
    if not supabase:
        return {"success": True, "packages": []}
    try:
        result = (supabase.table("provider_packages").select("*")
                  .eq("is_active", True).eq("status", "approved").limit(limit).execute())
        return {"success": True, "packages": result.data or []}
    except Exception as e:
        logger.error(f"Error fetching packages: {e}")
        return {"success": True, "packages": []}


@router.post("/org/doctor/{doctor_user_id}/schedule", response_model=APIResponse)
async def update_org_doctor_schedule(
    doctor_user_id: str,
    payload: OrgDoctorScheduleUpdate,
    current_user: dict = Depends(get_current_user),
):
    """
    Allow an authenticated organization (clinic, polyclinic, hospital) to configure
    in-person walk-in OP shifts, slot duration, and consultation fee for their linked doctor.
    """
    role = current_user.get("role")
    if role not in ("organization", "admin"):
        raise HTTPException(status_code=403, detail="Only organization accounts can manage doctor facility schedules")

    if not supabase:
        raise HTTPException(status_code=503, detail="Database unavailable")

    org_user_id = current_user["sub"]

    # 1. Resolve the organisation. The column is organization_name — selecting
    # a non-existent `name` made PostgREST reject the query, and the unhandled
    # error reached the organisation as "An internal error occurred".
    org_rows = _rows(
        supabase.table("organizations")
        .select("id, organization_name")
        .eq("user_id", org_user_id)
        .execute()
    )
    if not org_rows:
        raise HTTPException(status_code=404, detail="Organization record not found for user")
    org_id = org_rows[0]["id"]
    org_name = org_rows[0].get("organization_name") or "Main Facility"

    # 2. Verify doctor is linked to this organization
    link_rows = _rows(
        supabase.table("organization_doctors")
        .select("id, is_active")
        .eq("organization_id", org_id)
        .eq("doctor_user_id", doctor_user_id)
        .execute()
    )
    # is_active defaults to true; false means the org removed this doctor.
    if not link_rows or link_rows[0].get("is_active") is False:
        raise HTTPException(status_code=404, detail="Doctor is not linked to this organization")

    # 3. Only this organisation's real branches can carry a shift.
    branch_rows = _rows(
        supabase.table("provider_branches")
        .select("id, name, address")
        .eq("provider_user_id", org_user_id)
        .eq("is_active", True)
        .execute()
    )
    branch_map = {str(b["id"]): b for b in branch_rows}
    main_name = f"{org_name} (Main Facility)"
    main_address = ""
    try:
        u = _rows(supabase.table("users").select("address").eq("id", org_user_id).limit(1).execute())
        main_address = (u[0].get("address") if u else "") or ""
    except Exception as e:
        logger.warning(f"Could not load main facility address: {e}")
    resolver_branches = [{"id": "main", "name": main_name}] + [{"id": str(b["id"]), "name": b.get("name")} for b in branch_rows]

    new_records = []
    for idx, shift in enumerate(payload.shifts, start=1):
        try:
            st = datetime.strptime(shift.start_time[:5], "%H:%M").time()
            et = datetime.strptime(shift.end_time[:5], "%H:%M").time()
        except ValueError:
            raise HTTPException(400, f"Shift #{idx}: use HH:MM for start and end time")
        if st >= et:
            raise HTTPException(400, f"Shift #{idx}: start time must be before end time")

        days = shift.days_of_week if shift.days_of_week else ([shift.day_of_week] if shift.day_of_week is not None else [])
        days = sorted({int(d) for d in days if 0 <= int(d) <= 6})
        if not days:
            raise HTTPException(400, f"Shift #{idx}: select at least one day")

        bid = shift.branch_id if shift.branch_id and shift.branch_id not in ("main", "undefined", "null", "") else None
        if bid and bid not in branch_map:
            raise HTTPException(400, f"Shift #{idx}: that branch is not an active branch of {org_name}")
        loc_name = branch_map[bid].get("name") if bid else main_name
        loc_addr = (branch_map[bid].get("address") or "") if bid else main_address

        for day in days:
            new_records.append({
                "id": str(uuid.uuid4()),
                "doctor_id": doctor_user_id,
                "day_of_week": day,
                "start_time": shift.start_time[:5],
                "end_time": shift.end_time[:5],
                "slot_duration_minutes": shift.slot_duration_minutes or payload.slot_duration_minutes or 10,
                "max_patients_per_slot": 1,
                "consultation_mode": "in_person",
                "organization_id": org_id,
                # Branch UUID for a branch, None for the main facility — the
                # convention doctor_branches.resolve_branch reads back.
                "template_group_id": bid,
                "location_name": loc_name,
                "location_address": loc_addr,
                "is_active": True,
            })

    def _clash(a: dict, b: dict) -> bool:
        return (a["day_of_week"] == b["day_of_week"]
                and str(a["start_time"])[:5] < str(b["end_time"])[:5]
                and str(b["start_time"])[:5] < str(a["end_time"])[:5])

    for i, a in enumerate(new_records):
        for b in new_records[i + 1:]:
            if _clash(a, b):
                raise HTTPException(400, f"Two shifts overlap on {DAY_NAMES[a['day_of_week']]} ({a['start_time']}–{a['end_time']} and {b['start_time']}–{b['end_time']})")

    # 4. The doctor's existing walk-in rows: the ones at this organisation are
    # replaced; the ones elsewhere must not clash — a doctor cannot be in two
    # clinics at once, and a clash means patients are double-booked.
    existing = _rows(
        supabase.table("doctor_availability")
        .select("id, day_of_week, start_time, end_time, consultation_mode, organization_id, template_group_id, location_name, is_active")
        .eq("doctor_id", doctor_user_id)
        .execute()
    )
    walkin = [r for r in existing if r.get("consultation_mode") == "in_person"]
    ours = [r["id"] for r in walkin if resolve_branch(r, org_id, org_name, resolver_branches) is not None]
    elsewhere = [r for r in walkin if r["id"] not in ours and r.get("is_active", True)]
    for rec in new_records:
        for other in elsewhere:
            if _clash(rec, other):
                raise HTTPException(
                    409,
                    f"The doctor is already scheduled at {other.get('location_name') or 'another clinic'} on "
                    f"{DAY_NAMES[rec['day_of_week']]} {str(other['start_time'])[:5]}–{str(other['end_time'])[:5]}.",
                )

    # 5. Insert first, then retire the old rows, so a failure can never leave
    # the doctor with no schedule at all.
    if new_records:
        try:
            supabase.table("doctor_availability").insert(new_records).execute()
        except Exception as ie:
            logger.error(f"Error inserting new facility doctor_availability: {ie}")
            raise HTTPException(status_code=500, detail="Failed to save doctor availability")
    if ours:
        try:
            supabase.table("doctor_availability").delete().in_("id", ours).execute()
        except Exception as de:
            logger.error(f"Failed retiring prior facility availability: {de}")
            if new_records:
                try:
                    supabase.table("doctor_availability").delete().in_("id", [r["id"] for r in new_records]).execute()
                except Exception:
                    pass
            raise HTTPException(status_code=500, detail="Failed to replace the previous schedule. Nothing was changed.")

    if payload.consultation_fee is not None:
        try:
            supabase.table("organization_doctors").update({
                "consultation_fee": payload.consultation_fee
            }).eq("organization_id", org_id).eq("doctor_user_id", doctor_user_id).execute()
        except Exception as e:
            logger.warning(f"Failed to update consultation fee in organization_doctors: {e}")

    return APIResponse(
        success=True,
        message="Doctor walk-in OP schedule updated successfully",
        data={
            "doctor_user_id": doctor_user_id,
            "organization_id": org_id,
            "slot_duration_minutes": payload.slot_duration_minutes,
            "consultation_fee": payload.consultation_fee,
            "shifts_count": len(payload.shifts),
            "slots_blocks_count": len(new_records),
        }
    )


# Backward compatibility alias
org_update_doctor_schedule = update_org_doctor_schedule


