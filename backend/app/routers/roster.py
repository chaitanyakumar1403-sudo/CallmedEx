"""
Roster endpoints.

The centre marks who is available tomorrow; the assignment pass runs at the
roster_cutoff. A phlebotomist sees their advance list this evening and may
decline, which reassigns rather than cancels.
"""
import logging
from datetime import date, datetime, timezone, timedelta
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from app.database import supabase
from app.middleware.auth import get_current_user
from app.middleware.pc_auth import get_current_pc_staff, require_pc_admin
from app.services.roster import decline_job, run_roster_pass
from app.utils.db_helpers import _rows

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["Roster"])


class RosterEntry(BaseModel):
    phlebotomist_user_id: str
    status: str = "available"
    max_jobs: int = 0


@router.get("/pc/roster")
async def get_roster(date: str, staff: dict = Depends(get_current_pc_staff)):
    return {"roster": _rows(
        supabase.table("phlebotomist_roster").select("*")
        .eq("processing_center_id", staff["processing_center_id"])
        .eq("roster_date", date).execute()
    )}


@router.put("/pc/roster/{date}")
async def set_roster(date: str, entries: List[RosterEntry],
                     staff: dict = Depends(require_pc_admin)):
    centre = staff["processing_center_id"]
    for entry in entries:
        if entry.status not in ("available", "unavailable", "leave"):
            raise HTTPException(status_code=400, detail=f"Bad status: {entry.status}")
        existing = _rows(
            supabase.table("phlebotomist_roster").select("id")
            .eq("phlebotomist_user_id", entry.phlebotomist_user_id)
            .eq("processing_center_id", centre)
            .eq("roster_date", date).limit(1).execute()
        )
        body = {"status": entry.status, "max_jobs": entry.max_jobs}
        if existing:
            supabase.table("phlebotomist_roster").update(body) \
                .eq("id", existing[0]["id"]).execute()
        else:
            # No roster row for this phlebotomist at THIS centre. Before
            # inserting, confirm the phlebotomist actually belongs here —
            # otherwise a phlebo of another centre with an existing row
            # there would silently fail the unique (phlebotomist_user_id,
            # roster_date) constraint on insert, or worse, if that centre
            # had no row yet, this would create a roster entry for someone
            # who isn't staff here at all.
            phlebo_rows = _rows(
                supabase.table("phlebotomists").select("processing_center_id")
                .eq("user_id", entry.phlebotomist_user_id).limit(1).execute()
            )
            if not phlebo_rows or phlebo_rows[0]["processing_center_id"] != centre:
                raise HTTPException(
                    status_code=403,
                    detail="Phlebotomist does not belong to this processing centre.",
                )
            body.update({
                "processing_center_id": centre,
                "phlebotomist_user_id": entry.phlebotomist_user_id,
                "roster_date": date,
            })
            supabase.table("phlebotomist_roster").insert(body).execute()
    return {"ok": True}


@router.post("/pc/roster/{date}/run")
async def run_pass(date: str, staff: dict = Depends(require_pc_admin)):
    """Force the assignment pass early rather than waiting for the cutoff."""
    assigned = run_roster_pass(staff["processing_center_id"], date)
    return {"assigned": assigned, "count": len(assigned)}


@router.get("/phlebo/jobs")
async def my_jobs(
    date: Optional[str] = Query(None),
    timeframe: Optional[str] = Query(None),
    user: dict = Depends(get_current_user),
):
    """Fetch advance and scheduled home collection jobs assigned to this phlebotomist."""
    if user.get("role") != "phlebotomist":
        raise HTTPException(status_code=403, detail="Phlebotomists only.")
    
    uid = user.get("sub")
    IST = timezone(timedelta(hours=5, minutes=30))
    now_ist = datetime.now(IST)
    today_str = now_ist.strftime("%Y-%m-%d")
    tomorrow_str = (now_ist + timedelta(days=1)).strftime("%Y-%m-%d")

    target_date = None
    if isinstance(date, str) and date.strip():
        target_date = date.strip()
    elif isinstance(timeframe, str) and timeframe.strip().lower() == "today":
        target_date = today_str
    elif isinstance(timeframe, str) and timeframe.strip().lower() == "tomorrow":
        target_date = tomorrow_str

    is_upcoming = isinstance(timeframe, str) and timeframe.strip().lower() == "upcoming"

    # 1. Query dispatch_requests assigned to this phlebotomist
    query = (
        supabase.table("dispatch_requests").select("*")
        .eq("assigned_provider_id", uid)
        .not_.in_("status", [
            "cancelled",
            "completed",
            "samples_delivered_to_lab",
            "no_provider",
            "needs_manual_assignment",
        ])
    )
    if target_date:
        query = query.eq("scheduled_for", target_date)
    elif is_upcoming:
        query = query.gte("scheduled_for", today_str)

    raw_jobs = _rows(query.order("scheduled_for", desc=False).execute())
    seen_booking_ids = {j.get("booking_id") for j in raw_jobs if j.get("booking_id")}

    # 2. Also query bookings directly assigned to this phlebotomist
    b_query = (
        supabase.table("bookings").select("*")
        .eq("provider_id", uid)
        .eq("booking_kind", "home_collection")
        .not_.in_("status", ["cancelled", "completed", "expired", "no_show", "slot_rejected"])
    )
    if target_date:
        b_query = b_query.eq("collection_date", target_date)
    elif is_upcoming:
        b_query = b_query.gte("collection_date", today_str)

    direct_bookings = _rows(b_query.execute())
    for db in direct_bookings:
        if db["id"] not in seen_booking_ids:
            seen_booking_ids.add(db["id"])
            raw_jobs.append({
                "id": f"dr-{db['id'][:8]}",
                "booking_id": db["id"],
                "patient_id": db.get("patient_id"),
                "scheduled_for": db.get("collection_date") or target_date or today_str,
                "status": "provider_accepted",
                "priority": db.get("priority") or "normal",
                "patient_address": (db.get("notes") or "").split("Collection address:")[-1].strip() if "Collection address:" in (db.get("notes") or "") else db.get("collection_city", ""),
                "patient_lat": db.get("collection_lat"),
                "patient_lng": db.get("collection_lng"),
                "_is_direct_booking": True,
            })

    enriched_jobs = []
    for job in raw_jobs:
        b_id = job.get("booking_id")
        b_data = {}
        if b_id:
            try:
                b_res = _rows(supabase.table("bookings").select("*").eq("id", b_id).limit(1).execute())
                if b_res:
                    b_data = b_res[0]
            except Exception:
                pass

        pat_id = job.get("patient_id") or b_data.get("patient_id")
        pat_name = "Patient"
        pat_phone = ""
        if pat_id:
            try:
                u_res = _rows(supabase.table("users").select("full_name, mobile, address").eq("id", pat_id).limit(1).execute())
                if u_res:
                    pat_name = u_res[0].get("full_name") or pat_name
                    pat_phone = u_res[0].get("mobile") or u_res[0].get("phone") or ""
            except Exception:
                pass

        slot_str = b_data.get("slot_id") or ""
        slot_parts = slot_str.split("|")
        slot_time = b_data.get("slot_time") or "06:00"
        if len(slot_parts) == 3 and ":" in slot_parts[2]:
            slot_time = slot_parts[2]
        elif b_data.get("slot_start") and "T" in b_data["slot_start"]:
            try:
                # Convert UTC slot_start to IST time
                dt = datetime.fromisoformat(b_data["slot_start"].replace("Z", "+00:00"))
                dt_ist = dt.astimezone(IST)
                slot_time = dt_ist.strftime("%H:%M")
            except Exception:
                pass

        # Clean display time: e.g. "06:00 AM"
        display_time = slot_time
        try:
            h, m = [int(p) for p in slot_time.split(":")[:2]]
            ampm = "AM" if h < 12 else "PM"
            h12 = h % 12 or 12
            display_time = f"{h12:02d}:{m:02d} {ampm}"
        except Exception:
            pass

        addr = job.get("patient_address") or (b_data.get("notes", "").split("Collection address:")[-1].strip() if "Collection address:" in b_data.get("notes", "") else "") or b_data.get("collection_city") or "Patient address"
        if addr.startswith("\n"):
            addr = addr.strip()

        tests_list = b_data.get("selected_tests") or []

        enriched_jobs.append({
            **job,
            "patient_name": pat_name,
            "patient_phone": pat_phone,
            "patient_address": addr,
            "scheduled_time": display_time,
            # Raw HH:MM. The collector widget formats it itself, so sending
            # the display string rendered "6:30 AM AM" / "3:00 PM AM".
            "slot_time": slot_time[:5],
            "selected_tests": tests_list,
            "tests": tests_list,
            "collection_date": job.get("scheduled_for") or b_data.get("collection_date") or today_str,
            "total_price": b_data.get("total_price") or 0,
            "dispatch_id": job.get("id"),
        })

    return {"jobs": enriched_jobs}


@router.post("/phlebo/jobs/{dispatch_id}/decline")
async def decline(dispatch_id: str, user: dict = Depends(get_current_user)):
    if user.get("role") != "phlebotomist":
        raise HTTPException(status_code=403, detail="Phlebotomists only.")
    try:
        result = decline_job(dispatch_id, user.get("sub"))
    except ValueError as exc:
        # decline_job raises when this dispatch request is not an advance-mode
        # roster job (realtime/urgent jobs are declined through the offer flow
        # in dispatch_engine instead) — surface that as a client error, not a
        # 500.
        raise HTTPException(status_code=400, detail=str(exc))
    except PermissionError as exc:
        # decline_job raises when the caller is not the phlebotomist actually
        # assigned to this job — never let a phlebotomist decline (and so
        # reassign) another centre's work by guessing a dispatch_id.
        raise HTTPException(status_code=403, detail=str(exc))
    if result is None:
        # Nobody left. The centre picks it up manually rather than it vanishing.
        return {"reassigned": False, "needs_manual_assignment": True}
    return {"reassigned": True, "assigned_to": result["phlebotomist_user_id"]}


@router.get("/nurse/jobs")
async def my_nurse_jobs(
    date: Optional[str] = Query(None),
    timeframe: Optional[str] = Query(None),
    user: dict = Depends(get_current_user),
):
    """Fetch scheduled and advance home nursing visit jobs assigned to this nurse."""
    role = user.get("role")
    if role not in ("nurse", "admin"):
        raise HTTPException(status_code=403, detail="Nurses only.")

    uid = user.get("sub")
    IST = timezone(timedelta(hours=5, minutes=30))
    now_ist = datetime.now(IST)
    today_str = now_ist.strftime("%Y-%m-%d")
    tomorrow_str = (now_ist + timedelta(days=1)).strftime("%Y-%m-%d")

    target_date = None
    if isinstance(date, str) and date.strip():
        target_date = date.strip()
    elif isinstance(timeframe, str) and timeframe.strip().lower() == "today":
        target_date = today_str
    elif isinstance(timeframe, str) and timeframe.strip().lower() == "tomorrow":
        target_date = tomorrow_str

    is_upcoming = isinstance(timeframe, str) and timeframe.strip().lower() == "upcoming"

    raw_jobs = []
    seen_booking_ids = set()
    seen_dispatch_ids = set()
    pending_offers_by_dispatch = {}

    # 1. Query dispatch_requests assigned to this nurse or where provider_type == 'nurse'
    if supabase:
        try:
            # First check pending dispatch_offers so scheduled advance confirmation offers also show up
            if role != "admin":
                offers = _rows(
                    supabase.table("dispatch_offers").select("*")
                    .eq("provider_id", uid)
                    .eq("status", "pending")
                    .execute()
                )
                for off in offers:
                    d_id = off.get("dispatch_request_id") or off.get("dispatch_id")
                    if d_id:
                        pending_offers_by_dispatch[d_id] = off

                if pending_offers_by_dispatch:
                    offered_drs = _rows(
                        supabase.table("dispatch_requests").select("*")
                        .in_("id", list(pending_offers_by_dispatch.keys()))
                        .eq("provider_type", "nurse")
                        .not_.in_("status", [
                            "cancelled", "completed", "expired", "no_provider",
                            "needs_manual_assignment", "no_show", "slot_rejected",
                        ])
                        .execute()
                    )
                    for odr in offered_drs:
                        sched_d = odr.get("scheduled_for") or today_str
                        if target_date and sched_d != target_date:
                            continue
                        if is_upcoming and sched_d < today_str:
                            continue
                        odr_copy = dict(odr)
                        odr_copy["_offer_id"] = pending_offers_by_dispatch[odr["id"]]["id"]
                        odr_copy["_awaiting_confirmation"] = True
                        raw_jobs.append(odr_copy)
                        seen_dispatch_ids.add(odr["id"])
                        if odr.get("booking_id"):
                            seen_booking_ids.add(odr["booking_id"])

            closed_nurse_statuses = [
                "cancelled", "completed", "expired", "no_provider",
                "needs_manual_assignment", "no_show", "slot_rejected",
            ]
            query = (
                supabase.table("dispatch_requests").select("*")
                .eq("provider_type", "nurse")
                .not_.in_("status", closed_nurse_statuses)
            )
            if role != "admin":
                query = query.eq("assigned_provider_id", uid)
            if target_date:
                query = query.eq("scheduled_for", target_date)
            elif is_upcoming:
                query = query.gte("scheduled_for", today_str)

            assigned_drs = _rows(query.order("scheduled_for", desc=False).execute())
            for adr in assigned_drs:
                if adr["id"] in seen_dispatch_ids:
                    continue
                seen_dispatch_ids.add(adr["id"])
                if adr.get("booking_id"):
                    seen_booking_ids.add(adr["booking_id"])
                raw_jobs.append(adr)
        except Exception as e:
            logger.warning(f"Error querying nurse dispatch_requests: {e}")

        # 2. Also query bookings assigned directly to this nurse (real schema columns only)
        try:
            b_query = (
                supabase.table("bookings").select("*")
                .in_("service_type", ["nurse_visit", "nurse", "home_nurse", "home_nursing"])
                .not_.in_("status", ["cancelled", "completed", "expired", "no_show", "slot_rejected"])
            )
            if role != "admin":
                b_query = b_query.eq("provider_id", uid)
            if target_date:
                b_query = b_query.eq("collection_date", target_date)
            elif is_upcoming:
                b_query = b_query.gte("collection_date", today_str)

            direct_bookings = _rows(b_query.execute())
            for db in direct_bookings:
                if db["id"] not in seen_booking_ids:
                    seen_booking_ids.add(db["id"])
                    sched_date = db.get("collection_date") or target_date or today_str
                    raw_jobs.append({
                        "id": f"dr-{db['id'][:8]}",
                        "booking_id": db["id"],
                        "patient_id": db.get("patient_id"),
                        "scheduled_for": sched_date,
                        "status": db.get("status") or "confirmed",
                        "priority": db.get("priority") or "normal",
                        "patient_address": db.get("collection_address") or db.get("patient_address") or (db.get("notes") or "").split("Address:")[-1].strip() if "Address:" in (db.get("notes") or "") else db.get("collection_city", ""),
                        "patient_lat": db.get("collection_lat") or db.get("patient_lat"),
                        "patient_lng": db.get("collection_lng") or db.get("patient_lng"),
                        "service_subtype": db.get("service_subtype") or "Wound Dressing & Vitals Check",
                        "_is_direct_booking": True,
                    })
        except Exception as e:
            logger.warning(f"Error querying direct nurse bookings: {e}")

    enriched_jobs = []
    for job in raw_jobs:
        b_id = job.get("booking_id")
        b_data = {}
        if b_id and supabase:
            try:
                b_res = _rows(supabase.table("bookings").select("*").eq("id", b_id).limit(1).execute())
                if b_res:
                    b_data = b_res[0]
            except Exception:
                pass

        pat_id = job.get("patient_id") or b_data.get("patient_id")
        pat_name = "Patient"
        pat_phone = ""
        pat_age_gender = ""

        # Resolve actual patient subject (booking_subjects -> family_members) before falling back to account holder
        subject_resolved = False
        if b_id and supabase:
            try:
                subj_rows = _rows(
                    supabase.table("booking_subjects")
                    .select("family_member_id")
                    .eq("booking_id", b_id)
                    .limit(1)
                    .execute()
                )
                fm_id = subj_rows[0].get("family_member_id") if subj_rows else None
                if fm_id:
                    fm_rows = _rows(
                        supabase.table("family_members")
                        .select("full_name, gender, date_of_birth, mobile")
                        .eq("id", fm_id)
                        .limit(1)
                        .execute()
                    )
                    if fm_rows:
                        fm_row = fm_rows[0]
                        if fm_row.get("full_name"):
                            pat_name = fm_row["full_name"]
                            subject_resolved = True
                        if fm_row.get("mobile"):
                            pat_phone = fm_row["mobile"]
                        age = None
                        if fm_row.get("date_of_birth"):
                            try:
                                dob = date.fromisoformat(str(fm_row["date_of_birth"])[:10])
                                today_d = datetime.now(IST).date()
                                age = today_d.year - dob.year - ((today_d.month, today_d.day) < (dob.month, dob.day))
                            except Exception:
                                age = None
                        gender = fm_row.get("gender") or ""
                        if age is not None and gender:
                            pat_age_gender = f"{age} Yrs / {gender[0].upper()}"
                        elif age is not None:
                            pat_age_gender = f"{age} Yrs"
                        elif gender:
                            pat_age_gender = gender
            except Exception:
                pass

        if pat_id and supabase and (not subject_resolved or not pat_phone):
            try:
                u_res = _rows(supabase.table("users").select("full_name, mobile, address, age, gender").eq("id", pat_id).limit(1).execute())
                if u_res:
                    if not subject_resolved:
                        pat_name = u_res[0].get("full_name") or pat_name
                        age = u_res[0].get("age")
                        gender = u_res[0].get("gender")
                        if age and gender:
                            pat_age_gender = f"{age} Yrs / {gender[0].upper()}"
                        elif age:
                            pat_age_gender = f"{age} Yrs"
                    if not pat_phone:
                        pat_phone = u_res[0].get("mobile") or u_res[0].get("phone") or ""
            except Exception:
                pass

        slot_str = b_data.get("slot_id") or ""
        slot_parts = slot_str.split("|")
        slot_time = b_data.get("slot_time") or "10:00"
        if len(slot_parts) == 3 and ":" in slot_parts[2]:
            slot_time = slot_parts[2]
        elif b_data.get("slot_start") and "T" in b_data["slot_start"]:
            try:
                dt = datetime.fromisoformat(b_data["slot_start"].replace("Z", "+00:00"))
                dt_ist = dt.astimezone(IST)
                slot_time = dt_ist.strftime("%H:%M")
            except Exception:
                pass

        display_time = slot_time
        try:
            h, m = [int(p) for p in slot_time.split(":")[:2]]
            ampm = "AM" if h < 12 else "PM"
            h12 = h % 12 or 12
            display_time = f"{h12:02d}:{m:02d} {ampm}"
        except Exception:
            pass

        addr = job.get("patient_address") or b_data.get("patient_address") or "Patient address"
        procedure_name = job.get("service_subtype") or b_data.get("service_subtype") or b_data.get("notes") or "Clinical Nursing Care"
        if "Request:" in str(procedure_name):
            procedure_name = str(procedure_name).split("Request:")[-1].split("\n")[0].strip()

        enriched_jobs.append({
            **job,
            "patient_name": pat_name,
            "patient_age_gender": pat_age_gender,
            "patient_phone": pat_phone,
            "patient_address": addr,
            "scheduled_time": display_time,
            "slot_time": slot_time[:5] if ":" in str(slot_time) else display_time,
            "service_name": procedure_name,
            "procedure": procedure_name,
            "scheduled_date": job.get("scheduled_for") or b_data.get("collection_date") or today_str,
            "total_price": b_data.get("total_price") or 0,
            "dispatch_id": job.get("id"),
            "offer_id": job.get("_offer_id"),
            "awaiting_confirmation": bool(job.get("_awaiting_confirmation") or job.get("status") in ("searching", "provider_notified")),
            "assignment_mode": job.get("assignment_mode") or "realtime",
            "series_id": job.get("series_id") or b_data.get("series_id"),
            "series_day": b_data.get("series_day"),
            "series_total_days": b_data.get("series_total_days"),
            "payment_method": b_data.get("payment_method") or "razorpay",
            "payment_status": b_data.get("payment_status") or "pending",
        })

    return {"jobs": enriched_jobs}


@router.post("/nurse/jobs/{dispatch_id}/confirm")
async def confirm_nurse_job(dispatch_id: str, user: dict = Depends(get_current_user)):
    """Nurse confirms a scheduled advance visit (accepting the pending offer or pre-assignment)."""
    if user.get("role") not in ("nurse", "admin"):
        raise HTTPException(status_code=403, detail="Nurses only.")
    if not supabase:
        raise HTTPException(status_code=503, detail="Database unavailable.")

    uid = user.get("sub")
    from app.services.dispatch_engine import UniversalDispatchEngine

    pending = _rows(
        supabase.table("dispatch_offers").select("id, status")
        .eq("dispatch_request_id", dispatch_id)
        .eq("provider_id", uid)
        .eq("status", "pending")
        .limit(1)
        .execute()
    )
    if pending:
        res = await UniversalDispatchEngine.respond_to_offer(
            offer_id=pending[0]["id"],
            provider_id=uid,
            accepted=True,
        )
        if not res.get("success"):
            raise HTTPException(status_code=409, detail=res.get("error") or "Visit could not be confirmed.")
        return {"confirmed": True, **res}

    # Check if already assigned directly to this nurse
    dr_rows = _rows(
        supabase.table("dispatch_requests").select("id, assigned_provider_id, booking_id, status")
        .eq("id", dispatch_id)
        .eq("provider_type", "nurse")
        .limit(1)
        .execute()
    )
    if not dr_rows:
        raise HTTPException(status_code=404, detail="Visit dispatch not found.")
    dr = dr_rows[0]
    if user.get("role") != "admin" and dr.get("assigned_provider_id") != uid:
        raise HTTPException(status_code=403, detail="You are not assigned to this visit.")

    if dr.get("status") in ("searching", "provider_notified", "provider_accepted"):
        now_iso = datetime.now(timezone.utc).isoformat()
        upd_res = _rows(
            supabase.table("dispatch_requests")
            .update({
                "status": "provider_accepted",
                "assigned_provider_id": uid,
                "accepted_at": now_iso,
                "updated_at": now_iso,
            })
            .eq("id", dispatch_id)
            .in_("status", ["searching", "provider_notified", "provider_accepted"])
            .execute()
        )
        if not upd_res:
            raise HTTPException(status_code=409, detail="Visit dispatch status changed concurrently. Please refresh.")
    else:
        raise HTTPException(status_code=409, detail=f"Cannot confirm a visit in status '{dr.get('status')}'.")

    if dr.get("booking_id"):
        supabase.table("bookings").update({
            "status": "confirmed",
            "provider_id": uid,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }).eq("id", dr["booking_id"]).execute()

    return {"confirmed": True, "dispatch_id": dispatch_id}


@router.post("/nurse/jobs/{dispatch_id}/decline")
async def decline_nurse_job(dispatch_id: str, user: dict = Depends(get_current_user)):
    """Nurse declines an advance nursing assignment -> triggers cascade reassignment."""
    if user.get("role") not in ("nurse", "admin"):
        raise HTTPException(status_code=403, detail="Nurses only.")
    if not supabase:
        raise HTTPException(status_code=503, detail="Database unavailable.")

    uid = user.get("sub")
    from app.services.dispatch_engine import UniversalDispatchEngine
    from app.services.nurse_dispatch import NurseDispatchService

    pending = _rows(
        supabase.table("dispatch_offers").select("id, status")
        .eq("dispatch_request_id", dispatch_id)
        .eq("provider_id", uid)
        .eq("status", "pending")
        .limit(1)
        .execute()
    )
    if pending:
        res = await UniversalDispatchEngine.respond_to_offer(
            offer_id=pending[0]["id"],
            provider_id=uid,
            accepted=False,
        )
        return {"declined": True, "reassigned": bool(res.get("reassigned_to")), **res}

    dr_rows = _rows(
        supabase.table("dispatch_requests").select("id, assigned_provider_id")
        .eq("id", dispatch_id)
        .eq("provider_type", "nurse")
        .limit(1)
        .execute()
    )
    if not dr_rows:
        raise HTTPException(status_code=404, detail="Visit dispatch not found.")
    if user.get("role") != "admin" and dr_rows[0].get("assigned_provider_id") != uid:
        raise HTTPException(status_code=403, detail="You are not assigned to this visit.")

    result = await NurseDispatchService.reassign_nurse_dispatch(dispatch_id, declined_nurse_id=uid)
    if not result:
        return {"declined": True, "reassigned": False, "needs_manual_assignment": True}
    return {"declined": True, "reassigned": bool(result.get("reassigned_to")), **result}



