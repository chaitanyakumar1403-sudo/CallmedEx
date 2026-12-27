"""
End-to-End Home Nursing Dispatch, Scheduling & Coverage Engine — CallMedex

Handles:
1. Canonical Nursing Service Catalog & Authoritative Pricing (NURSE_MASTER_CATALOG + legacy IDs)
2. Locality Coverage & Live Radar Check (Zero PII before acceptance)
3. Time-Slot Generation & Conflict Prevention (Today Urgent <1hr vs Scheduled vs Tomorrow+)
4. Multi-Day / Recurring Series (e.g. Daily Wound Dressing across N days, prefers same nurse)
5. Tiered Dispatch:
   - Immediate / Within 1 Hour Today: Radar broadcast to all free local nurses (online prioritized)
   - Later Today / Tomorrow+: Nearest Full-Time nurse priority -> Part-Time fallback -> City escalation
   - Unanswered / Declined escalation + 90-min pre-slot safety radar
"""
import asyncio
import logging
import math
import re
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from app.database import supabase
from app.services.dispatch_engine import (
    DEFAULT_SEARCH_RADIUS_KM,
    FULL_TIME_PHLEBO_RADIUS_KM,
    URGENT_MAX_OFFERS,
    UniversalDispatchEngine,
    offer_window_minutes,
)
from app.services.email import EmailService
from app.services.scope_catalogs import NURSE_MASTER_CATALOG, compute_commercial_split
from app.utils.db_helpers import _rows
from app.utils.personas import is_test_persona

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))

URGENT_LOOKAHEAD_MINUTES = 90
ADVANCE_OFFER_WINDOW_MINUTES = 30
PENDING_PAYMENT_HOLD_MINUTES = 15
FULL_TIME_NURSE_RADIUS_KM = FULL_TIME_PHLEBO_RADIUS_KM  # 20 km
PART_TIME_NURSE_RADIUS_KM = DEFAULT_SEARCH_RADIUS_KM     # 15 km
CITY_FALLBACK_RADIUS_KM = 35.0
CLOSED_DISPATCH_STATUSES = frozenset({
    "cancelled", "completed", "no_provider", "needs_manual_assignment",
    "expired", "slot_rejected", "no_show",
})


class NurseServiceError(ValueError):
    """Domain error carrying an HTTP status code while staying ValueError-compatible."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _is_stale_pending_payment(booking: dict, ref_utc: Optional[datetime] = None) -> bool:
    """True when a `pending_payment` (or unpaid `pending`) nursing hold has expired."""
    st = (booking.get("status") or "").lower()
    if st not in ("pending_payment", "pending"):
        return False
    if st == "pending" and (booking.get("payment_status") or "").lower() != "pending":
        return False
    created = booking.get("created_at")
    if not created:
        return False
    try:
        c_dt = datetime.fromisoformat(str(created).replace("Z", "+00:00"))
        if c_dt.tzinfo is None:
            c_dt = c_dt.replace(tzinfo=timezone.utc)
        now = ref_utc or datetime.now(timezone.utc)
        return (now - c_dt).total_seconds() >= PENDING_PAYMENT_HOLD_MINUTES * 60
    except Exception:
        return False


def _unlisted_nurse_ids(user_ids: List[str]) -> set:
    """Batch-check provider_settings.is_listed = False; fail closed on DB outage."""
    if not user_ids or not supabase:
        return set()
    try:
        rows = _rows(
            supabase.table("provider_settings")
            .select("provider_user_id, is_listed")
            .in_("provider_user_id", list({u for u in user_ids if u}))
            .execute()
        )
        return {
            r["provider_user_id"]
            for r in rows
            if r.get("provider_user_id") and r.get("is_listed") is False
        }
    except Exception as e:
        logger.error(f"provider_settings visibility lookup failed for nurses: {e}")
        raise NurseServiceError(
            "Could not verify nurse directory visibility. Please retry.",
            status_code=503,
        )

# Legacy short service IDs mapped cleanly onto canonical NURSE_MASTER_CATALOG entries
LEGACY_SERVICE_ALIASES: Dict[str, Dict[str, Any]] = {
    "wound_dressing": {"catalog_id": "nurse_minor_dressing", "duration_minutes": 45},
    "injection": {"catalog_id": "nurse_injection", "duration_minutes": 30},
    "iv_infusion": {"catalog_id": "nurse_iv_cannulation", "duration_minutes": 60},
    "post_operative": {"catalog_id": "nurse_complex_dressing", "duration_minutes": 60},
    "catheter_care": {"catalog_id": "nurse_catheter", "duration_minutes": 45},
    "elderly_care": {"catalog_id": "nurse_shift_12hr", "duration_minutes": 240},
    "pediatric": {"catalog_id": "nurse_vitals", "duration_minutes": 45},
    "general": {"catalog_id": "nurse_vitals", "duration_minutes": 45},
}

DEFAULT_DURATION_BY_ID: Dict[str, int] = {
    "nurse_vitals": 30,
    "nurse_injection": 25,
    "nurse_iv_cannulation": 60,
    "nurse_rbs_monitoring": 25,
    "nurse_minor_dressing": 45,
    "nurse_complex_dressing": 60,
    "nurse_suture_removal": 30,
    "nurse_catheter": 45,
    "nurse_ryles_tube": 45,
    "nurse_tracheostomy": 45,
    "nurse_shift_12hr": 720,
    "nurse_shift_24hr": 1440,
}

# Slot window for scheduled nursing visits (07:00 IST to 21:00 IST, hourly)
NURSE_SLOT_HOURS = list(range(7, 22))


def get_nursing_catalog() -> List[Dict[str, Any]]:
    """Return canonical nursing services enriched with duration_minutes and 80/20 split."""
    out: List[Dict[str, Any]] = []
    for item in NURSE_MASTER_CATALOG:
        price = float(item.get("benchmark_price", 350.0))
        split = compute_commercial_split(price)
        sid = item["id"]
        supports_daily = sid in (
            "nurse_minor_dressing",
            "nurse_complex_dressing",
            "nurse_injection",
            "nurse_iv_cannulation",
            "nurse_vitals",
            "nurse_rbs_monitoring",
            "nurse_tracheostomy",
            "nurse_shift_12hr",
        )
        out.append({
            **item,
            "price": split["gross_price"],
            "nurse_share": split["provider_share_amount"],
            "platform_fee": split["platform_fee_amount"],
            "duration_minutes": DEFAULT_DURATION_BY_ID.get(sid, 45),
            "supports_daily_repeat": supports_daily,
        })
    return out


MAX_SYNC_GEOCODES_PER_LOAD = 2
_GEOCODE_MISS_TTL_SECONDS = 600
_GEOCODE_MISS_CACHE: Dict[str, float] = {}


def _iso_to_ist_date(val: Any) -> str:
    """Convert an ISO UTC/offset timestamp to IST YYYY-MM-DD (preserving plain dates)."""
    if not val:
        return ""
    s = str(val).strip()
    if len(s) == 10 and s[4] == "-" and s[7] == "-":
        return s
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(IST).strftime("%Y-%m-%d")
    except Exception:
        return s[:10]


def _format_address_details_tag(details: Optional[dict]) -> str:
    """Format doorstep details (house/floor/landmark) into a readable note line."""
    if not isinstance(details, dict):
        return ""
    parts = []
    for key, label in (("house", "House"), ("floor", "Floor"), ("landmark", "Landmark")):
        val = str(details.get(key) or "").strip()
        if val:
            parts.append(f"{label}: {val}")
    return f"\nDoorstep details: {', '.join(parts)}" if parts else ""


def extract_address_details_from_notes(notes: Optional[str]) -> Dict[str, str]:
    """Recover structured doorstep details persisted in booking notes."""
    out: Dict[str, str] = {}
    if not notes:
        return out
    for line in str(notes).splitlines():
        if not line.strip().startswith("Doorstep details:"):
            continue
        raw = line.split("Doorstep details:", 1)[1].strip()
        for segment in raw.split(","):
            if ":" not in segment:
                continue
            k, v = segment.split(":", 1)
            kl = k.strip().lower()
            if kl in ("house", "floor", "landmark") and v.strip():
                out[kl] = v.strip()
        break
    return out


def _is_valid_nonzero_coords(lat_val: Any, lng_val: Any) -> bool:
    try:
        fl_lat = float(lat_val)
        fl_lng = float(lng_val)
    except (TypeError, ValueError):
        return False
    return (
        math.isfinite(fl_lat)
        and math.isfinite(fl_lng)
        and -90.0 <= fl_lat <= 90.0
        and -180.0 <= fl_lng <= 180.0
        and not (fl_lat == 0.0 and fl_lng == 0.0)
    )


def resolve_nursing_service(service_id: Optional[str]) -> Optional[Dict[str, Any]]:
    """Resolve canonical or legacy nursing service ID to catalog item."""
    if not service_id:
        return None
    key = service_id.strip().lower()
    catalog = {item["id"]: item for item in get_nursing_catalog()}
    if key in catalog:
        return catalog[key]
    alias = LEGACY_SERVICE_ALIASES.get(key)
    if alias and alias["catalog_id"] in catalog:
        base = dict(catalog[alias["catalog_id"]])
        base["requested_alias"] = key
        base["duration_minutes"] = alias.get("duration_minutes", base["duration_minutes"])
        return base
    # Token/word-boundary fallback only for sufficiently specific keys (avoid short noise matches)
    if len(key) >= 4:
        pattern = re.compile(rf"\b{re.escape(key)}\b")
        for item in catalog.values():
            if pattern.search((item.get("service_name") or "").lower()):
                return item
    return None


def _parse_hhmm_to_minutes(hhmm: str) -> Optional[int]:
    try:
        parts = hhmm.strip().split(":")
        h, m = int(parts[0]), int(parts[1])
        if 0 <= h < 24 and 0 <= m < 60:
            return h * 60 + m
    except Exception:
        pass
    return None


def _extract_slot_hhmm(row: dict) -> str:
    """Extract HH:MM IST from dispatch_requests / bookings row."""
    st = (row.get("slot_time") or "").strip()
    if st and ":" in st and len(st) >= 4:
        return st[:5]
    sid = row.get("slot_id") or ""
    parts = sid.split("|")
    if len(parts) >= 3 and ":" in parts[2]:
        return parts[2][:5]
    s_start = row.get("slot_start") or ""
    if "T" in s_start:
        try:
            dt = datetime.fromisoformat(s_start.replace("Z", "+00:00"))
            return dt.astimezone(IST).strftime("%H:%M")
        except Exception:
            if len(s_start.split("T")[1]) >= 5:
                return s_start.split("T")[1][:5]
    return ""


def _windows_overlap(start1: int, dur1: int, start2: int, dur2: int) -> bool:
    """True when [start1, start1+dur1) overlaps [start2, start2+dur2)."""
    end1 = start1 + max(15, dur1)
    end2 = start2 + max(15, dur2)
    return start1 < end2 and start2 < end1


def _load_verified_nurses() -> List[dict]:
    """Load all verified, active, non-test nurses joined with user & live location info."""
    if not supabase:
        return []
    try:
        nurse_rows = _rows(
            supabase.table("nurses")
            .select("*")
            .eq("verification_status", "verified")
            .execute()
        )
    except Exception as e:
        logger.warning(f"_load_verified_nurses failed: {e}")
        return []

    if not nurse_rows:
        return []

    uids = list({n["user_id"] for n in nurse_rows if n.get("user_id")})
    if not uids:
        return []

    unlisted = _unlisted_nurse_ids(uids)

    users_by_id: Dict[str, dict] = {}
    try:
        u_rows = _rows(
            supabase.table("users")
            .select(
                "id, full_name, mobile, email, owner_email, registrant_role, role, "
                "city, district, address, pincode, is_active, registration_status"
            )
            .in_("id", uids)
            .execute()
        )
        users_by_id = {u["id"]: u for u in u_rows if u.get("id")}
    except Exception as e:
        logger.warning(f"Nurse users join failed: {e}")

    locs_by_id: Dict[str, dict] = {}
    try:
        l_rows = _rows(
            supabase.table("provider_locations")
            .select("user_id, is_online, current_lat, current_lng, last_updated")
            .eq("provider_type", "nurse")
            .in_("user_id", uids)
            .execute()
        )
        locs_by_id = {r["user_id"]: r for r in l_rows if r.get("user_id")}
    except Exception:
        pass

    from app.services import ratings as _ratings
    rating_map = _ratings.get_summaries(uids, db=supabase)

    enriched: List[dict] = []
    geocode_attempts = 0
    now_mono = time.monotonic()
    for n in nurse_rows:
        uid = n.get("user_id")
        if not uid or uid in unlisted:
            continue
        u = users_by_id.get(uid)
        if not u:
            continue
        if u.get("is_active") is False:
            continue
        if (u.get("registration_status") or "").lower() == "suspended":
            continue
        if (u.get("role") or "").lower() not in ("", "nurse"):
            continue
        if is_test_persona(u) or is_test_persona(n):
            continue

        loc = locs_by_id.get(uid) or {}
        is_online = bool(loc.get("is_online") if loc.get("is_online") is not None else n.get("is_online"))

        lat = loc.get("current_lat") if loc.get("current_lat") is not None else n.get("current_lat")
        lng = loc.get("current_lng") if loc.get("current_lng") is not None else n.get("current_lng")
        location_source = "live" if (lat is not None and lng is not None and is_online) else "base"

        if lat is None or lng is None:
            lat = n.get("base_lat")
            lng = n.get("base_lng")
            location_source = "base"

        # Best-effort geocode with per-run cap and miss cooldown so coverage lookups stay fast
        if (
            (lat is None or lng is None)
            and (u.get("city") or u.get("address"))
            and geocode_attempts < MAX_SYNC_GEOCODES_PER_LOAD
            and (now_mono - _GEOCODE_MISS_CACHE.get(uid, -_GEOCODE_MISS_TTL_SECONDS)) >= _GEOCODE_MISS_TTL_SECONDS
        ):
            geocode_attempts += 1
            glat, glng = UniversalDispatchEngine._geocode_registered_address(uid)
            if glat is not None and glng is not None:
                lat, lng = glat, glng
                location_source = "base"
                # Cache safely so subsequent lookups are instant
                try:
                    supabase.table("nurses").update({"base_lat": float(lat), "base_lng": float(lng)}).eq("user_id", uid).execute()
                except Exception:
                    pass
            else:
                _GEOCODE_MISS_CACHE[uid] = now_mono
                logger.debug(f"Nurse {uid} registered address could not be geocoded; skipping for cooldown window.")

        n_type = (n.get("nurse_type") or "part_time").lower()
        if n_type not in ("full_time", "part_time"):
            n_type = "part_time"

        base_radius = float(n.get("service_radius_km") or PART_TIME_NURSE_RADIUS_KM)
        effective_radius = max(base_radius, FULL_TIME_NURSE_RADIUS_KM if n_type == "full_time" else PART_TIME_NURSE_RADIUS_KM)

        r_sum = rating_map.get(uid) or {}
        enriched.append({
            "user_id": uid,
            "name": u.get("full_name") or n.get("full_name") or "Registered Nurse",
            "mobile": u.get("mobile") or "",
            "email": u.get("email") or "",
            "city": n.get("city") or u.get("city") or "",
            "district": n.get("district") or u.get("district") or "",
            "qualification": n.get("qualification") or "GNM / B.Sc Nursing",
            "years_of_experience": n.get("years_of_experience") or 0,
            "nurse_type": n_type,
            "is_online": is_online,
            "lat": float(lat) if lat is not None else None,
            "lng": float(lng) if lng is not None else None,
            "location_source": location_source,
            "service_radius_km": effective_radius,
            "rating": r_sum.get("average_stars") if r_sum.get("average_stars") is not None else n.get("rating"),
            "rating_count": r_sum.get("rating_count", 0),
            "offered_services": offered_service_ids(n.get("scope_of_services")),
        })
    return enriched


def _load_nurse_roster_for_date(uids: List[str], target_date: str) -> Dict[str, dict]:
    """Return {nurse_user_id: roster_row} for target_date (empty dict if table absent)."""
    if not supabase or not uids:
        return {}
    try:
        rows = _rows(
            supabase.table("nurse_roster")
            .select("nurse_user_id, status, shift_window, max_jobs")
            .in_("nurse_user_id", uids)
            .eq("roster_date", target_date)
            .execute()
        )
        return {r["nurse_user_id"]: r for r in rows if r.get("nurse_user_id")}
    except Exception:
        return {}


def _load_nurse_busy_windows(uids: List[str], target_date: str) -> Tuple[Dict[str, List[Tuple[int, int]]], Dict[str, int]]:
    """Return ({nurse_uid: [(start_min, dur_min), ...]}, {nurse_uid: job_count}) on target_date."""
    busy: Dict[str, List[Tuple[int, int]]] = {}
    counts: Dict[str, int] = {}
    if not supabase or not uids:
        return busy, counts

    closed_statuses = {"cancelled", "completed", "no_provider", "needs_manual_assignment", "expired", "slot_rejected", "no_show"}
    seen_booking_ids: set = set()

    # 1. Dispatch requests scheduled on target_date (or created today for urgent)
    try:
        dr_rows = _rows(
            supabase.table("dispatch_requests")
            .select("id, booking_id, assigned_provider_id, status, scheduled_for, slot_time, duration_minutes, created_at")
            .eq("provider_type", "nurse")
            .in_("assigned_provider_id", uids)
            .execute()
        )
        for dr in dr_rows:
            st = (dr.get("status") or "").lower()
            if st in closed_statuses:
                continue
            uid = dr.get("assigned_provider_id")
            if not uid:
                continue
            s_for = str(dr.get("scheduled_for") or "")[:10]
            if s_for and s_for != target_date:
                continue
            if not s_for:
                c_ist_date = _iso_to_ist_date(dr.get("created_at"))
                if c_ist_date != target_date:
                    continue
            hhmm = _extract_slot_hhmm(dr)
            start_min = _parse_hhmm_to_minutes(hhmm) if hhmm else None
            if start_min is None and dr.get("created_at"):
                try:
                    c_ist = datetime.fromisoformat(str(dr["created_at"]).replace("Z", "+00:00")).astimezone(IST)
                    start_min = c_ist.hour * 60 + c_ist.minute
                except Exception:
                    start_min = 9 * 60
            dur = int(dr.get("duration_minutes") or 45)
            if start_min is not None:
                busy.setdefault(uid, []).append((start_min, dur))
            counts[uid] = counts.get(uid, 0) + 1
            if dr.get("booking_id"):
                seen_booking_ids.add(dr["booking_id"])
    except Exception as e:
        logger.debug(f"_load_nurse_busy_windows dispatch query note: {e}")

    # 2. Direct bookings assigned to any nurse on target_date
    try:
        b_rows = _rows(
            supabase.table("bookings")
            .select("id, provider_id, status, collection_date, slot_id, slot_start, service_type")
            .eq("service_type", "nurse_visit")
            .in_("provider_id", uids)
            .execute()
        )
        for b in b_rows:
            if b.get("id") in seen_booking_ids:
                continue
            if (b.get("status") or "").lower() in closed_statuses:
                continue
            b_date = str(b.get("collection_date") or "")[:10]
            if not b_date and b.get("slot_start"):
                b_date = _iso_to_ist_date(b["slot_start"])
            if b_date != target_date:
                continue
            uid = b.get("provider_id")
            hhmm = _extract_slot_hhmm(b)
            start_min = _parse_hhmm_to_minutes(hhmm)
            if start_min is not None:
                busy.setdefault(uid, []).append((start_min, 45))
            counts[uid] = counts.get(uid, 0) + 1
    except Exception as e:
        logger.debug(f"_load_nurse_busy_windows bookings query note: {e}")

    # 3. Pending targeted advance offers holding a nurse's slot
    try:
        offers = _rows(
            supabase.table("dispatch_offers")
            .select("provider_id, dispatch_requests!inner(provider_type, scheduled_for, slot_time, duration_minutes, status)")
            .in_("provider_id", uids)
            .eq("status", "pending")
            .execute()
        )
        for o in offers:
            dr = o.get("dispatch_requests") or {}
            if dr.get("provider_type") != "nurse":
                continue
            if (dr.get("status") or "").lower() in closed_statuses:
                continue
            if str(dr.get("scheduled_for") or "")[:10] != target_date:
                continue
            uid = o.get("provider_id")
            hhmm = _extract_slot_hhmm(dr)
            start_min = _parse_hhmm_to_minutes(hhmm)
            if start_min is not None:
                busy.setdefault(uid, []).append((start_min, int(dr.get("duration_minutes") or 45)))
    except Exception:
        pass

    return busy, counts


def _is_nurse_free_at_slot(
    nurse: dict,
    target_date: str,
    slot_start_min: int,
    duration_minutes: int,
    roster_map: Dict[str, dict],
    busy_map: Dict[str, List[Tuple[int, int]]],
    counts_map: Dict[str, int],
) -> bool:
    uid = nurse["user_id"]
    r_row = roster_map.get(uid)
    if r_row:
        r_status = (r_row.get("status") or "available").lower()
        if r_status in ("leave", "unavailable"):
            return False
        if r_status == "half_day":
            shift = (r_row.get("shift_window") or "morning").lower()
            if shift == "morning" and slot_start_min >= 13 * 60 + 30:
                return False
            if shift == "evening" and slot_start_min < 13 * 60 + 30:
                return False
        max_jobs = int(r_row.get("max_jobs") or 0)
        if max_jobs > 0 and counts_map.get(uid, 0) >= max_jobs:
            return False

    for b_start, b_dur in busy_map.get(uid, []):
        if _windows_overlap(slot_start_min, duration_minutes, b_start, b_dur):
            return False
    return True


# The nurse dashboard once saved its own NUR-xx codes instead of catalog ids.
LEGACY_SCOPE_CODES = {
    "NUR-01": "nurse_injection",
    "NUR-02": "nurse_minor_dressing",
    "NUR-03": "nurse_iv_cannulation",
    "NUR-04": "nurse_catheter",
    "NUR-05": "nurse_ryles_tube",
    "NUR-06": "nurse_tracheostomy",
    "NUR-07": "nurse_shift_12hr",
}


def offered_service_ids(scope: Any) -> Optional[set]:
    """Catalog ids a nurse has switched ON, or None when they never set a
    scope (treated as offering everything, so existing nurses keep getting work)."""
    if not isinstance(scope, list) or not scope:
        return None
    ids = set()
    legacy_only = True
    for item in scope:
        if not isinstance(item, dict):
            continue
        sid = item.get("id") or item.get("code")
        if sid and sid not in LEGACY_SCOPE_CODES:
            legacy_only = False
        if not sid or item.get("is_active", item.get("enabled", True)) is False:
            continue
        ids.add(LEGACY_SCOPE_CODES.get(sid, sid))
    if legacy_only:
        # The old list never showed the other catalog treatments, so silence
        # there is not an opt-out; keep offering them until the nurse re-saves.
        ids |= {i["id"] for i in NURSE_MASTER_CATALOG} - set(LEGACY_SCOPE_CODES.values())
    return ids


def _offers(nurse: dict, service_id: Optional[str]) -> bool:
    offered = nurse.get("offered_services")
    return not service_id or offered is None or service_id in offered


def _match_local_and_city_nurses(
    nurses: List[dict],
    patient_lat: float,
    patient_lng: float,
    city: Optional[str] = None,
    service_id: Optional[str] = None,
) -> Tuple[List[dict], List[dict]]:
    """Return (strict_local_nurses, city_fallback_nurses) ranked by proximity + FT preference.
    With service_id, only nurses who offer that treatment are considered."""
    strict_local: List[dict] = []
    city_fallback: List[dict] = []
    clean_city = (city or "").strip().lower()

    for n in nurses:
        if not _offers(n, service_id):
            continue
        lat, lng = n.get("lat"), n.get("lng")
        if lat is not None and lng is not None:
            dist = UniversalDispatchEngine.haversine_km(patient_lat, patient_lng, lat, lng)
            eta = UniversalDispatchEngine.estimate_eta_minutes(dist, "nurse")
            item = {**n, "distance_km": round(dist, 2), "eta_minutes": eta}
            if dist <= n["service_radius_km"]:
                strict_local.append(item)
            elif dist <= CITY_FALLBACK_RADIUS_KM or (clean_city and clean_city in (n.get("city") or "").lower()):
                city_fallback.append(item)
        elif clean_city and clean_city in (n.get("city") or "").lower():
            city_fallback.append({**n, "distance_km": None, "eta_minutes": None})

    def _sort_key(item: dict):
        # Online first for immediate responsiveness, Full-Time priority, then distance, then rating
        d = item["distance_km"] if item.get("distance_km") is not None else 999.0
        ft_rank = 0 if item.get("nurse_type") == "full_time" else 1
        rating = -(item["rating"] if item.get("rating") is not None else 4.0)
        return (round(d), ft_rank, rating, d)

    strict_local.sort(key=_sort_key)
    city_fallback.sort(key=_sort_key)
    return strict_local, city_fallback


def _slot_label_12h(hour: int, minute: int = 0) -> str:
    ampm = "AM" if hour < 12 else "PM"
    h12 = hour % 12 or 12
    return f"{h12:02d}:{minute:02d} {ampm}"


class NurseDispatchService:
    """Orchestrates nurse coverage lookup, slot availability, booking series, and dispatch."""

    @staticmethod
    async def check_coverage_and_slots(
        patient_lat: float,
        patient_lng: float,
        target_date: Optional[str] = None,
        city: Optional[str] = None,
        district: Optional[str] = None,
        service_id: Optional[str] = None,
    ) -> dict:
        now_ist = datetime.now(IST)
        today_str = now_ist.strftime("%Y-%m-%d")
        t_date = (target_date or today_str).strip()
        svc = resolve_nursing_service(service_id)
        dur_mins = svc["duration_minutes"] if svc else 45

        all_verified = await asyncio.to_thread(_load_verified_nurses)
        strict_local, city_fb = _match_local_and_city_nurses(
            all_verified, patient_lat, patient_lng, city or district, svc["id"] if svc else None
        )

        pool = strict_local if strict_local else city_fb
        is_city_fallback = bool(not strict_local and city_fb)
        uids = [n["user_id"] for n in pool]

        roster_map, (busy_map, counts_map) = await asyncio.gather(
            asyncio.to_thread(_load_nurse_roster_for_date, uids, t_date),
            asyncio.to_thread(_load_nurse_busy_windows, uids, t_date),
        )

        # Immediate (< 1 hr) check for right now
        now_mins = now_ist.hour * 60 + now_ist.minute
        today_roster, (today_busy, today_counts) = (
            (roster_map, (busy_map, counts_map))
            if t_date == today_str
            else await asyncio.gather(
                asyncio.to_thread(_load_nurse_roster_for_date, uids, today_str),
                asyncio.to_thread(_load_nurse_busy_windows, uids, today_str),
            )
        )

        free_now = [
            n for n in pool
            if _is_nurse_free_at_slot(n, today_str, now_mins, dur_mins, today_roster, today_busy, today_counts)
        ]
        online_now = [n for n in free_now if n.get("is_online")]

        # Build slots for target_date
        slots: List[dict] = []
        is_today = (t_date == today_str)
        is_past_date = (t_date < today_str)

        if not is_past_date:
            for hr in NURSE_SLOT_HOURS:
                slot_min = hr * 60
                if is_today and slot_min < now_mins - 10:
                    continue  # Hide passed hours today
                hhmm = f"{hr:02d}:00"
                free_for_slot = [
                    n for n in pool
                    if _is_nurse_free_at_slot(n, t_date, slot_min, dur_mins, roster_map, busy_map, counts_map)
                ]
                is_urgent_window = is_today and (slot_min - now_mins <= URGENT_LOOKAHEAD_MINUTES)
                slots.append({
                    "time": hhmm,
                    "display": _slot_label_12h(hr, 0),
                    "is_available": len(free_for_slot) > 0,
                    "available_nurses": len(free_for_slot),
                    "full_time_available": sum(1 for n in free_for_slot if n.get("nurse_type") == "full_time"),
                    "part_time_available": sum(1 for n in free_for_slot if n.get("nurse_type") != "full_time"),
                    "dispatch_mode": "urgent_radar" if is_urgent_window else "advance_assign",
                })

        nearest = pool[0] if pool else None
        ft_count = sum(1 for n in pool if n.get("nurse_type") == "full_time")
        pt_count = sum(1 for n in pool if n.get("nurse_type") != "full_time")

        if not pool:
            coverage_status = "no_coverage"
            message = "No verified nurses are currently registered in your locality yet."
        elif online_now:
            coverage_status = "immediate_available"
            message = (
                f"{len(online_now)} on-duty verified nurse{'s' if len(online_now) != 1 else ''} ready nearby"
                + (f" (~{nearest['eta_minutes']} min ETA)" if nearest and nearest.get("eta_minutes") else "")
            )
        elif free_now:
            coverage_status = "city_fallback" if is_city_fallback else "immediate_available"
            message = (
                f"{len(pool)} verified nurse{'s' if len(pool) != 1 else ''} available in your area "
                f"(Radar alert + scheduled booking ready)"
            )
        else:
            coverage_status = "scheduled_only"
            message = (
                f"{len(pool)} verified nurse{'s' if len(pool) != 1 else ''} in your area — "
                f"book an available time slot below."
            )

        # Anonymized radar preview (NEVER expose mobile/email pre-booking)
        preview = [
            {
                "first_name": (n["name"].split(" ")[0] if n.get("name") else "Nurse"),
                "qualification": n.get("qualification") or "Registered Nurse",
                "nurse_type": n.get("nurse_type") or "part_time",
                "distance_km": n.get("distance_km"),
                "eta_minutes": n.get("eta_minutes"),
                "rating": n.get("rating"),
                "is_online": bool(n.get("is_online")),
            }
            for n in pool[:6]
        ]

        return {
            "success": True,
            "target_date": t_date,
            "coverage_status": coverage_status,
            "is_city_fallback": is_city_fallback,
            "message": message,
            "registered_nearby_count": len(pool),
            "online_now_count": len(online_now),
            "immediate_free_count": len(free_now),
            "full_time_count": ft_count,
            "part_time_count": pt_count,
            "nearest_distance_km": nearest.get("distance_km") if nearest else None,
            "nearest_eta_minutes": nearest.get("eta_minutes") if nearest else None,
            "nearby_nurses": preview,
            "slots": slots,
        }

    @staticmethod
    def _pick_best_nurse_for_scheduled_slot(
        pool: List[dict],
        visit_date: str,
        slot_min: int,
        duration_minutes: int,
        preferred_nurse_id: Optional[str] = None,
    ) -> Optional[dict]:
        """Select best available nurse: Preferred continuity -> Full-Time nearest & least loaded -> Part-Time fallback."""
        if not pool:
            return None
        uids = [n["user_id"] for n in pool]
        roster_map = _load_nurse_roster_for_date(uids, visit_date)
        busy_map, counts_map = _load_nurse_busy_windows(uids, visit_date)

        free = [
            n for n in pool
            if _is_nurse_free_at_slot(n, visit_date, slot_min, duration_minutes, roster_map, busy_map, counts_map)
        ]
        if not free:
            return None

        if preferred_nurse_id:
            pref = next((n for n in free if n["user_id"] == preferred_nurse_id), None)
            if pref:
                return pref

        # Full-time priority (Pass 1), then Part-time fallback (Pass 2)
        def _rank(n: dict):
            load = counts_map.get(n["user_id"], 0)
            d = n["distance_km"] if n.get("distance_km") is not None else 999.0
            rating = -(n["rating"] if n.get("rating") is not None else 4.0)
            return (load, round(d), rating, d)

        ft = [n for n in free if n.get("nurse_type") == "full_time"]
        if ft:
            ft.sort(key=_rank)
            return ft[0]

        free.sort(key=_rank)
        return free[0]

    @staticmethod
    async def create_nurse_booking(
        *,
        patient_id: str,
        service_id: str,
        patient_lat: float,
        patient_lng: float,
        patient_address: str,
        patient_address_details: Optional[dict] = None,
        city: Optional[str] = None,
        district: Optional[str] = None,
        booking_date: Optional[str] = None,
        slot_time: Optional[str] = None,  # "NOW" or "HH:MM"
        urgency: str = "auto",            # "auto" | "urgent" | "scheduled"
        repeat_days: int = 1,
        repeat_frequency: str = "daily",  # "daily" | "alternate_days"
        family_member_id: Optional[str] = None,
        notes: str = "",
        payment_method: str = "online",   # "online" | "cash_on_visit" | "test_bypass" | "merchant_upi_qr"
    ) -> dict:
        if not supabase:
            raise RuntimeError("Database connection unavailable")

        svc = resolve_nursing_service(service_id)
        if not svc:
            raise ValueError(f"Unknown nursing service: {service_id}")

        now_utc = datetime.now(timezone.utc)
        now_ist = now_utc.astimezone(IST)
        now_iso = now_utc.isoformat()
        today_str = now_ist.strftime("%Y-%m-%d")

        req_date_str = (booking_date or today_str).strip()
        try:
            start_date_obj = date.fromisoformat(req_date_str)
        except ValueError:
            raise ValueError("Invalid booking_date format. Use YYYY-MM-DD.")

        if start_date_obj < now_ist.date():
            raise ValueError("Cannot book a nursing visit in the past.")

        clean_slot = (slot_time or "NOW").strip().upper()
        is_urgent = False
        if urgency == "urgent" or clean_slot == "NOW":
            is_urgent = True
            req_date_str = today_str
            start_date_obj = now_ist.date()
            effective_hhmm = now_ist.strftime("%H:%M")
        else:
            parsed_min = _parse_hhmm_to_minutes(clean_slot)
            if parsed_min is None:
                raise ValueError("Invalid slot_time. Use 'NOW' or 'HH:MM'.")
            effective_hhmm = f"{parsed_min // 60:02d}:{parsed_min % 60:02d}"
            if req_date_str == today_str:
                now_mins = now_ist.hour * 60 + now_ist.minute
                if parsed_min < now_mins - 15:
                    raise ValueError("This time slot has already passed today. Please choose another time.")
                if parsed_min - now_mins <= URGENT_LOOKAHEAD_MINUTES:
                    is_urgent = True

        days_count = max(1, min(30, int(repeat_days or 1)))
        step_days = 2 if repeat_frequency == "alternate_days" else 1
        series_id = str(uuid.uuid4()) if days_count > 1 else None

        unit_price = float(svc["price"])
        total_amount = round(unit_price * days_count, 2)
        dur_mins = int(svc.get("duration_minutes") or 45)

        def _validate_coords(lat_val: float, lng_val: float) -> Tuple[float, float]:
            try:
                fl_lat = float(lat_val)
                fl_lng = float(lng_val)
            except (TypeError, ValueError):
                raise NurseServiceError("Valid numeric doorstep coordinates are required.", status_code=422)
            if not (math.isfinite(fl_lat) and math.isfinite(fl_lng)):
                raise NurseServiceError("Valid finite doorstep coordinates are required.", status_code=422)
            if not (-90.0 <= fl_lat <= 90.0 and -180.0 <= fl_lng <= 180.0):
                raise NurseServiceError("Coordinates are out of valid latitude/longitude range.", status_code=422)
            if fl_lat == 0.0 and fl_lng == 0.0:
                raise NurseServiceError("Please pin your actual doorstep location on the map.", status_code=422)
            return fl_lat, fl_lng

        # Preserve caller-submitted doorstep coords/address; only fall back to saved family_members values when omitted
        has_req_coords = _is_valid_nonzero_coords(patient_lat, patient_lng)
        resolved_lat: Optional[float] = float(patient_lat) if has_req_coords else None
        resolved_lng: Optional[float] = float(patient_lng) if has_req_coords else None
        resolved_addr = (patient_address or "").strip()
        resolved_city = (city or (patient_address_details or {}).get("city") or "").strip()
        resolved_district = (district or "").strip()

        # Verify family_member_id belongs strictly to patient_id via real column account_user_id (fail closed 403/503)
        verified_family_member_id: Optional[str] = None
        if family_member_id:
            try:
                fm = _rows(
                    supabase.table("family_members")
                    .select("id, account_user_id")
                    .eq("id", family_member_id)
                    .eq("account_user_id", patient_id)
                    .limit(1)
                    .execute()
                )
            except Exception as fm_err:
                logger.error(f"family_members verification failed for {family_member_id}: {fm_err}")
                raise NurseServiceError("Could not verify selected family member. Please retry.", status_code=503)
            if not fm:
                raise NurseServiceError("Selected family member does not belong to your account.", status_code=403)
            verified_family_member_id = fm[0]["id"]

            # Decoupled optional address fallback (never overwrite freshly pinned Step 2 doorstep data)
            if not has_req_coords or not resolved_addr or not resolved_city or not resolved_district:
                try:
                    fm_addr_rows = _rows(
                        supabase.table("family_members")
                        .select("address, city, district, lat, lng")
                        .eq("id", verified_family_member_id)
                        .eq("account_user_id", patient_id)
                        .limit(1)
                        .execute()
                    )
                    fm_row = fm_addr_rows[0] if fm_addr_rows else {}
                    if not has_req_coords and _is_valid_nonzero_coords(fm_row.get("lat"), fm_row.get("lng")):
                        resolved_lat = float(fm_row["lat"])
                        resolved_lng = float(fm_row["lng"])
                    if not resolved_addr and fm_row.get("address"):
                        resolved_addr = str(fm_row["address"]).strip()
                    if not resolved_city and fm_row.get("city"):
                        resolved_city = str(fm_row["city"]).strip()
                    if not resolved_district and fm_row.get("district"):
                        resolved_district = str(fm_row["district"]).strip()
                except Exception as fm_addr_err:
                    logger.warning(f"Optional family_members address lookup skipped for {verified_family_member_id}: {fm_addr_err}")

        # Validate final resolved doorstep coordinates (rejects missing, NaN, out-of-range, or (0,0))
        resolved_lat, resolved_lng = _validate_coords(resolved_lat, resolved_lng)

        # Hard-lock test_bypass OFF in production before touching coverage/DB
        from app.services.payment_controls import PaymentControlsService, is_production_env

        if payment_method == "test_bypass" and is_production_env():
            raise NurseServiceError("Test payment bypass is permanently disabled in production.", status_code=403)

        # Pre-check registered nurse pool
        all_verified = await asyncio.to_thread(_load_verified_nurses)
        strict_local, city_fb = _match_local_and_city_nurses(
            all_verified, resolved_lat, resolved_lng, resolved_city or resolved_district, svc["id"]
        )
        pool = strict_local if strict_local else city_fb

        if not pool:
            return {
                "success": False,
                "no_coverage": True,
                "message": "No verified nurses are currently registered in your locality yet.",
                "booking_ids": [],
            }

        # Enforce Platform Admin payment & testing bypass toggles from platform_settings
        pay_controls = PaymentControlsService.get_controls()
        payments_on = bool(pay_controls.get("payments_enabled", True))
        bypass_on = (not is_production_env()) and bool(pay_controls.get("testing_bypass_enabled", False))
        online_on = bool(pay_controls.get("online_razorpay_enabled", True))
        cashfree_on = bool(pay_controls.get("cashfree_enabled", False))
        phonepe_on = bool(pay_controls.get("phonepe_enabled", False))
        merchant_qr_on = bool(pay_controls.get("merchant_qr_enabled", False))
        cash_on = bool(pay_controls.get("cash_on_visit_enabled", True))
        upfront_required = bool(
            (pay_controls.get("require_upfront_payment") or {}).get("nurse_visit", False)
        )

        if not payments_on:
            is_pay_now = False
            initial_booking_status = "confirmed"
            pay_status = "waived"
        elif payment_method == "test_bypass":
            if not bypass_on:
                raise NurseServiceError("Test payment bypass is disabled by Platform Admin.", status_code=403)
            is_pay_now = False
            initial_booking_status = "confirmed"
            pay_status = "test_bypass"
        elif payment_method == "merchant_upi_qr":
            if not merchant_qr_on:
                raise NurseServiceError("Merchant UPI QR payment is currently disabled by Platform Admin.", status_code=400)
            is_pay_now = True
            initial_booking_status = "pending_payment"
            pay_status = "pending"
        elif payment_method == "online":
            if not (online_on or cashfree_on or phonepe_on or merchant_qr_on):
                raise NurseServiceError("Online payment is currently disabled by Platform Admin.", status_code=400)
            is_pay_now = True
            initial_booking_status = "pending_payment"
            pay_status = "pending"
        else:
            if not cash_on:
                raise NurseServiceError("Pay After Visit (Cash/UPI) is currently disabled by Platform Admin.", status_code=400)
            if upfront_required and not bypass_on:
                raise NurseServiceError("Upfront online payment is required for Home Nursing visits.", status_code=400)
            is_pay_now = False
            initial_booking_status = "confirmed"
            pay_status = "pay_on_visit"

        created_bookings: List[dict] = []
        created_dispatches: List[dict] = []

        try:
            for idx in range(days_count):
                visit_date = (start_date_obj + timedelta(days=idx * step_days)).strftime("%Y-%m-%d")
                # Day 1 may be urgent (<1 hr); subsequent days in a series are always scheduled advance slots
                day_is_urgent = (idx == 0 and is_urgent)
                day_hhmm = effective_hhmm if not day_is_urgent else now_ist.strftime("%H:%M")

                fm_suffix = f"|{verified_family_member_id[:8]}" if verified_family_member_id else ""
                if day_is_urgent:
                    slot_id = f"nurse|{visit_date}|NOW|{day_hhmm}|{svc['id']}{fm_suffix}"
                else:
                    slot_id = f"nurse|{visit_date}|{day_hhmm}|{svc['id']}{fm_suffix}"
                slot_start_iso = f"{visit_date}T{day_hhmm}:00+05:30"
                end_dt = datetime.fromisoformat(slot_start_iso) + timedelta(minutes=dur_mins)
                slot_end_iso = end_dt.isoformat()

                # Duplicate guard scoped by family_member_id (booking_subjects).
                # For urgent "NOW" visits, suppress only rapid double-submits (within 15 min)
                # for the same subject + service so another family member or a visit hours later succeeds.
                try:
                    if day_is_urgent:
                        cand_rows = _rows(
                            supabase.table("bookings")
                            .select("*")
                            .eq("patient_id", patient_id)
                            .eq("service_type", "nurse_visit")
                            .eq("service_subtype", svc["id"])
                            .eq("collection_date", visit_date)
                            .eq("priority", "urgent")
                            .not_.in_("status", ["cancelled", "slot_rejected", "expired", "completed"])
                            .execute()
                        )
                        recent_cands = []
                        for c in cand_rows:
                            if _is_stale_pending_payment(c, now_utc):
                                continue
                            c_ts = c.get("created_at")
                            if not c_ts:
                                continue
                            try:
                                c_dt = datetime.fromisoformat(str(c_ts).replace("Z", "+00:00"))
                                if c_dt.tzinfo is None:
                                    c_dt = c_dt.replace(tzinfo=timezone.utc)
                                if (now_utc - c_dt).total_seconds() <= PENDING_PAYMENT_HOLD_MINUTES * 60:
                                    recent_cands.append(c)
                            except Exception:
                                continue
                    else:
                        recent_cands = [
                            c for c in _rows(
                                supabase.table("bookings")
                                .select("*")
                                .eq("patient_id", patient_id)
                                .eq("slot_id", slot_id)
                                .eq("service_type", "nurse_visit")
                                .not_.in_("status", ["cancelled", "slot_rejected", "expired", "completed"])
                                .execute()
                            )
                            if not _is_stale_pending_payment(c, now_utc)
                        ]

                    dup_row = None
                    if recent_cands:
                        subj_by_booking: Dict[str, set] = {}
                        try:
                            s_rows = _rows(
                                supabase.table("booking_subjects")
                                .select("booking_id, family_member_id")
                                .in_("booking_id", [c["id"] for c in recent_cands if c.get("id")])
                                .execute()
                            )
                            for sr in s_rows:
                                if sr.get("booking_id") and sr.get("family_member_id"):
                                    subj_by_booking.setdefault(sr["booking_id"], set()).add(sr["family_member_id"])
                        except Exception:
                            subj_by_booking = {}

                        for c in recent_cands:
                            c_subjs = subj_by_booking.get(c.get("id") or "")
                            if verified_family_member_id:
                                # Only collide when subject matches this family member (or legacy row has matching slot_id suffix without subject table)
                                if c_subjs is not None:
                                    if verified_family_member_id not in c_subjs:
                                        continue
                                elif not day_is_urgent and not str(c.get("slot_id") or "").endswith(fm_suffix):
                                    continue
                                elif day_is_urgent:
                                    # Without booking_subjects rows, check embedded slot suffix rather than colliding across members
                                    if not str(c.get("slot_id") or "").endswith(fm_suffix):
                                        continue
                            else:
                                if c_subjs:
                                    continue
                            dup_row = c
                            break

                    if dup_row:
                        if idx == 0:
                            is_hold = (
                                dup_row.get("status") in ("pending_payment", "pending")
                                and (dup_row.get("payment_status") or "").lower() == "pending"
                            )
                            return {
                                "success": True,
                                "duplicate_suppressed": True,
                                "message": "You already have an active nursing booking for this time slot.",
                                "booking_id": dup_row["id"],
                                "booking_ids": [dup_row["id"]],
                                "status": dup_row.get("status"),
                                "total_amount": total_amount,
                                "payment_method": payment_method,
                                "requires_payment": is_hold,
                            }
                        continue
                except Exception:
                    pass

                b_id = str(uuid.uuid4())
                addr_tag = f"\nCollection address: {resolved_addr}" if resolved_addr else ""
                details_tag = _format_address_details_tag(patient_address_details)
                series_tag = f" (Day {idx + 1} of {days_count})" if days_count > 1 else ""
                full_notes = f"{svc['service_name']}{series_tag}" + (f" — {notes}" if notes else "") + addr_tag + details_tag

                booking_row = {
                    "id": b_id,
                    "patient_id": patient_id,
                    "provider_id": None,
                    "provider_type": "nurse",
                    "service_type": "nurse_visit",
                    "service_subtype": svc["id"],
                    "booking_kind": "nurse_visit",
                    "consultation_mode": "home_visit",
                    "slot_id": slot_id,
                    "slot_start": slot_start_iso,
                    "slot_end": slot_end_iso,
                    "collection_date": visit_date,
                    "collection_lat": resolved_lat,
                    "collection_lng": resolved_lng,
                    "collection_address": resolved_addr,
                    "collection_city": resolved_city,
                    "collection_district": resolved_district,
                    "total_price": unit_price,
                    "final_amount": unit_price,
                    "payment_method": payment_method,
                    "payment_status": pay_status,
                    "priority": "urgent" if day_is_urgent else "normal",
                    "status": initial_booking_status,
                    "notes": full_notes,
                    "created_at": now_iso,
                    "updated_at": now_iso,
                }
                if series_id:
                    booking_row["series_id"] = series_id
                    booking_row["series_day"] = idx + 1
                    booking_row["series_total_days"] = days_count

                inserted = await asyncio.to_thread(_safe_insert_booking, booking_row)
                created_bookings.append(inserted)

                # Persist verified subject linkage in booking_subjects (non-fatal for legacy mocks/duplicates)
                if verified_family_member_id and inserted.get("id"):
                    try:
                        supabase.table("booking_subjects").insert({
                            "id": str(uuid.uuid4()),
                            "booking_id": inserted["id"],
                            "family_member_id": verified_family_member_id,
                        }).execute()
                    except Exception as bs_err:
                        if "23505" not in str(bs_err) and "duplicate" not in str(bs_err).lower():
                            logger.warning(f"booking_subjects insert skipped for nurse booking {inserted['id']}: {bs_err}")
        except Exception as ins_err:
            # Compensating rollback: remove or cancel Sessions 1..k-1 so no orphan series rows linger
            for prev_b in created_bookings:
                prev_id = prev_b.get("id")
                if not prev_id:
                    continue
                try:
                    supabase.table("bookings").delete().eq("id", prev_id).execute()
                except Exception:
                    try:
                        supabase.table("bookings").update({
                            "status": "cancelled",
                            "notes": ((prev_b.get("notes") or "") + "\n[Rollback] Series insert failed mid-loop.").strip(),
                            "updated_at": datetime.now(timezone.utc).isoformat(),
                        }).eq("id", prev_id).execute()
                    except Exception as rb_err:
                        logger.error(f"Series rollback failed for nurse booking {prev_id}: {rb_err}")
            logger.error(f"create_nurse_booking series loop failed (rolled back {len(created_bookings)} row(s)): {ins_err}")
            raise

        if not created_bookings:
            raise RuntimeError("Could not create nursing booking")

        # For Cash on Visit / Waiver / Test Bypass, trigger dispatch immediately.
        # For Online payment, dispatch triggers after payment verify succeeds
        # (via activate_paid_nurse_bookings).
        preferred_nurse_id: Optional[str] = None
        if not is_pay_now:
            preferred_nurse_id, created_dispatches = await NurseDispatchService.dispatch_bookings(
                created_bookings=created_bookings,
                patient_id=patient_id,
                svc=svc,
                patient_lat=resolved_lat,
                patient_lng=resolved_lng,
                patient_address=resolved_addr,
                address_details=patient_address_details or {},
                city=resolved_city,
                district=resolved_district,
                is_first_urgent=is_urgent,
            )

        primary_b = created_bookings[0]
        primary_d = created_dispatches[0] if created_dispatches else {}
        hold_expires_at = (
            (now_utc + timedelta(minutes=PENDING_PAYMENT_HOLD_MINUTES)).isoformat()
            if is_pay_now
            else None
        )

        return {
            "success": True,
            "booking_id": primary_b["id"],
            "booking_ids": [b["id"] for b in created_bookings],
            "series_id": series_id,
            "days_count": len(created_bookings),
            "status": initial_booking_status,
            "hold_expires_at": hold_expires_at,
            "unit_price": unit_price,
            "total_amount": round(unit_price * len(created_bookings), 2),
            "payment_method": payment_method,
            "requires_payment": is_pay_now,
            "dispatch_id": primary_d.get("dispatch_id"),
            "dispatch_mode": "urgent_radar" if is_urgent else "advance_assign",
            "dispatches": created_dispatches,
            "all_candidates": primary_d.get("all_candidates", len(pool)),
            "assigned_nurse_name": primary_d.get("assigned_nurse_name"),
            "service": svc,
            "message": (
                f"Slot held for {PENDING_PAYMENT_HOLD_MINUTES} minutes — complete ₹{total_amount:.0f} payment to notify nurses."
                if is_pay_now
                else (
                    f"Urgent radar sent to {primary_d.get('all_candidates', 0)} nearby nurse(s)!"
                    if is_urgent
                    else f"Nursing schedule booked ({len(created_bookings)} visit{'s' if len(created_bookings) > 1 else ''}) and sent to nearest nurse."
                )
            ),
        }

    @staticmethod
    async def dispatch_bookings(
        *,
        created_bookings: List[dict],
        patient_id: str,
        svc: dict,
        patient_lat: float,
        patient_lng: float,
        patient_address: str,
        address_details: dict,
        city: str,
        district: str,
        is_first_urgent: bool,
    ) -> Tuple[Optional[str], List[dict]]:
        """Execute tiered dispatch for one or more nurse bookings (single or daily series)."""
        all_verified = await asyncio.to_thread(_load_verified_nurses)
        strict_local, city_fb = _match_local_and_city_nurses(
            all_verified, patient_lat, patient_lng, city or district, svc.get("id")
        )
        pool = strict_local if strict_local else city_fb
        dur_mins = int(svc.get("duration_minutes") or 45)
        preferred_nurse_id: Optional[str] = None
        dispatches_out: List[dict] = []

        for idx, b in enumerate(created_bookings):
            visit_date = str(b.get("collection_date") or "")[:10]
            slot_hhmm = _extract_slot_hhmm(b) or datetime.now(IST).strftime("%H:%M")
            slot_min = _parse_hhmm_to_minutes(slot_hhmm) or (datetime.now(IST).hour * 60 + datetime.now(IST).minute)
            day_urgent = (idx == 0 and is_first_urgent) or (b.get("priority") == "urgent")

            if day_urgent:
                # URGENT / <1 HR: Radar broadcast to ALL free local verified nurses
                uids = [n["user_id"] for n in pool]
                roster_map, (busy_map, counts_map) = await asyncio.gather(
                    asyncio.to_thread(_load_nurse_roster_for_date, uids, visit_date),
                    asyncio.to_thread(_load_nurse_busy_windows, uids, visit_date),
                )
                free_candidates = [
                    n for n in pool
                    if _is_nurse_free_at_slot(n, visit_date, slot_min, dur_mins, roster_map, busy_map, counts_map)
                ]
                # Online nurses notified first, then all free verified nurses in the locality
                free_candidates.sort(key=lambda n: (
                    0 if n.get("is_online") else 1,
                    round(n["distance_km"]) if n.get("distance_km") is not None else 999,
                    0 if n.get("nurse_type") == "full_time" else 1,
                ))
                free_candidates = free_candidates[:URGENT_MAX_OFFERS]

                d_res = await _create_nurse_dispatch_with_offers(
                    booking=b,
                    patient_id=patient_id,
                    candidates=free_candidates,
                    svc=svc,
                    patient_lat=patient_lat,
                    patient_lng=patient_lng,
                    patient_address=patient_address,
                    address_details=address_details,
                    visit_date=visit_date,
                    slot_hhmm=slot_hhmm,
                    dur_mins=dur_mins,
                    assignment_mode="urgent",
                    window_mins=offer_window_minutes(),
                )
                dispatches_out.append(d_res)
            else:
                # SCHEDULED (Later today >90m OR Tomorrow+):
                # Pick nearest free nurse (prefers primary series nurse, then Full-Time, then Part-Time)
                chosen = await asyncio.to_thread(
                    NurseDispatchService._pick_best_nurse_for_scheduled_slot,
                    pool, visit_date, slot_min, dur_mins, preferred_nurse_id
                )
                candidates = [chosen] if chosen else []
                if chosen and not preferred_nurse_id:
                    preferred_nurse_id = chosen["user_id"]

                # Give longer response window (30 min) for future dates; 10 min for today
                today_ist_str = datetime.now(IST).strftime("%Y-%m-%d")
                win_mins = ADVANCE_OFFER_WINDOW_MINUTES if visit_date > today_ist_str else offer_window_minutes()

                d_res = await _create_nurse_dispatch_with_offers(
                    booking=b,
                    patient_id=patient_id,
                    candidates=candidates,
                    svc=svc,
                    patient_lat=patient_lat,
                    patient_lng=patient_lng,
                    patient_address=patient_address,
                    address_details=address_details,
                    visit_date=visit_date,
                    slot_hhmm=slot_hhmm,
                    dur_mins=dur_mins,
                    assignment_mode="advance",
                    window_mins=win_mins,
                )
                if chosen:
                    d_res["assigned_nurse_id"] = chosen["user_id"]
                    d_res["assigned_nurse_name"] = chosen.get("name")
                dispatches_out.append(d_res)

        return preferred_nurse_id, dispatches_out

    @staticmethod
    async def activate_paid_nurse_bookings(
        booking_id: str,
        target_payment_status: str = "paid",
    ) -> None:
        """Called after payment capture (or UTR submission with immediate access) to confirm & dispatch a booking (or full series).

        Pass `target_payment_status='qr_submitted_unverified'` so Merchant UPI QR
        submissions never falsely mark a booking as 'paid'.
        """
        if not supabase:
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
            primary = rows[0]
            if primary.get("service_type") != "nurse_visit":
                return

            now_iso = datetime.now(timezone.utc).isoformat()
            eff_pay_status = target_payment_status if target_payment_status in ("paid", "qr_submitted_unverified") else "paid"
            series_id = primary.get("series_id")
            if series_id:
                series_rows = _rows(
                    supabase.table("bookings")
                    .select("*")
                    .eq("series_id", series_id)
                    .order("series_day", desc=False)
                    .execute()
                )
            else:
                series_rows = [primary]

            to_dispatch = []
            for b in series_rows:
                st = (b.get("status") or "").lower()
                if st in ("cancelled", "expired", "completed"):
                    continue
                cur_pay = (b.get("payment_status") or "").lower()
                was_paid_confirmed = (st == "confirmed" and cur_pay in ("paid", eff_pay_status))
                if not was_paid_confirmed:
                    next_pay = "paid" if cur_pay == "paid" else eff_pay_status
                    try:
                        upd_res = (
                            supabase.table("bookings")
                            .update({
                                "status": "confirmed",
                                "payment_status": next_pay,
                                "updated_at": now_iso,
                            })
                            .eq("id", b["id"])
                            .not_.in_("status", ["cancelled", "expired", "completed"])
                            .execute()
                        )
                        if not _rows(upd_res):
                            continue
                        b["status"] = "confirmed"
                        b["payment_status"] = next_pay
                    except Exception as upd_err:
                        logger.warning(f"Failed updating paid nurse booking {b['id']}: {upd_err}")
                        continue
                # Ignore closed dispatches (cancelled/expired/etc.) when checking for an active dispatch
                existing_d = _rows(
                    supabase.table("dispatch_requests")
                    .select("id")
                    .eq("booking_id", b["id"])
                    .not_.in_("status", list(CLOSED_DISPATCH_STATUSES))
                    .limit(1)
                    .execute()
                )
                if not existing_d:
                    to_dispatch.append(b)

            if not to_dispatch:
                return

            # Guard against missing or (0,0) coordinates — never dispatch nurses to Null Island
            raw_lat = primary.get("collection_lat")
            raw_lng = primary.get("collection_lng")
            if not _is_valid_nonzero_coords(raw_lat, raw_lng):
                logger.error(f"activate_paid_nurse_bookings skipped for {booking_id}: missing/invalid doorstep coords ({raw_lat}, {raw_lng})")
                try:
                    from app.services.ops_alerts import OpsAlertService
                    OpsAlertService.create_alert(
                        alert_type="nurse_booking_missing_coords",
                        entity_type="booking",
                        entity_id=booking_id,
                        severity="warning",
                        details={"booking_id": booking_id, "lat": raw_lat, "lng": raw_lng},
                    )
                except Exception:
                    pass
                return

            recovered_details = extract_address_details_from_notes(primary.get("notes"))
            svc = resolve_nursing_service(primary.get("service_subtype")) or get_nursing_catalog()[0]
            await NurseDispatchService.dispatch_bookings(
                created_bookings=to_dispatch,
                patient_id=primary.get("patient_id"),
                svc=svc,
                patient_lat=float(raw_lat),
                patient_lng=float(raw_lng),
                patient_address=primary.get("collection_address") or "",
                address_details=recovered_details,
                city=primary.get("collection_city") or "",
                district=primary.get("collection_district") or "",
                is_first_urgent=(primary.get("priority") == "urgent"),
            )
        except Exception as e:
            logger.error(f"activate_paid_nurse_bookings failed for {booking_id}: {e}")

    @staticmethod
    async def reassign_nurse_dispatch(dispatch_id: str, declined_nurse_id: Optional[str] = None) -> dict:
        """Cascade an unanswered or declined advance nursing job to the next free local nurse, or city radar."""
        if not supabase:
            return {"reassigned": False}

        rows = _rows(
            supabase.table("dispatch_requests")
            .select("*")
            .eq("id", dispatch_id)
            .limit(1)
            .execute()
        )
        if not rows:
            return {"reassigned": False}
        dr = rows[0]
        if dr.get("provider_type") != "nurse":
            return {"reassigned": False}

        # Refuse to reassign a visit once a nurse is already travelling, arrived, in session, or closed
        cur_status = (dr.get("status") or "").lower()
        if cur_status in ("en_route", "arrived", "in_progress", "completed", "cancelled"):
            return {"reassigned": False, "skipped": True, "reason": f"status:{cur_status}"}

        booking_id = dr.get("booking_id")
        visit_date = str(dr.get("scheduled_for") or datetime.now(IST).strftime("%Y-%m-%d"))[:10]
        slot_hhmm = _extract_slot_hhmm(dr) or "10:00"
        slot_min = _parse_hhmm_to_minutes(slot_hhmm) or 600
        dur_mins = int(dr.get("duration_minutes") or 45)
        now_utc = datetime.now(timezone.utc)
        now_iso = now_utc.isoformat()

        # Gather all previously declined/expired/assigned nurses for this dispatch
        excluded = set(dr.get("declined_by") or [])
        if declined_nurse_id:
            excluded.add(declined_nurse_id)
        if dr.get("assigned_provider_id"):
            excluded.add(dr["assigned_provider_id"])

        try:
            prev_offers = _rows(
                supabase.table("dispatch_offers")
                .select("provider_id, status")
                .eq("dispatch_request_id", dispatch_id)
                .execute()
            )
            for o in prev_offers:
                if o.get("status") in ("rejected", "expired", "declined", "pending") and o.get("provider_id"):
                    excluded.add(o["provider_id"])
        except Exception:
            pass

        patient_lat = float(dr.get("patient_lat") or 0)
        patient_lng = float(dr.get("patient_lng") or 0)
        b_city = ""
        if booking_id:
            b_res = _rows(
                supabase.table("bookings")
                .select("collection_city, collection_district")
                .eq("id", booking_id)
                .limit(1)
                .execute()
            )
            if b_res:
                b_city = b_res[0].get("collection_city") or b_res[0].get("collection_district") or ""

        all_verified = await asyncio.to_thread(_load_verified_nurses)
        strict_local, city_fb = _match_local_and_city_nurses(
            all_verified, patient_lat, patient_lng, b_city,
            (resolve_nursing_service(dr.get("service_subtype")) or {}).get("id"),
        )
        pool = [n for n in (strict_local + city_fb) if n["user_id"] not in excluded]

        next_nurse = await asyncio.to_thread(
            NurseDispatchService._pick_best_nurse_for_scheduled_slot,
            pool, visit_date, slot_min, dur_mins, None
        )

        if next_nurse:
            # Expire any prior pending offer(s) before issuing the cascaded offer
            try:
                supabase.table("dispatch_offers").update({
                    "status": "expired",
                    "responded_at": now_iso,
                }).eq("dispatch_request_id", dispatch_id).eq("status", "pending").execute()
            except Exception:
                pass

            # Offer to next nearest free nurse
            offer_id = str(uuid.uuid4())
            expires_at = (now_utc + timedelta(minutes=ADVANCE_OFFER_WINDOW_MINUTES)).isoformat()
            supabase.table("dispatch_offers").insert({
                "id": offer_id,
                "dispatch_request_id": dispatch_id,
                "provider_id": next_nurse["user_id"],
                "status": "pending",
                "distance_km": next_nurse.get("distance_km"),
                "offered_at": now_iso,
                "responded_at": None,
                "expires_at": expires_at,
            }).execute()

            _safe_update_dispatch(dispatch_id, {
                "status": "provider_notified",
                "assigned_provider_id": next_nurse["user_id"],
                "declined_by": list(excluded),
                "updated_at": now_iso,
            })

            await _notify_nurse_offer(
                candidate=next_nurse,
                offer_id=offer_id,
                dispatch_id=dispatch_id,
                service_label=dr.get("service_subtype") or "Home Nursing Visit",
                patient_address=dr.get("patient_address") or "",
                notes=dr.get("notes") or "",
                priority=dr.get("priority") or "normal",
                window_minutes=ADVANCE_OFFER_WINDOW_MINUTES,
            )
            return {
                "reassigned": True,
                "assigned_to": next_nurse["user_id"],
                "offered_to": next_nurse["user_id"],
                "nurse_name": next_nurse["name"],
            }

        # Nobody left for 1-to-1 advance cascade — mark searching so 90-min city radar + ops picks it up
        _safe_update_dispatch(dispatch_id, {
            "status": "searching",
            "assigned_provider_id": None,
            "declined_by": list(excluded),
            "updated_at": now_iso,
        })
        from app.services.ops_alerts import OpsAlertService
        OpsAlertService.create_alert(
            alert_type="nurse_advance_needs_coverage",
            entity_type="dispatch_request",
            entity_id=dispatch_id,
            severity="warning",
            details={"scheduled_for": visit_date, "slot_time": slot_hhmm, "booking_id": booking_id},
        )
        return {"reassigned": False, "escalated_to_radar": True}


def _safe_insert_booking(row: dict) -> dict:
    """Insert a booking row, gracefully stripping unknown columns if migration not yet run."""
    from app.routers.auth import _unknown_column
    payload = dict(row)
    for _ in range(len(payload) + 2):
        try:
            res = supabase.table("bookings").insert(payload).execute()
            if res.data:
                return res.data[0]
            return payload
        except Exception as e:
            err_str = str(e)
            bad = _unknown_column(err_str, payload)
            if bad:
                payload.pop(bad, None)
                continue
            # A database whose booking_kind check predates nurse visits
            # (database/nurse_booking_kind.sql not applied) rejects
            # 'nurse_visit'; nothing reads that value, so fall back rather
            # than fail every nurse booking.
            if "booking_kind_check" in err_str and payload.get("booking_kind") not in (None, "legacy"):
                payload["booking_kind"] = "legacy"
                continue
            raise
    return payload


def _safe_insert_dispatch(row: dict) -> dict:
    from app.routers.auth import _unknown_column
    payload = dict(row)
    for _ in range(len(payload) + 1):
        try:
            res = supabase.table("dispatch_requests").insert(payload).execute()
            if res.data:
                return res.data[0]
            return payload
        except Exception as e:
            bad = _unknown_column(str(e), payload)
            if bad:
                payload.pop(bad, None)
                continue
            raise
    return payload


def _safe_update_dispatch(dispatch_id: str, updates: dict) -> None:
    from app.routers.auth import _unknown_column
    payload = dict(updates)
    for _ in range(len(payload) + 1):
        try:
            supabase.table("dispatch_requests").update(payload).eq("id", dispatch_id).execute()
            return
        except Exception as e:
            bad = _unknown_column(str(e), payload)
            if bad:
                payload.pop(bad, None)
                if not payload:
                    return
                continue
            logger.warning(f"Failed updating dispatch {dispatch_id}: {e}")
            return


async def _notify_nurse_offer(
    *,
    candidate: dict,
    offer_id: str,
    dispatch_id: str,
    service_label: str,
    patient_address: str,
    notes: str,
    priority: str,
    window_minutes: int,
) -> None:
    """Send Email + Push + In-App Radar notification to a candidate nurse."""
    uid = candidate["user_id"]
    dist = candidate.get("distance_km")
    if candidate.get("email"):
        asyncio.create_task(
            asyncio.to_thread(
                EmailService.send_magic_dispatch_email_safe,
                to_email=candidate["email"],
                provider_name=candidate.get("name"),
                task_details={
                    "service_subtype": service_label,
                    "patient_address": patient_address,
                    "distance_km": dist,
                    "notes": notes,
                    "priority": priority,
                    "window_minutes": window_minutes,
                },
                offer_id=offer_id,
                provider_id=uid,
            )
        )
    asyncio.create_task(
        UniversalDispatchEngine._push_offer_to_candidate(
            provider_id=uid,
            service_subtype=service_label,
            distance_km=dist,
            patient_address=patient_address,
            priority=priority,
            dispatch_id=dispatch_id,
            offer_id=offer_id,
        )
    )
    asyncio.create_task(
        UniversalDispatchEngine._notify_offer_in_app(
            provider_id=uid,
            service_subtype=service_label,
            distance_km=dist,
            priority=priority,
            dispatch_id=dispatch_id,
            offer_id=offer_id,
        )
    )


async def _create_nurse_dispatch_with_offers(
    *,
    booking: dict,
    patient_id: str,
    candidates: List[dict],
    svc: dict,
    patient_lat: float,
    patient_lng: float,
    patient_address: str,
    address_details: dict,
    visit_date: str,
    slot_hhmm: str,
    dur_mins: int,
    assignment_mode: str,
    window_mins: int,
) -> dict:
    dispatch_id = str(uuid.uuid4())
    now_utc = datetime.now(timezone.utc)
    now_iso = now_utc.isoformat()
    expires_at = (now_utc + timedelta(minutes=window_mins)).isoformat()

    status = "provider_notified" if candidates else "searching"
    preassigned_uid = (
        candidates[0]["user_id"]
        if (assignment_mode == "advance" and len(candidates) == 1)
        else None
    )
    dispatch_row = {
        "id": dispatch_id,
        "patient_id": patient_id,
        "booking_id": booking["id"],
        "provider_type": "nurse",
        "service_subtype": svc["id"],
        "assignment_mode": assignment_mode,
        "scheduled_for": visit_date,
        "slot_time": slot_hhmm,
        "duration_minutes": dur_mins,
        "status": status,
        "assigned_provider_id": preassigned_uid,
        "patient_lat": patient_lat,
        "patient_lng": patient_lng,
        "patient_address": patient_address,
        "patient_address_details": address_details,
        "priority": "urgent" if assignment_mode == "urgent" else "normal",
        "notes": booking.get("notes") or svc["service_name"],
        "search_radius_km": FULL_TIME_NURSE_RADIUS_KM,
        "created_at": now_iso,
        "updated_at": now_iso,
    }
    if booking.get("series_id"):
        dispatch_row["series_id"] = booking["series_id"]

    await asyncio.to_thread(_safe_insert_dispatch, dispatch_row)

    offers_payload = []
    for c in candidates:
        offers_payload.append({
            "id": str(uuid.uuid4()),
            "dispatch_request_id": dispatch_id,
            "provider_id": c["user_id"],
            "status": "pending",
            "distance_km": c.get("distance_km"),
            "offered_at": now_iso,
            "responded_at": None,
            "expires_at": expires_at,
        })

    if offers_payload:
        await asyncio.to_thread(
            lambda: supabase.table("dispatch_offers").insert(offers_payload).execute()
        )
        for c, o in zip(candidates, offers_payload):
            await _notify_nurse_offer(
                candidate=c,
                offer_id=o["id"],
                dispatch_id=dispatch_id,
                service_label=svc["service_name"],
                patient_address=patient_address,
                notes=booking.get("notes") or "",
                priority=dispatch_row["priority"],
                window_minutes=window_mins,
            )

    return {
        "dispatch_id": dispatch_id,
        "booking_id": booking["id"],
        "status": status,
        "assignment_mode": assignment_mode,
        "all_candidates": len(candidates),
    }
