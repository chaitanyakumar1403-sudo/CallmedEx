"""
Bookings Router — Next-Gen CallMedex
Slot-based booking for diagnostic services + universal service types.
Includes booking history audit trail for every status change.
"""
import uuid
import logging
import secrets
from datetime import datetime, timezone, date, time, timedelta
from typing import Optional
from fastapi import APIRouter, HTTPException, Depends, Query
from pydantic import BaseModel
from app.models.schemas import (
    BookingCreate, BookingResponse, APIResponse,
    BookingStatus, ServiceType,
    SlotAllotment, SlotAllotmentResponse as SlotResponseSchema
)
from app.middleware.auth import get_current_user
from app.database import supabase
from app.utils.slot_time import _to_24h, slot_date_ist, slot_hhmm_ist
from app.services.marketplace import MarketplaceService
from app.services import lab_pricing
from app.services.processing_center import assign_booking
from app.services.dispatch_engine import UniversalDispatchEngine
from app.routers.family_members import ensure_self_member
from app.services.email import EmailService
from app.services.otp import _hash_otp
from app.utils.db_helpers import _rows

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/bookings", tags=["Bookings"])

# Scheduled home sample collection window (IST, inclusive).
HOME_COLLECTION_WINDOW = ("06:00", "11:00")
# How far ahead a doorstep slot must be for a collector to reach it. The
# booking wizard hides slots inside this window too (HOME_LEAD_MINUTES there).
HOME_COLLECTION_LEAD_MINUTES = 30
_IST = timezone(timedelta(hours=5, minutes=30))


def _reject_past_slot(slot_start: Optional[str], preferred_date: Optional[str],
                      is_home_collection: bool) -> None:
    """422 when a scheduled booking points at a time that has already passed."""
    now_ist = datetime.now(_IST)
    if slot_start:
        try:
            slot_dt = datetime.fromisoformat(slot_start)
        except ValueError:
            raise HTTPException(status_code=422, detail="Invalid slot time.")
        lead = timedelta(minutes=HOME_COLLECTION_LEAD_MINUTES if is_home_collection else 0)
        if slot_dt < now_ist + lead:
            raise HTTPException(
                status_code=422,
                detail=(
                    "This time slot has already passed or is too close to book. "
                    "Please pick a later slot."
                ),
            )
    elif preferred_date and str(preferred_date)[:10] < now_ist.strftime("%Y-%m-%d"):
        raise HTTPException(status_code=422, detail="This date has already passed. Please pick today or a later date.")


def _home_slot_capacity(city: str, date_str: str) -> int:
    """How many doorstep collections one slot can take in this city that day.

    One per available collector — not one per city. The old rule locked a slot
    city-wide after the first booking, so a city with 20 collectors could take
    only 11 home collections a day.
    """
    if not city:
        return 1
    try:
        from app.services.roster import _city_phlebos
        return max(1, len(_city_phlebos(city, date_str)))
    except Exception as e:
        logger.warning(f"home slot capacity lookup failed for {city}: {e}")
        return 1


def _home_slot_counts(city: str, date_str: str) -> dict:
    """Live home-collection bookings per HH:MM slot in this city on this date."""
    query = (
        supabase.table("bookings")
        .select("slot_id, slot_start")
        .eq("booking_kind", "home_collection")
        .not_.in_("status", ["cancelled", "slot_rejected"])
    )
    if city:
        query = query.eq("collection_city", city)
    counts: dict = {}
    for b in _rows(query.execute()):
        t = slot_hhmm_ist(b) if slot_date_ist(b) == date_str else ""
        if t:
            counts[t] = counts.get(t, 0) + 1
    return counts


def _strip_centre_identity(booking: dict) -> dict:
    """A home-collection booking's provider IS the internal processing
    centre — never a partner the patient chose, unlike a walk-in
    organization booking. `processing_center_id` must never reach the
    patient, and neither should provider_id/provider_type when they resolve
    to that centre (assign_booking sets provider_id to the centre's own UUID
    and provider_type='processing_center'). Other provider types (e.g. a
    walk-in organization the patient was told about via `allocated_centre`)
    are left untouched."""
    booking = dict(booking)
    booking.pop("processing_center_id", None)
    if booking.get("provider_type") == "processing_center":
        booking.pop("provider_id", None)
        booking.pop("provider_type", None)
    return booking


def _reveal_walkin_centre(provider_user_id: str) -> Optional[dict]:
    """
    Name + address of the allocated partner centre, for a CONFIRMED walk-in
    lab booking only.

    Never called during test selection — the patient books CallMedex, not a
    named lab. This is what tells them where to physically go once the
    booking already exists, which is the one moment a walk-in test requires
    revealing it at all.
    """
    if not supabase or not provider_user_id:
        return None
    try:
        directory = (
            supabase.table("provider_directory")
            .select("display_name, city, state")
            .eq("provider_user_id", provider_user_id).limit(1).execute()
        )
        # Supabase returns loosely-typed JSON; narrow to a dict once here so the
        # three .get() calls below are safe whatever the client hands back.
        dir_rows = directory.data or []
        row: dict = dir_rows[0] if dir_rows and isinstance(dir_rows[0], dict) else {}
        user_row = (
            supabase.table("users").select("address")
            .eq("id", provider_user_id).limit(1).execute()
        )
        usr_rows = user_row.data or []
        usr: dict = usr_rows[0] if usr_rows and isinstance(usr_rows[0], dict) else {}
        addr = str(usr.get("address") or "")
        parts = [p for p in [addr, row.get("city", ""), row.get("state", "")] if p]
        return {
            "name": row.get("display_name") or "CallMedex partner centre",
            "address": ", ".join(parts) or "Address will follow shortly by SMS.",
        }
    except Exception as e:
        logger.warning(f"walk-in centre reveal failed: {e}")
        return None


def _record_booking_history(
    booking_id: str,
    old_status: str,
    new_status: str,
    changed_by: str = None,
    notes: str = "",
):
    """Record a status change to the booking_history table for audit."""
    valid_changed_by = None
    audit_notes = notes
    if changed_by:
        try:
            uuid.UUID(str(changed_by))
            valid_changed_by = str(changed_by)
        except (ValueError, AttributeError):
            audit_notes = f"[{changed_by}] {notes}".strip()

    record = {
        "id": str(uuid.uuid4()),
        "booking_id": booking_id,
        "old_status": old_status,
        "new_status": new_status,
        "changed_by": valid_changed_by,
        "notes": audit_notes,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    if supabase:
        try:
            supabase.table("booking_history").insert(record).execute()
        except Exception as e:
            logger.warning(f"Failed to record booking history: {e}")
    logger.info(f"Booking {booking_id}: {old_status} → {new_status}")


def _resolve_home_service(entry: str, by_id: dict, by_code: dict, by_name: dict) -> Optional[dict]:
    """Match one `selected_tests` entry against a home_services row.

    `selected_tests` is a free-form list of strings the frontend has sent as
    either the service's id, its code ("CBC"), or its display name ("Lipid
    Profile") depending on which picker produced it — there is no single
    reliable key. Try all three rather than assuming one.
    """
    if entry in by_id:
        return by_id[entry]
    key = entry.strip().lower()
    if key in by_code:
        return by_code[key]
    if key in by_name:
        return by_name[key]
    return None


# The provider roles that publish their own rates (app/routers/provider_scope.py).
# Organisations are absent on purpose: they price through the slot-allotment
# workflow, not a profile field.
PROVIDER_FEE_TABLE = {
    "doctor": "doctors",
    "dietitian": "dietitians",
    "physiotherapist": "physiotherapists",
    "nurse": "nurses",
}


def _resolve_provider_fee(
    provider_user_id: Optional[str],
    provider_type: Optional[str],
    consultation_mode: Optional[str],
    selected_tests: Optional[list] = None,
) -> Optional[float]:
    """The fee this provider published for this kind of visit.

    bookings.total_price arrived from the browser, so what a patient owed was
    whatever their client said it was — and /payments/create-order now bills
    against that stored figure, which makes the booking record the last place a
    price could still be dictated from outside. The provider's own published
    rate is a number no patient ever touches, so where one exists it wins.

    For physiotherapists (and doctors), checks:
      1. Matching active procedure tariffs in `scope_of_services` (when selected_tests provided)
      2. `consultation_fees` rows matching the normalized visit mode
      3. `home_visit_fee` (home_visit), `walkin_fee` (in_person), or `consultation_fee`

    Returns None when this provider type publishes no rate, leaving the
    caller's existing behaviour exactly as it was.
    """
    norm_mode = _normalised_mode(consultation_mode)
    p_type = (provider_type or "").lower()
    table = PROVIDER_FEE_TABLE.get(p_type)
    if not table or not supabase or not provider_user_id:
        return None

    profile_row = None
    try:
        rows = _rows(
            supabase.table(table)
            .select("*")  # naming a column this DB lacks failed the lookup and let the client price through
            .or_(f"user_id.eq.{provider_user_id},id.eq.{provider_user_id}")
            .limit(1).execute()
        )
        if rows:
            profile_row = rows[0]
    except Exception as e:
        logger.warning(
            f"Could not read the published fee from {table} for "
            f"{provider_user_id}: {e}"
        )

    # 1. Check scope_of_services agreed procedure tariffs when specific items were chosen
    if selected_tests and profile_row and isinstance(profile_row.get("scope_of_services"), list):
        scope_items = profile_row["scope_of_services"]
        matched_sum = 0.0
        matched_count = 0
        for req_item in selected_tests:
            q = str(req_item or "").strip().lower()
            if not q:
                continue
            found = None
            for s in scope_items:
                if not isinstance(s, dict):
                    continue
                if s.get("is_active", s.get("enabled", True)) is False:
                    continue
                sid = str(s.get("id") or s.get("code") or "").strip().lower()
                sname = str(s.get("service_name") or s.get("name") or "").strip().lower()
                if q == sid or (sname and (q == sname or q in sname)):
                    found = s
                    break
            if found:
                raw_p = (
                    found.get("custom_price")
                    if found.get("custom_price") is not None
                    else found.get("price")
                    if found.get("price") is not None
                    else found.get("benchmark_price")
                )
                try:
                    p_val = float(raw_p or 0)
                except (TypeError, ValueError):
                    p_val = 0.0
                if p_val > 0:
                    matched_sum += p_val
                    matched_count += 1
        if matched_count > 0 and matched_count == len([x for x in selected_tests if str(x or "").strip()]):
            return round(matched_sum, 2)

    # 2. Check consultation_fees for doctors AND physiotherapists
    if table in ("doctors", "physiotherapists") and norm_mode in ("online", "in_person", "home_visit"):
        fee_lookup_ids = [provider_user_id]
        if profile_row and profile_row.get("user_id") and profile_row["user_id"] not in fee_lookup_ids:
            fee_lookup_ids.append(profile_row["user_id"])
        for fid in fee_lookup_ids:
            try:
                cf_rows = _rows(
                    supabase.table("consultation_fees")
                    .select("fee_type, amount, is_active")
                    .eq("doctor_id", fid)
                    .eq("is_active", True)
                    .execute()
                )
                wanted_types = ("online", "teleconsultation") if norm_mode == "online" else (norm_mode,)
                for cf in cf_rows:
                    if cf.get("is_active", True) is False:
                        continue
                    if cf.get("fee_type") in wanted_types and float(cf.get("amount") or 0) > 0:
                        return float(cf["amount"])
            except Exception:
                pass

    if not profile_row:
        return None

    # 3. Profile fallback: home_visit_fee / walkin_fee (in_person) / consultation_fee
    if norm_mode == "home_visit":
        column_order = ("home_visit_fee",)
    elif norm_mode == "in_person" and table == "physiotherapists":
        column_order = ("walkin_fee", "consultation_fee")
    else:
        column_order = ("consultation_fee",)

    for col in column_order:
        try:
            fee = float(profile_row.get(col) or 0)
        except (TypeError, ValueError):
            fee = 0.0
        if fee > 0:
            return fee
    return None


# The three values bookings_consultation_mode_check allows (see
# database/booking_consultation_mode.sql). BookingCreate.consultation_mode is
# free text off the wire, and writing an unlisted value straight through would
# have Postgres reject the whole insert — turning a bad client string into a
# failed booking rather than a mislabelled one.
_CONSULTATION_MODES = {"in_person", "online", "home_visit"}


def _normalised_mode(mode: Optional[str]) -> str:
    if mode in ("video", "teleconsultation"):
        return "online"
    return mode if mode in _CONSULTATION_MODES else "in_person"


def _enrich_bookings_with_patient_info(bookings: list[dict]) -> list[dict]:
    """Enriches booking rows with complete patient and family member details.

    Populates:
    - patient_name (from family_member if subject, else users.full_name)
    - patient_mobile & patient_phone (from users.mobile / users.phone)
    - patient_email (from users.email)
    - patient_gender (from family_member or users.gender)
    - patient_date_of_birth (from users.date_of_birth)
    - family_member_name & relationship (if booking was booked for a family member)
    - slot_time & slot_date
    """
    if not bookings or not supabase:
        return bookings

    patient_ids = [b["patient_id"] for b in bookings if b.get("patient_id")]
    b_ids = [b["id"] for b in bookings if b.get("id")]

    # 1. Batched user lookup
    by_user_id = {}
    if patient_ids:
        try:
            people = _rows(
                supabase.table("users")
                .select("id, full_name, gender, date_of_birth, mobile, email")
                .in_("id", list(set(patient_ids)))
                .execute()
            )
            by_user_id = {p["id"]: p for p in people}
        except Exception as ue:
            logger.warning(f"Could not batch load users for bookings: {ue}")

    # 2. Batched family members / subjects lookup
    booking_subj_map = {}
    if b_ids:
        try:
            subj_res = (
                supabase.table("booking_subjects")
                .select("id, booking_id, family_member_id")
                .in_("booking_id", b_ids)
                .execute()
            )
            subjects = subj_res.data or []
            fm_ids = list({s["family_member_id"] for s in subjects if s.get("family_member_id")})
            for b in bookings:
                if b.get("family_member_id") and b["family_member_id"] not in fm_ids:
                    fm_ids.append(b["family_member_id"])
            fm_map = {}
            if fm_ids:
                fm_res = (
                    supabase.table("family_members")
                    .select("id, full_name, relationship, is_self, gender")
                    .in_("id", fm_ids)
                    .execute()
                )
                fm_map = {f["id"]: f for f in (fm_res.data or [])}

            for s in subjects:
                fm = fm_map.get(s.get("family_member_id", ""))
                if fm:
                    booking_subj_map[s["booking_id"]] = fm
            for b in bookings:
                if b.get("family_member_id") and b["id"] not in booking_subj_map:
                    fm = fm_map.get(b["family_member_id"])
                    if fm:
                        booking_subj_map[b["id"]] = fm
        except Exception as se:
            logger.warning(f"Could not batch load subjects for bookings: {se}")

    for b in bookings:
        person = by_user_id.get(b.get("patient_id")) or {}
        subject = booking_subj_map.get(b.get("id")) or {}

        if subject and not subject.get("is_self") and subject.get("full_name"):
            b["patient_name"] = subject["full_name"]
            b["family_member_name"] = subject["full_name"]
            b["relationship"] = subject.get("relationship", "Family")
            if subject.get("gender"):
                b["patient_gender"] = subject["gender"]
        else:
            b["patient_name"] = person.get("full_name") or "Patient"
            b["patient_gender"] = person.get("gender")

        phone = person.get("mobile") or person.get("phone") or ""
        b["patient_mobile"] = phone
        b["patient_phone"] = phone
        b["patient_email"] = person.get("email") or ""
        b["patient_date_of_birth"] = person.get("date_of_birth")

        parts = (b.get("slot_id") or "").split("|")
        if len(parts) >= 3 and ":" in parts[2]:
            b.setdefault("slot_time", parts[2])  # verbatim, e.g. doctor "10:00 AM"
        elif slot_hhmm_ist(b):
            b.setdefault("slot_time", slot_hhmm_ist(b))
        if slot_date_ist(b):
            b["slot_date"] = slot_date_ist(b)
        if not b.get("home_visit_address"):
            notes_txt = b.get("notes") or ""
            for marker in ("Home Visit Address:", "Collection address:"):
                if marker in notes_txt:
                    b["home_visit_address"] = notes_txt.split(marker, 1)[1].splitlines()[0].strip()
                    break
            else:
                if b.get("collection_address"):
                    b["home_visit_address"] = b["collection_address"]

    return bookings



def _slot_needs_immediate_dispatch(slot_start_str: str) -> bool:
    """True when a picked slot is for today (same calendar date in IST) or
    is within the lead time window (up to 4 hours), so the phlebotomist on duty
    is notified immediately rather than having the booking sit unseen.
    """
    try:
        from app.workers.tasks.scheduled_dispatch import LOOKAHEAD_MINUTES, IST
        slot_dt = datetime.fromisoformat(slot_start_str)
        now_utc = datetime.now(timezone.utc)
        # Check lookahead window (at least 240 minutes)
        if slot_dt - now_utc <= timedelta(minutes=max(LOOKAHEAD_MINUTES, 240)):
            return True
        # Check same calendar date in IST
        slot_ist = slot_dt.astimezone(IST) if slot_dt.tzinfo else slot_dt
        now_ist = datetime.now(IST)
        if slot_ist.date() <= now_ist.date():
            return True
    except Exception as e:
        logger.warning(f"Could not parse slot_start {slot_start_str!r}: {e}")
    return False


async def _dispatch_home_visit(
    *,
    booking,
    booking_id: str,
    patient_id: str,
    provider_user_id: str,
    slot_date: Optional[str] = None,
    slot_time: Optional[str] = None,
    slot_start: Optional[str] = None,
    duration_minutes: int = 45,
) -> dict:
    """Raise a direct dispatch to the provider the patient chose for a home visit.

    Never raises: the booking row is already committed, and losing it over a
    dispatch failure would be worse than a booking an operator can chase. The
    returned dict is echoed to the patient so the UI can be honest about
    whether a provider was actually pinged.
    """
    lat, lng = booking.collection_lat, booking.collection_lng
    address = booking.collection_address or ""
    city = booking.city or ""

    # Family-member bookings visit THEIR address, not the account holder's.
    if booking.family_member_id and supabase:
        try:
            fm = _rows(
                supabase.table("family_members")
                .select("address, city, district, lat, lng")
                .eq("id", booking.family_member_id).limit(1).execute()
            )
            if fm:
                row = fm[0]
                lat = row.get("lat") if row.get("lat") is not None else lat
                lng = row.get("lng") if row.get("lng") is not None else lng
                address = row.get("address") or address
                city = row.get("city") or city
        except Exception as e:
            logger.warning(f"Home visit {booking_id}: family member lookup failed: {e}")

    # Fall back to the patient's own registered address.
    if (not address or lat is None or lng is None) and supabase:
        try:
            u = _rows(
                supabase.table("users").select("address, city")
                .eq("id", patient_id).limit(1).execute()
            )
            if u:
                address = address or (u[0].get("address") or "")
                city = city or (u[0].get("city") or "")
        except Exception as e:
            logger.warning(f"Home visit {booking_id}: patient address lookup failed: {e}")

    if lat is None or lng is None:
        # Never guess a location — a provider sent to the wrong house is worse
        # than an honest "we need your address".
        try:
            from app.services.geocoding import geocode_address, GeocodingError
            try:
                lat, lng = geocode_address(address=address or city, city=city)
            except GeocodingError as e:
                logger.warning(
                    f"Home visit {booking_id}: could not geocode "
                    f"{address!r} (city={city!r}): {e}"
                )
        except Exception as e:
            logger.warning(f"Home visit {booking_id}: geocoding unavailable: {e}")

    if lat is None or lng is None:
        return {
            "success": False,
            "message": (
                "Your appointment is booked, but we could not pin your address "
                "for the home visit. Please add it to your profile — our team "
                "will call to confirm."
            ),
        }

    resolved_sched_date = (slot_date or booking.preferred_date or None)
    assignment_mode = "realtime"
    if slot_start:
        try:
            s_dt = datetime.fromisoformat(slot_start.replace("Z", "+00:00"))
            if s_dt.tzinfo is None:
                s_dt = s_dt.replace(tzinfo=_IST)
            mins_away = (s_dt.astimezone(_IST) - datetime.now(_IST)).total_seconds() / 60.0
            if mins_away > 90:
                assignment_mode = "advance"
        except Exception:
            pass
    elif resolved_sched_date and resolved_sched_date > datetime.now(_IST).strftime("%Y-%m-%d"):
        assignment_mode = "advance"

    try:
        return await UniversalDispatchEngine.create_direct_dispatch(
            patient_id=patient_id,
            provider_id=provider_user_id,
            provider_type=booking.provider_type or "physiotherapist",
            patient_lat=float(lat),
            patient_lng=float(lng),
            patient_address=address or city,
            booking_id=booking_id,
            service_subtype=booking.service_type.value,
            notes=booking.notes or "",
            scheduled_for=resolved_sched_date,
            slot_time=slot_time,
            duration_minutes=duration_minutes,
            assignment_mode=assignment_mode,
            is_direct=True,
        )
    except Exception as e:
        logger.error(f"Home visit dispatch failed for booking {booking_id}: {e}")
        return {
            "success": False,
            "message": "Appointment booked. We are still contacting your provider.",
        }


def _provision_home_collection(
    booking_id: str, patient_id: str, full_name: str, selected_tests: list,
    family_member_id: Optional[str] = None,
) -> None:
    """Bridge `bookings.selected_tests` (a list of test name/code strings) into
    the `booking_subjects`/`booking_tests` rows `assign_booking` actually reads,
    then hand off to it.

    When `family_member_id` is provided, the booking subject is that family
    member (e.g. a parent) rather than the account holder. This ensures the
    phlebotomist's dispatch address resolves to the patient's address, not the
    booker's.

    `assign_booking` derives tubes by iterating `booking_subjects` and
    `booking_tests` — NOT `bookings.selected_tests`. Called without this bridge
    it would create zero samples and silently look like it worked, which is
    worse than not calling it at all.

    An entry that cannot be matched to a home_services row (by id, code, or
    name) is never guessed at — that would risk drawing the wrong test. It is
    logged loudly instead and simply produces no sample; failing the entire
    booking over one unmatched test name would take a booking (and payment)
    the patient already committed to and destroy it over what is often a
    stale/renamed catalog entry, which is worse for the patient than a gap an
    operator can catch from the log and follow up on manually.
    """
    # If a specific family member was chosen, use that. Otherwise, use self.
    member_id: Optional[str] = family_member_id
    if not member_id:
        self_member = ensure_self_member(patient_id, full_name)
        if not self_member or not self_member.get("id"):
            logger.warning(
                f"Home-collection booking {booking_id}: could not resolve the "
                "account holder's family_members row; no subject/tests created."
            )
            return
        member_id = self_member["id"]

    subject_rows = _rows(
        supabase.table("booking_subjects").insert({
            "booking_id": booking_id,
            "family_member_id": member_id,
        }).execute()
    )
    if not subject_rows:
        logger.warning(f"Home-collection booking {booking_id}: booking_subjects insert returned no row.")
        return
    subject_id = subject_rows[0]["id"]

    services = _rows(
        supabase.table("home_services").select("id, code, name, base_price").execute()
    )
    by_id = {s["id"]: s for s in services}
    by_code = {(s.get("code") or "").strip().lower(): s for s in services}
    by_name = {(s.get("name") or "").strip().lower(): s for s in services}

    packages = _rows(
        supabase.table("health_packages").select("id, name, tests_included")
        .eq("is_active", True).execute()
    )
    by_package_name = {(p.get("name") or "").strip().lower(): p for p in packages}

    inserted_service_ids: set = set()

    def _create_booking_test(svc: dict) -> None:
        # A package and an individually-selected test can both name the same
        # underlying service (e.g. CBC) — booking_tests has a UNIQUE
        # (booking_subject_id, home_service_id), so insert each service once.
        if svc["id"] in inserted_service_ids:
            return
        inserted_service_ids.add(svc["id"])
        supabase.table("booking_tests").insert({
            "booking_id": booking_id,
            "booking_subject_id": subject_id,
            "home_service_id": svc["id"],
            "price_charged": svc.get("base_price") or 0,
            "source": "booking",
        }).execute()

    for raw_entry in selected_tests or []:
        # "<test> (Add-on 30% OFF)" and "<package> (Couple Plan)" are priced
        # variants of the same test/package: what to draw is the plain name.
        entry = lab_pricing.plain_name(str(raw_entry))
        svc = _resolve_home_service(str(entry), by_id, by_code, by_name)
        if svc:
            _create_booking_test(svc)
            continue

        # Not a single test — try it as a health package name and expand
        # into its component tests instead of giving up on the whole entry.
        pkg = by_package_name.get(str(entry).strip().lower())
        if pkg:
            for component in pkg.get("tests_included") or []:
                comp_svc = _resolve_home_service(str(component), by_id, by_code, by_name)
                if comp_svc:
                    _create_booking_test(comp_svc)
                else:
                    logger.warning(
                        f"Home-collection booking {booking_id}: package {entry!r} "
                        f"component {component!r} did not match any home_services "
                        "row — no sample will be created for it; needs manual follow-up."
                    )
            continue

        logger.warning(
            f"Home-collection booking {booking_id}: selected test {entry!r} "
            "did not match any home_services row or health_packages name — "
            "no sample will be created for it. A phlebotomist will NOT be "
            "told to draw this test; needs manual follow-up."
        )

    assign_booking(booking_id)

@router.get("/slots", response_model=APIResponse)
async def get_available_slots(
    provider_id: Optional[str] = None,
    date_str: Optional[str] = Query(None, alias="date"),
    service_type: Optional[str] = None,
):
    """Get available booking slots, optionally filtered by provider and date."""
    if not supabase:
        raise HTTPException(status_code=503, detail="Database connection unavailable")
        
    query = supabase.table("slots").select("*").eq("is_available", True)
    if provider_id:
        query = query.eq("provider_id", provider_id)
    if date_str:
        query = query.eq("date", date_str)
    
    try:
        result = query.execute()
        return APIResponse(success=True, message="Available slots", data={"slots": result.data})
    except Exception as e:
        logger.error(f"Failed to fetch slots: {e}")
        raise HTTPException(status_code=500, detail="Internal server error while fetching slots")


@router.get("/booked-slots", response_model=APIResponse)
async def get_booked_slots(
    provider_id: Optional[str] = Query(None),
    date_str: str = Query(..., alias="date"),
    service_type: Optional[str] = Query(None),
    city: Optional[str] = Query(None),
    district: Optional[str] = Query(None),
):
    """Return all booked slot time strings for a provider or home collection area on a given date."""
    if not supabase:
        raise HTTPException(status_code=503, detail="Database connection unavailable")
    try:
        booked_times = []

        # Area-based home collection: a slot shows as booked only once it is
        # at capacity (one booking per available collector in the city).
        if service_type in ("home_collection", "lab") or not provider_id:
            capacity = _home_slot_capacity(city or "", date_str)
            booked_times.extend(
                t for t, n in _home_slot_counts(city or "", date_str).items() if n >= capacity
            )

        if provider_id:
            target_ids = [provider_id]
            for tbl in ("doctors", "physiotherapists"):
                try:
                    p_res = _rows(
                        supabase.table(tbl).select("id, user_id").or_(f"id.eq.{provider_id},user_id.eq.{provider_id}").limit(1).execute()
                    )
                    if p_res:
                        target_ids.extend([p_res[0]["id"], p_res[0]["user_id"]])
                except Exception:
                    pass

            active_bookings = _rows(
                supabase.table("bookings")
                .select("slot_id, slot_start")
                .in_("provider_id", list(set(target_ids)))
                .not_.in_("status", ["cancelled", "slot_rejected"])
                .execute()
            )
            for b in active_bookings:
                parts = (b.get("slot_id") or "").split("|")
                if len(parts) >= 3 and parts[1] == date_str and ":" in parts[2]:
                    booked_times.append(parts[2])  # verbatim: doctor slots are "10:00 AM"
                elif slot_date_ist(b) == date_str and slot_hhmm_ist(b):
                    booked_times.append(slot_hhmm_ist(b))

        return APIResponse(success=True, message="Booked slots", data={"booked_slots": list(set(booked_times))})
    except Exception as e:
        logger.warning(f"Failed to fetch booked slots: {e}")
        return APIResponse(success=True, message="Booked slots", data={"booked_slots": []})


# Booking types whose price is a list of tests / scans / packages.
LAB_SERVICE_TYPES = {
    ServiceType.LAB_TEST, ServiceType.IMAGING,
    ServiceType.HEALTH_PACKAGE, ServiceType.HOME_COLLECTION,
}


def _price_lab_selection(booking: BookingCreate, allocation: Optional[dict]) -> list:
    """Price every selected item server-side (see app/services/lab_pricing.py).

    A centre the patient chose that publishes its own list is priced from that
    list -- the same rule the booking page uses to decide which list to show.
    Everything else (partner-blind, on-demand, re-order) is the CallMedex list.
    """
    chosen_centre = (
        not allocation
        and booking.provider_id
        and booking.provider_id not in ("on_demand",)
    )
    if chosen_centre and booking.service_type == ServiceType.IMAGING and len(booking.selected_tests or []) == 1:
        # The radiology directory card: that centre's live offer for the study,
        # priced by MarketplaceService exactly as the card showed it.
        study = lab_pricing._key(booking.selected_tests[0])
        for svc in MarketplaceService.radiology_services_with_offers():
            if lab_pricing._key(svc.get("name")) != study:
                continue
            for offer in svc.get("offers") or []:
                if offer.get("provider_id") == booking.provider_id and float(offer.get("callmedex_price") or 0) > 0:
                    return [{"name": svc["name"], "price": float(offer["callmedex_price"]), "kind": "imaging"}]
    if chosen_centre and supabase:
        services = _rows(
            supabase.table("provider_services").select("name, base_price")
            .eq("provider_user_id", booking.provider_id).eq("is_active", True).execute()
        )
        if services:
            packages = _rows(
                supabase.table("provider_packages").select("name, price")
                .eq("provider_user_id", booking.provider_id).eq("is_active", True)
                .eq("status", "approved").execute()
            )
            tests, pkgs = lab_pricing.centre_lists(services, packages)
            return lab_pricing.price_items(booking.selected_tests, tests, pkgs)
    return lab_pricing.price_callmedex(booking.selected_tests)


@router.post("", response_model=APIResponse)
async def create_booking(
    booking: BookingCreate,
    current_user: dict = Depends(get_current_user),
):
    """Create a new booking for the authenticated patient."""
    if current_user.get("role") != "patient":
        raise HTTPException(status_code=403, detail="Only patients can create bookings")

    booking_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat()

    # The frontend sends slot_id as "provider_id|date|time" or "provider_id|date|pending"
    # Parse it to build the booking record
    slot_parts = booking.slot_id.split("|")
    if len(slot_parts) == 3 and slot_parts[2] != "pending" and ":" in slot_parts[2]:
        slot_provider, slot_date, slot_time = slot_parts
        # "10:00 AM" / "10:00AM" (doctor and radiology cards) -> "10:00" for ISO.
        slot_time = _to_24h(slot_time) or slot_time
        slot_start = f"{slot_date}T{slot_time}:00+05:30"
        try:
            slot_end = (datetime.fromisoformat(slot_start) + timedelta(minutes=30)).isoformat()
        except ValueError:
            slot_end = f"{slot_date}T23:59:59+05:30"
    elif len(slot_parts) == 3 or booking.preferred_date:
        slot_date = slot_parts[1] if len(slot_parts) >= 2 else (booking.preferred_date or now.split("T")[0])
        slot_start = f"{slot_date}T00:00:00+05:30"
        slot_end = f"{slot_date}T23:59:59+05:30"
    else:
        # Default to full day if slot_id is dynamic/custom
        slot_start = f"{now.split('T')[0]}T00:00:00+05:30"
        slot_end = f"{now.split('T')[0]}T23:59:59+05:30"

    # Determine if this is a diagnostic/lab booking that uses the review workflow
    is_diagnostic_review = booking.service_type in (
        ServiceType.LAB_TEST, ServiceType.IMAGING, ServiceType.HEALTH_PACKAGE
    ) and booking.preferred_date

    # Check if the booking has a specific time slot, not just a date.
    # Frontend sends "provider_id|date|HH:MM" when a slot is chosen.
    slot_has_time = (
        len(slot_parts) == 3
        and slot_parts[2] != "pending"
        and ":" in slot_parts[2]
    )

    # Reject placeholder "pending" slots for physiotherapy up front (422) —
    # before fee/quote comparison so callers always get the real validation error.
    if booking.service_type == ServiceType.PHYSIOTHERAPY and not slot_has_time:
        raise HTTPException(
            status_code=422,
            detail="Please select a concrete time slot for physiotherapy bookings.",
        )

    # Partner-blind diagnostics: the lab/diagnostics flow no longer lets the
    # patient choose a centre, so provider_id arrives empty. Resolve the
    # allocation here, server-side, from the marketplace layer — the patient
    # never sees which partner won; dispatch/samples/settlement still key off
    # provider_id exactly as before.
    resolved_provider_id = booking.provider_id
    resolved_provider_type = booking.provider_type
    allocation = None

    if not resolved_provider_id and is_diagnostic_review:
        allocation = MarketplaceService.select_fulfilment(
            catalog_id=booking.catalog_id,
            query=booking.query,
            city=booking.city,
            # Always prefer a home-capable partner on the partner-blind path.
            # The patient picks no centre here, and the only way they are ever
            # told to walk in is `walk_in_required` — i.e. nobody in their city
            # collects at home. Passing the browser's `home` flag through meant
            # a cheaper walk-in-only partner could win, producing a booking
            # that was neither a home collection nor a revealed walk-in: no
            # centre address for the patient, and no phlebotomist ever
            # dispatched. Preferring home here makes `home_available` and
            # `not walk_in_required` equivalent, so that gap cannot reopen.
            home=True,
        )
        if not allocation:
            raise HTTPException(
                status_code=422,
                detail="No CallMedex partner currently covers this test in your area.",
            )

        # The org-review workflow (pending-review queue, allot-slot) keys
        # bookings.provider_id off organizations.id, not the marketplace
        # layer's users.id — resolve through that join so staff still see
        # this booking in their queue.
        resolved_provider_id = allocation["provider_user_id"]
        resolved_provider_type = allocation.get("provider_type", "organization")
        if supabase and resolved_provider_type != "processing_center":
            try:
                org_row = (
                    supabase.table("organizations")
                    .select("id").eq("user_id", allocation["provider_user_id"])
                    .limit(1).execute()
                )
                if org_row.data:
                    resolved_provider_id = org_row.data[0]["id"]
            except Exception as e:
                logger.warning(f"organization lookup for allocation failed: {e}")

    # Doctor / Physiotherapist profile resolution: if patient booked via profile.id, resolve to user_id
    if supabase and resolved_provider_id:
        try:
            doc_lookup = _rows(
                supabase.table("doctors")
                .select("id, user_id")
                .eq("id", resolved_provider_id)
                .limit(1).execute()
            )
            if doc_lookup and doc_lookup[0].get("user_id"):
                resolved_provider_id = doc_lookup[0]["user_id"]
                resolved_provider_type = "doctor"
        except Exception as d_err:
            logger.warning(f"Doctor profile lookup for booking failed: {d_err}")

        if not resolved_provider_type or resolved_provider_type == "physiotherapist":
            try:
                pt_lookup = _rows(
                    supabase.table("physiotherapists")
                    .select("id, user_id")
                    .eq("id", resolved_provider_id)
                    .limit(1).execute()
                )
                if pt_lookup and pt_lookup[0].get("user_id"):
                    resolved_provider_id = pt_lookup[0]["user_id"]
                    resolved_provider_type = "physiotherapist"
            except Exception as p_err:
                logger.warning(f"Physiotherapist profile lookup for booking failed: {p_err}")

    # Infer provider_type from DB when omitted on provider-backed service bookings
    # so server-side fee resolution is never bypassed to trust client total_price.
    _PROVIDER_SERVICE_TYPES = {
        ServiceType.PHYSIOTHERAPY,
        ServiceType.DOCTOR_APPOINTMENT,
        ServiceType.VIDEO_CONSULT,
        ServiceType.CONSULTATION,
        ServiceType.HOME_VISIT,
        ServiceType.NURSE_VISIT,
    }
    if supabase and resolved_provider_id and not resolved_provider_type and booking.service_type in _PROVIDER_SERVICE_TYPES:
        try:
            u_role_rows = _rows(
                supabase.table("users")
                .select("id, role")
                .eq("id", resolved_provider_id)
                .limit(1).execute()
            )
            if u_role_rows and u_role_rows[0].get("role"):
                inferred = str(u_role_rows[0]["role"]).lower()
                if inferred in PROVIDER_FEE_TABLE:
                    resolved_provider_type = inferred
        except Exception as u_err:
            logger.warning(f"User role lookup for booking fee inference failed: {u_err}")

        if not resolved_provider_type:
            for p_type, tbl in PROVIDER_FEE_TABLE.items():
                try:
                    t_rows = _rows(
                        supabase.table(tbl)
                        .select("id, user_id")
                        .or_(f"id.eq.{resolved_provider_id},user_id.eq.{resolved_provider_id}")
                        .limit(1).execute()
                    )
                    if t_rows:
                        if t_rows[0].get("user_id"):
                            resolved_provider_id = t_rows[0]["user_id"]
                        resolved_provider_type = p_type
                        break
                except Exception:
                    pass

    # The price is the provider's published rate, never the browser's claim.
    # Where no rate is published (organisations, which price through the
    # slot-allotment workflow) the caller's figure stands, exactly as before.
    resolved_price = _resolve_provider_fee(
        resolved_provider_id,
        resolved_provider_type,
        booking.consultation_mode,
        selected_tests=booking.selected_tests,
    )
    lab_priced = None
    if booking.service_type in LAB_SERVICE_TYPES:
        # Tests, scans and packages are priced here from records the browser
        # cannot touch. The page's total_price (once taken from the URL) is only
        # a cross-check: lower than ours means a stale or edited quote.
        try:
            lab_priced = _price_lab_selection(booking, allocation)
        except lab_pricing.LabPriceError as e:
            raise HTTPException(status_code=422, detail=str(e))
        server_total = lab_pricing.total(lab_priced)
        if booking.total_price is not None and float(booking.total_price) + 0.01 < server_total:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"The price for your selection is Rs {server_total:.2f}. "
                    "Please refresh and book again."
                ),
            )
        resolved_price = server_total
    elif resolved_price is None:
        if resolved_provider_id and (
            (resolved_provider_type or "").lower() in PROVIDER_FEE_TABLE
            or booking.service_type in _PROVIDER_SERVICE_TYPES
        ):
            raise HTTPException(
                status_code=422,
                detail="This provider has not published a fee for the selected visit mode.",
            )
        resolved_price = booking.total_price or 0
    elif booking.total_price is not None and float(booking.total_price) + 0.01 < resolved_price:
        # The client was quoting less than the provider charges. Confirming it
        # would commit the patient to a price the provider never agreed to, so
        # send them back to a fresh quote rather than silently charging either
        # party the wrong number. A client figure ABOVE the published rate is
        # simply a stale listing — the lower published rate is used and the
        # patient is never charged more than they were shown.
        raise HTTPException(
            status_code=409,
            detail=(
                f"This provider's fee is now Rs {resolved_price:.2f}. "
                "Please refresh and book again."
            ),
        )

    # Enforce service_radius_km for physiotherapy home visits when coords exist
    norm_consult_mode = _normalised_mode(booking.consultation_mode)
    if (
        supabase
        and norm_consult_mode == "home_visit"
        and (resolved_provider_type == "physiotherapist" or booking.service_type == ServiceType.PHYSIOTHERAPY)
        and resolved_provider_id
    ):
        try:
            pt_rows = _rows(
                supabase.table("physiotherapists")
                .select("user_id, base_lat, base_lng, current_lat, current_lng, service_radius_km")
                .or_(f"user_id.eq.{resolved_provider_id},id.eq.{resolved_provider_id}")
                .limit(1)
                .execute()
            )
            if pt_rows:
                pt_r = pt_rows[0]
                p_lat = pt_r.get("base_lat") if pt_r.get("base_lat") is not None else pt_r.get("current_lat")
                p_lng = pt_r.get("base_lng") if pt_r.get("base_lng") is not None else pt_r.get("current_lng")
                radius = float(pt_r.get("service_radius_km") or 15.0)
                c_lat, c_lng = booking.collection_lat, booking.collection_lng
                if (
                    p_lat is not None and p_lng is not None
                    and c_lat is not None and c_lng is not None
                    and not (c_lat == 0 and c_lng == 0)
                ):
                    dist_km = UniversalDispatchEngine.haversine_km(float(c_lat), float(c_lng), float(p_lat), float(p_lng))
                    if dist_km > radius:
                        raise HTTPException(
                            status_code=422,
                            detail=f"Your location is {dist_km:.1f} km away, outside this physiotherapist's {radius:.0f} km service radius.",
                        )
        except HTTPException:
            raise
        except Exception as rad_err:
            logger.warning(f"Physio service_radius_km check skipped: {rad_err}")

    # Delegate physiotherapy bookings through PhysioDispatchService so legacy
    # callers cannot bypass require_upfront_payment["therapy"], radius checks,
    # seat capacity, or payment-gated dispatch.
    if booking.service_type == ServiceType.PHYSIOTHERAPY:
        from app.services.payment_controls import PaymentControlsService, is_production_env
        from app.services.physio_dispatch import PhysioDispatchService, PhysioServiceError

        p_controls = PaymentControlsService.get_controls()
        payments_on = bool(p_controls.get("payments_enabled", True))
        bypass_on = (not is_production_env()) and bool(p_controls.get("testing_bypass_enabled", False))
        upfront_on = bool((p_controls.get("require_upfront_payment") or {}).get("therapy", False))
        cash_on = bool(p_controls.get("cash_on_visit_enabled", True))
        online_on = bool(p_controls.get("online_razorpay_enabled", True))

        if (booking.payment_method or "").strip().lower() == "merchant_upi_qr":
            delegated_pm = "merchant_upi_qr"
        elif (booking.payment_method or "").strip().lower() in ("online", "cash_on_visit", "test_bypass"):
            delegated_pm = (booking.payment_method or "").strip().lower()
        elif payments_on and upfront_on and not bypass_on:
            delegated_pm = "online"
        elif payments_on and not cash_on and (online_on or bool(p_controls.get("merchant_qr_enabled", False))):
            delegated_pm = "online"
        elif not payments_on and not is_production_env():
            delegated_pm = "test_bypass"
        else:
            delegated_pm = "cash_on_visit"

        if not resolved_provider_id and norm_consult_mode != "home_visit":
            raise HTTPException(status_code=422, detail="Please choose a physiotherapist for this booking.")

        b_date = slot_parts[1] if len(slot_parts) >= 2 else (booking.preferred_date or "")
        b_time = _to_24h(slot_parts[2]) or slot_parts[2]
        try:
            physio_res = await PhysioDispatchService.create_physio_booking(
                patient_id=current_user["sub"],
                mode=norm_consult_mode,
                booking_date=b_date,
                slot_time=b_time,
                provider_id=resolved_provider_id,
                service_ids=list(booking.selected_tests or []),
                patient_lat=booking.collection_lat,
                patient_lng=booking.collection_lng,
                patient_address=booking.collection_address or "",
                city=booking.city or "",
                district="",
                payment_method=delegated_pm,
                notes=booking.notes or "",
                quoted_total=booking.total_price,
            )
        except PhysioServiceError as pe:
            raise HTTPException(status_code=pe.status_code, detail=pe.message)

        return APIResponse(
            success=True,
            message=physio_res.get("message") or "Physiotherapy booking created.",
            data={
                **physio_res,
                "id": physio_res.get("booking_id"),
                "provider_id": resolved_provider_id,
                "provider_type": "physiotherapist",
                "service_type": "physiotherapy",
                "total_price": physio_res.get("total_amount"),
                "final_amount": physio_res.get("total_amount"),
            },
        )

    # Home-collection signal: the patient asked for home collection AND at
    # least one verified partner in this city can actually do it at home.
    # `walk_in_required` is the walk-in path's own marker — a booking routed
    # to a walk-in-only partner (even when the patient's `home` flag was set)
    # must be left completely alone; that is the existing org-review/allot-slot
    # workflow and none of the processing-centre machinery below applies to it.
    # Whether this is a home collection is decided by what the CHOSEN partner
    # can actually do, not by a flag the browser happened to send. The old gate
    # required `booking.home`, which the wizard only sets for package deep-links
    # and `?mode=home` — so a lab test booked from the plain test list was
    # written as booking_kind "legacy": no processing centre, no collection
    # date, no dispatch, invisible to both the roster pass and the scheduled
    # dispatch worker (both filter on booking_kind = 'home_collection'). The
    # patient still saw "confirmed" with a Track Phlebo button against a
    # booking nobody would ever service, and re-booked — which is how one
    # booking showed up twice on the dashboard.
    #
    # `walk_in_required` (no partner in this city collects at home) still wins,
    # and an explicitly chosen centre never reaches here at all — `allocation`
    # is only set on the partner-blind path where the patient picks no centre.
    is_home_collection = bool(
        booking.service_type == ServiceType.HOME_COLLECTION
        or (getattr(booking.service_type, "value", None) == "home_collection")
        or (
            allocation
            and not allocation["fulfilment"].get("walk_in_required")
            and allocation["fulfilment"].get("home_available")
        )
    )

    # Partner-blind diagnostic booking: patient selects date + time slot.
    # When a specific time is given, confirm immediately. When only a date is
    # chosen, the centre reviews and allots the time later.
    #
    # The gate used to be `not resolved_provider_id`, which the allocation a few
    # lines above always fills in — so it was never true and this whole branch
    # was dead. Every walk-in diagnostic and dental booking without a time was
    # written CONFIRMED against a 00:00–23:59 slot: the centre's pending-review
    # queue stayed empty, /allot-slot refused the booking because it was already
    # confirmed, and the patient held a "confirmed" appointment with no time on
    # it. What actually decides this is whether a time was picked.
    #
    # Home collection is excluded on purpose: there the phlebotomist is
    # dispatched to the patient inside the day's window, so there is no centre
    # slot to allot and the roster/dispatch machinery below owns the booking.
    needs_org_review = (
        is_diagnostic_review and not slot_has_time and not is_home_collection
    )

    # Scheduled doorstep collection runs 06:00–11:00 IST — the fasting window
    # the booking wizard offers and the phlebotomist roster is planned around.
    # Enforced here too, so no client can book a collector outside it.
    # On-demand / reorder dispatches are "now", not a scheduled slot.
    if (
        is_home_collection and slot_has_time
        and not booking.slot_id.startswith(("on_demand|", "reorder|"))
        and not (HOME_COLLECTION_WINDOW[0] <= slot_parts[2][:5] <= HOME_COLLECTION_WINDOW[1])
    ):
        raise HTTPException(
            status_code=422,
            detail="Home sample collection slots run from 6:00 AM to 11:00 AM. Please pick a time in that window.",
        )

    # A slot that has already gone by (or, for doorstep collection, is too
    # close for a collector to reach) can never be honoured. The wizard hides
    # these, but the server is the only place that can guarantee it — a page
    # left open overnight still submits yesterday's "today".
    if not booking.slot_id.startswith(("on_demand|", "reorder|")):
        _reject_past_slot(slot_start if slot_has_time else None,
                          booking.preferred_date, is_home_collection)

    if needs_org_review:
        booking_status = BookingStatus.PENDING_REVIEW.value
        booking_data = {
            "id": booking_id,
            "patient_id": current_user["sub"],
            "provider_id": resolved_provider_id,
            "provider_type": resolved_provider_type,
            "service_type": booking.service_type.value,
            "slot_id": f"{resolved_provider_id}|{booking.preferred_date}|pending",
            "slot_start": f"{booking.preferred_date}T00:00:00+05:30",
            "slot_end": f"{booking.preferred_date}T23:59:59+05:30",
            "preferred_date": booking.preferred_date,
            "status": booking_status,
            "notes": booking.notes or "",
            "selected_tests": booking.selected_tests or [],
            "total_price": resolved_price,
            "consultation_mode": _normalised_mode(booking.consultation_mode),
            "created_at": now,
        }
    else:
        # Standard booking: patient selects date + time slot → confirmed immediately
        booking_data = {
            "id": booking_id,
            "patient_id": current_user["sub"],
            "provider_id": resolved_provider_id,
            "provider_type": resolved_provider_type,
            "service_type": booking.service_type.value,
            "slot_id": booking.slot_id,
            "slot_start": slot_start,
            "slot_end": slot_end,
            "status": BookingStatus.CONFIRMED.value,
            "notes": booking.notes or "",
            "selected_tests": booking.selected_tests or [],
            "total_price": resolved_price,
            # The mode decides the price (_resolve_provider_fee reads
            # home_visit_fee vs consultation_fee) and decides whether a
            # dispatch is raised, but it was never written to the row — so
            # afterwards nothing could tell a home visit from a clinic visit:
            # not the patient dashboard looking for a visit to track, not the
            # provider's day list, not a billing query asking why this booking
            # cost Rs 800.
            "consultation_mode": _normalised_mode(booking.consultation_mode),
            "created_at": now,
        }

    if booking.branch_name and "[Branch:" not in (booking_data.get("notes") or ""):
        b_note = f"[Branch: {booking.branch_name}{f', {booking.branch_address}' if booking.branch_address else ''}]"
        booking_data["notes"] = f"{b_note} {booking_data.get('notes') or ''}".strip()

    if is_home_collection:
        booking_data["booking_kind"] = "home_collection"
        booking_data["collection_city"] = booking.city
        # roster.run_roster_pass filters unassigned bookings on this DATE
        # column (advance rostering runs the evening before). Without it,
        # every scheduled home-collection booking is invisible to the roster
        # pass and silently never gets a phlebotomist assigned.
        slot_start_str = booking_data.get("slot_start") or ""
        if len(slot_start_str) >= 10:
            booking_data["collection_date"] = slot_start_str[:10]
        # District-level centre resolution (see processing_center.resolve_center).
        # Column added by database/processing_center_area_districts.sql.
        booking_data["collection_district"] = booking.district or ""
        # Precise collection location for phlebotomist dispatch (lat/lng).
        # When booking is for a family member, resolve their address below.
        if booking.collection_lat is not None and booking.collection_lat != 0:
            booking_data["collection_lat"] = booking.collection_lat
        if booking.collection_lng is not None and booking.collection_lng != 0:
            booking_data["collection_lng"] = booking.collection_lng
        if booking.collection_address and "Collection address:" not in (booking_data.get("notes") or ""):
            booking_data["notes"] = ((booking_data.get("notes") or "").strip() + f"\nCollection address: {booking.collection_address}").strip()
        # When booking for a specific family member, resolve their address for dispatch
        if booking.family_member_id:
            try:
                fm = _rows(
                    supabase.table("family_members")
                    .select("address, city, district, state, pincode, lat, lng")
                    .eq("id", booking.family_member_id).limit(1).execute()
                )
                if fm and fm[0]:
                    fm_row = fm[0]
                    # Only override with family member's address if they have one
                    if fm_row.get("lat") is not None and fm_row.get("lng") is not None and fm_row["lat"] != 0 and fm_row["lng"] != 0:
                        booking_data["collection_lat"] = fm_row["lat"]
                        booking_data["collection_lng"] = fm_row["lng"]
                    if fm_row.get("city"):
                        booking_data["collection_city"] = fm_row["city"]
                    if fm_row.get("district"):
                        booking_data["collection_district"] = fm_row["district"]
                    # Append family member's address to booking notes for dispatch
                    if fm_row.get("address"):
                        addr_note = f"Collection address: {fm_row['address']}"
                        booking_data["notes"] = (booking.notes or "") + f"\n{addr_note}"
            except Exception as e:
                logger.warning(f"Failed to resolve family member address: {e}")

        # Pre-insert Geocoding Guarantee:
        # If collection_lat / collection_lng are missing or 0, geocode immediately
        if (
            booking_data.get("collection_lat") is None
            or booking_data.get("collection_lng") is None
            or (booking_data.get("collection_lat") == 0 and booking_data.get("collection_lng") == 0)
        ):
            patient_addr = (
                booking.collection_address
                or (booking_data.get("notes", "").split("Collection address:")[-1].strip() if "Collection address:" in (booking_data.get("notes") or "") else "")
                or booking.district
                or booking.city
                or ""
            )
            city = booking.city or booking_data.get("collection_city") or ""
            if not city and supabase:
                try:
                    u_row = _rows(supabase.table("users").select("city").eq("id", current_user["sub"]).limit(1).execute())
                    if u_row:
                        city = u_row[0].get("city") or ""
                except Exception:
                    pass
            if patient_addr or city:
                from app.services.geocoding import geocode_address
                try:
                    glat, glng = geocode_address(address=patient_addr or city, city=city)
                    if glat and glng:
                        booking_data["collection_lat"] = glat
                        booking_data["collection_lng"] = glng
                        logger.info(f"Pre-insert geocoded collection coordinates for booking: ({glat}, {glng})")
                except Exception as e:
                    logger.warning(f"Pre-insert geocoding failed: {e}")
    elif booking_data.get("consultation_mode") == "home_visit" or booking.collection_address:
        if booking.collection_lat is not None and booking.collection_lat != 0:
            booking_data["collection_lat"] = booking.collection_lat
        if booking.collection_lng is not None and booking.collection_lng != 0:
            booking_data["collection_lng"] = booking.collection_lng
        if booking.collection_address and "Home Visit Address:" not in (booking_data.get("notes") or "") and "Collection address:" not in (booking_data.get("notes") or ""):
            booking_data["notes"] = ((booking_data.get("notes") or "").strip() + f"\nHome Visit Address: {booking.collection_address}").strip()

    if supabase:
        # Same patient, same slot, still live → this is a re-submit, not a
        # second appointment. The 23505 handler below has always claimed to
        # cover this, but no unique index existed to raise one, so a patient
        # whose first confirm failed (an expired token, a dropped connection,
        # an impatient second tap) ended up with two live bookings for one
        # visit. Return the booking they already hold instead of making
        # another. database/task14_registration_integrity.sql adds the index
        # that makes this race-proof; this check makes it true today.
        try:
            duplicate = _rows(
                supabase.table("bookings")
                .select("*")
                .eq("patient_id", current_user["sub"])
                .eq("slot_id", booking.slot_id)
                # Same minute, different service (an on-demand nurse and an
                # on-demand collector share a slot_id) is two real bookings.
                .eq("service_type", booking.service_type.value)
                .not_.in_("status", ["cancelled", "slot_rejected", "completed"])
                .limit(1)
                .execute()
            )
            if duplicate:
                logger.info(
                    f"Duplicate booking suppressed for patient "
                    f"{current_user['sub']} on slot {booking.slot_id}; "
                    f"returning existing booking {duplicate[0]['id']}"
                )
                return APIResponse(
                    success=True,
                    message="You already have this booking — showing your existing appointment.",
                    data=_strip_centre_identity(duplicate[0]),
                )
        except Exception as dup_err:
            logger.warning(f"Duplicate-booking check failed: {dup_err}")

        # A doctor/physiotherapist/dietitian slot enforces max_patients_per_slot
        # (default 1). The slot picker hides taken slots, but two patients
        # submitting together (or a stale page) both reached the insert.
        if (
            resolved_provider_type in ("doctor", "physiotherapist", "dietitian")
            and slot_has_time
            and not needs_org_review
            and booking_data.get("slot_start")
        ):
            clash_ids = {resolved_provider_id}
            role_tbl = {"doctor": "doctors", "physiotherapist": "physiotherapists", "dietitian": "dietitians"}[resolved_provider_type]
            try:
                p_row = _rows(
                    supabase.table(role_tbl).select("id, user_id")
                    .or_(f"user_id.eq.{resolved_provider_id},id.eq.{resolved_provider_id}")
                    .limit(1).execute()
                )
                if p_row:
                    if p_row[0].get("id"):
                        clash_ids.add(p_row[0]["id"])
                    if p_row[0].get("user_id"):
                        clash_ids.add(p_row[0]["user_id"])

                max_capacity = 1
                cand_start_min = None
                cand_end_min = None
                cand_date_ist = None
                try:
                    slot_dt_obj = datetime.fromisoformat(booking_data["slot_start"].replace("Z", "+00:00"))
                    if slot_dt_obj.tzinfo is None:
                        slot_dt_obj = slot_dt_obj.replace(tzinfo=_IST)
                    slot_ist = slot_dt_obj.astimezone(_IST)
                    cand_date_ist = slot_ist.date().isoformat()
                    cand_start_min = slot_ist.hour * 60 + slot_ist.minute
                    cand_dur = 30
                    if booking_data.get("slot_end"):
                        end_dt_obj = datetime.fromisoformat(booking_data["slot_end"].replace("Z", "+00:00"))
                        if end_dt_obj.tzinfo is None:
                            end_dt_obj = end_dt_obj.replace(tzinfo=_IST)
                        end_ist = end_dt_obj.astimezone(_IST)
                        cand_dur = max(10, int((end_ist - slot_ist).total_seconds() // 60))
                    cand_end_min = cand_start_min + cand_dur
                    db_day = (slot_ist.weekday() + 1) % 7
                    slot_hhmm_val = slot_ist.strftime("%H:%M")
                    av_rows = _rows(
                        supabase.table("doctor_availability")
                        .select("start_time, end_time, max_patients_per_slot, consultation_mode, day_of_week, is_active")
                        .in_("doctor_id", [i for i in clash_ids if i])
                        .eq("day_of_week", db_day)
                        .eq("is_active", True)
                        .execute()
                    )
                    for av in av_rows:
                        st_s = str(av.get("start_time") or "")[:5]
                        en_s = str(av.get("end_time") or "")[:5]
                        if st_s and en_s and st_s <= slot_hhmm_val < en_s:
                            max_capacity = max(max_capacity, int(av.get("max_patients_per_slot") or 1))
                except Exception:
                    pass

                taken_rows = _rows(
                    supabase.table("bookings").select("id, slot_start, slot_end, slot_seat_index")
                    .in_("provider_id", [i for i in clash_ids if i])
                    .not_.in_("status", ["cancelled", "slot_rejected", "expired", "no_show"])
                    .execute()
                )
                overlapping_rows = []
                for tr in taken_rows:
                    ts_raw = tr.get("slot_start")
                    if not ts_raw:
                        continue
                    if cand_start_min is None or cand_date_ist is None:
                        if ts_raw == booking_data["slot_start"]:
                            overlapping_rows.append(tr)
                        continue
                    try:
                        t_dt = datetime.fromisoformat(str(ts_raw).replace("Z", "+00:00"))
                        if t_dt.tzinfo is None:
                            t_dt = t_dt.replace(tzinfo=_IST)
                        t_ist = t_dt.astimezone(_IST)
                        if t_ist.date().isoformat() != cand_date_ist:
                            continue
                        t_start_min = t_ist.hour * 60 + t_ist.minute
                        t_dur = 30
                        if tr.get("slot_end"):
                            te_dt = datetime.fromisoformat(str(tr["slot_end"]).replace("Z", "+00:00"))
                            if te_dt.tzinfo is None:
                                te_dt = te_dt.replace(tzinfo=_IST)
                            t_dur = max(10, int((te_dt.astimezone(_IST) - t_ist).total_seconds() // 60))
                        t_end_min = t_start_min + t_dur
                        if cand_start_min < t_end_min and t_start_min < cand_end_min:
                            overlapping_rows.append(tr)
                    except Exception:
                        if ts_raw == booking_data["slot_start"]:
                            overlapping_rows.append(tr)

                if len(overlapping_rows) >= max_capacity:
                    raise HTTPException(
                        status_code=409,
                        detail="This slot was just booked by another patient. Please pick another time.",
                    )
                if resolved_provider_type == "physiotherapist" and max_capacity > 1:
                    used_seats = {int(r.get("slot_seat_index") or 1) for r in overlapping_rows}
                    for seat_num in range(1, max_capacity + 1):
                        if seat_num not in used_seats:
                            booking_data["slot_seat_index"] = seat_num
                            break
            except HTTPException:
                raise
            except Exception as clash_err:
                logger.warning(f"{resolved_provider_type} slot clash check failed: {clash_err}")

        # Capacity check for home collection: a slot in a city is full once it
        # holds as many live bookings as there are collectors available there.
        if is_home_collection and slot_has_time:
            try:
                col_city = booking.city or booking_data.get("collection_city") or ""
                col_date = booking_data.get("collection_date") or (slot_parts[1] if len(slot_parts) >= 2 else "")
                req_time = slot_parts[2][:5] if len(slot_parts) >= 3 else ""
                if col_city and col_date and req_time and ":" in req_time:
                    taken = _home_slot_counts(col_city, col_date).get(req_time, 0)
                    if taken >= _home_slot_capacity(col_city, col_date):
                        raise HTTPException(
                            status_code=409,
                            detail=f"The {req_time} home collection time slot in {col_city} is fully booked. Please select an alternate time slot."
                        )
            except HTTPException:
                raise
            except Exception as conflict_err:
                logger.warning(f"Area conflict check failed: {conflict_err}")

        if lab_priced is not None:
            # Server-written, so payment bills this rather than any client figure.
            booking_data["final_amount"] = resolved_price

        # Apply Platform Admin payment controls cleanly across doctor, video,
        # lab, home collection, dental, dietitian, and pharmacy bookings.
        # Legacy callers that omit payment_method retain existing defaults
        # unless require_upfront_payment[service_key] is ON and bypass is OFF.
        from app.services.payment_controls import PaymentControlsService, is_production_env

        req_pm = (booking.payment_method or "").strip().lower()
        if req_pm and req_pm not in ("online", "cash_on_visit", "test_bypass", "merchant_upi_qr"):
            raise HTTPException(
                status_code=400,
                detail="Invalid payment_method. Use online, merchant_upi_qr, cash_on_visit, or test_bypass.",
            )
        if req_pm == "test_bypass" and is_production_env():
            raise HTTPException(
                status_code=403,
                detail="Test payment bypass is permanently disabled in production.",
            )

        p_controls = PaymentControlsService.get_controls()
        payments_on = bool(p_controls.get("payments_enabled", True))
        bypass_on = (not is_production_env()) and bool(p_controls.get("testing_bypass_enabled", False))
        svc_val = (booking.service_type.value or "").lower()
        if svc_val in ("lab_test", "home_collection", "health_package", "diagnostics", "ecg", "xray"):
            upfront_key = "lab_test"
        elif svc_val == "pharmacy":
            upfront_key = "pharmacy"
        elif svc_val == "nurse_visit":
            upfront_key = "nurse_visit"
        elif svc_val == "physiotherapy":
            upfront_key = "therapy"
        else:
            upfront_key = "consultation"
        upfront_required = bool((p_controls.get("require_upfront_payment") or {}).get(upfront_key, False))
        online_any_on = bool(
            p_controls.get("online_razorpay_enabled", True)
            or p_controls.get("cashfree_enabled", False)
            or p_controls.get("phonepe_enabled", False)
        )
        merchant_qr_on = bool(p_controls.get("merchant_qr_enabled", False))
        cash_on = bool(p_controls.get("cash_on_visit_enabled", True))

        if not payments_on:
            if req_pm:
                booking_data["payment_method"] = "waived"
                booking_data["payment_status"] = "waived"
        elif req_pm == "merchant_upi_qr":
            if not merchant_qr_on:
                raise HTTPException(
                    status_code=409,
                    detail="Merchant UPI QR payment is currently disabled by Platform Admin.",
                )
            booking_data["payment_method"] = "merchant_upi_qr"
            booking_data["payment_status"] = "pending"
            if resolved_price > 0:
                booking_data["status"] = "pending_payment"
        elif req_pm == "online":
            if not (online_any_on or merchant_qr_on):
                raise HTTPException(
                    status_code=409,
                    detail="Online payment is currently disabled by Platform Admin.",
                )
            booking_data["payment_method"] = "online"
            booking_data["payment_status"] = "pending"
            if resolved_price > 0:
                booking_data["status"] = "pending_payment"
        elif req_pm == "test_bypass":
            if not bypass_on:
                raise HTTPException(
                    status_code=403,
                    detail="Test payment bypass is disabled by Platform Admin.",
                )
            booking_data["payment_method"] = "test_bypass"
            booking_data["payment_status"] = "test_bypass"
        elif req_pm == "cash_on_visit":
            if not cash_on:
                raise HTTPException(
                    status_code=400,
                    detail="Pay After Visit (Cash/UPI) is currently disabled by Platform Admin.",
                )
            if upfront_required and not bypass_on:
                raise HTTPException(
                    status_code=400,
                    detail=f"Upfront payment is required for {upfront_key.replace('_', ' ')} bookings.",
                )
            booking_data["payment_method"] = "cash_on_visit"
            booking_data["payment_status"] = "pay_on_visit"
        elif upfront_required and not bypass_on and resolved_price > 0:
            booking_data["payment_status"] = "pending"
            booking_data["status"] = "pending_payment"

        try:
            try:
                supabase.table("bookings").insert(booking_data).execute()
            except Exception as ins_err:
                # database/task18_server_priced_bookings.sql not applied yet:
                # book without the column rather than fail the patient.
                if "final_amount" in booking_data and "final_amount" in str(ins_err):
                    logger.warning("bookings.final_amount missing; run task18 migration")
                    booking_data.pop("final_amount")
                    supabase.table("bookings").insert(booking_data).execute()
                else:
                    raise
            if is_home_collection and booking_data.get("status") != "pending_payment":
                # Processing-centre assignment and sample creation must never
                # break checkout. The booking row above is already committed;
                # anything below is best-effort and fully logged, never raised.
                try:
                    _provision_home_collection(
                        booking_id,
                        current_user["sub"],
                        current_user.get("full_name") or current_user.get("name") or "",
                        booking.selected_tests or [],
                        family_member_id=booking.family_member_id,
                    )
                    # ── Create dispatch request for phlebotomist ──────
                    # When a home collection booking is confirmed, immediately
                    # create a dispatch so the phlebotomist gets notified.
                    # Errors are logged but never break the booking.
                    # Bound before the try so the except-block retry queuing
                    # below (which reads these) can never hit an unbound-
                    # variable error if an earlier line in the try raises.
                    patient_lat = None
                    patient_lng = None
                    patient_address = ""
                    pc_id: Optional[str] = None
                    is_immediate = False
                    try:
                        patient_lat = booking_data.get("collection_lat") or booking.collection_lat
                        patient_lng = booking_data.get("collection_lng") or booking.collection_lng
                        patient_address = (
                            booking_data.get("notes", "").split("Collection address:")[-1].strip()
                            if "Collection address:" in (booking_data.get("notes") or "")
                            else (booking.collection_address or booking.city or "")
                        )

                        # If no collection lat/lng, geocode the patient's address
                        # via GeocodingService (Google -> Geoapify -> error).
                        # Never silently defaults to any city's coordinates —
                        # on failure, patient_lat/patient_lng stay unset and the
                        # "no lat/lng" branch below leaves the booking confirmed
                        # for manual/walk-in assignment instead of dispatching
                        # to the wrong location.
                        if not patient_lat or not patient_lng:
                            try:
                                city = booking.city or ""
                                if not city:
                                    user_row = _rows(
                                        supabase.table("users").select("city")
                                        .eq("id", current_user["sub"]).limit(1).execute()
                                    )
                                    if user_row:
                                        city = (user_row[0].get("city") or "")

                                from app.services.geocoding import geocode_address, GeocodingError
                                try:
                                    geo_address = patient_address or booking.district or city
                                    patient_lat, patient_lng = geocode_address(
                                        address=geo_address,
                                        city=city,
                                    )
                                    logger.info(
                                        f"Geocoded booking {booking_id} address "
                                        f"({geo_address!r}, city={city!r}) to "
                                        f"({patient_lat}, {patient_lng})"
                                    )
                                except GeocodingError as geo_err:
                                    logger.warning(
                                        f"Geocoding failed for booking {booking_id} "
                                        f"(address={patient_address!r}, city={city!r}): {geo_err}"
                                    )
                            except Exception as lookup_err:
                                logger.warning(f"City coordinate lookup failed: {lookup_err}")

                        if patient_lat and patient_lng:
                            try:
                                supabase.table("bookings").update({
                                    "collection_lat": float(patient_lat),
                                    "collection_lng": float(patient_lng),
                                }).eq("id", booking_id).execute()
                            except Exception as upd_err:
                                logger.warning(f"Failed to update booking coordinates: {upd_err}")

                            # Resolve processing_center_id from the booking row
                            # (set by _provision_home_collection → assign_booking above)
                            pc_id: Optional[str] = None
                            try:
                                pc_row = _rows(
                                    supabase.table("bookings")
                                    .select("processing_center_id")
                                    .eq("id", booking_id).limit(1).execute()
                                )
                                if pc_row and pc_row[0].get("processing_center_id"):
                                    pc_id = pc_row[0]["processing_center_id"]
                                    logger.info(
                                        f"Dispatch for booking {booking_id}: "
                                        f"bound to processing_center {pc_id}"
                                    )
                            except Exception as pc_err:
                                logger.warning(
                                    f"Could not resolve processing_center_id for "
                                    f"booking {booking_id}: {pc_err}"
                                )

                            # Only spawn a LIVE dispatch immediately if this is an on-demand/reorder booking,
                            # or the picked slot is already close enough that waiting for the next
                            # trigger_dispatch_for_upcoming_bookings poll tick (every 10 min) would leave
                            # the phlebotomist with too little lead time — same lookahead window that
                            # task uses, so a booking never falls into the gap between the two paths.
                            slot_id_str = booking.slot_id or ""
                            is_immediate = slot_id_str.startswith("on_demand|") or slot_id_str.startswith("reorder|")
                            if not is_immediate:
                                try:
                                    is_immediate = _slot_needs_immediate_dispatch(slot_start_str)
                                except Exception as slot_parse_err:
                                    logger.warning(
                                        f"Could not parse slot_start {slot_start_str!r} for booking "
                                        f"{booking_id} to check near-term dispatch: {slot_parse_err}"
                                    )

                            if is_immediate:
                                await UniversalDispatchEngine.create_dispatch(
                                    patient_id=current_user["sub"],
                                    patient_lat=float(patient_lat),
                                    patient_lng=float(patient_lng),
                                    patient_address=patient_address or "",
                                    provider_type="phlebotomist",
                                    service_subtype="home_collection",
                                    booking_id=booking_id,
                                    notes=f"Home collection: {', '.join((booking.selected_tests or [])[:3])}",
                                    priority="normal",
                                    processing_center_id=pc_id,
                                )
                            else:
                                logger.info(
                                    f"Booking {booking_id} is scheduled for future slot {slot_id_str}. "
                                    f"Creating advance dispatch request and notifying phlebotomist."
                                )
                                try:
                                    scheduled_date = booking_data.get("collection_date") or (slot_parts[1] if len(slot_parts) >= 2 else datetime.now(_IST).strftime("%Y-%m-%d"))
                                    col_slot_time = slot_parts[2] if len(slot_parts) >= 3 and ":" in slot_parts[2] else (slot_start_str.split("T")[1][:5] if "T" in slot_start_str else "07:00")

                                    # Full-time first, nearest, least loaded, not on
                                    # leave and not already booked at this slot time.
                                    # The old inline pick took the first full-time row
                                    # regardless of distance or clashes, fell back to
                                    # collectors on leave, and with nobody wrote a
                                    # collector-less row that stopped the same-day
                                    # trigger from ever offering the job.
                                    from app.services.roster import pick_advance_collector
                                    chosen_phlebo = pick_advance_collector(
                                        {
                                            "collection_lat": float(patient_lat),
                                            "collection_lng": float(patient_lng),
                                            "processing_center_id": pc_id,
                                            "slot_id": booking.slot_id,
                                            "slot_start": slot_start_str,
                                        },
                                        scheduled_date,
                                        city=booking.city or booking_data.get("collection_city"),
                                    )
                                    assigned_phlebo_id = chosen_phlebo["user_id"] if chosen_phlebo else None
                                    adv_req_id = str(uuid.uuid4())
                                    if assigned_phlebo_id:
                                        adv_otp = str(secrets.randbelow(900000) + 100000)
                                        adv_otp_hash = _hash_otp(adv_otp)
                                        supabase.table("dispatch_requests").insert({
                                            "id": adv_req_id,
                                            "booking_id": booking_id,
                                            "patient_id": current_user["sub"],
                                            "provider_type": "phlebotomist",
                                            "service_subtype": "home_collection",
                                            "assigned_provider_id": assigned_phlebo_id,
                                            "assignment_mode": "advance",
                                            "scheduled_for": scheduled_date,
                                            "status": "provider_accepted",
                                            "priority": getattr(booking, "priority", None) or "normal",
                                            "patient_address": patient_address or booking.collection_address or booking.city or "",
                                            "patient_lat": float(patient_lat),
                                            "patient_lng": float(patient_lng),
                                            "notes": f"Advance collection ({col_slot_time}): {', '.join((booking.selected_tests or [])[:3])}",
                                            "verification_otp": adv_otp_hash,
                                            "patient_otp": adv_otp,
                                            "otp_generated_at": now,
                                            "otp_verified": False,
                                            "otp_attempts": 0,
                                        }).execute()
                                        logger.info(f"Created advance dispatch {adv_req_id} with OTP for booking {booking_id} assigned to phlebo {assigned_phlebo_id}")
                                    else:
                                        logger.info(
                                            f"No collector free for booking {booking_id} at {scheduled_date} {col_slot_time}; "
                                            "left for the roster pass / same-day live offer."
                                        )

                                    if assigned_phlebo_id:
                                        # Update booking row to point to assigned phlebotomist
                                        try:
                                            supabase.table("bookings").update({
                                                "provider_id": assigned_phlebo_id,
                                                "provider_type": "phlebotomist",
                                            }).eq("id", booking_id).execute()
                                        except Exception as b_upd_err:
                                            logger.warning(f"Failed to update booking provider_id: {b_upd_err}")

                                        # Multi-channel notification to phlebotomist
                                        from app.services.notification_engine import NotificationEngine
                                        await NotificationEngine.send_multi(
                                            user_id=assigned_phlebo_id,
                                            channels=["in_app", "push"],
                                            title="Advance Home Collection Scheduled",
                                            body=(
                                                f"Doorstep collection scheduled for {scheduled_date} at {col_slot_time} "
                                                f"({booking.city or 'your area'}). Tests: {', '.join((booking.selected_tests or [])[:3])}"
                                            ),
                                            data={
                                                "booking_id": booking_id,
                                                "dispatch_id": adv_req_id,
                                                "scheduled_date": scheduled_date,
                                                "slot_time": col_slot_time,
                                                "address": patient_address or "",
                                            },
                                        )

                                        # Notification to patient
                                        phlebo_user = _rows(supabase.table("users").select("full_name").eq("id", assigned_phlebo_id).limit(1).execute())
                                        phlebo_name = phlebo_user[0].get("full_name") if phlebo_user else "CallMedex Phlebotomist"
                                        await NotificationEngine.send_multi(
                                            user_id=current_user["sub"],
                                            channels=["in_app"],
                                            title="Phlebotomist Assigned",
                                            body=f"{phlebo_name} has been assigned for your home collection on {scheduled_date} at {col_slot_time}.",
                                            data={"booking_id": booking_id, "phlebotomist_id": assigned_phlebo_id}
                                        )
                                except Exception as adv_dispatch_err:
                                    logger.warning(f"Advance dispatch setup failed: {adv_dispatch_err}")
                        else:
                            # No lat/lng at all — dispatch cannot be created, but
                            # the booking itself is confirmed. The phlebotomist
                            # will need to be assigned manually or the patient
                            # will use the walk-in option instead.
                            logger.warning(
                                f"Booking {booking_id} confirmed but no coordinates "
                                f"available for dispatch. Patient may need to walk in."
                            )
                    except Exception as dispatch_err:
                        logger.warning(
                            f"Dispatch creation failed for booking {booking_id}, "
                            f"booking still created: {dispatch_err}. "
                            f"Queuing background retry."
                        )
                        # P1.2: Retry dispatch creation with backoff instead of
                        # silently dropping it — the booking stays CONFIRMED and
                        # an ops alert fires only if all retries are exhausted.
                        try:
                            if patient_lat and patient_lng and is_immediate:
                                from app.workers.tasks.dispatch_retry import retry_dispatch_creation
                                retry_dispatch_creation.delay(
                                    booking_id=booking_id,
                                    patient_id=current_user["sub"],
                                    patient_lat=float(patient_lat),
                                    patient_lng=float(patient_lng),
                                    patient_address=patient_address or "",
                                    provider_type="phlebotomist",
                                    service_subtype="home_collection",
                                    notes=f"Home collection: {', '.join((booking.selected_tests or [])[:3])}",
                                    processing_center_id=pc_id,
                                )
                            else:
                                logger.warning(
                                    f"Booking {booking_id}: no coordinates available, "
                                    f"cannot queue dispatch retry either."
                                )
                        except Exception as queue_err:
                            logger.error(
                                f"Failed to queue dispatch retry for booking "
                                f"{booking_id}: {queue_err}"
                            )
                except Exception as e:
                    logger.warning(
                        f"Home-collection processing-centre assignment failed "
                        f"for booking {booking_id}, booking still created: {e}"
                    )
        except Exception as e:
            error_msg = str(e).lower()
            if "23505" in error_msg or "duplicate key" in error_msg:
                raise HTTPException(status_code=409, detail="This slot has just been booked. Please choose a different time.")
            logger.error(f"Supabase insert failed: {e}")
            raise HTTPException(status_code=500, detail="Database insertion failed")
    else:
        raise HTTPException(status_code=503, detail="Database connection unavailable")

    # Home visit booked against a provider the patient chose by name
    # (physiotherapist, dietitian, doctor, nurse). Use normalized consultation_mode
    # and forward resolved slot_date / slot_time / slot_start so future visits get
    # assignment_mode="advance" rather than a 10-min immediate expiry.
    if (
        booking_data.get("consultation_mode") == "home_visit"
        and resolved_provider_id
        and booking_data.get("status") != "pending_payment"
    ):
        _resolved_slot_date = slot_date_ist(booking_data) or booking.preferred_date or None
        _resolved_slot_time = slot_hhmm_ist(booking_data) if slot_has_time else None
        booking_data["dispatch"] = await _dispatch_home_visit(
            booking=booking,
            booking_id=booking_id,
            patient_id=current_user["sub"],
            provider_user_id=resolved_provider_id,
            slot_date=_resolved_slot_date,
            slot_time=_resolved_slot_time,
            slot_start=booking_data.get("slot_start") if slot_has_time else None,
        )

    # Walk-in lab booking: the patient must now learn where to go. Reveal the
    # allocated centre's name/address only here, on the CONFIRMED booking —
    # never during test/centre selection. Home-collection bookings need no
    # such reveal; a phlebotomist is dispatched to the patient instead.
    if allocation and allocation["fulfilment"].get("walk_in_required"):
        centre = _reveal_walkin_centre(allocation["provider_user_id"])
        if centre:
            booking_data["allocated_centre"] = centre

    status_msg = (
        "Booking confirmed — your time slot has been booked."
        if slot_has_time
        else "Booking submitted for review. The diagnostic centre will allot your time slot."
        if needs_org_review
        else "Booking confirmed"
    )

    # A booking parked in the org's review queue is still a booking someone has
    # to act on. The gate used to be CONFIRMED-only, so a patient who booked a
    # root canal or a diagnostic without picking a time landed in the centre's
    # pending-review queue and NOBODY was told — no email, no in-app row, no
    # push. The centre found out whenever they next happened to open the tab.
    _booking_status = booking_data.get("status")
    _is_confirmed = _booking_status == BookingStatus.CONFIRMED.value
    _awaiting_review = _booking_status == BookingStatus.PENDING_REVIEW.value

    if supabase and (_is_confirmed or _awaiting_review):
        try:
            patient_row = _rows(
                supabase.table("users").select("full_name, mobile, email")
                .eq("id", current_user["sub"]).limit(1).execute()
            )
            p_name = (patient_row[0].get("full_name") if patient_row else None) or current_user.get("name") or "Patient"
            p_email = (patient_row[0].get("email") if patient_row else None) or current_user.get("email")

            # 1. SMS Notification to Patient — only once it is actually
            # confirmed. A booking still awaiting slot allotment must not be
            # announced to the patient as confirmed.
            if _is_confirmed and patient_row and patient_row[0].get("mobile"):
                try:
                    from app.workers.tasks.notifications import send_booking_confirmation
                    send_booking_confirmation.delay(
                        booking_id=booking_id,
                        patient_mobile=patient_row[0]["mobile"],
                        patient_name=p_name,
                        slot_time=booking_data.get("slot_start", ""),
                        service_type=booking_data.get("service_type", ""),
                    )
                except Exception as sms_err:
                    logger.warning(f"SMS enqueue failed for {booking_id}: {sms_err}")

            # 2. Email Confirmation to Patient (confirmed bookings only)
            if _is_confirmed and p_email:
                try:
                    EmailService.send_booking_alert_email(
                        to_email=p_email,
                        recipient_role="patient",
                        recipient_name=p_name,
                        booking_details={
                            "booking_id": booking_id,
                            "service_type": booking_data.get("service_type", ""),
                            "slot_time": booking_data.get("slot_start", ""),
                            "amount": booking_data.get("total_price") or booking_data.get("final_amount") or 0,
                        }
                    )
                except Exception as p_mail_err:
                    logger.warning(f"Patient booking confirmation email failed for {booking_id}: {p_mail_err}")

            # 2b. In-app + push to the patient. Email and SMS were the only
            # confirmations, so the notification bell on the patient dashboard
            # — which reads the in_app channel — stayed empty after a booking,
            # and nothing reached the phone at all.
            if _is_confirmed:
                try:
                    from app.services.notification_engine import NotificationEngine
                    from app.services.push import CHANNEL_APPOINTMENTS

                    _slot = booking_data.get("slot_start", "")
                    _svc = (booking_data.get("service_type") or "your appointment").replace("_", " ")
                    await NotificationEngine.send_multi(
                        user_id=current_user["sub"],
                        channels=["in_app", "push"],
                        title="Booking confirmed",
                        body=(
                            f"{_svc.capitalize()} is confirmed"
                            + (f" for {_slot[:16].replace('T', ' ')}." if _slot else ".")
                            + (
                                " We are finding a collector near you."
                                if is_home_collection else ""
                            )
                        ),
                        data={
                            "booking_id": booking_id,
                            "type": "booking_confirmed",
                            "service_type": booking_data.get("service_type", ""),
                            "action_url": (
                                f"/consultation/{resolved_provider_id or booking.provider_id}?booking_id={booking_id}"
                                if booking_data.get("service_type") == "video_consult"
                                else "/dashboard/patient"
                            ),
                            "channel_id": CHANNEL_APPOINTMENTS,
                        },
                    )
                except Exception as p_note_err:
                    logger.warning(
                        f"Patient booking notification failed for {booking_id}: {p_note_err}"
                    )

            # 3. Alert the Assigned Healthcare Provider (Doctor/Nurse/Dietitian/Physio)
            target_prov_id = resolved_provider_id or booking.provider_id
            if target_prov_id:
                try:
                    prov_row = _rows(
                        supabase.table("users").select("id, full_name, email, role")
                        .eq("id", target_prov_id).limit(1).execute()
                    )
                    if not prov_row:
                        # For diagnostics the allocation above rewrote
                        # provider_id to organizations.id, which is NOT a
                        # users.id — so this lookup found nothing and the
                        # centre was never told a booking had landed. Resolve
                        # back through the organization to its login user.
                        org_user = _rows(
                            supabase.table("organizations").select("user_id")
                            .eq("id", target_prov_id).limit(1).execute()
                        )
                        if org_user and org_user[0].get("user_id"):
                            prov_row = _rows(
                                supabase.table("users").select("id, full_name, email, role")
                                .eq("id", org_user[0]["user_id"]).limit(1).execute()
                            )
                    if not prov_row:
                        # Check doctors and physiotherapists tables
                        for _tbl in ("doctors", "physiotherapists"):
                            p_user = _rows(
                                supabase.table(_tbl).select("user_id")
                                .eq("id", target_prov_id).limit(1).execute()
                            )
                            if p_user and p_user[0].get("user_id"):
                                prov_row = _rows(
                                    supabase.table("users").select("id, full_name, email, role")
                                    .eq("id", p_user[0]["user_id"]).limit(1).execute()
                                )
                                break
                    _prov_role_val = (
                        (prov_row[0].get("role") if prov_row else None)
                        or resolved_provider_type
                        or ("physiotherapist" if booking_data.get("service_type") == "physiotherapy" else "doctor")
                    ).lower()
                    _is_physio = (
                        _prov_role_val == "physiotherapist"
                        or booking_data.get("service_type") == "physiotherapy"
                    )
                    _svc_type = booking_data.get("service_type", "")
                    _cmode = booking_data.get("consultation_mode", "in_person")
                    _is_video = _svc_type == "video_consult" or (_is_physio and _cmode == "online")
                    _is_home_visit = _cmode == "home_visit"
                    _role_dash_path = "physiotherapist" if _is_physio else (_prov_role_val if _prov_role_val in ("doctor", "dentist", "nurse", "dietitian", "organization", "pharmacy", "phlebotomist") else "doctor")
                    _prov_action_url = (
                        f"/dashboard/{_role_dash_path}/consult/{booking_id}"
                        if _is_video
                        else f"/dashboard/{_role_dash_path}"
                    )
                    if prov_row and prov_row[0].get("email"):
                        EmailService.send_booking_alert_email(
                            to_email=prov_row[0]["email"],
                            recipient_role="provider",
                            recipient_name=prov_row[0].get("full_name") or ("Physiotherapist" if _is_physio else "Healthcare Partner"),
                            booking_details={
                                "booking_id": booking_id,
                                "patient_name": p_name,
                                "service_type": _svc_type,
                                "slot_time": booking_data.get("slot_start", ""),
                                "notes": (
                                    "ACTION REQUIRED — the patient chose a date "
                                    "but no time. Allot a slot from your dashboard."
                                    if _awaiting_review
                                    else booking_data.get("notes")
                                    or "Appointment booked via CallMedex"
                                ),
                                "amount": booking_data.get("total_price") or booking_data.get("final_amount") or 0,
                                "provider_role": _role_dash_path,
                                "action_url": _prov_action_url,
                            }
                        )

                    # Email was the ONLY way a provider learned a booking had
                    # landed, so an unconfigured mail key or a spam folder meant
                    # nobody was told at all. The in-app row is what their
                    # notification bell reads, and the push is the phone buzz.
                    prov_user_id = prov_row[0].get("id") if prov_row else None
                    if prov_user_id:
                        from app.services.notification_engine import NotificationEngine
                        from app.services.push import CHANNEL_APPOINTMENTS

                        slot_when = booking_data.get("slot_start", "")
                        if _awaiting_review:
                            _notif_title = "New booking awaiting your slot"
                            _visit_desc = (_svc_type or "an appointment").replace("_", " ")
                        elif _is_physio:
                            if _is_video:
                                _notif_title = "New Physiotherapy Video Session"
                                _visit_desc = "physiotherapy video session"
                            elif _is_home_visit:
                                _notif_title = "New Physiotherapy Home Visit"
                                _visit_desc = "physiotherapy home visit"
                            else:
                                _notif_title = "New Walk-In Physiotherapy Booking"
                                _visit_desc = "walk-in physiotherapy session"
                        elif _is_video:
                            _notif_title = "New Video Consultation Booked"
                            _visit_desc = (_svc_type or "video consultation").replace("_", " ")
                        elif _is_home_visit:
                            _notif_title = "New Doctor Home Visit Booked"
                            _visit_desc = "doctor home visit"
                        else:
                            _notif_title = "New booking assigned to you"
                            _visit_desc = (_svc_type or "an appointment").replace("_", " ")

                        await NotificationEngine.send_multi(
                            user_id=prov_user_id,
                            channels=["in_app", "push"],
                            title=_notif_title,
                            body=(
                                f"{p_name} booked {_visit_desc}"
                                + (
                                    " and is waiting for you to allot a time slot."
                                    if _awaiting_review
                                    else (
                                        f" for {slot_when[:16].replace('T', ' ')}."
                                        if slot_when
                                        else "."
                                    )
                                )
                                + (f" Address: {booking.collection_address}" if _is_home_visit and booking.collection_address else "")
                            ),
                            data={
                                "booking_id": booking_id,
                                "service_type": _svc_type,
                                "consultation_mode": _cmode,
                                "patient_name": p_name,
                                "slot_time": slot_when,
                                "action_url": _prov_action_url,
                                "channel_id": CHANNEL_APPOINTMENTS,
                            },
                        )
                except Exception as prov_err:
                    logger.warning(f"Provider booking alert failed for {booking_id}: {prov_err}")

        except Exception as notify_err:
            logger.warning(
                f"Booking confirmation notification enqueue failed for "
                f"{booking_id}: {notify_err}"
            )

    return APIResponse(
        success=True,
        message=status_msg,
        data=booking_data
    )


def _extract_ist_date_str(val: Optional[str]) -> Optional[str]:
    """Convert an ISO date/datetime string to an IST YYYY-MM-DD date string."""
    if not val:
        return None
    s = str(val).strip()
    if len(s) == 10 and s.count("-") == 2:
        return s
    if "T" in s or "+" in s or s.endswith("Z"):
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                # Bare timestamps without tz are treated as IST in CallMedex
                return dt.strftime("%Y-%m-%d")
            ist_dt = dt.astimezone(timezone(timedelta(hours=5, minutes=30)))
            return ist_dt.strftime("%Y-%m-%d")
        except Exception:
            pass
    if len(s) >= 10 and s[4:5] == "-" and s[7:8] == "-":
        return s[:10]
    return None


def _resolve_booking_ist_date(b: dict) -> Optional[str]:
    """Resolve a booking's scheduled service date in IST from its fields or linked dispatch."""
    for field in ("slot_start", "preferred_date", "collection_date", "scheduled_date"):
        d = _extract_ist_date_str(b.get(field))
        if d:
            return d
    slot_id = b.get("slot_id")
    if slot_id and "|" in str(slot_id):
        parts = str(slot_id).split("|")
        if len(parts) >= 2 and len(parts[1]) == 10 and parts[1].count("-") == 2:
            return parts[1]
    b_id = b.get("id")
    if b_id and supabase:
        try:
            d_rows = _rows(
                supabase.table("dispatch_requests")
                .select("scheduled_for")
                .eq("booking_id", b_id)
                .limit(1)
                .execute()
            )
            if d_rows and d_rows[0].get("scheduled_for"):
                return _extract_ist_date_str(d_rows[0]["scheduled_for"])
        except Exception:
            pass
    return None


async def activate_home_collection_booking(booking_id: str) -> None:
    """Idempotently provision and dispatch a home_collection booking once payment
    is captured or a Merchant UPI QR UTR is submitted with immediate access enabled."""
    if not supabase or not booking_id:
        return
    try:
        rows = _rows(
            supabase.table("bookings")
            .select("*")
            .eq("id", booking_id)
            .limit(1)
            .execute()
        )
        if not rows:
            return
        b = rows[0]
        if (b.get("service_type") or "").lower() != "home_collection" and b.get("booking_kind") != "home_collection":
            return
        if (b.get("status") or "").lower() in ("cancelled", "expired", "completed", "slot_rejected"):
            return

        # Skip if already provisioned with an active dispatch
        existing_d = _rows(
            supabase.table("dispatch_requests")
            .select("id")
            .eq("booking_id", booking_id)
            .not_.in_("status", ["cancelled", "expired", "completed", "no_provider"])
            .limit(1)
            .execute()
        )
        if existing_d:
            return

        patient_id = b.get("patient_id") or ""
        p_name = ""
        if patient_id:
            u_rows = _rows(supabase.table("users").select("full_name").eq("id", patient_id).limit(1).execute())
            if u_rows:
                p_name = u_rows[0].get("full_name") or ""

        existing_subj = _rows(
            supabase.table("booking_subjects").select("id").eq("booking_id", booking_id).limit(1).execute()
        )
        if not existing_subj:
            _provision_home_collection(
                booking_id,
                patient_id,
                p_name,
                b.get("selected_tests") or [],
            )

        lat = b.get("collection_lat")
        lng = b.get("collection_lng")
        if not lat or not lng:
            logger.warning(f"activate_home_collection_booking({booking_id}): missing coordinates.")
            return

        pc_id = b.get("processing_center_id")
        slot_id_str = b.get("slot_id") or ""
        slot_start_str = b.get("slot_start") or ""
        notes_str = b.get("notes") or ""
        patient_address = (
            notes_str.split("Collection address:")[-1].strip()
            if "Collection address:" in notes_str
            else (b.get("collection_city") or "")
        )
        is_immediate = slot_id_str.startswith(("on_demand|", "reorder|"))
        if not is_immediate and slot_start_str:
            try:
                is_immediate = _slot_needs_immediate_dispatch(slot_start_str)
            except Exception:
                pass

        if is_immediate:
            await UniversalDispatchEngine.create_dispatch(
                patient_id=patient_id,
                patient_lat=float(lat),
                patient_lng=float(lng),
                patient_address=patient_address,
                provider_type="phlebotomist",
                service_subtype="home_collection",
                booking_id=booking_id,
                notes=f"Home collection: {', '.join((b.get('selected_tests') or [])[:3])}",
                priority="normal",
                processing_center_id=pc_id,
            )
        else:
            from app.services.roster import pick_advance_collector
            scheduled_date = b.get("collection_date") or (slot_start_str[:10] if len(slot_start_str) >= 10 else "")
            chosen_phlebo = pick_advance_collector(
                {
                    "collection_lat": float(lat),
                    "collection_lng": float(lng),
                    "processing_center_id": pc_id,
                    "slot_id": slot_id_str,
                    "slot_start": slot_start_str,
                },
                scheduled_date,
                city=b.get("collection_city"),
            )
            if chosen_phlebo and chosen_phlebo.get("user_id"):
                now_iso = datetime.now(timezone.utc).isoformat()
                adv_otp = str(secrets.randbelow(900000) + 100000)
                supabase.table("dispatch_requests").insert({
                    "id": str(uuid.uuid4()),
                    "booking_id": booking_id,
                    "patient_id": patient_id,
                    "provider_type": "phlebotomist",
                    "service_subtype": "home_collection",
                    "assigned_provider_id": chosen_phlebo["user_id"],
                    "assignment_mode": "advance",
                    "scheduled_for": scheduled_date,
                    "status": "provider_accepted",
                    "priority": b.get("priority") or "normal",
                    "patient_address": patient_address,
                    "patient_lat": float(lat),
                    "patient_lng": float(lng),
                    "notes": f"Advance collection: {', '.join((b.get('selected_tests') or [])[:3])}",
                    "verification_otp": _hash_otp(adv_otp),
                    "patient_otp": adv_otp,
                    "otp_generated_at": now_iso,
                    "otp_verified": False,
                    "otp_attempts": 0,
                }).execute()
    except Exception as exc:
        logger.error(f"activate_home_collection_booking failed for {booking_id}: {exc}")


def auto_expire_stale_bookings(patient_id: Optional[str] = None) -> int:
    """
    Forensic Auto-Refutation / Cancellation for Stale & Past-Due Bookings:
    When an appointment or diagnostic test was scheduled for yesterday or an earlier date
    (or slot end time has passed) and was never accepted by a doctor/phlebotomist,
    serviced, or completed, it must automatically be refuted/cancelled.
    This permanently prevents yesterday's unattended bookings from lingering into today
    as 'upcoming' or remaining unrefuted when no provider/phlebotomist picked them up.
    """
    if not supabase:
        return 0

    now_utc = datetime.now(timezone.utc)
    # India Standard Time (UTC+5:30) is CallMedex primary operational timezone
    now_ist = now_utc + timedelta(hours=5, minutes=30)
    today_ist_str = now_ist.strftime("%Y-%m-%d")
    now_iso = now_utc.isoformat()

    try:
        # Fetch active or unfulfilled bookings eligible for expiry check
        query = (
            supabase.table("bookings")
            .select("*")
            # provider_accepted / in_progress are included: a collector who
            # accepted and never turned up used to leave the booking "upcoming"
            # forever. Condition B below keeps anything actually serviced.
            .in_("status", ["pending", "pending_payment", "pending_review", "slot_allotted",
                            "requested", "searching", "provider_notified", "confirmed",
                            "provider_accepted", "in_progress"])
        )
        if patient_id:
            query = query.eq("patient_id", patient_id)

        res = query.execute()
        candidates = res.data or []
        if not candidates:
            return 0

        expired_count = 0
        for b in candidates:
            b_id = b.get("id")
            if not b_id:
                continue

            status = b.get("status")
            pay_status_l = (b.get("payment_status") or "").strip().lower()
            # Never auto-expire a booking whose patient already submitted a UPI UTR
            # and is waiting on Accounts Staff bank statement verification.
            if pay_status_l == "qr_submitted_unverified":
                continue
            # Never auto-expire in-progress or completed bookings on payment rejection.
            if pay_status_l == "payment_rejected" and status in ("in_progress", "completed"):
                continue
            svc_type = (b.get("service_type") or "").lower()
            c_mode = (b.get("consultation_mode") or "").lower()
            slot_date = _resolve_booking_ist_date(b)

            is_past_due = False
            is_unpaid_hold_expired = False

            # Condition 0: Payment-gated holds expire after 15 minutes so locked slots free immediately.
            # Exception: payment_rejected bookings get a configurable grace window (default 24h)
            # from the latest rejection timestamp so patients can re-submit a corrected UTR.
            if status == "pending_payment" or (
                status == "pending"
                and svc_type == "physiotherapy"
                and pay_status_l == "pending"
            ):
                if pay_status_l == "payment_rejected":
                    from app.config import settings as _cfg
                    grace_secs = float(getattr(_cfg, "MERCHANT_QR_REJECTED_GRACE_HOURS", 24.0)) * 3600.0
                    ref_ts_str = b.get("updated_at") or b.get("created_at") or ""
                    try:
                        rej_rows = _rows(
                            supabase.table("payments")
                            .select("verified_at, updated_at")
                            .eq("booking_id", b_id)
                            .eq("status", "rejected")
                            .order("verified_at", desc=True)
                            .limit(1)
                            .execute()
                        )
                        if rej_rows:
                            ref_ts_str = rej_rows[0].get("verified_at") or rej_rows[0].get("updated_at") or ref_ts_str
                    except Exception:
                        pass
                    if ref_ts_str:
                        try:
                            r_dt = datetime.fromisoformat(str(ref_ts_str).replace("Z", "+00:00"))
                            if r_dt.tzinfo is None:
                                r_dt = r_dt.replace(tzinfo=timezone.utc)
                            if (now_utc - r_dt).total_seconds() >= grace_secs:
                                is_past_due = True
                                is_unpaid_hold_expired = True
                            else:
                                continue
                        except Exception:
                            continue
                else:
                    created_at_str = b.get("created_at") or ""
                    if created_at_str:
                        try:
                            c_dt = datetime.fromisoformat(created_at_str.replace("Z", "+00:00"))
                            if c_dt.tzinfo is None:
                                c_dt = c_dt.replace(tzinfo=timezone.utc)
                            if (now_utc - c_dt).total_seconds() >= 900:
                                is_past_due = True
                                is_unpaid_hold_expired = True
                        except Exception:
                            pass

            # Condition A: Scheduled date strictly in the past (yesterday or older in IST)
            if not is_past_due and slot_date and slot_date < today_ist_str:
                is_past_due = True
            elif not is_past_due and not slot_date:
                # If no scheduled date exists (e.g., on-demand dispatch), expire
                # home-visit/field services after 12h (or prior IST day > 4h),
                # and other unscheduled bookings after 24h.
                created_at_str = b.get("created_at") or ""
                if created_at_str:
                    try:
                        c_dt = datetime.fromisoformat(created_at_str.replace("Z", "+00:00"))
                        if c_dt.tzinfo is None:
                            c_dt = c_dt.replace(tzinfo=timezone.utc)
                        age_sec = (now_utc - c_dt).total_seconds()
                        c_ist_date = c_dt.astimezone(timezone(timedelta(hours=5, minutes=30))).strftime("%Y-%m-%d")
                        is_field = svc_type in ("home_collection", "home_visit", "phlebotomy", "nurse_care", "nursing") or (
                            svc_type in ("physiotherapy", "therapy_visit") and c_mode == "home_visit"
                        )
                        if is_field and (age_sec > 43200 or (c_ist_date < today_ist_str and age_sec > 14400)):
                            is_past_due = True
                        elif age_sec > 86400:
                            is_past_due = True
                    except Exception:
                        pass

            if not is_past_due:
                continue

            # Condition B: never cancel a booking that was actually serviced —
            # a tube left the patient (`samples`), the dispatch completed, an
            # online consultation is active/ended/completed (`consultations`), or
            # a physio assessment was recorded (`physio_assessments`).
            if not is_unpaid_hold_expired and status in ("confirmed", "provider_accepted", "in_progress"):
                try:
                    serviced_samples = _rows(
                        supabase.table("samples").select("id")
                        .eq("booking_id", b_id)
                        .not_.in_("status", ["pending_collection", "cancelled"])
                        .limit(1).execute()
                    )
                    serviced_dispatches = _rows(
                        supabase.table("dispatch_requests").select("id")
                        .eq("booking_id", b_id)
                        .in_("status", ["completed", "samples_delivered_to_lab"])
                        .limit(1).execute()
                    )
                    serviced_consults = []
                    try:
                        serviced_consults = _rows(
                            supabase.table("consultations").select("id")
                            .eq("booking_id", b_id)
                            .in_("status", ["in_progress", "ended", "completed"])
                            .limit(1).execute()
                        )
                    except Exception:
                        pass
                    serviced_assessments = []
                    if svc_type in ("physiotherapy", "therapy_visit"):
                        try:
                            serviced_assessments = _rows(
                                supabase.table("physio_assessments").select("id")
                                .eq("booking_id", b_id)
                                .limit(1).execute()
                            )
                        except Exception:
                            pass
                    serviced = bool(serviced_samples or serviced_dispatches or serviced_consults or serviced_assessments)
                except Exception as s_chk_err:
                    logger.warning(f"Could not verify serviced status for stale booking {b_id}: {s_chk_err}")
                    continue
                if serviced:
                    continue

            # Auto-refute / expire this stale booking (or unpaid payment hold)
            is_paid = (b.get("payment_status") or "").lower() == "paid"
            if is_unpaid_hold_expired:
                reason = "Automatically expired: Payment was not completed within 15 minutes; slot released."
                target_status = "expired"
            else:
                reason = "Automatically cancelled: Scheduled appointment date passed without provider fulfillment/acceptance."
                if is_paid:
                    reason += f" Refund eligible: ₹{float(b.get('final_amount') or b.get('total_price') or 0):.2f} (requires refund processing)."
                target_status = "cancelled"
            notes = ((b.get("notes") or "").strip() + f"\n[Auto-Refuted] {reason}").strip()

            try:
                supabase.table("bookings").update({
                    "status": target_status,
                    "notes": notes,
                    "updated_at": now_iso,
                }).eq("id", b_id).execute()
            except Exception as upd_err:
                if target_status == "expired" and "bookings_status_check" in str(upd_err):
                    target_status = "cancelled"
                    supabase.table("bookings").update({
                        "status": "cancelled",
                        "notes": notes,
                        "updated_at": now_iso,
                    }).eq("id", b_id).execute()
                else:
                    raise

            # Close associated waiting/scheduled consultations
            try:
                supabase.table("consultations").update({
                    "status": "cancelled",
                }).eq("booking_id", b_id).in_("status", ["scheduled", "waiting"]).execute()
            except Exception:
                pass

            # Trigger automatic idempotent refund (and keep ops alert if gateway fails/manual needed)
            if is_paid:
                refund_result = None
                try:
                    from app.services.payment import PaymentService
                    refund_result = PaymentService.initiate_refund(
                        booking_id=b_id,
                        reason="Auto-expired: Scheduled appointment passed without fulfillment",
                        actor_role="system",
                        cancel_fee_override=0.0,
                    )
                except Exception as rf_err:
                    logger.warning(f"Auto-expire refund failed for {b_id}: {rf_err}")
                if not refund_result or not refund_result.get("success"):
                    try:
                        from app.services.ops_alerts import OpsAlertService
                        OpsAlertService.create_alert(
                            alert_type="paid_booking_expired_refund_needed",
                            entity_type="booking",
                            entity_id=b_id,
                            severity="critical",
                            details={
                                "patient_id": b.get("patient_id"),
                                "service_type": svc_type,
                                "refund_eligible_amount": float(b.get('final_amount') or b.get('total_price') or 0),
                                "refund_error": (refund_result or {}).get("error", ""),
                            },
                        )
                    except Exception as al_err:
                        logger.warning(f"Paid-booking expiry ops alert failed for {b_id}: {al_err}")

            # Close the dispatch too (including arrived / in_progress when zero
            # tubes were drawn so stale field runs cannot stay "ongoing").
            try:
                supabase.table("dispatch_requests").update({
                    "status": "cancelled",
                    "cancel_reason": "Expired: Scheduled date passed without provider fulfillment",
                    "updated_at": now_iso,
                }).eq("booking_id", b_id).in_("status", [
                    "searching", "provider_notified", "provider_accepted",
                    "en_route", "arrived", "in_progress", "needs_manual_assignment",
                ]).execute()
            except Exception as d_err:
                logger.debug(f"Could not cancel dispatch for stale booking {b_id}: {d_err}")
            # Undrawn tubes leave the processing centre's expected list too.
            try:
                stale_samples = _rows(
                    supabase.table("samples")
                    .select("id, processing_center_id")
                    .eq("booking_id", b_id)
                    .eq("status", "pending_collection")
                    .execute()
                )
                for s_row in stale_samples:
                    sid = s_row.get("id")
                    if not sid:
                        continue
                    supabase.table("samples").update({
                        "status": "cancelled",
                        "updated_at": now_iso,
                    }).eq("id", sid).eq("status", "pending_collection").execute()
                    try:
                        supabase.table("sample_events").insert({
                            "id": str(uuid.uuid4()),
                            "sample_id": sid,
                            "event": "cancelled",
                            "actor_role": "system",
                            "processing_center_id": s_row.get("processing_center_id"),
                            "location_label": "system",
                            "notes": reason,
                            "created_at": now_iso,
                        }).execute()
                    except Exception as ev_err:
                        logger.error(f"Could not log cancel event for stale sample {sid} (booking {b_id}): {ev_err}")
            except Exception as s_err:
                logger.error(f"Could not cancel pending samples for stale booking {b_id}: {s_err}")

            _record_booking_history(
                booking_id=b_id,
                old_status=status,
                new_status="cancelled",
                changed_by="system_auto_expire",
                notes=reason
            )

            # Send audit in-app notification to patient
            p_id = b.get("patient_id")
            if p_id:
                try:
                    svc = (b.get("service_type") or "appointment").replace("_", " ")
                    supabase.table("notifications").insert({
                        "id": str(uuid.uuid4()),
                        "user_id": p_id,
                        "channel": "in_app",
                        "title": "Appointment concluded / expired",
                        "body": f"Your {svc} scheduled for {slot_date or 'a past date'} was not conducted and has been closed.",
                        "data": {"booking_id": b_id, "type": "booking_expired", "status": "cancelled"},
                        "status": "sent",
                        "created_at": now_iso,
                    }).execute()
                except Exception as n_err:
                    logger.debug(f"Could not write expiry notification: {n_err}")

            expired_count += 1
            logger.info(f"Auto-expired stale booking {b_id} (date={slot_date}, old_status={status})")

        return expired_count
    except Exception as e:
        logger.error(f"auto_expire_stale_bookings error: {e}")
        return 0


@router.post("/auto-expire-stale", response_model=APIResponse)
async def trigger_auto_expire_stale_bookings(
    current_user: dict = Depends(get_current_user)
):
    """Admin / system trigger to sweep and auto-refute stale past bookings."""
    count = auto_expire_stale_bookings()
    return APIResponse(
        success=True,
        message=f"Auto-refuted {count} stale bookings.",
        data={"expired_count": count}
    )


@router.post("/dispatch-appointment-alerts", response_model=APIResponse)
async def trigger_appointment_alerts(
    target_date: Optional[str] = Query(None),
    current_user: dict = Depends(get_current_user),
):
    """Trigger appointment alerts pass for today or specific date."""
    from app.services.appointment_alerts import AppointmentAlertService
    res = await AppointmentAlertService.run_appointment_alerts_pass(target_date_ist=target_date)
    return APIResponse(
        success=res.get("status") != "error",
        message=f"Alerts dispatched. Sent count: {res.get('sent_count', 0)}",
        data=res
    )


@router.post("/{booking_id}/notify-ready", response_model=APIResponse)
async def notify_consultation_ready(
    booking_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Notify the counterparty that the doctor or patient is waiting in the teleconsultation room."""
    from app.services.appointment_alerts import AppointmentAlertService
    res = await AppointmentAlertService.send_consultation_ready_ping(
        booking_id=booking_id,
        sender_user_id=current_user["sub"],
        sender_role=current_user.get("role", "patient")
    )
    if not res.get("success"):
        raise HTTPException(status_code=400, detail=res.get("error", "Failed to dispatch ready notification"))
    return APIResponse(
        success=True,
        message=res.get("message", "Ready notification sent successfully"),
        data=res
    )


@router.get("/my", response_model=APIResponse)
async def get_my_bookings(
    current_user: dict = Depends(get_current_user),
    limit: int = 50,
    offset: int = 0,
):
    """
    Get bookings for the authenticated user with pagination.
    Automatically refutes and cancels any stale unserviced bookings from yesterday or older.
    Enriches each booking with subject/family member details for the Health Records view.
    """
    user_id = current_user["sub"]
    limit = max(1, min(limit, 200))  # Clamp: 1-200
    offset = max(0, offset)

    if not supabase:
        raise HTTPException(status_code=503, detail="Database connection unavailable")

    try:
        # Forensic Guard: Sweep and auto-expire past unattended bookings for this patient
        auto_expire_stale_bookings(user_id)

        # Dispatch day-of appointment alerts for today's active appointments
        try:
            from app.services.appointment_alerts import AppointmentAlertService
            import asyncio
            asyncio.create_task(AppointmentAlertService.run_appointment_alerts_pass())
        except Exception as alert_err:
            logger.debug(f"Appointment alert pass deferred: {alert_err}")

        # Get total count first
        count_result = (
            supabase.table("bookings")
            .select("id", count="exact")
            .eq("patient_id", user_id)
            .execute()
        )
        total_count = count_result.count if hasattr(count_result, "count") and count_result.count else len(count_result.data or [])

        # Fetch paginated results
        result = (
            supabase.table("bookings")
            .select("*")
            .eq("patient_id", user_id)
            .order("created_at", desc=True)
            .range(offset, offset + limit - 1)
            .execute()
        )
        sorted_bookings = result.data or []
    except Exception as e:
        logger.error(f"Supabase read failed: {e}")
        raise HTTPException(status_code=500, detail="Failed to fetch bookings")

    sorted_bookings = [_strip_centre_identity(b) for b in sorted_bookings]

    # Enrich bookings with family member / subject metadata for the Health Records view
    b_ids = [b["id"] for b in sorted_bookings if b.get("id")]
    if b_ids and supabase:
        try:
            subj_res = (
                supabase.table("booking_subjects")
                .select("id, booking_id, family_member_id")
                .in_("booking_id", b_ids)
                .execute()
            )
            subjects = subj_res.data or []
            fm_ids = list({s["family_member_id"] for s in subjects if s.get("family_member_id")})
            fm_map = {}
            if fm_ids:
                fm_res = (
                    supabase.table("family_members")
                    .select("id, full_name, relationship, is_self")
                    .in_("id", fm_ids)
                    .execute()
                )
                fm_map = {f["id"]: f for f in (fm_res.data or [])}

            booking_subj_map = {}
            for s in subjects:
                fm = fm_map.get(s.get("family_member_id", ""))
                if fm:
                    booking_subj_map[s["booking_id"]] = {
                        "subject_name": fm.get("full_name"),
                        "relationship": fm.get("relationship", "Family"),
                        "is_self": bool(fm.get("is_self")),
                        "family_member_id": fm.get("id"),
                    }
                else:
                    booking_subj_map[s["booking_id"]] = {
                        "subject_name": "Self",
                        "relationship": "Self",
                        "is_self": True,
                        "family_member_id": None,
                    }

            for b in sorted_bookings:
                subj_info = booking_subj_map.get(b.get("id"))
                if subj_info:
                    b["subject_name"] = subj_info["subject_name"]
                    b["subject_relationship"] = subj_info["relationship"]
                    b["is_self"] = subj_info["is_self"]
                    b["family_member_id"] = subj_info["family_member_id"]
                else:
                    b["is_self"] = True
                    b["subject_name"] = "Self"
                    b["subject_relationship"] = "Self"
        except Exception as enrich_err:
            logger.debug(f"Could not enrich bookings with subjects: {enrich_err}")

        # Attach latest signed lab report link from samples so the main Patient
        # Dashboard Health Records card updates automatically after PC upload.
        try:
            from app.services.storage import StorageService
            smp_res = (
                supabase.table("samples")
                .select("booking_id, status, report_url, report_uploaded_at, report_delivered_at")
                .in_("booking_id", b_ids)
                .execute()
            )
            ready_by_booking: dict = {}
            for s in (smp_res.data or []):
                st = str(s.get("status") or "").strip().lower()
                raw_url = (s.get("report_url") or "").strip()
                bid = s.get("booking_id")
                if not bid or not raw_url or st not in ("report_ready", "delivered", "completed"):
                    continue
                ts = str(s.get("report_delivered_at") or s.get("report_uploaded_at") or "")
                entry = ready_by_booking.setdefault(bid, {"count": 0, "latest_ts": "", "raw_url": ""})
                entry["count"] += 1
                if ts >= entry["latest_ts"]:
                    entry["latest_ts"] = ts
                    entry["raw_url"] = raw_url
            for b in sorted_bookings:
                info = ready_by_booking.get(b.get("id"))
                if info:
                    b["report_count"] = info["count"]
                    if not b.get("report_url"):
                        signed = StorageService.report_link(info["raw_url"])
                        if signed:
                            b["report_url"] = signed
        except Exception as rep_err:
            logger.debug(f"Could not enrich bookings with sample reports: {rep_err}")

        # Attach latest Merchant UPI QR metadata (UTR, rejection reason, retry lock)
        # so the patient dashboard can display honest two-step verification status.
        try:
            from app.config import settings as _cfg
            max_qr_attempts = max(1, int(getattr(_cfg, "MERCHANT_QR_MAX_REJECTED_ATTEMPTS", 5)))
            try:
                p_res = (
                    supabase.table("payments")
                    .select(
                        "id, booking_id, gateway, payment_method, status, utr_number, "
                        "rejection_reason, rejection_code, submitted_at, verified_at, "
                        "cancelled_while_pending, created_at"
                    )
                    .in_("booking_id", b_ids)
                    .order("created_at", desc=True)
                    .execute()
                )
            except Exception:
                p_res = (
                    supabase.table("payments")
                    .select(
                        "id, booking_id, gateway, payment_method, status, utr_number, "
                        "rejection_reason, submitted_at, verified_at, created_at"
                    )
                    .in_("booking_id", b_ids)
                    .order("created_at", desc=True)
                    .execute()
                )
            pay_by_booking: dict = {}
            for p_row in (p_res.data or []):
                bid = p_row.get("booking_id")
                if bid:
                    pay_by_booking.setdefault(bid, []).append(p_row)
            for b in sorted_bookings:
                p_list = pay_by_booking.get(b.get("id")) or []
                if not p_list:
                    continue
                qr_rows = [
                    pr for pr in p_list
                    if str(pr.get("gateway") or pr.get("payment_method") or "").strip().lower() == "merchant_upi_qr"
                ]
                if not qr_rows:
                    continue
                rej_count = sum(
                    1 for pr in qr_rows
                    if str(pr.get("status") or "").strip().lower() == "rejected"
                    and str(pr.get("rejection_code") or "").strip().lower() != "cancelled_no_funds"
                )
                # Prefer pending > captured/settled > rejected > created
                chosen = None
                for target_st in (("verification_pending",), ("captured", "settled"), ("rejected",), ("created",)):
                    chosen = next(
                        (pr for pr in qr_rows if str(pr.get("status") or "").strip().lower() in target_st),
                        None,
                    )
                    if chosen:
                        break
                if chosen:
                    b["utr_number"] = chosen.get("utr_number") or ""
                    b["qr_payment_status"] = chosen.get("status") or ""
                    b["qr_rejection_reason"] = chosen.get("rejection_reason") or ""
                    b["qr_rejection_code"] = chosen.get("rejection_code") or ""
                    b["qr_submitted_at"] = chosen.get("submitted_at") or ""
                    b["qr_verified_at"] = chosen.get("verified_at") or ""
                    b["qr_cancelled_while_pending"] = bool(chosen.get("cancelled_while_pending"))
                b["qr_rejected_attempts"] = rej_count
                b["qr_max_attempts"] = max_qr_attempts
                b["qr_retry_locked"] = rej_count >= max_qr_attempts
        except Exception as qr_en_err:
            logger.debug(f"Could not enrich bookings with QR payment metadata: {qr_en_err}")

    return APIResponse(
        success=True,
        message="Your bookings",
        data={
            "bookings": sorted_bookings,
            "total": total_count or len(sorted_bookings),
            "limit": limit,
            "offset": offset,
            "has_more": (offset + limit) < (total_count or len(sorted_bookings)),
        }
    )


_TERMINAL_BOOKING_STATUSES = {"completed", "cancelled", "no_show", "slot_rejected", "expired"}

_ALLOWED_BOOKING_TRANSITIONS = {
    "pending": {"pending_review", "slot_allotted", "searching", "provider_notified", "provider_accepted", "confirmed", "cancelled"},
    "pending_payment": {"confirmed", "cancelled", "expired"},
    "pending_review": {"slot_allotted", "confirmed", "cancelled", "slot_rejected"},
    "slot_allotted": {"slot_accepted", "slot_rejected", "confirmed", "cancelled"},
    "slot_accepted": {"confirmed", "checked_in", "in_progress", "cancelled"},
    "searching": {"provider_notified", "provider_accepted", "confirmed", "cancelled"},
    "provider_notified": {"provider_accepted", "searching", "confirmed", "cancelled"},
    "provider_accepted": {"in_progress", "confirmed", "cancelled", "no_show"},
    "confirmed": {"provider_accepted", "checked_in", "in_progress", "completed", "cancelled", "no_show"},
    "checked_in": {"in_progress", "completed", "cancelled", "no_show"},
    "in_progress": {"completed", "cancelled", "no_show"},
}


def _active_dispatch_for_booking(booking_id: str) -> Optional[dict]:
    """Return the active (non-cancelled/non-expired) dispatch_requests row for booking_id, if any."""
    if not supabase or not booking_id:
        return None
    try:
        rows = _rows(
            supabase.table("dispatch_requests")
            .select("id, status")
            .eq("booking_id", booking_id)
            .execute()
        )
        for r in rows:
            if (r.get("status") or "").lower() not in ("cancelled", "expired"):
                return r
    except Exception as e:
        logger.error(f"Active dispatch lookup failed for booking {booking_id}: {e}")
        raise HTTPException(status_code=503, detail="Unable to verify doorstep dispatch status")
    return None


@router.patch("/{booking_id}/status", response_model=APIResponse)
async def update_booking_status(
    booking_id: str,
    status: BookingStatus,
    current_user: dict = Depends(get_current_user),
):
    """Update booking status with strict authorization and state-transition guards."""
    if not supabase:
        raise HTTPException(status_code=503, detail="Database connection unavailable")
    try:
        old_result = supabase.table("bookings").select("*").eq("id", booking_id).limit(1).execute()
    except Exception as e:
        logger.error(f"Failed to fetch booking {booking_id} for status update: {e}")
        raise HTTPException(status_code=503, detail="Failed to load booking")

    old_rows = _rows(old_result)
    if not old_rows:
        raise HTTPException(status_code=404, detail="Booking not found")
    booking_row = old_rows[0]
    old_status = (booking_row.get("status") or "unknown").lower()
    target_status = status.value.lower()

    uid = current_user.get("sub")
    role = (current_user.get("role") or "").lower()
    if role == "patient":
        if booking_row.get("patient_id") != uid or target_status != "cancelled":
            raise HTTPException(status_code=403, detail="Patients may only cancel their own bookings")
    elif not _is_booking_owner(booking_row, current_user):
        raise HTTPException(status_code=403, detail="Not authorized to update this booking's status")

    # Enforce valid transitions (allow idempotent same-status writes).
    if old_status != target_status:
        if old_status in _TERMINAL_BOOKING_STATUSES:
            raise HTTPException(
                status_code=409,
                detail=f"Cannot transition booking from terminal status '{old_status}' to '{target_status}'",
            )
        allowed = _ALLOWED_BOOKING_TRANSITIONS.get(old_status)
        if allowed is not None and target_status not in allowed:
            raise HTTPException(
                status_code=409,
                detail=f"Invalid booking status transition: '{old_status}' -> '{target_status}'",
            )
        if old_status == "pending_payment" and target_status == "confirmed" and role != "admin":
            raise HTTPException(
                status_code=403,
                detail="Only verified payment capture or platform admin may confirm a pending_payment booking.",
            )

    # Prevent bypassing doorstep arrival OTP via booking status patching.
    if target_status in ("in_progress", "completed"):
        active_dispatch = _active_dispatch_for_booking(booking_id)
        if active_dispatch:
            d_id = active_dispatch.get("id")
            d_status = (active_dispatch.get("status") or "").lower()
            if target_status == "in_progress":
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"Arrival OTP verification is required to start this doorstep visit. "
                        f"Use /api/dispatch/{d_id}/verify-otp."
                    ),
                )
            if target_status == "completed" and d_status not in ("in_progress", "completed"):
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"Cannot complete doorstep visit before OTP verification. "
                        f"Use /api/dispatch/{d_id}/verify-otp first."
                    ),
                )

    try:
        result = (
            supabase.table("bookings")
            .update({"status": target_status, "updated_at": datetime.now(timezone.utc).isoformat()})
            .eq("id", booking_id)
            .execute()
        )
        if not result.data:
            raise HTTPException(status_code=404, detail="Booking not found")
        _record_booking_history(booking_id, old_status, target_status, uid)
        response_data = dict(result.data[0])
        if target_status == "completed":
            try:
                from app.services.wallet_accrual import accrue_booking_completion
                payout = accrue_booking_completion(booking_id, actor_id=uid)
                response_data["payout"] = payout
            except Exception as accrual_err:
                logger.error(f"Wallet accrual failed on status->completed for booking {booking_id}: {accrual_err}")
                response_data["payout"] = {"success": False, "wallet_credited": False, "error": str(accrual_err)}
        return APIResponse(success=True, message=f"Booking {target_status}", data=response_data)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Supabase update failed: {e}")
        raise HTTPException(status_code=500, detail="Failed to update booking status")


@router.get("/health-packages", response_model=APIResponse)
async def get_health_packages():
    """Get all available health packages."""
    if supabase:
        result = supabase.table("health_packages").select("*").execute()
        return APIResponse(success=True, message="Health packages", data={"packages": result.data})

    # Demo packages for local dev
    demo_packages = [
        {
            "id": "pkg-1",
            "name": "Basic Health Checkup",
            "description": "Complete blood count, blood sugar, lipid profile, thyroid, liver & kidney function",
            "tests_included": ["CBC", "Fasting Blood Sugar", "Lipid Profile", "Thyroid Profile", "LFT", "KFT", "Urine Routine"],
            "price": 799,
            "organization_name": "Vizag Diagnostics Center",
        },
        {
            "id": "pkg-2",
            "name": "Comprehensive Wellness Panel",
            "description": "Full-body screening with 60+ parameters including cardiac, diabetic, and vitamin markers",
            "tests_included": ["CBC", "HbA1c", "Lipid Profile", "Thyroid Profile", "LFT", "KFT", "Vitamin D", "Vitamin B12", "Iron Studies", "Uric Acid", "Calcium", "ECG"],
            "price": 1999,
            "organization_name": "Vizag Diagnostics Center",
        },
        {
            "id": "pkg-3",
            "name": "Cardiac Risk Assessment",
            "description": "Specialized cardiac markers with ECG and advanced lipid analysis",
            "tests_included": ["Lipid Profile Advanced", "hs-CRP", "Homocysteine", "ECG", "Troponin T", "BNP"],
            "price": 2499,
            "organization_name": "Apollo Health Hub",
        },
        {
            "id": "pkg-4",
            "name": "Diabetic Care Package",
            "description": "Complete diabetic monitoring with HbA1c, fasting/PP sugar, kidney function, and eye screening referral",
            "tests_included": ["HbA1c", "Fasting Blood Sugar", "Post-Prandial Sugar", "KFT", "Urine Microalbumin", "Lipid Profile"],
            "price": 1299,
            "organization_name": "Apollo Health Hub",
        },
        {
            "id": "pkg-5",
            "name": "Women's Wellness Package",
            "description": "Comprehensive screening tailored for women including hormonal, thyroid, and anemia panels",
            "tests_included": ["CBC", "Thyroid Profile", "Iron Studies", "Vitamin D", "Vitamin B12", "Calcium", "FSH", "LH", "Prolactin", "Pap Smear Referral"],
            "price": 2299,
            "organization_name": "Vizag Diagnostics Center",
        },
    ]
    return APIResponse(success=True, message="Health packages", data={"packages": demo_packages})


# ─── Staff Endpoints ─────────────────────────────────────────────────────

def _get_staff_profile(user_id: str) -> dict | None:
    """Get staff profile with linked_organization_id."""
    if supabase:
        try:
            result = supabase.table("staff").select("*").eq("user_id", user_id).execute()
            if result.data:
                return result.data[0]
        except Exception as e:
            logger.error(f"Supabase staff lookup failed: {e}")

    # Local fallback
    from app.routers.auth import _local_profiles
    if "staff" in _local_profiles:
        for profile in _local_profiles["staff"]:
            if profile["user_id"] == user_id:
                return profile
    return None


def _get_org_profile(user_id: str) -> dict | None:
    """Get organization profile for an org admin."""
    if supabase:
        try:
            result = supabase.table("organizations").select("*").eq("user_id", user_id).execute()
            if result.data:
                return result.data[0]
        except Exception as e:
            logger.error(f"Supabase org lookup failed: {e}")

    from app.routers.auth import _local_profiles
    if "organizations" in _local_profiles:
        for profile in _local_profiles["organizations"]:
            if profile["user_id"] == user_id:
                return profile
    return None


@router.get("/staff/profile", response_model=APIResponse)
async def get_staff_profile(current_user: dict = Depends(get_current_user)):
    """Get the staff member's profile including their linked organization."""
    role = current_user.get("role")

    if role == "staff":
        profile = _get_staff_profile(current_user["sub"])
        if not profile:
            raise HTTPException(status_code=404, detail="Staff profile not found")
        return APIResponse(success=True, message="Staff profile", data=profile)

    elif role == "organization":
        profile = _get_org_profile(current_user["sub"])
        if not profile:
            raise HTTPException(status_code=404, detail="Organization profile not found")
        # For org admins, they ARE the organization, so linked_organization_id = their own user_id
        profile["linked_organization_id"] = current_user["sub"]
        return APIResponse(success=True, message="Organization profile", data=profile)

    raise HTTPException(status_code=403, detail="Only staff and organization roles can access this")


@router.get("/organization/{org_id}", response_model=APIResponse)
async def get_org_bookings(
    org_id: str,
    current_user: dict = Depends(get_current_user),
    limit: int = 50,
    offset: int = 0,
):
    """
    Get bookings for a specific organization with pagination. Staff/Org-admin only.

    Query params:
      - limit: Max bookings to return (default 50, max 200)
      - offset: Number of bookings to skip (for pagination)
    """
    role = current_user.get("role")
    limit = max(1, min(limit, 200))
    offset = max(0, offset)

    # Verify that the user is either:
    # 1. A staff member linked to this org
    # 2. An org admin (their own user_id matches org_id)
    # 3. A super admin
    if role == "staff":
        staff_profile = _get_staff_profile(current_user["sub"])
        if not staff_profile or staff_profile.get("linked_organization_id") != org_id:
            raise HTTPException(status_code=403, detail="You are not linked to this organization")
    elif role == "organization":
        # Look up the org record to verify this user owns the org
        owns_org = False
        if supabase:
            try:
                org_check = supabase.table("organizations").select("id").eq("user_id", current_user["sub"]).eq("id", org_id).execute()
                if org_check.data:
                    owns_org = True
            except Exception:
                pass
        if not owns_org:
            raise HTTPException(status_code=403, detail="You can only view your own organization's bookings")
    elif role != "admin":
        raise HTTPException(status_code=403, detail="Insufficient permissions")

    # Fetch bookings by provider_id with pagination
    total_count = 0
    all_bookings = []
    if not supabase:
        raise HTTPException(status_code=503, detail="Database connection unavailable")

    try:
        # Get total count
        count_result = (
            supabase.table("bookings")
            .select("id", count="exact")
            .eq("provider_id", org_id)
            .execute()
        )
        total_count = count_result.count if hasattr(count_result, "count") and count_result.count else len(count_result.data or [])

        # Fetch paginated results
        result = (
            supabase.table("bookings")
            .select("*")
            .eq("provider_id", org_id)
            .order("created_at", desc=True)
            .range(offset, offset + limit - 1)
            .execute()
        )
        all_bookings = result.data or []
        if all_bookings:
            all_bookings = _enrich_bookings_with_patient_info(all_bookings)
    except Exception as e:
        logger.error(f"Supabase org bookings fetch failed: {e}")
        raise HTTPException(status_code=500, detail="Failed to fetch organization bookings")

    return APIResponse(
        success=True,
        message=f"Bookings for organization {org_id}",
        data={
            "bookings": all_bookings,
            "total": total_count or len(all_bookings),
            "limit": limit,
            "offset": offset,
            "has_more": (offset + limit) < (total_count or len(all_bookings)),
        }
    )


@router.patch("/{booking_id}/checkin", response_model=APIResponse)
async def checkin_patient(
    booking_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Mark a patient as checked-in. Staff/Org-admin only."""
    role = current_user.get("role")
    if role not in ("staff", "organization", "admin"):
        raise HTTPException(status_code=403, detail="Only staff can check in patients")

    now = datetime.now(timezone.utc).isoformat()

    if not supabase:
        raise HTTPException(status_code=503, detail="Database connection unavailable")

    try:
        bk_chk = _rows(
            supabase.table("bookings")
            .select("id, status, payment_status, payment_method")
            .eq("id", booking_id)
            .limit(1)
            .execute()
        )
        if not bk_chk:
            raise HTTPException(status_code=404, detail="Booking not found")
        from app.services.payment_controls import is_booking_payment_access_allowed
        ok, reason = is_booking_payment_access_allowed(bk_chk[0])
        if not ok:
            raise HTTPException(status_code=402, detail=reason)

        result = (
            supabase.table("bookings")
            .update({"status": "checked_in", "updated_at": now})
            .eq("id", booking_id)
            .execute()
        )
        if result.data:
            return APIResponse(success=True, message="Patient checked in", data=result.data[0])
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Supabase checkin failed: {e}")
        raise HTTPException(status_code=500, detail="Failed to check in patient")

    raise HTTPException(status_code=404, detail="Booking not found")


class HomeVisitUpdateRequest(BaseModel):
    stage: str  # en_route | arrived | completed
    eta_minutes: Optional[int] = None


def _is_booking_owner(booking_row: dict, current_user: dict) -> bool:
    role = (current_user.get("role") or "").lower()
    uid = current_user.get("sub")
    prov_id = booking_row.get("provider_id")
    if role == "admin":
        return True
    if not uid or not prov_id:
        return False
    if prov_id == uid:
        return True

    if role == "organization":
        org_profile = _get_org_profile(uid)
        if org_profile and org_profile.get("id") == prov_id:
            return True
        return False

    if role == "staff":
        staff_profile = _get_staff_profile(uid)
        linked_org_id = staff_profile.get("linked_organization_id") if staff_profile else None
        if not linked_org_id:
            return False
        if linked_org_id == prov_id:
            return True
        if supabase:
            try:
                org_rows = _rows(
                    supabase.table("organizations")
                    .select("id, user_id")
                    .or_(f"id.eq.{linked_org_id},user_id.eq.{linked_org_id}")
                    .limit(1)
                    .execute()
                )
                if org_rows and prov_id in (org_rows[0].get("id"), org_rows[0].get("user_id")):
                    return True
            except Exception:
                pass
        return False

    if supabase:
        for tbl in ("doctors", "physiotherapists"):
            try:
                p_res = _rows(
                    supabase.table(tbl)
                    .select("id, user_id")
                    .eq("user_id", uid)
                    .limit(1)
                    .execute()
                )
                if p_res and p_res[0].get("id") == prov_id:
                    return True
            except Exception:
                pass
    return False


def _can_view_booking(booking_row: dict, current_user: dict) -> bool:
    uid = current_user.get("sub")
    if uid and booking_row.get("patient_id") == uid:
        return True
    return _is_booking_owner(booking_row, current_user)


@router.patch("/{booking_id}/complete", response_model=APIResponse)
async def complete_booking(
    booking_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Mark a booking as completed by the assigned provider, staff, org, or admin."""
    role = current_user.get("role")
    if role not in ("staff", "organization", "admin", "doctor", "dietitian", "physiotherapist", "nurse", "phlebotomist"):
        raise HTTPException(status_code=403, detail="Not authorized to complete bookings")

    now = datetime.now(timezone.utc).isoformat()

    if not supabase:
        raise HTTPException(status_code=503, detail="Database connection unavailable")

    existing_rows = _rows(supabase.table("bookings").select("*").eq("id", booking_id).limit(1).execute())
    if not existing_rows:
        raise HTTPException(status_code=404, detail="Booking not found")
    existing_bk = existing_rows[0]
    if not _is_booking_owner(existing_bk, current_user):
        raise HTTPException(status_code=403, detail="You are not the assigned provider for this booking")

    from app.services.payment_controls import is_booking_payment_access_allowed
    ok, reason = is_booking_payment_access_allowed(existing_bk)
    if not ok:
        raise HTTPException(status_code=402, detail=reason)

    # Enforce same doorstep arrival OTP guard as PATCH /status.
    active_dispatch = _active_dispatch_for_booking(booking_id)
    if active_dispatch:
        d_id = active_dispatch.get("id")
        d_status = (active_dispatch.get("status") or "").lower()
        if d_status not in ("in_progress", "completed"):
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Cannot complete doorstep visit before OTP verification. "
                    f"Use /api/dispatch/{d_id}/verify-otp first."
                ),
            )

    # Delegate physiotherapy completion so 80% wallet credit, cash_on_visit
    # receivable logging, session logs, and notifications stay consistent.
    if (existing_bk.get("service_type") or "").lower() == "physiotherapy":
        from app.routers.physio import complete_physio_session
        physio_out = await complete_physio_session(
            booking_id=booking_id,
            body=None,
            current_user=current_user,
        )
        return APIResponse(success=True, message="Physiotherapy session completed", data=physio_out)

    # Delegate home nursing completion so OTP checks, optimistic lock,
    # dispatch sync, 80% wallet credit, and cash_on_visit receivables stay consistent.
    if (existing_bk.get("service_type") or "").lower() == "nurse_visit":
        from app.routers.nurse_visits import complete_nurse_session
        nurse_out = await complete_nurse_session(
            booking_id=booking_id,
            body=None,
            current_user=current_user,
        )
        return APIResponse(success=True, message="Home nursing visit completed", data=nurse_out)

    try:
        result = (
            supabase.table("bookings")
            .update({"status": "completed", "updated_at": now})
            .eq("id", booking_id)
            .execute()
        )
        if result.data:
            _record_booking_history(booking_id, existing_bk.get("status", "confirmed"), "completed", current_user.get("sub"))
            response_data = dict(result.data[0])
            try:
                from app.services.wallet_accrual import accrue_booking_completion
                payout = accrue_booking_completion(booking_id, actor_id=current_user.get("sub"))
                response_data["payout"] = payout
            except Exception as accrual_err:
                logger.error(f"Wallet accrual failed on complete for booking {booking_id}: {accrual_err}")
                response_data["payout"] = {"success": False, "wallet_credited": False, "error": str(accrual_err)}
            if existing_bk.get("patient_id"):
                try:
                    from app.services.notification_engine import NotificationEngine
                    await NotificationEngine.send_multi(
                        user_id=existing_bk["patient_id"],
                        channels=["in_app", "push"],
                        title="Session Completed" if role == "physiotherapist" else "Consultation Completed",
                        body=(
                            f"Your session has been marked completed by your {role}."
                            if role in ("physiotherapist", "dietitian", "nurse")
                            else "Your appointment has been marked completed by your doctor. Check Health Records for your summary."
                        ),
                        data={"booking_id": booking_id, "type": "booking_completed", "action_url": "/dashboard/patient"},
                    )
                except Exception:
                    pass
            return APIResponse(success=True, message="Booking completed", data=response_data)
    except Exception as e:
        logger.error(f"Supabase complete failed: {e}")
        raise HTTPException(status_code=500, detail="Failed to complete booking")

    raise HTTPException(status_code=404, detail="Booking not found")


@router.post("/{booking_id}/home-visit-update", response_model=APIResponse)
async def update_home_visit_progress(
    booking_id: str,
    req: HomeVisitUpdateRequest,
    current_user: dict = Depends(get_current_user),
):
    """Allow an assigned doctor/provider to broadcast home-visit ETA, arrival, or completion."""
    if not supabase:
        raise HTTPException(status_code=503, detail="Database connection unavailable")
    rows = _rows(supabase.table("bookings").select("*").eq("id", booking_id).limit(1).execute())
    if not rows:
        raise HTTPException(status_code=404, detail="Booking not found")
    bk = rows[0]
    if not _is_booking_owner(bk, current_user):
        raise HTTPException(status_code=403, detail="Not authorized for this booking")

    from app.services.payment_controls import is_booking_payment_access_allowed
    ok, reason = is_booking_payment_access_allowed(bk)
    if not ok:
        raise HTTPException(status_code=402, detail=reason)

    stage = (req.stage or "").strip().lower()
    if stage not in ("en_route", "arrived", "completed"):
        raise HTTPException(status_code=400, detail="stage must be 'en_route', 'arrived', or 'completed'")

    # Close OTP bypass: if this booking is backed by an active dispatch_requests row,
    # require using the dispatch lifecycle & OTP endpoints instead of bypassing OTP here.
    active_dispatch = _active_dispatch_for_booking(booking_id)
    if active_dispatch:
        d_id = active_dispatch.get("id")
        raise HTTPException(
            status_code=409,
            detail=(
                f"This doorstep visit is managed by dispatch {d_id}. "
                f"Use /api/dispatch/{d_id}/update-status for en_route/arrived and "
                f"/api/dispatch/{d_id}/verify-otp before completing the visit."
            ),
        )

    new_status = "completed" if stage == "completed" else "in_progress"
    now = datetime.now(timezone.utc).isoformat()
    supabase.table("bookings").update({"status": new_status, "updated_at": now}).eq("id", booking_id).execute()
    _record_booking_history(booking_id, bk.get("status", "confirmed"), new_status, current_user.get("sub"))
    payout = None
    if new_status == "completed":
        try:
            from app.services.wallet_accrual import accrue_booking_completion
            payout = accrue_booking_completion(booking_id, actor_id=current_user.get("sub"))
        except Exception as accrual_err:
            logger.error(f"Wallet accrual failed on home-visit completed for booking {booking_id}: {accrual_err}")
            payout = {"success": False, "wallet_credited": False, "error": str(accrual_err)}

    prov_role = (
        bk.get("provider_type")
        or ("physiotherapist" if bk.get("service_type") == "physiotherapy" else "")
        or current_user.get("role")
        or "doctor"
    ).lower()
    role_label_map = {
        "physiotherapist": "Physiotherapist",
        "dietitian": "Dietitian",
        "nurse": "Nurse",
        "phlebotomist": "Phlebotomist",
        "dentist": "Dentist",
        "doctor": "Doctor",
    }
    role_label = role_label_map.get(prov_role, "Care Provider")
    raw_name = (current_user.get("name") or f"Your {role_label}").strip()
    if prov_role in ("doctor", "dentist"):
        display_name = raw_name if raw_name.startswith("Dr.") or raw_name.startswith("Your ") else f"Dr. {raw_name}"
    else:
        display_name = raw_name

    if stage == "en_route":
        eta_label = f"{req.eta_minutes} mins" if req.eta_minutes else "soon"
        p_title = f"{role_label} En Route — ETA {eta_label}"
        p_body = f"{display_name} is on the way for your doorstep home visit (ETA {eta_label})."
    elif stage == "arrived":
        p_title = f"{role_label} Has Arrived"
        p_body = f"{display_name} has arrived at your doorstep for your home visit."
    else:
        p_title = "Home Visit Completed"
        p_body = f"Your home visit with {display_name} is complete."

    if bk.get("patient_id"):
        try:
            from app.services.notification_engine import NotificationEngine
            await NotificationEngine.send_multi(
                user_id=bk["patient_id"],
                channels=["in_app", "push"],
                title=p_title,
                body=p_body,
                data={
                    "booking_id": booking_id,
                    "type": f"home_visit_{stage}",
                    "eta_minutes": req.eta_minutes,
                    "action_url": "/dashboard/patient",
                },
            )
        except Exception as ne:
            logger.warning(f"Home visit ETA notification failed: {ne}")

    resp_payload = {"booking_id": booking_id, "status": new_status, "stage": stage, "eta_minutes": req.eta_minutes}
    if payout is not None:
        resp_payload["payout"] = payout
    return APIResponse(
        success=True,
        message=p_title,
        data=resp_payload,
    )


@router.get("/{booking_id}", response_model=APIResponse)
async def get_booking_details(
    booking_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Fetch details of a specific booking with patient demographics."""
    if not supabase:
        raise HTTPException(status_code=404, detail="Booking not found")

    try:
        res = supabase.table("bookings").select("*").eq("id", booking_id).limit(1).execute()
        rows = _rows(res)
        if not rows:
            raise HTTPException(status_code=404, detail="Booking not found")
        b = rows[0]
        if not _can_view_booking(b, current_user):
            raise HTTPException(status_code=403, detail="Access denied to this booking")

        # Attach patient details using real users columns (mobile, date_of_birth)
        patient_id = b.get("patient_id")
        if patient_id:
            u_res = (
                supabase.table("users")
                .select("id, full_name, email, mobile, gender, date_of_birth")
                .eq("id", patient_id)
                .limit(1)
                .execute()
            )
            u_rows = _rows(u_res)
            if u_rows:
                u = u_rows[0]
                b["patient_name"] = u.get("full_name") or b.get("patient_name") or "Patient"
                b["patient_email"] = u.get("email") or ""
                b["patient_mobile"] = u.get("mobile") or u.get("phone") or ""
                age_val = u.get("age")
                if age_val is None and u.get("date_of_birth"):
                    try:
                        from datetime import date as _date
                        dob = _date.fromisoformat(str(u["date_of_birth"])[:10])
                        ist_today = (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)).date()
                        age_val = ist_today.year - dob.year - ((ist_today.month, ist_today.day) < (dob.month, dob.day))
                    except Exception:
                        age_val = None
                b["patient_age"] = age_val
                b["patient_gender"] = u.get("gender")

        return APIResponse(success=True, message="Booking details retrieved", data=b)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to fetch booking {booking_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# ─── Booking History (Audit Trail) ────────────────────────────────────────

@router.get("/{booking_id}/history", response_model=APIResponse)
async def get_booking_history(
    booking_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Get the complete status change history for a booking (ownership-gated)."""
    if not supabase:
        raise HTTPException(status_code=503, detail="Database connection unavailable")

    b_res = supabase.table("bookings").select("id, patient_id, provider_id").eq("id", booking_id).limit(1).execute()
    b_rows = _rows(b_res)
    if not b_rows:
        raise HTTPException(status_code=404, detail="Booking not found")
    if not _can_view_booking(b_rows[0], current_user):
        raise HTTPException(status_code=403, detail="Access denied to this booking history")

    try:
        result = (
            supabase.table("booking_history")
            .select("*")
            .eq("booking_id", booking_id)
            .order("created_at", desc=False)
            .execute()
        )
        return APIResponse(
            success=True,
            message="Booking history",
            data={"history": result.data or [], "booking_id": booking_id},
        )
    except Exception as e:
        logger.error(f"Failed to fetch booking history for {booking_id}: {e}")
        raise HTTPException(status_code=500, detail="Failed to fetch booking history")


# ─── Public Endpoint for Booking Page ──────────────────────────────────────

@router.get("/org-services/{org_id}", response_model=APIResponse)
async def get_org_services_for_booking(org_id: str):
    """Fetch tests, packages, and doctors for a specific organization.

    Accepts either organizations.id (the org's internal UUID) or users.id
    (the provider_user_id from the marketplace). When given a user_id, resolves
    the correct org_id transparently.
    """
    if not supabase:
        return APIResponse(success=True, message="Services fetched", data={"services": [], "packages": [], "doctors": []})

    try:
        # Resolve org_id from user_id if needed — the marketplace search pages
        # link with ?org=<provider_user_id>, but the org tables key on
        # organizations.id.
        try:
            resolved = supabase.table("organizations").select("id").eq("user_id", org_id).limit(1).execute()
            if resolved.data:
                org_id = resolved.data[0]["id"]
        except Exception:
            pass

        # This route is public and takes an id straight off the URL, so it was
        # the one way to reach a centre the marketplace filters out. A centre
        # that is not verified is not bookable, and listing its services to a
        # patient presents it as one that is.
        #
        # Deliberately outside the try above: if we cannot establish that the
        # centre is verified, we withhold the listing rather than fall through
        # to it. Failing open here would defeat the check entirely.
        empty = {"services": [], "packages": [], "doctors": [], "timings": []}
        try:
            status_row = _rows(
                supabase.table("organizations")
                .select("id, user_id, organization_name, organization_type, verification_status, head_of_institution, operating_hours, created_at")
                .or_(f"id.eq.{org_id},user_id.eq.{org_id}")
                .limit(1).execute()
            )
        except Exception as e:
            logger.warning(f"Could not read verification for org {org_id}: {e}")
            return APIResponse(
                success=True,
                message="Could not confirm this centre right now. Please retry.",
                data=empty,
            )
        if not status_row or status_row[0].get("verification_status") != "verified":
            return APIResponse(
                success=True,
                message="This centre is not currently accepting bookings.",
                data=empty,
            )

        org_info = status_row[0]
        actual_org_id = org_info["id"]

        # Fetch organization details (address, coordinates, timings)
        org_details = {}
        try:
            user_res = _rows(
                supabase.table("users")
                .select("full_name, email, mobile, address, city, district, state, pincode")
                .eq("id", org_info.get("user_id", "")).limit(1).execute()
            )
            user_info = user_res[0] if user_res else {}
            org_details = {
                "id": actual_org_id,
                "user_id": org_info.get("user_id"),
                "name": org_info.get("organization_name") or user_info.get("full_name", ""),
                "organization_type": org_info.get("organization_type", "clinic"),
                "head_of_institution": org_info.get("head_of_institution") or "",
                "address": user_info.get("address") or "",
                "city": user_info.get("city") or "",
                "district": user_info.get("district") or "",
                "state": user_info.get("state") or "",
                "pincode": user_info.get("pincode") or "",
                "phone": user_info.get("mobile") or "",
                "operating_hours": org_info.get("operating_hours") or "",
            }
        except Exception as oe:
            logger.warning(f"Could not load full org details for {org_id}: {oe}")

        # Fetch active services
        services_res = supabase.table("organization_services").select("*").eq("organization_id", actual_org_id).eq("is_active", True).execute()
        services = services_res.data or []
        
        # Fetch active packages (graceful fallback if table missing)
        packages = []
        try:
            packages_res = supabase.table("organization_packages").select("*").eq("organization_id", actual_org_id).eq("is_active", True).execute()
            packages = packages_res.data or []
        except Exception:
            pass
        
        # Fetch active doctors (graceful fallback)
        doctors = []
        try:
            doctors_res = (
                supabase.table("organization_doctors")
                .select("*, doctors(id, specialization, consultation_mode, years_of_experience, qualification, consultation_fee), users!doctor_user_id(id, full_name, email, mobile)")
                .eq("organization_id", actual_org_id)
                .eq("is_active", True)
                .execute()
            )
            docs_raw = doctors_res.data or []

            doc_uids = [d.get("doctor_user_id") for d in docs_raw if d.get("doctor_user_id")]
            doc_avails_map = {}
            if doc_uids:
                try:
                    av_res = (
                        supabase.table("doctor_availability")
                        .select("doctor_id, day_of_week, start_time, end_time, slot_duration_minutes, consultation_mode, organization_id, template_group_id, location_name, location_address")
                        .in_("doctor_id", doc_uids)
                        .eq("consultation_mode", "in_person")
                        .eq("is_active", True)
                        .execute()
                    )
                    for av in (av_res.data or []):
                        doc_avails_map.setdefault(av["doctor_id"], []).append(av)
                except Exception:
                    pass

            # Format doctors
            for d in docs_raw:
                user = d.get("users", {}) or {}
                doc = d.get("doctors", {}) or {}
                doc_user_id = d.get("doctor_user_id") or user.get("id") or d.get("doctor_id")
                d_avails = doc_avails_map.get(doc_user_id, [])

                # Branches are resolved below, once the branch list is loaded.
                doc_branch_ids: list = []
                branch_shifts: list = []

                doctors.append({
                    "doctor_id": d.get("doctor_id") or doc.get("id") or doc_user_id,
                    "doctor_user_id": doc_user_id,
                    "name": user.get("full_name", ""),
                    "specialization": d.get("specialization") or doc.get("specialization", ""),
                    "qualification": doc.get("qualification", ""),
                    "experience_years": doc.get("years_of_experience", 0),
                    "consultation_mode": doc.get("consultation_mode", "both"),
                    "consultation_fee": d.get("consultation_fee") or doc.get("consultation_fee") or 500,
                    "assigned_branches": doc_branch_ids,
                    "branch_shifts": branch_shifts,
                    "availability": d_avails,
                    "slot_duration_minutes": d_avails[0].get("slot_duration_minutes", 10) if d_avails else 10,
                })
        except Exception as e:
            logger.error(f"Error fetching doctors: {e}")

        # Fetch organization operating hours (timings)
        timings = []
        try:
            timings_res = supabase.table("organization_timings").select("*").eq("organization_id", actual_org_id).order("day_of_week").execute()
            timings = timings_res.data or []
        except Exception:
            pass

        # Fetch physical branches
        branches = []
        try:
            b_res = (
                supabase.table("provider_branches")
                .select("id, name, address, city, phone, is_active")
                .eq("provider_user_id", org_info.get("user_id", ""))
                .eq("is_active", True)
                .order("created_at")
                .execute()
            )
            branches = b_res.data or []
        except Exception as be:
            logger.warning(f"Failed to fetch branches in get_org_services_for_booking: {be}")

        main_branch = {
            "id": "main",
            "branch_id": "main",
            "name": f"{org_details.get('name', 'Facility')} (Main Facility)",
            "address": org_details.get("address") or "",
            "city": org_details.get("city") or "Visakhapatnam",
            "phone": org_details.get("phone") or "",
            "operating_hours": org_details.get("operating_hours") or "",
            "is_main_branch": True,
        }
        all_branches = [main_branch] + [b for b in branches if b.get("name") != main_branch["name"]]

        # Which branch each doctor actually works at. A doctor with no walk-in
        # shift here gets no branch, so the booking page says "no doctors are
        # available at this branch" instead of offering invented hours.
        from app.services.doctor_branches import doctor_branch_shifts
        for doc_entry in doctors:
            doc_entry["assigned_branches"], doc_entry["branch_shifts"] = doctor_branch_shifts(
                doc_entry.get("availability") or [], actual_org_id,
                org_info.get("organization_name") or org_details.get("name"), all_branches,
            )

        return APIResponse(
            success=True,
            message="Organization services fetched",
            data={
                "organization": org_details,
                "services": services,
                "packages": packages,
                "doctors": doctors,
                "timings": timings,
                "branches": all_branches,
                "branch_count": len(all_branches),
            }
        )
    except Exception as e:
        logger.error(f"Error fetching org services for booking: {e}")
        return APIResponse(success=False, message="Failed to fetch services", data={"organization": {}, "services": [], "packages": [], "doctors": [], "timings": []})


@router.get("/provider/today", response_model=APIResponse)
@router.get("/provider/schedule", response_model=APIResponse)
async def get_provider_today_bookings(
    timeframe: str = Query("today"),
    date: Optional[str] = Query(None),
    current_user: dict = Depends(get_current_user),
):
    """Bookings for the authenticated provider with timeframe filtering (today, tomorrow, upcoming, all)."""
    role = current_user.get("role")
    if role not in (
        "doctor", "nurse", "phlebotomist", "organization", "admin",
        # Dietitians and physiotherapists take bookings like any other
        # consulting provider; omitting them here 403'd their own appointment
        # list, which is why both dashboards were showing a hardcoded one.
        "dietitian", "physiotherapist",
    ):
        raise HTTPException(status_code=403, detail="Not a provider account")

    if not supabase:
        raise HTTPException(status_code=503, detail="Database connection unavailable")

    try:
        auto_expire_stale_bookings()
        from app.services.appointment_alerts import AppointmentAlertService
        import asyncio
        asyncio.create_task(AppointmentAlertService.run_appointment_alerts_pass())
    except Exception as e:
        logger.debug(f"Provider sweep notice: {e}")

    # slot_start is stored with an explicit +05:30 offset, so bound the day in
    # IST rather than UTC or the evening slots land on the wrong date.
    ist_today = (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)).date()
    day_start = f"{ist_today.isoformat()}T00:00:00+05:30"
    day_end = f"{ist_today.isoformat()}T23:59:59+05:30"

    range_start = day_start
    range_end = day_end

    if date:
        range_start = f"{date}T00:00:00+05:30"
        range_end = f"{date}T23:59:59+05:30"
    elif timeframe == "tomorrow":
        ist_tomorrow = ist_today + timedelta(days=1)
        range_start = f"{ist_tomorrow.isoformat()}T00:00:00+05:30"
        range_end = f"{ist_tomorrow.isoformat()}T23:59:59+05:30"
    elif timeframe == "upcoming":
        range_start = day_start
        range_end = f"{(ist_today + timedelta(days=14)).isoformat()}T23:59:59+05:30"
    elif timeframe == "all":
        range_start = None
        range_end = None

    try:
        doc_profile_id = None
        org_linked_provider_ids = []
        if role in ("doctor", "physiotherapist"):
            _tbl = "doctors" if role == "doctor" else "physiotherapists"
            try:
                p_rows = _rows(
                    supabase.table(_tbl).select("id").eq("user_id", current_user["sub"]).execute()
                )
                if p_rows and "slot_start" not in p_rows[0]:
                    p_id = p_rows[0].get("id")
                    if p_id and p_id != current_user["sub"]:
                        doc_profile_id = p_id
            except Exception:
                pass
        elif role == "organization":
            try:
                org_rows = _rows(
                    supabase.table("organizations").select("id").eq("user_id", current_user["sub"]).execute()
                )
                org_id = org_rows[0]["id"] if org_rows else None
                org_linked_provider_ids = [current_user["sub"]]
                if org_id and org_id != current_user["sub"]:
                    org_linked_provider_ids.append(org_id)
                if org_id:
                    l_docs = _rows(
                        supabase.table("organization_doctors").select("doctor_id, doctor_user_id").eq("organization_id", org_id).eq("is_active", True).execute()
                    )
                    for ld in l_docs:
                        if ld.get("doctor_user_id"):
                            org_linked_provider_ids.append(ld["doctor_user_id"])
                        if ld.get("doctor_id"):
                            org_linked_provider_ids.append(ld["doctor_id"])
            except Exception as oe:
                logger.warning(f"Failed to query linked doctors for org roster: {oe}")

        b_query = supabase.table("bookings").select("*")
        if doc_profile_id:
            b_query = b_query.or_(f"provider_id.eq.{current_user['sub']},provider_id.eq.{doc_profile_id}")
        elif role == "organization" and org_linked_provider_ids:
            unique_ids = list(set(org_linked_provider_ids))
            b_query = b_query.in_("provider_id", unique_ids)
        else:
            b_query = b_query.eq("provider_id", current_user["sub"])

        all_provider_bookings = _rows(b_query.order("slot_start").execute())

        # Filter in Python so on-demand physio bookings whose slot_start IS NULL
        # are included (matching created_at IST date or active status).
        bookings = []
        for bk in all_provider_bookings:
            s_start = bk.get("slot_start")
            if s_start:
                if range_start and s_start < range_start:
                    continue
                if range_end and s_start > range_end:
                    continue
                bookings.append(bk)
            else:
                if not range_start and not range_end:
                    bookings.append(bk)
                    continue
                c_ist = _extract_ist_date_str(bk.get("created_at"))
                target_d_str = date or (ist_today.isoformat() if timeframe == "today" else None)
                if target_d_str and c_ist == target_d_str:
                    bookings.append(bk)
                elif timeframe == "upcoming" and (bk.get("status") or "").lower() not in ("cancelled", "completed", "expired"):
                    bookings.append(bk)
    except Exception as e:
        logger.error(f"Failed to load today's bookings for {current_user['sub']}: {e}")
        raise HTTPException(status_code=503, detail="Could not load today's bookings")

    bookings = _enrich_bookings_with_patient_info(bookings)

    # For organizations, also resolve provider/doctor names if bookings are for linked doctors
    if role == "organization":
        provider_ids = [b["provider_id"] for b in bookings if b.get("provider_id")]
        if provider_ids:
            try:
                doc_users = _rows(
                    supabase.table("users")
                    .select("id, full_name")
                    .in_("id", list(set(provider_ids)))
                    .execute()
                )
                doc_name_by_id = {u["id"]: u["full_name"] for u in doc_users}
                for b in bookings:
                    if b.get("provider_id") in doc_name_by_id:
                        b["doctor_name"] = doc_name_by_id[b["provider_id"]]
            except Exception as de:
                logger.warning(f"Could not attach doctor names to org bookings: {de}")

    return APIResponse(
        success=True,
        message=f"{len(bookings)} booking(s) found",
        data={"bookings": bookings, "date": ist_today.isoformat(), "timeframe": timeframe},
    )


# ─── Diagnostic Booking Workflow: Request → Review → Allot → Accept ──────

@router.get("/pending-review", response_model=APIResponse)
async def get_pending_review_bookings(current_user: dict = Depends(get_current_user)):
    """Get all bookings with PENDING_REVIEW status for this organization."""
    role = current_user.get("role")
    if role not in ("organization", "staff", "admin"):
        raise HTTPException(status_code=403, detail="Only organization staff can view pending reviews")

    user_id = current_user["sub"]
    org_id = None

    if role == "staff":
        staff_profile = _get_staff_profile(user_id)
        if not staff_profile:
            raise HTTPException(status_code=404, detail="Staff profile not found")
        org_id = staff_profile.get("linked_organization_id")
    elif role == "organization":
        # Look up the actual organization ID from the organizations table
        if supabase:
            try:
                org_result = supabase.table("organizations").select("id").eq("user_id", user_id).execute()
                if org_result.data:
                    org_id = org_result.data[0]["id"]
                else:
                    logger.warning(f"No organization found for user_id={user_id}")
            except Exception as e:
                logger.error(f"Error looking up org for user {user_id}: {e}")
    elif role == "admin":
        org_id = user_id  # Admin can see all — handled separately if needed

    if not org_id:
        return APIResponse(
            success=True,
            message="No organization linked to this account",
            data={"bookings": [], "total": 0}
        )

    pending_bookings = []
    try:
        result = (
            supabase.table("bookings")
            .select("*")
            .eq("provider_id", org_id)
            .eq("status", "pending_review")
            .order("created_at", desc=True)
            .execute()
        )
        pending_bookings = result.data or []
        if pending_bookings:
            pending_bookings = _enrich_bookings_with_patient_info(pending_bookings)
    except Exception as e:
        logger.error(f"Failed to fetch pending reviews: {e}")
        raise HTTPException(status_code=503, detail="Database service unavailable")

    return APIResponse(
        success=True,
        message="Pending review bookings",
        data={"bookings": pending_bookings, "total": len(pending_bookings)}
    )


@router.post("/{booking_id}/allot-slot", response_model=APIResponse)
async def allot_slot(
    booking_id: str,
    allotment: SlotAllotment,
    current_user: dict = Depends(get_current_user),
):
    """Organization allots a specific time slot to a pending diagnostic booking."""
    role = current_user.get("role")
    if role not in ("organization", "staff", "admin"):
        raise HTTPException(status_code=403, detail="Only organization staff can allot slots")

    now = datetime.now(timezone.utc).isoformat()

    # Find the booking
    try:
        result = supabase.table("bookings").select("*").eq("id", booking_id).execute()
        booking = result.data[0] if result.data else None
    except Exception as e:
        logger.error(f"Failed to query booking: {e}")
        raise HTTPException(status_code=503, detail="Database service unavailable")

    if not booking:
        raise HTTPException(status_code=404, detail="Booking not found")

    if booking.get("status") not in ("pending_review", "slot_rejected"):
        raise HTTPException(
            status_code=400,
            detail=f"Cannot allot slot to a booking with status '{booking.get('status')}'."
        )

    # Build the allotted slot datetime using the preferred date
    preferred_date = booking.get("preferred_date", booking.get("slot_start", "")[:10])
    allotted_start = f"{preferred_date}T{allotment.allotted_start_time}:00+05:30"
    allotted_end = f"{preferred_date}T{allotment.allotted_end_time}:00+05:30"

    update_data = {
        "status": BookingStatus.SLOT_ALLOTTED.value,
        "slot_start": allotted_start,
        "slot_end": allotted_end,
        "updated_at": now,
    }
    if allotment.message:
        existing_notes = booking.get("notes", "")
        update_data["notes"] = f"{existing_notes}\n[Org] {allotment.message}".strip()

    try:
        supabase.table("bookings").update(update_data).eq("id", booking_id).execute()
    except Exception as e:
        logger.error(f"Failed to allot slot: {e}")
        raise HTTPException(status_code=500, detail="Failed to allot slot")

    _record_booking_history(
        booking_id, booking.get("status", "pending_review"),
        "slot_allotted", current_user.get("sub"),
        f"Allotted: {allotment.allotted_start_time} - {allotment.allotted_end_time}"
    )

    return APIResponse(
        success=True,
        message=f"Slot allotted: {allotment.allotted_start_time} - {allotment.allotted_end_time}. Waiting for patient response.",
        data={
            "booking_id": booking_id,
            "allotted_start": allotted_start,
            "allotted_end": allotted_end,
            "status": "slot_allotted",
        }
    )


@router.post("/{booking_id}/respond-slot", response_model=APIResponse)
async def respond_to_slot(
    booking_id: str,
    response: SlotResponseSchema,
    current_user: dict = Depends(get_current_user),
):
    """Patient accepts or rejects an allotted time slot."""
    if current_user.get("role") != "patient":
        raise HTTPException(status_code=403, detail="Only patients can respond to slot allotments")

    now = datetime.now(timezone.utc).isoformat()

    # Find the booking
    try:
        result = supabase.table("bookings").select("*").eq("id", booking_id).execute()
        booking = result.data[0] if result.data else None
    except Exception as e:
        logger.error(f"Failed to query booking: {e}")
        raise HTTPException(status_code=503, detail="Database service unavailable")

    if not booking:
        raise HTTPException(status_code=404, detail="Booking not found")

    if booking.get("patient_id") != current_user["sub"]:
        raise HTTPException(status_code=403, detail="Not your booking")

    if booking.get("status") != "slot_allotted":
        raise HTTPException(status_code=400, detail="This booking does not have a pending slot allotment")

    if response.accepted:
        new_status = BookingStatus.CONFIRMED.value
        message = "Slot accepted! Your booking is now confirmed."
    else:
        new_status = BookingStatus.SLOT_REJECTED.value
        message = "Slot declined. The centre will assign a new time slot."

    update_data = {"status": new_status, "updated_at": now}
    if response.reason:
        existing_notes = booking.get("notes", "")
        update_data["notes"] = f"{existing_notes}\n[Patient] Declined: {response.reason}".strip()

    try:
        supabase.table("bookings").update(update_data).eq("id", booking_id).execute()
    except Exception as e:
        logger.error(f"Failed to respond to slot: {e}")
        raise HTTPException(status_code=500, detail="Failed to process response")

    _record_booking_history(
        booking_id, "slot_allotted", new_status, current_user.get("sub"),
        f"{'Accepted' if response.accepted else 'Rejected'}: {response.reason or ''}"
    )

    return APIResponse(success=True, message=message, data={"status": new_status, "booking_id": booking_id})


@router.post("/{booking_id}/cancel")
async def cancel_booking(booking_id: str, current_user: dict = Depends(get_current_user)):
    """
    Cancel a booking based on industry-standard cancellation policies.
    - Free cancellation if 'pending' or 'searching'.
    - 5-min grace period if 'provider_accepted'.
    - Fee applies if 'en_route' or late 'provider_accepted'.
    - Blocked if 'arrived', 'in_progress', 'completed'.
    """
    user_id = current_user["sub"]
    
    if not supabase:
        return APIResponse(success=True, message="Simulated cancellation", data={"status": "cancelled"})
        
    # 1. Fetch booking
    try:
        b_res = supabase.table("bookings").select("*").eq("id", booking_id).execute()
        booking = b_res.data[0] if b_res.data else None
    except Exception as e:
        logger.error(f"Failed to query booking for cancellation: {e}")
        raise HTTPException(status_code=503, detail="Database service unavailable")
        
    if not booking:
        raise HTTPException(status_code=404, detail="Booking not found")

    # Delegate physiotherapy cancellations to the unified IST appointment-time-relative
    # policy (cascades dispatch + consultations + role-accurate provider alerts).
    if (booking.get("service_type") or "").lower() == "physiotherapy":
        from app.services.physio_dispatch import PhysioDispatchService, PhysioServiceError
        try:
            res = await PhysioDispatchService.cancel_physio_booking(
                booking_id=booking_id,
                actor_user_id=user_id,
                actor_role=(current_user.get("role") or "patient").lower(),
                cancel_series=False,
                reason="Cancelled via booking endpoint",
            )
            return APIResponse(
                success=True,
                message=res.get("message", "Physiotherapy booking cancelled."),
                data=res,
            )
        except PhysioServiceError as pe:
            raise HTTPException(status_code=pe.status_code, detail=pe.message)

    if booking.get("patient_id") != user_id:
        raise HTTPException(status_code=403, detail="Not authorized to cancel this booking")
        
    current_status = booking.get("status")

    # The booking stays provider_accepted while the collector is on the way
    # or at the door; the dispatch row carries that finer step, and the
    # policy below (fee when en route, blocked once arrived) depends on it.
    if current_status in ("provider_accepted", "confirmed"):
        try:
            live = _rows(
                supabase.table("dispatch_requests").select("status")
                .eq("booking_id", booking_id)
                .in_("status", ["en_route", "arrived", "in_progress", "completed", "samples_delivered_to_lab"])
                .limit(1).execute()
            )
            if live:
                current_status = live[0]["status"]
        except Exception as d_err:
            logger.warning(f"cancel_booking: dispatch lookup for {booking_id} failed: {d_err}")

    if current_status in ["cancelled", "completed", "arrived", "in_progress", "samples_delivered_to_lab"]:
        raise HTTPException(status_code=400, detail=f"Cannot cancel a booking that is currently {current_status}")
        
    # 2. Enforce Cancellation Policy (Grace Period vs Fee)
    fee_applied = False
    penalty_amount = 0
    
    if current_status in ["provider_accepted", "en_route", "confirmed"]:
        # Check time since booking created (Using created_at for MVP)
        created_at_str = booking.get("created_at")
        if created_at_str:
            try:
                # Handle ISO format with Z
                created_at = datetime.fromisoformat(created_at_str.replace('Z', '+00:00'))
                elapsed_mins = (datetime.now(timezone.utc) - created_at).total_seconds() / 60
                
                if current_status == "en_route" or elapsed_mins > 5:
                    fee_applied = True
                    total_price = booking.get("total_price") or 0
                    penalty_amount = round(float(total_price) * 0.20, 2) # 20% industry standard fee
            except Exception as e:
                logger.error(f"Error parsing date for cancellation: {e}")
                fee_applied = True # Safe fallback if date parsing fails

    # 3. Update Booking
    update_data = {"status": "cancelled"}
    notes = "Cancelled by patient."
    if fee_applied:
        notes += f" Cancellation fee applied (Late Cancellation / En Route). Penalty: ₹{penalty_amount}."
        update_data["notes"] = booking.get("notes", "") + f"\n[{datetime.now(_IST).isoformat()}] {notes}"
        
        # Deduct penalty directly from total_price for accounting purposes (or we could store it separately if a cancellation_fee column existed)
        # We will keep total_price intact for history, and just add it to notes.
        
    try:
        supabase.table("bookings").update(update_data).eq("id", booking_id).execute()
        
        # 4. Cancel related live_dispatch if it exists
        try:
            d_req_res = (
                supabase.table("dispatch_requests")
                .select("assigned_provider_id")
                .eq("booking_id", booking_id)
                .execute()
            )
            assigned_provider_ids = [
                row["assigned_provider_id"] for row in (d_req_res.data or [])
                if row.get("assigned_provider_id")
            ]

            supabase.table("dispatch_requests").update({"status": "cancelled"}).eq("booking_id", booking_id).execute()

            # A phlebotomist who already accepted this task needs to know it's
            # off, or they'll keep it sitting in their active tasks list.
            for provider_id in assigned_provider_ids:
                try:
                    from app.services.notification_engine import NotificationEngine
                    await NotificationEngine.send(
                        user_id=provider_id,
                        channel="in_app",
                        title="Booking cancelled",
                        body="The patient cancelled this booking. It has been removed from your active tasks.",
                        data={"booking_id": booking_id, "status": "cancelled"},
                    )
                except Exception as notify_err:
                    logger.warning(f"Failed to notify provider {provider_id} of booking {booking_id} cancellation: {notify_err}")
        except Exception as e:
            logger.warning(f"Failed to cancel dispatch request: {e}")

        # Cancel the tubes too. The cascade stopped at dispatch_requests, so
        # the booking's samples stayed pending_collection for ever: they kept
        # showing on the patient's status rail as a live collection, kept
        # counting toward the processing centre's expected intake, and stayed
        # scannable at the doorstep. Only UNCOLLECTED tubes are voided -- a
        # tube already drawn is a physical specimen in someone's hand and an
        # app cancellation does not make it disappear.
        try:
            sample_ids_to_cancel = set()
            uncollected_direct = _rows(
                supabase.table("samples")
                .select("id")
                .eq("booking_id", booking_id)
                .eq("status", "pending_collection")
                .execute()
            )
            for r in uncollected_direct:
                if r.get("id"):
                    sample_ids_to_cancel.add(r["id"])

            # Also check booking_subjects belonging to this booking
            bs_rows = _rows(
                supabase.table("booking_subjects")
                .select("id")
                .eq("booking_id", booking_id)
                .execute()
            )
            bs_ids = [r["id"] for r in bs_rows if r.get("id")]
            if bs_ids:
                uncollected_via_subject = _rows(
                    supabase.table("samples")
                    .select("id")
                    .in_("booking_subject_id", bs_ids)
                    .eq("status", "pending_collection")
                    .execute()
                )
                for r in uncollected_via_subject:
                    if r.get("id"):
                        sample_ids_to_cancel.add(r["id"])

            for sid in sample_ids_to_cancel:
                supabase.table("samples").update({"status": "cancelled"}) \
                    .eq("id", sid).eq("status", "pending_collection").execute()
                try:
                    supabase.table("sample_events").insert({
                        "id": str(uuid.uuid4()),
                        "sample_id": sid,
                        "event": "cancelled",
                        "actor_id": user_id,
                        "actor_role": current_user.get("role", "patient"),
                        "notes": "Booking cancelled by the patient.",
                        "created_at": datetime.now(timezone.utc).isoformat(),
                    }).execute()
                except Exception as ev_err:
                    logger.error(f"Cancel custody event failed for {sid}: {ev_err}")
            if sample_ids_to_cancel:
                logger.info(
                    f"Cancelled {len(sample_ids_to_cancel)} uncollected sample(s) for booking {booking_id}"
                )
        except Exception as e:
            logger.error(f"Failed to cancel samples for booking {booking_id}: {e}")

        _record_booking_history(booking_id, current_status, "cancelled", changed_by=user_id, notes=notes)

        refund_result = None
        pay_st_l = (booking.get("payment_status") or "").lower()
        if pay_st_l in ("paid", "qr_submitted_unverified"):
            try:
                from app.services.payment import PaymentService
                refund_result = PaymentService.initiate_refund(
                    booking_id=booking_id,
                    reason=notes,
                    actor_id=user_id,
                    actor_role=(current_user.get("role") or "patient").lower(),
                    cancel_fee_override=float(penalty_amount or 0) if pay_st_l == "paid" else 0.0,
                )
            except Exception as rf_err:
                logger.warning(f"Refund/check initiation failed for cancelled booking {booking_id}: {rf_err}")
                refund_result = {"success": False, "status": "failed", "error": str(rf_err)}

        return APIResponse(
            success=True,
            message=f"Booking cancelled successfully. {'A cancellation fee will be applied.' if fee_applied else 'No fee applied.'}",
            data={
                "status": "cancelled",
                "fee_applied": fee_applied,
                "fee_amount": penalty_amount,
                "refund": refund_result,
            },
        )
    except Exception as e:
        logger.error(f"Failed to cancel booking: {e}")
        raise HTTPException(status_code=500, detail="Failed to process cancellation")
