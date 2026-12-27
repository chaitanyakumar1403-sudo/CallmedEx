"""
End-to-End Physiotherapy Dispatch, Scheduling, Coverage & Lifecycle Service — CallMedex (Phase 3)

Mirrors the proven Nurse Dispatch reliability architecture while enforcing:
1. IST (UTC+05:30) everywhere — NEVER server UTC `date.today()`.
2. Zero PII before acceptance on coverage radar (no phone/email/live GPS/license).
3. Strict `service_radius_km` enforcement via haversine for home visits (district fallback
   only when coordinates are absent, flagged `location_source="district"`).
4. Payment-gated dispatch activation: online bookings hold a slot temporarily as
   `pending_payment` (15-min expiry) and NEVER notify/dispatch the physiotherapist until
   `activate_paid_physio_bookings(booking_id)` completes (idempotently).
5. Server-side procedure/mode pricing (`scope_of_services` -> `consultation_fees` ->
   `walkin_fee`/`consultation_fee`/`home_visit_fee`), rejecting <= 0 (422) and stale quotes (409).
6. Double-booking & seat-capacity (`max_patients_per_slot` + `slot_seat_index`) guard with
   clean compensation/rollback on multi-session series partial insert failures.
7. Appointment-time-relative cancellation policy (IST), rescheduling, 14-day self-service
   roster with safe leave handling (auto-reassign auto-assigned dispatches; never silently
   swap named providers!).
"""
from __future__ import annotations

import asyncio
import logging
import re
import uuid
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from app.database import supabase
from app.services.dispatch_engine import (
    DEFAULT_SEARCH_RADIUS_KM,
    URGENT_MAX_OFFERS,
    UniversalDispatchEngine,
    offer_window_minutes,
)
from app.services.email import EmailService
from app.services.marketplace import PricingService
from app.services.scope_catalogs import PHYSIOTHERAPIST_MASTER_CATALOG, compute_commercial_split
from app.utils.db_helpers import _rows
from app.utils.personas import is_test_persona

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))

URGENT_LOOKAHEAD_MINUTES = 90
ADVANCE_OFFER_WINDOW_MINUTES = 360  # 6 hours for future scheduled visits (never 10 min)
MIN_ADVANCE_OFFER_MINUTES = 60
PENDING_PAYMENT_HOLD_MINUTES = 15
DEFAULT_SERVICE_RADIUS_KM = float(DEFAULT_SEARCH_RADIUS_KM)  # 15 km
DEFAULT_HOME_VISIT_LEAD_MINUTES = 60
DEFAULT_MAX_DAILY_HOME_VISITS = 8
CITY_FALLBACK_RADIUS_KM = 35.0

# Appointment-time-relative cancellation policy fees (patient-initiated)
CANCEL_FREE_HOURS = 24.0
CANCEL_MID_HOURS = 2.0
CANCEL_MID_FEE_PCT = 0.10   # 10% between 2h and 24h before appointment
CANCEL_LATE_FEE_PCT = 0.20  # 20% within 2h or when provider is en_route

VALID_MODES = ("online", "home_visit", "in_person")
VALID_REPEAT_FREQUENCIES = ("daily", "alternate_days", "weekdays", "twice_weekly", "weekly")
CLOSED_BOOKING_STATUSES = frozenset({"cancelled", "slot_rejected", "expired", "no_show"})
CLOSED_DISPATCH_STATUSES = frozenset({
    "cancelled", "completed", "no_provider", "needs_manual_assignment", "expired", "slot_rejected", "no_show",
})
BLOCKED_CANCEL_STATUSES = frozenset({"in_progress", "arrived", "completed"})

DEFAULT_DURATION_BY_ID: Dict[str, int] = {
    "pt_assess_initial": 45,
    "pt_assess_followup": 30,
    "pt_home_session": 60,
    "pt_tele_rehab": 30,
    "pt_ortho_rehab": 60,
    "pt_neuro_stroke": 60,
    "pt_spine_pain": 45,
    "pt_manual_therapy": 40,
    "pt_electrotherapy": 30,
    "pt_sports_injury": 45,
    "pt_geriatric_fall": 45,
    "pt_chest_pulmonary": 40,
}

# Default slot grid for auto-assign home visit coverage when no named provider is selected
DEFAULT_HOME_SLOT_HOURS = list(range(7, 21))

_DISTRICT_ALIASES = {
    "vizag": "visakhapatnam",
    "visakhapatnam": "visakhapatnam",
    "bangalore": "bengaluru",
    "bengaluru": "bengaluru",
    "trivandrum": "thiruvananthapuram",
    "thiruvananthapuram": "thiruvananthapuram",
}
_GENERIC_DISTRICT_TOKENS = {
    "north", "south", "east", "west", "central", "upper", "lower",
    "urban", "rural", "city", "town", "district", "dist", "new", "old",
}


# ─── Typed Domain Exceptions ─────────────────────────────────────────────────

class PhysioServiceError(Exception):
    """Base error carrying HTTP status code for clean router translation."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


class SlotConflictError(PhysioServiceError):
    def __init__(self, message: str):
        super().__init__(message, status_code=409)


class StalePriceError(PhysioServiceError):
    def __init__(self, message: str):
        super().__init__(message, status_code=409)


class NoCoverageError(PhysioServiceError):
    def __init__(self, message: str):
        super().__init__(message, status_code=422)


class ValidationRuleError(PhysioServiceError):
    def __init__(self, message: str):
        super().__init__(message, status_code=422)


class NotFoundPhysioError(PhysioServiceError):
    def __init__(self, message: str):
        super().__init__(message, status_code=404)


class ForbiddenPhysioError(PhysioServiceError):
    def __init__(self, message: str):
        super().__init__(message, status_code=403)


# ─── IST Clock & Parsing Helpers ─────────────────────────────────────────────

def now_ist() -> datetime:
    return datetime.now(IST)


def today_ist_date() -> date:
    return now_ist().date()


def today_ist_str() -> str:
    return today_ist_date().isoformat()


def normalize_mode(mode: Optional[str]) -> str:
    raw = (mode or "home_visit").strip().lower()
    if raw in ("online", "video", "teleconsultation", "tele_rehab", "tele-rehab"):
        return "online"
    if raw in ("in_person", "in-person", "clinic", "walk_in", "walk-in", "walkin"):
        return "in_person"
    if raw in ("home_visit", "home-visit", "home"):
        return "home_visit"
    raise ValidationRuleError(f"Unsupported physiotherapy mode '{mode}'. Use online, home_visit, or in_person.")


def catalog_modality_matches(catalog_modality: Optional[str], mode: str) -> bool:
    mod = (catalog_modality or "hybrid").strip().lower()
    if mod in ("hybrid", "both", "all"):
        return True
    if mode == "home_visit":
        return mod in ("home", "home_visit")
    if mode == "in_person":
        return mod in ("clinic", "in_person")
    if mode == "online":
        return mod in ("online", "video", "teleconsultation")
    return False


def _matches_district(loc_a: Dict[str, Any], target: Optional[str]) -> bool:
    if not target or not target.strip():
        return False

    def _norm(val: Optional[str]) -> str:
        raw = "".join(ch for ch in (val or "").lower() if ch.isalnum())
        return _DISTRICT_ALIASES.get(raw, raw)

    def _tokens(val: Optional[str]) -> List[str]:
        parts = [p for p in re.split(r"[^a-z0-9]+", (val or "").lower()) if p]
        return [_DISTRICT_ALIASES.get(p, p) for p in parts]

    want_norm = _norm(target)
    if not want_norm:
        return False
    want_tokens = _tokens(target)
    for field in ("district", "city"):
        cand = str(loc_a.get(field) or "")
        cand_norm = _norm(cand)
        if not cand_norm:
            continue
        if cand_norm == want_norm:
            return True
        if want_tokens and not set(want_tokens).issubset(_GENERIC_DISTRICT_TOKENS):
            if len(want_norm) >= 4 and all(t in set(_tokens(cand)) for t in want_tokens):
                return True
    return False


def _parse_hhmm_to_minutes(hhmm: Optional[str]) -> Optional[int]:
    if not hhmm:
        return None
    try:
        parts = str(hhmm).strip().split(":")
        h, m = int(parts[0]), int(parts[1])
        if 0 <= h < 24 and 0 <= m < 60:
            return h * 60 + m
    except Exception:
        pass
    return None


def _format_display_12h(hour: int, minute: int = 0) -> str:
    ampm = "AM" if hour < 12 else "PM"
    h12 = (hour % 12) or 12
    return f"{h12}:{minute:02d} {ampm}"


def _extract_slot_hhmm(row: dict) -> str:
    st = str(row.get("slot_time") or "").strip()
    if st and ":" in st and len(st) >= 4:
        return st[:5]
    sid = str(row.get("slot_id") or "")
    parts = sid.split("|")
    if len(parts) >= 3 and ":" in parts[2]:
        return parts[2][:5]
    s_start = str(row.get("slot_start") or "")
    if "T" in s_start:
        try:
            dt = datetime.fromisoformat(s_start.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=IST)
            return dt.astimezone(IST).strftime("%H:%M")
        except Exception:
            if len(s_start.split("T")[1]) >= 5:
                return s_start.split("T")[1][:5]
    return ""


def _extract_slot_date_ist(row: dict) -> str:
    for field in ("collection_date", "scheduled_for", "booking_date", "preferred_date"):
        val = row.get(field)
        if val:
            s = str(val).strip()
            if len(s) >= 10 and s[4:5] == "-" and s[7:8] == "-":
                return s[:10]
    s_start = str(row.get("slot_start") or "")
    if s_start:
        try:
            dt = datetime.fromisoformat(s_start.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                return s_start[:10]
            return dt.astimezone(IST).strftime("%Y-%m-%d")
        except Exception:
            if len(s_start) >= 10:
                return s_start[:10]
    sid = str(row.get("slot_id") or "")
    parts = sid.split("|")
    if len(parts) >= 2 and len(parts[1]) == 10 and parts[1].count("-") == 2:
        return parts[1]
    return ""


def _parse_datetime_ist(val: Optional[str]) -> Optional[datetime]:
    if not val:
        return None
    try:
        dt = datetime.fromisoformat(str(val).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=IST)
        return dt.astimezone(IST)
    except Exception:
        return None


def _windows_overlap(start1: int, dur1: int, start2: int, dur2: int) -> bool:
    end1 = start1 + max(15, dur1)
    end2 = start2 + max(15, dur2)
    return start1 < end2 and start2 < end1


def _is_stale_pending_payment(booking: dict, ref_utc: Optional[datetime] = None) -> bool:
    """True when a `pending_payment` (or unpaid `pending` physio) hold has expired."""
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


def _generate_series_dates(start_d: date, count: int, frequency: str) -> List[date]:
    freq = (frequency or "daily").strip().lower()
    if freq not in VALID_REPEAT_FREQUENCIES:
        raise ValidationRuleError(
            f"Invalid repeat_frequency '{frequency}'. Use one of: {', '.join(VALID_REPEAT_FREQUENCIES)}."
        )
    dates: List[date] = []
    cur = start_d
    if freq == "daily":
        return [start_d + timedelta(days=i) for i in range(count)]
    if freq == "alternate_days":
        return [start_d + timedelta(days=i * 2) for i in range(count)]
    if freq == "weekly":
        return [start_d + timedelta(days=i * 7) for i in range(count)]
    if freq == "twice_weekly":
        offsets = [3, 4]
        idx = 0
        while len(dates) < count:
            dates.append(cur)
            cur = cur + timedelta(days=offsets[idx % 2])
            idx += 1
        return dates
    # weekdays (Mon-Fri)
    while len(dates) < count:
        if cur.weekday() < 5:
            dates.append(cur)
        cur = cur + timedelta(days=1)
    return dates


def _advance_offer_window_minutes(visit_date_str: str, slot_hhmm: str) -> int:
    """Offer expiry window for future scheduled visits (never 10 min!)."""
    try:
        slot_dt = datetime.fromisoformat(f"{visit_date_str}T{slot_hhmm}:00+05:30")
        mins_until = (slot_dt - now_ist()).total_seconds() / 60.0
        if mins_until <= 90:
            return max(offer_window_minutes(), 15)
        # Leave at least 2 hours before the slot, capped at 6 hours.
        window = min(float(ADVANCE_OFFER_WINDOW_MINUTES), max(float(MIN_ADVANCE_OFFER_MINUTES), mins_until - 120.0))
        return int(round(window))
    except Exception:
        return ADVANCE_OFFER_WINDOW_MINUTES


# ─── Canonical Catalog & Pricing ─────────────────────────────────────────────

def get_physio_catalog() -> List[Dict[str, Any]]:
    """Canonical physiotherapy catalog enriched with live platform_fee_pct split."""
    fee_pct = PricingService.platform_fee_pct()
    out: List[Dict[str, Any]] = []
    for item in PHYSIOTHERAPIST_MASTER_CATALOG:
        price = float(item.get("benchmark_price", 500.0))
        split = compute_commercial_split(price, platform_fee_pct=fee_pct)
        sid = item["id"]
        out.append({
            **item,
            "price": split["gross_price"],
            "custom_price": split["gross_price"],
            "platform_fee_pct": split["platform_fee_pct"],
            "platform_fee_amount": split["platform_fee_amount"],
            "provider_share_amount": split["provider_share_amount"],
            "duration_minutes": DEFAULT_DURATION_BY_ID.get(sid, 45),
            "supports_repeat": sid != "pt_assess_initial",
        })
    return out


def resolve_physio_service(service_id: Optional[str]) -> Optional[Dict[str, Any]]:
    if not service_id:
        return None
    key = service_id.strip().lower()
    catalog = get_physio_catalog()
    for item in catalog:
        if item["id"].lower() == key:
            return item
    for item in catalog:
        if item["service_name"].lower() == key:
            return item
    for item in catalog:
        if key in item["service_name"].lower():
            return item
    return None


def offered_service_ids(scope: Any) -> Optional[set]:
    """Active catalog IDs from `physiotherapists.scope_of_services`, or None if unset."""
    if not isinstance(scope, list) or not scope:
        return None
    ids = set()
    for item in scope:
        if not isinstance(item, dict):
            continue
        if item.get("is_active", item.get("enabled", True)) is False:
            continue
        sid = (item.get("id") or item.get("code") or "").strip().lower()
        if sid:
            ids.add(sid)
    return ids if ids else None


def resolve_physio_price(
    *,
    provider_profile: Optional[dict],
    provider_user_id: Optional[str],
    mode: str,
    service_ids: Optional[List[str]] = None,
) -> Tuple[float, List[Dict[str, Any]], int]:
    """Authoritative server-side price, selected service line items, and total duration."""
    norm = normalize_mode(mode)
    clean_ids = [str(s).strip() for s in (service_ids or []) if str(s).strip()]
    catalog_by_id = {c["id"].lower(): c for c in get_physio_catalog()}
    catalog_by_name = {c["service_name"].lower(): c for c in get_physio_catalog()}

    def _match_scope_item(scope_list: list, query: str) -> Optional[dict]:
        q = query.strip().lower()
        for entry in scope_list:
            if not isinstance(entry, dict):
                continue
            eid = str(entry.get("id") or entry.get("code") or "").strip().lower()
            ename = str(entry.get("service_name") or entry.get("name") or "").strip().lower()
            if q == eid or (ename and q == ename):
                return entry
        return None

    # 1. Explicit service_ids requested -> match scope_of_services / master catalog
    if clean_ids:
        line_items: List[Dict[str, Any]] = []
        total_price = 0.0
        total_duration = 0
        scope_list = (
            provider_profile.get("scope_of_services")
            if provider_profile and isinstance(provider_profile.get("scope_of_services"), list)
            else []
        )

        for req_id in clean_ids:
            q_low = req_id.lower()
            matched_scope = _match_scope_item(scope_list, req_id) if scope_list else None
            matched_cat = catalog_by_id.get(q_low) or catalog_by_name.get(q_low)
            if not matched_cat and matched_scope:
                s_id_low = str(matched_scope.get("id") or "").strip().lower()
                s_name_low = str(matched_scope.get("service_name") or "").strip().lower()
                matched_cat = catalog_by_id.get(s_id_low) or catalog_by_name.get(s_name_low)
            if not matched_cat:
                matched_cat = resolve_physio_service(req_id)

            if scope_list and matched_scope is not None:
                if matched_scope.get("is_active", matched_scope.get("enabled", True)) is False:
                    raise ValidationRuleError(f"Service '{req_id}' is not currently offered by this physiotherapist.")
                modality = matched_scope.get("modality") or (matched_cat.get("modality") if matched_cat else "hybrid")
                if not catalog_modality_matches(modality, norm):
                    raise ValidationRuleError(
                        f"Service '{matched_scope.get('service_name') or req_id}' is not available for '{norm}' mode."
                    )
                raw_price = (
                    matched_scope.get("custom_price")
                    if matched_scope.get("custom_price") is not None
                    else matched_scope.get("price")
                    if matched_scope.get("price") is not None
                    else matched_scope.get("benchmark_price")
                )
                unit = float(raw_price or 0)
                if unit <= 0 and matched_cat:
                    unit = float(matched_cat.get("benchmark_price") or 0)
                dur = int(matched_scope.get("duration_minutes") or (matched_cat.get("duration_minutes") if matched_cat else 45))
                item_id = matched_scope.get("id") or (matched_cat.get("id") if matched_cat else req_id)
                item_name = matched_scope.get("service_name") or (matched_cat.get("service_name") if matched_cat else req_id)
            elif matched_cat:
                if scope_list:
                    # Provider configured a custom scope and excluded this catalog item
                    raise ValidationRuleError(
                        f"Service '{matched_cat['service_name']}' is not offered by this physiotherapist."
                    )
                if not catalog_modality_matches(matched_cat.get("modality"), norm):
                    raise ValidationRuleError(
                        f"Service '{matched_cat['service_name']}' is not available for '{norm}' mode."
                    )
                unit = float(matched_cat.get("benchmark_price") or 0)
                dur = int(matched_cat.get("duration_minutes") or 45)
                item_id = matched_cat["id"]
                item_name = matched_cat["service_name"]
            else:
                raise ValidationRuleError(f"Unknown physiotherapy service '{req_id}'.")

            if unit <= 0:
                raise ValidationRuleError(f"Service '{item_name}' does not have a valid positive price configured.")
            total_price += unit
            total_duration += dur
            line_items.append({
                "id": item_id,
                "service_name": item_name,
                "modality": norm,
                "unit_price": round(unit, 2),
                "duration_minutes": dur,
            })

        total_price = round(total_price, 2)
        if total_price <= 0:
            raise ValidationRuleError("Calculated physiotherapy booking amount must be greater than ₹0.")
        return total_price, line_items, max(30, min(total_duration, 180))

    # 2. Auto-assign home visit without explicit service_ids -> canonical home session
    if not provider_profile and not provider_user_id:
        if norm != "home_visit":
            raise ValidationRuleError("Please choose a physiotherapist for online or in-person consultations.")
        cat = catalog_by_id["pt_home_session"]
        price = float(cat["benchmark_price"])
        return price, [{
            "id": cat["id"],
            "service_name": cat["service_name"],
            "modality": norm,
            "unit_price": price,
            "duration_minutes": int(cat["duration_minutes"]),
        }], int(cat["duration_minutes"])

    # 3. Named provider without explicit service_ids:
    #    consultation_fees -> walkin_fee (for in_person) -> consultation_fee / home_visit_fee
    fee = 0.0
    if supabase and provider_user_id:
        try:
            cf_rows = _rows(
                supabase.table("consultation_fees")
                .select("fee_type, amount, is_active")
                .eq("doctor_id", provider_user_id)
                .eq("is_active", True)
                .execute()
            )
            wanted = ("online", "teleconsultation") if norm == "online" else (norm,)
            for cf in cf_rows:
                if cf.get("is_active", True) is False:
                    continue
                if cf.get("fee_type") in wanted and float(cf.get("amount") or 0) > 0:
                    fee = float(cf["amount"])
                    break
        except Exception:
            pass

    if fee <= 0 and provider_profile:
        if norm == "home_visit":
            fee = float(provider_profile.get("home_visit_fee") or 0)
        elif norm == "in_person":
            walkin = float(provider_profile.get("walkin_fee") or 0)
            fee = walkin if walkin > 0 else float(provider_profile.get("consultation_fee") or 0)
        else:
            fee = float(provider_profile.get("consultation_fee") or 0)

    fee = round(fee, 2)
    if fee <= 0:
        raise ValidationRuleError(
            f"This physiotherapist has not published a valid fee for '{norm}' sessions."
        )
    default_id = "pt_home_session" if norm == "home_visit" else ("pt_tele_rehab" if norm == "online" else "pt_assess_initial")
    default_cat = catalog_by_id[default_id]
    return fee, [{
        "id": default_cat["id"],
        "service_name": default_cat["service_name"],
        "modality": norm,
        "unit_price": fee,
        "duration_minutes": int(default_cat["duration_minutes"]),
    }], int(default_cat["duration_minutes"])


# ─── Provider & Schedule Loaders ─────────────────────────────────────────────

def _resolve_physio_identity(provider_id: str) -> Optional[Tuple[str, Optional[str]]]:
    """Return (user_id, profile_id) for either physiotherapists.user_id or physiotherapists.id."""
    if not supabase or not provider_id:
        return None
    try:
        rows = _rows(
            supabase.table("physiotherapists")
            .select("id, user_id")
            .or_(f"user_id.eq.{provider_id},id.eq.{provider_id}")
            .limit(1)
            .execute()
        )
        if rows and rows[0].get("user_id"):
            return rows[0]["user_id"], rows[0].get("id")
    except Exception as e:
        logger.warning(f"_resolve_physio_identity failed for {provider_id}: {e}")
    return None


def _unlisted_provider_ids(user_ids: List[str]) -> set:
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
        logger.error(f"provider_settings visibility lookup failed: {e}")
        raise PhysioServiceError("Could not verify provider directory visibility. Please retry.", status_code=503)


def _load_verified_physios(provider_id: Optional[str] = None) -> List[dict]:
    """Load verified, active, listed, non-test-persona physiotherapists."""
    if not supabase:
        return []
    q = supabase.table("physiotherapists").select("*").eq("verification_status", "verified")
    if provider_id:
        q = q.or_(f"user_id.eq.{provider_id},id.eq.{provider_id}")
    try:
        pt_rows = _rows(q.execute())
    except Exception as e:
        logger.warning(f"_load_verified_physios query failed: {e}")
        return []
    if not pt_rows:
        return []

    uids = list({r["user_id"] for r in pt_rows if r.get("user_id")})
    if not uids:
        return []

    unlisted = _unlisted_provider_ids(uids)

    users_by_id: Dict[str, dict] = {}
    try:
        u_rows = _rows(
            supabase.table("users")
            .select(
                "id, full_name, mobile, email, owner_email, registrant_role, role, "
                "city, district, state, address, pincode, is_active, registration_status"
            )
            .in_("id", uids)
            .execute()
        )
        users_by_id = {u["id"]: u for u in u_rows if u.get("id")}
    except Exception as e:
        logger.warning(f"Physio users join failed: {e}")

    locs_by_id: Dict[str, dict] = {}
    try:
        l_rows = _rows(
            supabase.table("provider_locations")
            .select("user_id, is_online, current_lat, current_lng, last_updated")
            .eq("provider_type", "physiotherapist")
            .in_("user_id", uids)
            .execute()
        )
        locs_by_id = {r["user_id"]: r for r in l_rows if r.get("user_id")}
    except Exception:
        pass

    from app.services import ratings as _ratings
    rating_map = _ratings.get_summaries(uids, db=supabase)

    enriched: List[dict] = []
    for p in pt_rows:
        uid = p.get("user_id")
        if not uid or uid in unlisted:
            continue
        if (p.get("verification_status") or "").lower() != "verified":
            continue
        u = users_by_id.get(uid) or {}
        if u and u.get("is_active") is False:
            continue
        if u and (u.get("registration_status") or "").lower() == "suspended":
            continue
        if u and (u.get("role") or "").lower() not in ("", "physiotherapist"):
            continue
        if is_test_persona(u) or is_test_persona(p):
            continue

        loc = locs_by_id.get(uid) or {}
        is_online = bool(loc.get("is_online") if loc.get("is_online") is not None else p.get("is_online"))

        live_lat = loc.get("current_lat") if loc.get("current_lat") is not None else p.get("current_lat")
        live_lng = loc.get("current_lng") if loc.get("current_lng") is not None else p.get("current_lng")
        base_lat = p.get("base_lat")
        base_lng = p.get("base_lng")

        if is_online and live_lat is not None and live_lng is not None:
            lat, lng, location_source = float(live_lat), float(live_lng), "live"
        elif base_lat is not None and base_lng is not None:
            lat, lng, location_source = float(base_lat), float(base_lng), "base"
        elif live_lat is not None and live_lng is not None:
            lat, lng, location_source = float(live_lat), float(live_lng), "live"
        else:
            lat, lng, location_source = None, None, "district"

        try:
            radius_km = float(p.get("service_radius_km") or DEFAULT_SERVICE_RADIUS_KM)
            if radius_km <= 0:
                radius_km = DEFAULT_SERVICE_RADIUS_KM
        except (TypeError, ValueError):
            radius_km = DEFAULT_SERVICE_RADIUS_KM

        try:
            lead_mins = int(p.get("home_visit_lead_minutes")) if p.get("home_visit_lead_minutes") is not None else DEFAULT_HOME_VISIT_LEAD_MINUTES
        except (TypeError, ValueError):
            lead_mins = DEFAULT_HOME_VISIT_LEAD_MINUTES

        try:
            max_daily = int(p.get("max_daily_home_visits")) if p.get("max_daily_home_visits") is not None else DEFAULT_MAX_DAILY_HOME_VISITS
        except (TypeError, ValueError):
            max_daily = DEFAULT_MAX_DAILY_HOME_VISITS

        r_sum = rating_map.get(uid) or {}
        enriched.append({
            "profile_id": p.get("id"),
            "user_id": uid,
            "name": u.get("full_name") or p.get("full_name") or "Physiotherapist",
            "email": u.get("email") or "",
            "mobile": u.get("mobile") or "",
            "city": p.get("city") or u.get("city") or "",
            "district": p.get("district") or u.get("district") or "",
            "state": u.get("state") or "",
            "qualification": p.get("qualification") or "BPT / MPT",
            "specializations": list(p.get("specializations") or []),
            "years_of_experience": p.get("years_of_experience") or 0,
            "bio": p.get("bio") or "",
            "profile_photo_url": p.get("profile_photo_url") or "",
            "languages_spoken": list(p.get("languages_spoken") or []),
            "clinic_center_name": p.get("clinic_center_name") or p.get("clinic_name") or "",
            "clinic_address": u.get("address") or "",
            "consultation_fee": p.get("consultation_fee"),
            "walkin_fee": p.get("walkin_fee"),
            "home_visit_fee": p.get("home_visit_fee"),
            "available_for_online": bool(p.get("available_for_online", False)),
            "available_for_home_visit": bool(p.get("available_for_home_visit", False)),
            "consultation_mode": (p.get("consultation_mode") or "both").lower(),
            "is_online": is_online,
            "lat": lat,
            "lng": lng,
            "location_source": location_source,
            "service_radius_km": radius_km,
            "home_visit_lead_minutes": max(0, lead_mins),
            "max_daily_home_visits": max(1, max_daily),
            "rating": r_sum.get("average_stars") if r_sum.get("average_stars") is not None else p.get("rating"),
            "rating_count": r_sum.get("rating_count", 0),
            "scope_of_services": p.get("scope_of_services") or [],
            "offered_services": offered_service_ids(p.get("scope_of_services")),
            "raw_profile": p,
        })
    return enriched


def _sanitize_provider_preview(p: dict) -> dict:
    """Strictly strip all PII & live GPS before booking acceptance."""
    return {
        "provider_id": p.get("user_id"),
        "user_id": p.get("user_id"),
        "profile_id": p.get("profile_id"),
        "name": p.get("name") or "Physiotherapist",
        "qualification": p.get("qualification") or "BPT / MPT",
        "specializations": p.get("specializations") or [],
        "years_of_experience": p.get("years_of_experience") or 0,
        "languages_spoken": p.get("languages_spoken") or [],
        "clinic_center_name": p.get("clinic_center_name") or "",
        "city": p.get("city") or "",
        "district": p.get("district") or "",
        "distance_km": p.get("distance_km"),
        "eta_minutes": p.get("eta_minutes"),
        "location_source": p.get("location_source", "district"),
        "service_radius_km": p.get("service_radius_km"),
        "consultation_fee": p.get("consultation_fee"),
        "walkin_fee": p.get("walkin_fee"),
        "home_visit_fee": p.get("home_visit_fee"),
        "rating": p.get("rating"),
        "rating_count": p.get("rating_count", 0),
        "is_online": bool(p.get("is_online")),
    }


def _provider_offers_service(physio: dict, service_id: Optional[str]) -> bool:
    if not service_id:
        return True
    offered = physio.get("offered_services")
    if offered is None:
        return True
    return service_id.strip().lower() in offered


def _match_physios_for_mode(
    physios: List[dict],
    mode: str,
    lat: Optional[float] = None,
    lng: Optional[float] = None,
    city: Optional[str] = None,
    district: Optional[str] = None,
    service_id: Optional[str] = None,
) -> List[dict]:
    """Filter verified physiotherapists strictly by mode, service, and radius/district."""
    matched: List[dict] = []
    target_loc = (district or city or "").strip()
    has_patient_coords = lat is not None and lng is not None

    for p in physios:
        if not _provider_offers_service(p, service_id):
            continue

        if mode == "online" and not p.get("available_for_online"):
            continue
        if mode == "home_visit":
            if not p.get("available_for_home_visit"):
                continue
            if p.get("consultation_mode") == "online":
                continue

        item = dict(p)
        if mode == "home_visit":
            p_lat, p_lng = p.get("lat"), p.get("lng")
            if has_patient_coords and p_lat is not None and p_lng is not None:
                dist = UniversalDispatchEngine.haversine_km(float(lat), float(lng), float(p_lat), float(p_lng))
                if dist > float(p["service_radius_km"]):
                    # Strictly enforce service_radius_km when coordinates exist!
                    continue
                item["distance_km"] = round(dist, 2)
                item["eta_minutes"] = UniversalDispatchEngine.estimate_eta_minutes(dist, "physiotherapist")
            else:
                # Fall back cleanly to district match ONLY when coordinates are missing
                if target_loc and not _matches_district(p, target_loc):
                    continue
                if not target_loc and not (has_patient_coords and p_lat is not None and p_lng is not None):
                    # No coordinates and no district specified — still include as district-unknown only if exact single provider
                    pass
                item["distance_km"] = None
                item["eta_minutes"] = None
                item["location_source"] = "district"
        else:
            if target_loc and not _matches_district(p, target_loc):
                continue
            item["distance_km"] = None
            item["eta_minutes"] = None

        matched.append(item)

    def _rank(x: dict):
        d = x["distance_km"] if x.get("distance_km") is not None else 999.0
        rating = -(x["rating"] if x.get("rating") is not None else 3.5)
        online_rank = 0 if x.get("is_online") else 1
        return (online_rank if mode == "home_visit" else 0, round(d), rating, d)

    matched.sort(key=_rank)
    return matched


def _load_physio_roster_for_date(uids: List[str], target_date: str) -> Dict[str, dict]:
    if not supabase or not uids:
        return {}
    try:
        rows = _rows(
            supabase.table("physio_roster")
            .select("physio_user_id, status, shift_window, max_jobs, notes")
            .in_("physio_user_id", uids)
            .eq("roster_date", target_date)
            .execute()
        )
        return {r["physio_user_id"]: r for r in rows if r.get("physio_user_id")}
    except Exception:
        return {}


def _load_physio_roster_range(uids: List[str], from_date: str, to_date: str) -> Dict[str, Dict[str, dict]]:
    out: Dict[str, Dict[str, dict]] = {}
    if not supabase or not uids:
        return out
    try:
        rows = _rows(
            supabase.table("physio_roster")
            .select("physio_user_id, roster_date, status, shift_window, max_jobs, notes")
            .in_("physio_user_id", uids)
            .gte("roster_date", from_date)
            .lte("roster_date", to_date)
            .execute()
        )
        for r in rows:
            uid = r.get("physio_user_id")
            rdate = str(r.get("roster_date") or "")[:10]
            if uid and rdate:
                out.setdefault(uid, {})[rdate] = r
    except Exception:
        pass
    return out


def _load_blocked_dates(uids: List[str], from_date: str, to_date: str) -> Dict[str, set]:
    out: Dict[str, set] = {}
    if not supabase or not uids:
        return out
    try:
        rows = _rows(
            supabase.table("doctor_blocked_dates")
            .select("doctor_id, blocked_date")
            .in_("doctor_id", uids)
            .gte("blocked_date", from_date)
            .lte("blocked_date", to_date)
            .execute()
        )
        for r in rows:
            did = r.get("doctor_id")
            bdate = str(r.get("blocked_date") or "")[:10]
            if did and bdate:
                out.setdefault(did, set()).add(bdate)
    except Exception:
        pass
    return out


def _load_avail_blocks(uids: List[str], mode: Optional[str] = None) -> Dict[str, List[dict]]:
    out: Dict[str, List[dict]] = {}
    if not supabase or not uids:
        return out
    try:
        rows = _rows(
            supabase.table("doctor_availability")
            .select("*")
            .in_("doctor_id", uids)
            .eq("is_active", True)
            .execute()
        )
        allowed_modes = None
        if mode == "online":
            allowed_modes = {"online", "teleconsultation", "both"}
        elif mode == "in_person":
            allowed_modes = {"in_person", "both"}
        elif mode == "home_visit":
            allowed_modes = {"home_visit", "both"}
        for r in rows:
            if r.get("is_active", True) is False:
                continue
            cm = (r.get("consultation_mode") or "in_person").lower()
            if allowed_modes and cm not in allowed_modes:
                continue
            out.setdefault(r["doctor_id"], []).append(r)
    except Exception:
        pass
    return out


def _load_physio_busy_state(
    uids: List[str],
    profile_to_user: Dict[str, str],
    target_date: str,
) -> Tuple[Dict[str, Dict[str, List[int]]], Dict[str, List[Tuple[int, int]]], Dict[str, int]]:
    """
    Returns:
      occupied_seats: {user_id: {"HH:MM": [seat_index, ...]}}
      busy_windows:   {user_id: [(start_min, dur_min), ...]}
      daily_counts:   {user_id: active_booking_count_on_target_date}
    """
    occupied_seats: Dict[str, Dict[str, List[int]]] = {}
    busy_windows: Dict[str, List[Tuple[int, int]]] = {}
    daily_counts: Dict[str, int] = {}
    if not supabase or not uids:
        return occupied_seats, busy_windows, daily_counts

    query_ids = list(set(uids) | set(profile_to_user.keys()))
    seen_booking_ids: set = set()
    now_utc = datetime.now(timezone.utc)

    # 1. Bookings
    try:
        b_rows = _rows(
            supabase.table("bookings")
            .select("id, provider_id, provider_type, service_type, consultation_mode, status, payment_status, slot_id, slot_start, slot_end, slot_seat_index, created_at, collection_date")
            .in_("provider_id", query_ids)
            .execute()
        )
        for b in b_rows:
            st = (b.get("status") or "").lower()
            if st in CLOSED_BOOKING_STATUSES:
                continue
            if _is_stale_pending_payment(b, now_utc):
                continue
            b_date = _extract_slot_date_ist(b)
            if b_date != target_date:
                continue
            raw_pid = b.get("provider_id")
            uid = profile_to_user.get(raw_pid, raw_pid)
            if not uid or uid not in uids:
                continue
            hhmm = _extract_slot_hhmm(b)
            if hhmm:
                seat = int(b.get("slot_seat_index") or 1)
                occupied_seats.setdefault(uid, {}).setdefault(hhmm, []).append(seat)
                s_min = _parse_hhmm_to_minutes(hhmm)
                if s_min is not None:
                    dur = 45
                    if b.get("slot_start") and b.get("slot_end"):
                        sd = _parse_datetime_ist(b["slot_start"])
                        ed = _parse_datetime_ist(b["slot_end"])
                        if sd and ed and ed > sd:
                            dur = max(15, int((ed - sd).total_seconds() // 60))
                    busy_windows.setdefault(uid, []).append((s_min, dur))
            daily_counts[uid] = daily_counts.get(uid, 0) + 1
            if b.get("id"):
                seen_booking_ids.add(b["id"])
    except Exception as e:
        logger.debug(f"_load_physio_busy_state bookings note: {e}")

    # 2. Active dispatch_requests (auto-assign / on-demand home visits)
    try:
        dr_rows = _rows(
            supabase.table("dispatch_requests")
            .select("id, booking_id, assigned_provider_id, status, scheduled_for, slot_time, duration_minutes, created_at")
            .eq("provider_type", "physiotherapist")
            .in_("assigned_provider_id", uids)
            .execute()
        )
        for dr in dr_rows:
            if (dr.get("status") or "").lower() in CLOSED_DISPATCH_STATUSES:
                continue
            if dr.get("booking_id") in seen_booking_ids:
                continue
            s_for = _extract_slot_date_ist(dr) or str(dr.get("created_at") or "")[:10]
            if s_for != target_date:
                continue
            uid = dr.get("assigned_provider_id")
            hhmm = _extract_slot_hhmm(dr)
            s_min = _parse_hhmm_to_minutes(hhmm) if hhmm else None
            dur = int(dr.get("duration_minutes") or 45)
            if s_min is not None:
                busy_windows.setdefault(uid, []).append((s_min, dur))
            daily_counts[uid] = daily_counts.get(uid, 0) + 1
    except Exception as e:
        logger.debug(f"_load_physio_busy_state dispatches note: {e}")

    # 3. Pending offers holding a slot for this physio
    try:
        offers = _rows(
            supabase.table("dispatch_offers")
            .select("provider_id, dispatch_request_id, status, expires_at")
            .in_("provider_id", uids)
            .eq("status", "pending")
            .execute()
        )
        if offers:
            dr_ids = list({o["dispatch_request_id"] for o in offers if o.get("dispatch_request_id")})
            drs = _rows(
                supabase.table("dispatch_requests")
                .select("id, booking_id, provider_type, scheduled_for, slot_time, duration_minutes, status")
                .in_("id", dr_ids)
                .execute()
            ) if dr_ids else []
            dr_by_id = {d["id"]: d for d in drs if d.get("id")}
            for o in offers:
                if o.get("expires_at"):
                    exp = _parse_datetime_ist(o["expires_at"])
                    if exp and exp < now_ist():
                        continue
                dr = dr_by_id.get(o.get("dispatch_request_id")) or {}
                if dr.get("provider_type") != "physiotherapist":
                    continue
                if (dr.get("status") or "").lower() in CLOSED_DISPATCH_STATUSES:
                    continue
                if dr.get("booking_id") in seen_booking_ids:
                    continue
                if _extract_slot_date_ist(dr) != target_date:
                    continue
                hhmm = _extract_slot_hhmm(dr)
                s_min = _parse_hhmm_to_minutes(hhmm)
                if s_min is not None:
                    busy_windows.setdefault(o["provider_id"], []).append((s_min, int(dr.get("duration_minutes") or 45)))
    except Exception:
        pass

    return occupied_seats, busy_windows, daily_counts


def _roster_allows(
    roster_row: Optional[dict],
    slot_min: Optional[int],
    daily_count: int,
    max_daily_home_visits: int,
    mode: str,
) -> bool:
    if roster_row:
        r_status = (roster_row.get("status") or "available").lower()
        if r_status in ("leave", "unavailable"):
            return False
        if r_status == "half_day" and slot_min is not None:
            shift = (roster_row.get("shift_window") or "morning").lower()
            if shift == "morning" and slot_min >= 13 * 60 + 30:
                return False
            if shift == "evening" and slot_min < 13 * 60 + 30:
                return False
        max_jobs = int(roster_row.get("max_jobs") or 0)
        if max_jobs > 0 and daily_count >= max_jobs:
            return False
    if mode == "home_visit" and max_daily_home_visits > 0 and daily_count >= max_daily_home_visits:
        return False
    return True


def _slots_from_avail_for_date(
    physio: dict,
    target_d: date,
    mode: str,
    avail_blocks: List[dict],
    blocked_dates: set,
    roster_row: Optional[dict],
    occupied_seats: Dict[str, List[int]],
    daily_count: int,
    ist_now_dt: datetime,
) -> List[dict]:
    t_str = target_d.isoformat()
    if t_str in blocked_dates:
        return []
    if roster_row and (roster_row.get("status") or "").lower() in ("leave", "unavailable"):
        return []

    db_day = (target_d.weekday() + 1) % 7  # Python Mon=0 -> schema Sun=0
    day_blocks = [b for b in avail_blocks if b.get("day_of_week") == db_day]
    if not day_blocks:
        return []

    lead_mins = physio.get("home_visit_lead_minutes", DEFAULT_HOME_VISIT_LEAD_MINUTES) if mode == "home_visit" else 0
    is_today = target_d == ist_now_dt.date()
    cutoff_naive = (ist_now_dt + timedelta(minutes=lead_mins)).replace(tzinfo=None)

    slots: List[dict] = []
    seen = set()
    for av in day_blocks:
        try:
            sp = str(av["start_time"]).split(":")
            ep = str(av["end_time"]).split(":")
            cur = datetime.combine(target_d, time(int(sp[0]), int(sp[1])))
            end = datetime.combine(target_d, time(int(ep[0]), int(ep[1])))
            dur = max(10, int(av.get("slot_duration_minutes") or 30))
            max_pts = max(1, int(av.get("max_patients_per_slot") or 1))
        except Exception:
            continue

        while cur + timedelta(minutes=dur) <= end:
            if is_today and cur <= cutoff_naive:
                cur += timedelta(minutes=dur)
                continue
            hhmm = cur.strftime("%H:%M")
            end_hhmm = (cur + timedelta(minutes=dur)).strftime("%H:%M")
            slot_min = cur.hour * 60 + cur.minute
            if not _roster_allows(roster_row, slot_min, daily_count, physio.get("max_daily_home_visits", DEFAULT_MAX_DAILY_HOME_VISITS), mode):
                cur += timedelta(minutes=dur)
                continue
            taken_count = len(occupied_seats.get(hhmm, []))
            key = (hhmm, (av.get("location_name") or "").strip().lower())
            if key not in seen:
                seen.add(key)
                slots.append({
                    "time": hhmm,
                    "end_time": end_hhmm,
                    "display": _format_display_12h(cur.hour, cur.minute),
                    "consultation_mode": mode,
                    "duration_minutes": dur,
                    "max_patients": max_pts,
                    "booked_count": taken_count,
                    "remaining_seats": max(0, max_pts - taken_count),
                    "is_available": taken_count < max_pts,
                    "location": av.get("location_name") or physio.get("clinic_center_name") or "",
                    "location_address": av.get("location_address") or physio.get("clinic_address") or "",
                    "provider_id": physio["user_id"],
                })
            cur += timedelta(minutes=dur)

    slots.sort(key=lambda s: s["time"])
    return slots


def _pick_free_seat(
    *,
    physio: dict,
    visit_date: date,
    slot_time_str: str,
    mode: str,
    duration_minutes: int,
    allow_now: bool = False,
) -> Tuple[int, int, Optional[dict]]:
    """Validate roster, blocked date, availability, lead time, and capacity.
    Returns (seat_index, slot_duration_minutes, matched_avail_block)."""
    uid = physio["user_id"]
    prof_id = physio.get("profile_id")
    t_str = visit_date.isoformat()
    ist_now_dt = now_ist()

    if visit_date < ist_now_dt.date():
        raise ValidationRuleError("Cannot book a physiotherapy session in the past.")

    clean_slot = (slot_time_str or "").strip().upper()
    is_now = clean_slot == "NOW"
    if is_now and not (allow_now and mode == "home_visit"):
        raise ValidationRuleError("Urgent 'NOW' slot is only supported for home visits.")

    id_list = [uid] + ([prof_id] if prof_id and prof_id != uid else [])
    blocked = _load_blocked_dates(id_list, t_str, t_str)
    if t_str in (blocked.get(uid, set()) | (blocked.get(prof_id, set()) if prof_id else set())):
        raise SlotConflictError(f"{physio['name']} is unavailable on {t_str}.")

    roster_row = _load_physio_roster_for_date([uid], t_str).get(uid)
    p_map = {prof_id: uid} if prof_id else {}
    occ_map, busy_map, cnt_map = _load_physio_busy_state([uid], p_map, t_str)
    occ_for_uid = occ_map.get(uid, {})
    daily_count = cnt_map.get(uid, 0)

    if is_now:
        now_min = ist_now_dt.hour * 60 + ist_now_dt.minute
        if not _roster_allows(roster_row, now_min, daily_count, physio.get("max_daily_home_visits", DEFAULT_MAX_DAILY_HOME_VISITS), mode):
            raise SlotConflictError(f"{physio['name']} is not accepting visits right now.")
        for b_start, b_dur in busy_map.get(uid, []):
            if _windows_overlap(now_min, duration_minutes, b_start, b_dur):
                raise SlotConflictError(f"{physio['name']} is currently occupied in another session.")
        return 1, duration_minutes, None

    slot_min = _parse_hhmm_to_minutes(clean_slot)
    if slot_min is None:
        raise ValidationRuleError("Invalid slot_time format. Use 'HH:MM' or 'NOW'.")
    norm_hhmm = f"{slot_min // 60:02d}:{slot_min % 60:02d}"

    # Lead time check on today (IST)
    if visit_date == ist_now_dt.date():
        lead_mins = physio.get("home_visit_lead_minutes", DEFAULT_HOME_VISIT_LEAD_MINUTES) if mode == "home_visit" else 0
        slot_dt = datetime.fromisoformat(f"{t_str}T{norm_hhmm}:00+05:30")
        if slot_dt <= ist_now_dt + timedelta(minutes=lead_mins):
            raise ValidationRuleError(
                f"This time slot is too soon or has already passed (IST). Please allow at least {lead_mins} minutes lead time."
                if lead_mins > 0
                else "This time slot has already passed today (IST). Please pick a later slot."
            )

    if not _roster_allows(roster_row, slot_min, daily_count, physio.get("max_daily_home_visits", DEFAULT_MAX_DAILY_HOME_VISITS), mode):
        raise SlotConflictError(f"{physio['name']} is unavailable or at daily capacity on {t_str} at {norm_hhmm}.")

    avail_by_uid = _load_avail_blocks(id_list, mode=mode)
    avail_blocks = avail_by_uid.get(uid, []) + (avail_by_uid.get(prof_id, []) if prof_id and prof_id != uid else [])
    db_day = (visit_date.weekday() + 1) % 7
    matched_block = None
    for av in avail_blocks:
        if av.get("day_of_week") != db_day:
            continue
        s_av = _parse_hhmm_to_minutes(str(av.get("start_time") or ""))
        e_av = _parse_hhmm_to_minutes(str(av.get("end_time") or ""))
        block_dur = max(10, int(av.get("slot_duration_minutes") or 30))
        if s_av is not None and e_av is not None and s_av <= slot_min and slot_min + block_dur <= e_av:
            matched_block = av
            break

    if not matched_block:
        raise SlotConflictError(
            f"{physio['name']} does not have '{mode}' availability on {t_str} at {norm_hhmm}."
        )

    max_patients = max(1, int(matched_block.get("max_patients_per_slot") or 1))
    taken_seats = set(occ_for_uid.get(norm_hhmm, []))
    if len(taken_seats) >= max_patients:
        raise SlotConflictError(
            f"The {norm_hhmm} slot on {t_str} is fully booked. Please choose another time."
        )

    chosen_seat = 1
    for seat_idx in range(1, max_patients + 1):
        if seat_idx not in taken_seats:
            chosen_seat = seat_idx
            break

    block_dur = max(10, int(matched_block.get("slot_duration_minutes") or duration_minutes))
    return chosen_seat, max(duration_minutes, block_dur), matched_block


# ─── Safe Persistence Helpers ────────────────────────────────────────────────

def _safe_insert_booking(row: dict) -> dict:
    from app.routers.auth import _unknown_column
    payload = dict(row)
    for _ in range(len(payload) + 3):
        try:
            res = supabase.table("bookings").insert(payload).execute()
            return res.data[0] if res.data else payload
        except Exception as e:
            err_str = str(e)
            if "23505" in err_str or "duplicate key" in err_str.lower():
                raise
            bad = _unknown_column(err_str, payload)
            if bad:
                payload.pop(bad, None)
                continue
            if "bookings_status_check" in err_str and payload.get("status") == "pending_payment":
                logger.warning("bookings_status_check lacks 'pending_payment'; falling back to 'pending' (apply task19 SQL).")
                payload["status"] = "pending"
                continue
            if "bookings_booking_kind_check" in err_str and payload.get("booking_kind") == "physio_visit":
                payload["booking_kind"] = "legacy"
                continue
            raise
    return payload


def _safe_insert_dispatch(row: dict) -> dict:
    from app.routers.auth import _unknown_column
    payload = dict(row)
    for _ in range(len(payload) + 2):
        try:
            res = supabase.table("dispatch_requests").insert(payload).execute()
            return res.data[0] if res.data else payload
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
    for _ in range(len(payload) + 2):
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
            logger.warning(f"Failed updating physio dispatch {dispatch_id}: {e}")
            return


def _record_booking_history(
    booking_id: str,
    old_status: str,
    new_status: str,
    changed_by: Optional[str] = None,
    notes: str = "",
) -> None:
    if not supabase:
        return
    valid_actor = None
    audit_notes = notes
    if changed_by:
        try:
            uuid.UUID(str(changed_by))
            valid_actor = str(changed_by)
        except (ValueError, AttributeError):
            audit_notes = f"[{changed_by}] {notes}".strip()
    try:
        supabase.table("booking_history").insert({
            "id": str(uuid.uuid4()),
            "booking_id": booking_id,
            "old_status": old_status,
            "new_status": new_status,
            "changed_by": valid_actor,
            "notes": audit_notes,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }).execute()
    except Exception as e:
        logger.warning(f"Could not write booking_history for {booking_id}: {e}")


def _physio_notification_copy(mode: str, is_series: bool = False, series_day: int = 1, series_total: int = 1) -> Tuple[str, str]:
    """Role-accurate physiotherapy notification titles & labels (NEVER Doctor!)."""
    series_tag = f" (Session {series_day}/{series_total})" if is_series and series_total > 1 else ""
    if mode == "online":
        return f"New Physiotherapy Video Session{series_tag}", "physiotherapy video session"
    if mode == "home_visit":
        return f"New Physiotherapy Home Visit{series_tag}", "physiotherapy home visit"
    return f"New Walk-In Physiotherapy Booking{series_tag}", "walk-in physiotherapy session"


def _physio_action_url(mode: str, booking_id: str) -> str:
    if mode == "online":
        return f"/dashboard/physiotherapist/consult/{booking_id}"
    return "/dashboard/physiotherapist"


# ─── Notification Helpers ────────────────────────────────────────────────────

async def _notify_physio_offer(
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


async def _send_booking_party_alerts(
    *,
    booking: dict,
    patient_id: str,
    physio_user_id: Optional[str],
    mode: str,
    is_series: bool = False,
) -> None:
    if not supabase:
        return
    booking_id = booking["id"]
    slot_when = booking.get("slot_start") or ""
    amount = float(booking.get("final_amount") or booking.get("total_price") or 0)
    p_name = "Patient"
    p_email = ""
    try:
        u_rows = _rows(supabase.table("users").select("full_name, email").eq("id", patient_id).limit(1).execute())
        if u_rows:
            p_name = u_rows[0].get("full_name") or "Patient"
            p_email = u_rows[0].get("email") or ""
    except Exception:
        pass

    from app.services.notification_engine import NotificationEngine
    from app.services.push import CHANNEL_APPOINTMENTS

    # Patient alert
    _, visit_label = _physio_notification_copy(mode)
    patient_title = "Physiotherapy Session Confirmed"
    patient_body = f"Your {visit_label} is confirmed" + (f" for {slot_when[:16].replace('T', ' ')} IST." if slot_when else ".")
    try:
        await NotificationEngine.send_multi(
            user_id=patient_id,
            channels=["in_app", "push"],
            title=patient_title,
            body=patient_body,
            data={
                "booking_id": booking_id,
                "service_type": "physiotherapy",
                "consultation_mode": mode,
                "type": "booking_confirmed",
                "action_url": "/dashboard/patient",
                "channel_id": CHANNEL_APPOINTMENTS,
            },
        )
    except Exception as e:
        logger.warning(f"Patient physio confirmation alert failed for {booking_id}: {e}")

    if p_email:
        try:
            EmailService.send_booking_alert_email(
                to_email=p_email,
                recipient_role="patient",
                recipient_name=p_name,
                booking_details={
                    "booking_id": booking_id,
                    "service_type": "physiotherapy",
                    "slot_time": slot_when,
                    "amount": amount,
                },
            )
        except Exception as e:
            logger.warning(f"Patient physio email failed for {booking_id}: {e}")

    # Physiotherapist alert (role-aware copy + /dashboard/physiotherapist URL!)
    if not physio_user_id:
        return
    prov_title, _ = _physio_notification_copy(
        mode,
        is_series=is_series,
        series_day=int(booking.get("series_day") or 1),
        series_total=int(booking.get("series_total_days") or 1),
    )
    action_url = _physio_action_url(mode, booking_id)
    prov_body = f"{p_name} booked a {visit_label}" + (f" for {slot_when[:16].replace('T', ' ')} IST." if slot_when else ".")
    if mode == "home_visit" and booking.get("collection_address"):
        prov_body += f" Address: {booking['collection_address']}"
    try:
        await NotificationEngine.send_multi(
            user_id=physio_user_id,
            channels=["in_app", "push"],
            title=prov_title,
            body=prov_body,
            data={
                "booking_id": booking_id,
                "service_type": "physiotherapy",
                "consultation_mode": mode,
                "patient_name": p_name,
                "slot_time": slot_when,
                "action_url": action_url,
                "channel_id": CHANNEL_APPOINTMENTS,
            },
        )
    except Exception as e:
        logger.warning(f"Physiotherapist alert failed for {booking_id}: {e}")

    try:
        pr_rows = _rows(supabase.table("users").select("full_name, email").eq("id", physio_user_id).limit(1).execute())
        if pr_rows and pr_rows[0].get("email"):
            EmailService.send_booking_alert_email(
                to_email=pr_rows[0]["email"],
                recipient_role="provider",
                recipient_name=pr_rows[0].get("full_name") or "Physiotherapist",
                booking_details={
                    "booking_id": booking_id,
                    "patient_name": p_name,
                    "service_type": "physiotherapy",
                    "slot_time": slot_when,
                    "notes": booking.get("notes") or "Physiotherapy session booked via CallMedex",
                    "amount": amount,
                    "provider_role": "physiotherapist",
                    "action_url": action_url,
                },
            )
    except Exception as e:
        logger.warning(f"Physiotherapist email failed for {booking_id}: {e}")


# ─── Dispatch Creation Helpers ───────────────────────────────────────────────

async def _create_physio_auto_dispatch_with_offers(
    *,
    booking: dict,
    patient_id: str,
    candidates: List[dict],
    service_label: str,
    service_id: str,
    patient_lat: Optional[float],
    patient_lng: Optional[float],
    patient_address: str,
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
        "provider_type": "physiotherapist",
        "service_subtype": service_id or "physiotherapy",
        "is_direct": False,
        "assignment_mode": assignment_mode,
        "scheduled_for": visit_date,
        "slot_time": slot_hhmm,
        "duration_minutes": dur_mins,
        "status": status,
        "assigned_provider_id": preassigned_uid,
        "patient_lat": float(patient_lat) if patient_lat is not None else 0.0,
        "patient_lng": float(patient_lng) if patient_lng is not None else 0.0,
        "patient_address": patient_address,
        "priority": "urgent" if assignment_mode == "urgent" else "normal",
        "notes": booking.get("notes") or service_label,
        "search_radius_km": DEFAULT_SERVICE_RADIUS_KM,
        "created_at": now_iso,
        "updated_at": now_iso,
    }
    if booking.get("series_id"):
        dispatch_row["series_id"] = booking["series_id"]

    await asyncio.to_thread(_safe_insert_dispatch, dispatch_row)

    offers_payload = [
        {
            "id": str(uuid.uuid4()),
            "dispatch_request_id": dispatch_id,
            "provider_id": c["user_id"],
            "status": "pending",
            "distance_km": c.get("distance_km"),
            "offered_at": now_iso,
            "responded_at": None,
            "expires_at": expires_at,
        }
        for c in candidates
    ]
    if offers_payload:
        await asyncio.to_thread(
            lambda: supabase.table("dispatch_offers").insert(offers_payload).execute()
        )
        for c, o in zip(candidates, offers_payload):
            await _notify_physio_offer(
                candidate=c,
                offer_id=o["id"],
                dispatch_id=dispatch_id,
                service_label=service_label,
                patient_address=patient_address,
                notes=booking.get("notes") or "",
                priority=dispatch_row["priority"],
                window_minutes=window_mins,
            )

    return {
        "success": True,
        "dispatch_id": dispatch_id,
        "booking_id": booking["id"],
        "status": status,
        "assignment_mode": assignment_mode,
        "is_direct": False,
        "all_candidates": len(candidates),
    }


def _pick_best_auto_physio(
    pool: List[dict],
    visit_date: str,
    slot_min: int,
    duration_minutes: int,
    preferred_uid: Optional[str] = None,
) -> Optional[dict]:
    if not pool:
        return None
    uids = [p["user_id"] for p in pool]
    p_map = {p["profile_id"]: p["user_id"] for p in pool if p.get("profile_id")}
    roster_map = _load_physio_roster_for_date(uids, visit_date)
    blocked_map = _load_blocked_dates(uids + list(p_map.keys()), visit_date, visit_date)
    _, busy_map, cnt_map = _load_physio_busy_state(uids, p_map, visit_date)

    free: List[dict] = []
    for p in pool:
        uid = p["user_id"]
        pid = p.get("profile_id")
        if visit_date in (blocked_map.get(uid, set()) | (blocked_map.get(pid, set()) if pid else set())):
            continue
        if not _roster_allows(roster_map.get(uid), slot_min, cnt_map.get(uid, 0), p.get("max_daily_home_visits", DEFAULT_MAX_DAILY_HOME_VISITS), "home_visit"):
            continue
        if any(_windows_overlap(slot_min, duration_minutes, bs, bd) for bs, bd in busy_map.get(uid, [])):
            continue
        free.append(p)

    if not free:
        return None

    if preferred_uid:
        pref = next((p for p in free if p["user_id"] == preferred_uid), None)
        if pref:
            return pref

    free.sort(key=lambda p: (
        cnt_map.get(p["user_id"], 0),
        round(p["distance_km"]) if p.get("distance_km") is not None else 999,
        -(p["rating"] if p.get("rating") is not None else 3.5),
        p["distance_km"] if p.get("distance_km") is not None else 999.0,
    ))
    return free[0]


# ─── Public Service Class ────────────────────────────────────────────────────

class PhysioDispatchService:
    """Production-grade Physiotherapist coverage, booking, dispatch, cancel, reschedule & roster."""

    @staticmethod
    async def check_coverage_and_slots(
        *,
        lat: Optional[float] = None,
        lng: Optional[float] = None,
        target_date: Optional[str] = None,
        mode: str = "home_visit",
        city: Optional[str] = None,
        district: Optional[str] = None,
        service_id: Optional[str] = None,
        provider_id: Optional[str] = None,
    ) -> dict:
        norm_mode = normalize_mode(mode)
        ist_now_dt = now_ist()
        today_d = ist_now_dt.date()
        t_str = (target_date or today_d.isoformat()).strip()
        try:
            t_date_obj = date.fromisoformat(t_str)
        except ValueError:
            raise ValidationRuleError("Invalid target_date format. Use YYYY-MM-DD (IST).")

        svc = resolve_physio_service(service_id) if service_id else None
        if service_id and not svc:
            raise ValidationRuleError(f"Unknown physiotherapy service '{service_id}'.")
        if svc and not catalog_modality_matches(svc.get("modality"), norm_mode):
            return {
                "success": True,
                "serviceable": False,
                "mode": norm_mode,
                "target_date": t_str,
                "message": f"'{svc['service_name']}' is not offered in '{norm_mode}' mode.",
                "providers": [],
                "available_slots": [],
                "available_dates": [],
            }

        all_verified = await asyncio.to_thread(_load_verified_physios, provider_id)
        pool = _match_physios_for_mode(
            all_verified,
            norm_mode,
            lat=lat,
            lng=lng,
            city=city,
            district=district,
            service_id=svc["id"] if svc else None,
        )

        # Build 14-day IST availability horizon
        horizon_dates = [today_d + timedelta(days=i) for i in range(14)]
        if t_date_obj < today_d:
            return {
                "success": True,
                "serviceable": False,
                "mode": norm_mode,
                "target_date": t_str,
                "message": "Selected date is in the past (IST).",
                "providers": [_sanitize_provider_preview(p) for p in pool],
                "available_slots": [],
                "available_dates": [],
            }

        if not pool:
            return {
                "success": True,
                "serviceable": False,
                "mode": norm_mode,
                "target_date": t_str,
                "message": "No verified physiotherapists match your location and mode criteria.",
                "providers": [],
                "available_slots": [],
                "available_dates": [
                    {"date": d.isoformat(), "day_name": d.strftime("%a"), "has_slots": False, "open_slot_count": 0}
                    for d in horizon_dates
                ],
                "location_source": "district" if (lat is None or lng is None) else "coordinates",
            }

        uids = [p["user_id"] for p in pool]
        p_map = {p["profile_id"]: p["user_id"] for p in pool if p.get("profile_id")}
        all_ids = list(set(uids) | set(p_map.keys()))

        from_s = horizon_dates[0].isoformat()
        to_s = max(horizon_dates[-1], t_date_obj).isoformat()

        avail_map, blocked_map, roster_range = await asyncio.gather(
            asyncio.to_thread(_load_avail_blocks, all_ids, norm_mode),
            asyncio.to_thread(_load_blocked_dates, all_ids, from_s, to_s),
            asyncio.to_thread(_load_physio_roster_range, uids, from_s, to_s),
        )

        def _compute_slots_for_date(d_obj: date) -> List[dict]:
            ds = d_obj.isoformat()
            occ_map, _, cnt_map = _load_physio_busy_state(uids, p_map, ds)
            agg: Dict[str, dict] = {}
            for p in pool:
                uid = p["user_id"]
                pid = p.get("profile_id")
                p_av = avail_map.get(uid, []) + (avail_map.get(pid, []) if pid and pid != uid else [])
                p_blk = blocked_map.get(uid, set()) | (blocked_map.get(pid, set()) if pid else set())
                p_ros = (roster_range.get(uid) or {}).get(ds)
                p_slots = _slots_from_avail_for_date(
                    physio=p,
                    target_d=d_obj,
                    mode=norm_mode,
                    avail_blocks=p_av,
                    blocked_dates=p_blk,
                    roster_row=p_ros,
                    occupied_seats=occ_map.get(uid, {}),
                    daily_count=cnt_map.get(uid, 0),
                    ist_now_dt=ist_now_dt,
                )
                for s in p_slots:
                    t = s["time"]
                    if t not in agg:
                        agg[t] = {**s, "available_providers": 1 if s["is_available"] else 0}
                    elif s["is_available"]:
                        agg[t]["is_available"] = True
                        agg[t]["remaining_seats"] += s["remaining_seats"]
                        agg[t]["available_providers"] = agg[t].get("available_providers", 0) + 1
            return sorted(agg.values(), key=lambda x: x["time"])

        # Compute target date slots
        target_slots = await asyncio.to_thread(_compute_slots_for_date, t_date_obj)

        # Compute 14-day available_dates summary
        available_dates: List[dict] = []
        for d_obj in horizon_dates:
            if d_obj == t_date_obj:
                d_slots = target_slots
            else:
                d_slots = await asyncio.to_thread(_compute_slots_for_date, d_obj)
            open_cnt = sum(1 for s in d_slots if s.get("is_available"))
            available_dates.append({
                "date": d_obj.isoformat(),
                "day_name": d_obj.strftime("%a"),
                "has_slots": open_cnt > 0,
                "open_slot_count": open_cnt,
            })

        loc_src = (
            "district"
            if any(p.get("location_source") == "district" for p in pool)
            else "coordinates"
        )
        return {
            "success": True,
            "serviceable": True,
            "mode": norm_mode,
            "target_date": t_str,
            "location_source": loc_src,
            "provider_count": len(pool),
            "providers": [_sanitize_provider_preview(p) for p in pool],
            "available_slots": target_slots,
            "available_dates": available_dates,
            "message": f"{len(pool)} verified physiotherapist(s) available for {norm_mode.replace('_', ' ')}.",
        }

    @staticmethod
    async def create_physio_booking(
        *,
        patient_id: str,
        mode: str,
        booking_date: str,
        slot_time: str,
        provider_id: Optional[str] = None,
        service_ids: Optional[List[str]] = None,
        repeat_sessions: int = 1,
        repeat_frequency: str = "daily",
        family_member_id: Optional[str] = None,
        patient_lat: Optional[float] = None,
        patient_lng: Optional[float] = None,
        patient_address: str = "",
        city: str = "",
        district: str = "",
        urgency: str = "auto",
        payment_method: str = "online",
        notes: str = "",
        quoted_total: Optional[float] = None,
    ) -> dict:
        if not supabase:
            raise PhysioServiceError("Database connection unavailable.", status_code=503)

        norm_mode = normalize_mode(mode)
        if not provider_id and norm_mode != "home_visit":
            raise ValidationRuleError("provider_id is required for online and in-person physiotherapy bookings.")

        if payment_method not in ("online", "cash_on_visit", "test_bypass", "merchant_upi_qr"):
            raise ValidationRuleError("Invalid payment_method. Use online, cash_on_visit, merchant_upi_qr, or test_bypass.")

        sessions_count = max(1, min(30, int(repeat_sessions or 1)))
        ist_now_dt = now_ist()
        today_d = ist_now_dt.date()

        clean_slot = (slot_time or "").strip().upper()
        is_urgent = (urgency == "urgent" or clean_slot == "NOW")
        if is_urgent and norm_mode != "home_visit":
            raise ValidationRuleError("Urgent 'NOW' booking is only supported for home visits.")
        if clean_slot == "NOW" and sessions_count > 1:
            raise ValidationRuleError(
                "Urgent 'NOW' cannot be combined with a multi-session series. "
                "Please choose an explicit start time (HH:MM) for sessions."
            )

        try:
            start_d = today_d if is_urgent else date.fromisoformat((booking_date or today_d.isoformat()).strip())
        except ValueError:
            raise ValidationRuleError("Invalid booking_date format. Use YYYY-MM-DD (IST).")
        if start_d < today_d:
            raise ValidationRuleError("Cannot book a physiotherapy session in the past.")

        effective_hhmm = ist_now_dt.strftime("%H:%M") if is_urgent else None
        if not is_urgent:
            parsed_min = _parse_hhmm_to_minutes(clean_slot)
            if parsed_min is None:
                raise ValidationRuleError("Invalid slot_time. Use 'HH:MM' or 'NOW'.")
            effective_hhmm = f"{parsed_min // 60:02d}:{parsed_min % 60:02d}"
            if start_d == today_d and norm_mode == "home_visit":
                slot_dt = datetime.fromisoformat(f"{start_d.isoformat()}T{effective_hhmm}:00+05:30")
                if (slot_dt - ist_now_dt).total_seconds() / 60.0 <= URGENT_LOOKAHEAD_MINUTES:
                    is_urgent = (urgency != "scheduled")

        # 1. Resolve family member ownership (account_user_id) & optional address fallback for home visits
        has_req_coords = (
            patient_lat is not None
            and patient_lng is not None
            and not (float(patient_lat) == 0.0 and float(patient_lng) == 0.0)
        )
        resolved_lat = float(patient_lat) if has_req_coords else None
        resolved_lng = float(patient_lng) if has_req_coords else None
        resolved_addr = (patient_address or "").strip()
        resolved_city = (city or "").strip()
        resolved_district = (district or "").strip()

        if family_member_id:
            try:
                fm_rows = _rows(
                    supabase.table("family_members")
                    .select("id, account_user_id")
                    .eq("id", family_member_id)
                    .eq("account_user_id", patient_id)
                    .limit(1)
                    .execute()
                )
            except Exception as fm_err:
                logger.error(f"family_members verification failed for physio booking {family_member_id}: {fm_err}")
                raise PhysioServiceError("Could not verify selected family member. Please retry.", status_code=503)
            if not fm_rows:
                raise ForbiddenPhysioError("Selected family member does not belong to your account.")

            # Decoupled optional address lookup — never overwrite freshly pinned doorstep coords/address
            if not has_req_coords or not resolved_addr or not resolved_city or not resolved_district:
                try:
                    fm_addr_rows = _rows(
                        supabase.table("family_members")
                        .select("address, city, district, lat, lng")
                        .eq("id", family_member_id)
                        .eq("account_user_id", patient_id)
                        .limit(1)
                        .execute()
                    )
                    fm = fm_addr_rows[0] if fm_addr_rows else {}
                    if not has_req_coords and fm.get("lat") is not None and fm.get("lng") is not None:
                        fm_lat, fm_lng = float(fm["lat"]), float(fm["lng"])
                        if not (fm_lat == 0.0 and fm_lng == 0.0):
                            resolved_lat, resolved_lng = fm_lat, fm_lng
                    if not resolved_addr and fm.get("address"):
                        resolved_addr = str(fm["address"]).strip()
                    if not resolved_city and fm.get("city"):
                        resolved_city = str(fm["city"]).strip()
                    if not resolved_district and fm.get("district"):
                        resolved_district = str(fm["district"]).strip()
                except Exception as fm_addr_err:
                    logger.warning(f"Optional family_members address lookup skipped for physio {family_member_id}: {fm_addr_err}")

        if norm_mode == "home_visit" and (not resolved_addr or resolved_lat is None or resolved_lng is None):
            try:
                u_rows = _rows(
                    supabase.table("users")
                    .select("address, city, district")
                    .eq("id", patient_id)
                    .limit(1)
                    .execute()
                )
                if u_rows:
                    resolved_addr = resolved_addr or (u_rows[0].get("address") or "")
                    resolved_city = resolved_city or (u_rows[0].get("city") or "")
                    resolved_district = resolved_district or (u_rows[0].get("district") or "")
            except Exception:
                pass

        # Do NOT silently skip radius checks when home-visit GPS coordinates are missing.
        if norm_mode == "home_visit" and (
            resolved_lat is None
            or resolved_lng is None
            or (resolved_lat == 0 and resolved_lng == 0)
        ):
            raise ValidationRuleError(
                "Please drop a map pin or share your GPS location so we can verify "
                "home-visit service radius coverage."
            )

        # 2. Resolve named provider vs auto-assign home visit pool
        named_physio: Optional[dict] = None
        auto_pool: List[dict] = []

        if provider_id:
            matches = await asyncio.to_thread(_load_verified_physios, provider_id)
            if not matches:
                raise NotFoundPhysioError("Selected physiotherapist is not available for booking.")
            named_physio = matches[0]
            if norm_mode == "online" and not named_physio.get("available_for_online"):
                raise ValidationRuleError(f"{named_physio['name']} does not offer online video sessions.")
            if norm_mode == "home_visit":
                if not named_physio.get("available_for_home_visit") or named_physio.get("consultation_mode") == "online":
                    raise ValidationRuleError(f"{named_physio['name']} does not offer home visits.")
                # Enforce service_radius_km for named home visits too
                if (
                    resolved_lat is not None and resolved_lng is not None
                    and named_physio.get("lat") is not None and named_physio.get("lng") is not None
                ):
                    dist = UniversalDispatchEngine.haversine_km(
                        resolved_lat, resolved_lng, named_physio["lat"], named_physio["lng"]
                    )
                    if dist > float(named_physio["service_radius_km"]):
                        raise NoCoverageError(
                            f"Your address is {dist:.1f} km away, outside {named_physio['name']}'s "
                            f"{named_physio['service_radius_km']:.0f} km home-visit radius."
                        )
                elif resolved_district or resolved_city:
                    if not _matches_district(named_physio, resolved_district or resolved_city):
                        raise NoCoverageError(
                            f"Your location is outside {named_physio['name']}'s district coverage area."
                        )
        else:
            all_verified = await asyncio.to_thread(_load_verified_physios)
            primary_svc_id = (resolve_physio_service(service_ids[0]) or {}).get("id") if service_ids else None
            auto_pool = _match_physios_for_mode(
                all_verified,
                "home_visit",
                lat=resolved_lat,
                lng=resolved_lng,
                city=resolved_city,
                district=resolved_district,
                service_id=primary_svc_id,
            )
            if not auto_pool:
                raise NoCoverageError("No verified physiotherapists currently cover your locality for home visits.")

        # 3. Server-side price calculation (NEVER trust client total_price!)
        unit_price, line_items, total_duration = resolve_physio_price(
            provider_profile=named_physio.get("raw_profile") if named_physio else None,
            provider_user_id=named_physio["user_id"] if named_physio else None,
            mode=norm_mode,
            service_ids=service_ids,
        )
        total_amount = round(unit_price * sessions_count, 2)
        if quoted_total is not None and float(quoted_total) + 0.01 < total_amount:
            raise StalePriceError(
                f"The current total for this selection is ₹{total_amount:.2f}. Please refresh and confirm again."
            )

        # 4. Enforce PaymentControlsService (including require_upfront_payment["therapy"]!)
        from app.services.payment_controls import PaymentControlsService, is_production_env

        if payment_method == "test_bypass" and is_production_env():
            raise ForbiddenPhysioError("Test payment bypass is permanently disabled in production.")

        pay_controls = PaymentControlsService.get_controls()
        payments_on = bool(pay_controls.get("payments_enabled", True))
        bypass_on = (not is_production_env()) and bool(pay_controls.get("testing_bypass_enabled", False))
        online_on = bool(pay_controls.get("online_razorpay_enabled", True))
        cashfree_on = bool(pay_controls.get("cashfree_enabled", False))
        phonepe_on = bool(pay_controls.get("phonepe_enabled", False))
        merchant_qr_on = bool(pay_controls.get("merchant_qr_enabled", False))
        cash_on = bool(pay_controls.get("cash_on_visit_enabled", True))
        upfront_required = bool((pay_controls.get("require_upfront_payment") or {}).get("therapy", False))

        if not payments_on:
            is_pay_now = False
            initial_status = "confirmed"
            pay_status = "waived"
        elif payment_method == "test_bypass":
            if not bypass_on:
                raise ValidationRuleError("Test payment bypass is disabled by Platform Admin.")
            is_pay_now = False
            initial_status = "confirmed"
            pay_status = "test_bypass"
        elif payment_method == "merchant_upi_qr":
            if not merchant_qr_on:
                raise ValidationRuleError("Merchant UPI QR payment is currently disabled by Platform Admin.")
            is_pay_now = True
            initial_status = "pending_payment"
            pay_status = "pending"
        elif payment_method == "online":
            if not (online_on or cashfree_on or phonepe_on or merchant_qr_on):
                raise ValidationRuleError("Online payment is currently disabled by Platform Admin.")
            is_pay_now = True
            initial_status = "pending_payment"
            pay_status = "pending"
        else:
            if not cash_on:
                raise ValidationRuleError("Pay After Visit (Cash/UPI) is currently disabled by Platform Admin.")
            if upfront_required and not bypass_on:
                raise ValidationRuleError("Upfront online payment is required for physiotherapy bookings.")
            is_pay_now = False
            initial_status = "confirmed"
            pay_status = "pay_on_visit"

        # 5. Build session dates & validate every slot BEFORE inserting
        session_dates = _generate_series_dates(start_d, sessions_count, repeat_frequency)
        series_id = str(uuid.uuid4()) if sessions_count > 1 else None
        primary_svc_id = line_items[0]["id"] if line_items else "physiotherapy"
        primary_svc_label = ", ".join(li["service_name"] for li in line_items[:3]) or "Physiotherapy Session"

        validated_sessions: List[Tuple[date, str, int, int]] = []
        for idx, d_obj in enumerate(session_dates):
            day_is_now = (idx == 0 and is_urgent and clean_slot == "NOW")
            day_slot = "NOW" if day_is_now else effective_hhmm
            if named_physio:
                seat_idx, eff_dur, _ = await asyncio.to_thread(
                    _pick_free_seat,
                    physio=named_physio,
                    visit_date=d_obj,
                    slot_time_str=day_slot,
                    mode=norm_mode,
                    duration_minutes=total_duration,
                    allow_now=day_is_now,
                )
                validated_sessions.append((d_obj, day_slot, seat_idx, eff_dur))
            else:
                validated_sessions.append((d_obj, day_slot, 1, total_duration))

        # 6. Idempotent duplicate check on first session (same patient + slot + mode)
        first_date_str = validated_sessions[0][0].isoformat()
        first_slot = validated_sessions[0][1]
        first_slot_id = f"{named_physio['user_id'] if named_physio else 'physio_auto'}|{first_date_str}|{first_slot}|{norm_mode}"
        try:
            dup = _rows(
                supabase.table("bookings")
                .select("*")
                .eq("patient_id", patient_id)
                .eq("slot_id", first_slot_id)
                .eq("service_type", "physiotherapy")
                .not_.in_("status", ["cancelled", "slot_rejected", "expired", "completed"])
                .limit(1)
                .execute()
            )
            if dup and not _is_stale_pending_payment(dup[0]):
                return {
                    "success": True,
                    "duplicate_suppressed": True,
                    "booking_id": dup[0]["id"],
                    "booking_ids": [dup[0]["id"]],
                    "series_id": dup[0].get("series_id"),
                    "status": dup[0].get("status"),
                    "requires_payment": dup[0].get("status") in ("pending_payment", "pending") and dup[0].get("payment_status") == "pending",
                    "unit_price": unit_price,
                    "total_amount": total_amount,
                    "message": "You already have an active physiotherapy booking for this slot.",
                }
        except Exception:
            pass

        # 7. Insert all sessions with clean compensation rollback on partial failure
        now_iso = datetime.now(timezone.utc).isoformat()
        created_bookings: List[dict] = []
        created_ids: List[str] = []

        try:
            for idx, (d_obj, day_slot, seat_idx, eff_dur) in enumerate(validated_sessions):
                d_str = d_obj.isoformat()
                day_is_now = (day_slot == "NOW")
                hhmm_iso = ist_now_dt.strftime("%H:%M") if day_is_now else day_slot
                slot_start_iso = f"{d_str}T{hhmm_iso}:00+05:30"
                slot_end_iso = (datetime.fromisoformat(slot_start_iso) + timedelta(minutes=eff_dur)).isoformat()
                slot_id = f"{named_physio['user_id'] if named_physio else 'physio_auto'}|{d_str}|{day_slot}|{norm_mode}"
                b_id = str(uuid.uuid4())

                series_tag = f" (Session {idx + 1} of {sessions_count})" if sessions_count > 1 else ""
                addr_tag = f"\nHome Visit Address: {resolved_addr}" if (norm_mode == "home_visit" and resolved_addr) else ""
                full_notes = f"{primary_svc_label}{series_tag}" + (f" — {notes}" if notes else "") + addr_tag

                row: Dict[str, Any] = {
                    "id": b_id,
                    "patient_id": patient_id,
                    "provider_id": named_physio["user_id"] if named_physio else None,
                    "provider_type": "physiotherapist",
                    "service_type": "physiotherapy",
                    "service_subtype": primary_svc_id,
                    "booking_kind": "physio_visit",
                    "consultation_mode": norm_mode,
                    "slot_id": slot_id,
                    "slot_start": slot_start_iso,
                    "slot_end": slot_end_iso,
                    "slot_seat_index": seat_idx,
                    "collection_date": d_str,
                    "collection_lat": resolved_lat if norm_mode == "home_visit" else None,
                    "collection_lng": resolved_lng if norm_mode == "home_visit" else None,
                    "collection_address": resolved_addr if norm_mode == "home_visit" else "",
                    "collection_city": resolved_city,
                    "collection_district": resolved_district,
                    "selected_tests": [li["id"] for li in line_items],
                    "total_price": unit_price,
                    "final_amount": unit_price,
                    "payment_method": payment_method,
                    "payment_status": pay_status,
                    "priority": "urgent" if (idx == 0 and is_urgent) else "normal",
                    "status": initial_status,
                    "notes": full_notes,
                    "created_at": now_iso,
                    "updated_at": now_iso,
                }
                if series_id:
                    row["series_id"] = series_id
                    row["series_day"] = idx + 1
                    row["series_total_days"] = sessions_count
                if family_member_id:
                    row["family_member_id"] = family_member_id

                inserted = await asyncio.to_thread(_safe_insert_booking, row)
                if not inserted or not inserted.get("id"):
                    raise RuntimeError("Booking insert returned no row.")
                created_bookings.append(inserted)
                created_ids.append(inserted["id"])
        except Exception as ins_err:
            # Roll back sessions 1..k-1 so ZERO orphan partial series remain
            for oid in created_ids:
                try:
                    supabase.table("bookings").delete().eq("id", oid).execute()
                except Exception:
                    try:
                        supabase.table("bookings").update({
                            "status": "cancelled",
                            "notes": "[Rollback] Partial series insert failed.",
                            "updated_at": datetime.now(timezone.utc).isoformat(),
                        }).eq("id", oid).execute()
                    except Exception as rb_err:
                        logger.error(f"Series rollback failed for orphan booking {oid}: {rb_err}")
            err_l = str(ins_err).lower()
            if "23505" in err_l or "duplicate key" in err_l:
                raise SlotConflictError("This slot was just booked by another patient. Please pick a different time.")
            logger.error(f"Physio booking insert failed: {ins_err}")
            raise PhysioServiceError("Could not create physiotherapy booking. No slots were held.", status_code=500)

        # Record history for every created booking
        for b in created_bookings:
            _record_booking_history(
                b["id"], "", initial_status, patient_id,
                f"Booked {norm_mode} physiotherapy ({primary_svc_label}).",
            )

        # 8. Payment-gated dispatch: ONLY dispatch/notify NOW if NOT awaiting online payment!
        dispatches_out: List[dict] = []
        if not is_pay_now:
            dispatches_out = await PhysioDispatchService._dispatch_and_notify_bookings(
                bookings=created_bookings,
                patient_id=patient_id,
                named_physio=named_physio,
                auto_pool=auto_pool,
                mode=norm_mode,
                service_id=primary_svc_id,
                service_label=primary_svc_label,
                duration_minutes=total_duration,
                is_first_urgent=is_urgent,
            )

        fee_pct = PricingService.platform_fee_pct()
        split = compute_commercial_split(total_amount, platform_fee_pct=fee_pct)
        hold_expires_at = (
            (datetime.now(timezone.utc) + timedelta(minutes=PENDING_PAYMENT_HOLD_MINUTES)).isoformat()
            if is_pay_now else None
        )
        primary_b = created_bookings[0]
        primary_d = dispatches_out[0] if dispatches_out else {}

        return {
            "success": True,
            "booking_id": primary_b["id"],
            "booking_ids": created_ids,
            "series_id": series_id,
            "sessions_count": len(created_bookings),
            "mode": norm_mode,
            "status": primary_b.get("status", initial_status),
            "payment_method": payment_method,
            "payment_status": pay_status,
            "requires_payment": is_pay_now,
            "hold_expires_at": hold_expires_at,
            "unit_price": unit_price,
            "total_amount": total_amount,
            "services": line_items,
            "package_summary": {
                "series_id": series_id,
                "sessions_count": len(created_bookings),
                "repeat_frequency": repeat_frequency if sessions_count > 1 else "single",
                "session_dates": [d.isoformat() for d in session_dates],
                "unit_price": unit_price,
                "total_amount": total_amount,
                "platform_fee_pct": split["platform_fee_pct"],
                "platform_fee_amount": split["platform_fee_amount"],
                "provider_share_amount": split["provider_share_amount"],
            },
            "dispatch_id": primary_d.get("dispatch_id"),
            "dispatches": dispatches_out,
            "message": (
                f"Slot held for {PENDING_PAYMENT_HOLD_MINUTES} min — complete ₹{total_amount:.0f} payment to confirm and notify your physiotherapist."
                if is_pay_now
                else f"Physiotherapy booking confirmed ({len(created_bookings)} session{'s' if len(created_bookings) > 1 else ''})."
            ),
        }

    @staticmethod
    async def _dispatch_and_notify_bookings(
        *,
        bookings: List[dict],
        patient_id: str,
        named_physio: Optional[dict],
        auto_pool: List[dict],
        mode: str,
        service_id: str,
        service_label: str,
        duration_minutes: int,
        is_first_urgent: bool,
    ) -> List[dict]:
        dispatches_out: List[dict] = []
        is_series = len(bookings) > 1 or bool(bookings[0].get("series_id")) if bookings else False
        preferred_auto_uid: Optional[str] = None
        today_str = today_ist_str()

        for idx, b in enumerate(bookings):
            b_id = b["id"]
            visit_date = _extract_slot_date_ist(b) or today_str
            slot_hhmm = _extract_slot_hhmm(b) or now_ist().strftime("%H:%M")
            slot_min = _parse_hhmm_to_minutes(slot_hhmm) or (now_ist().hour * 60 + now_ist().minute)
            day_urgent = (idx == 0 and is_first_urgent) or (b.get("priority") == "urgent")

            if mode == "home_visit":
                # Idempotency guard: never create a duplicate ACTIVE dispatch for the same booking
                # (cancelled/expired dispatches from a prior reschedule must NOT suppress the new one).
                existing_d = _rows(
                    supabase.table("dispatch_requests")
                    .select("id, status, assignment_mode")
                    .eq("booking_id", b_id)
                    .not_.in_("status", list(CLOSED_DISPATCH_STATUSES))
                    .limit(1)
                    .execute()
                )
                if existing_d:
                    dispatches_out.append({
                        "success": True,
                        "dispatch_id": existing_d[0]["id"],
                        "booking_id": b_id,
                        "status": existing_d[0].get("status"),
                        "duplicate_suppressed": True,
                    })
                    continue

                p_lat = float(b["collection_lat"]) if b.get("collection_lat") is not None else 0.0
                p_lng = float(b["collection_lng"]) if b.get("collection_lng") is not None else 0.0
                p_addr = b.get("collection_address") or b.get("collection_city") or ""

                if named_physio:
                    # Named provider home visit -> direct dispatch (is_direct=True)
                    is_future_adv = (not day_urgent) and (
                        visit_date > today_str or _advance_offer_window_minutes(visit_date, slot_hhmm) > offer_window_minutes()
                    )
                    d_res = await UniversalDispatchEngine.create_direct_dispatch(
                        patient_id=patient_id,
                        provider_id=named_physio["user_id"],
                        provider_type="physiotherapist",
                        patient_lat=p_lat,
                        patient_lng=p_lng,
                        patient_address=p_addr,
                        booking_id=b_id,
                        service_subtype=service_id,
                        notes=b.get("notes") or service_label,
                        scheduled_for=visit_date,
                        slot_time=slot_hhmm,
                        duration_minutes=duration_minutes,
                        assignment_mode="advance" if is_future_adv else "realtime",
                        is_direct=True,
                    )
                    dispatches_out.append(d_res)
                else:
                    # Auto-assign home visit ("like Nurse Booking")
                    if day_urgent:
                        uids = [p["user_id"] for p in auto_pool]
                        p_map = {p["profile_id"]: p["user_id"] for p in auto_pool if p.get("profile_id")}
                        roster_map, (_, busy_map, cnt_map) = await asyncio.gather(
                            asyncio.to_thread(_load_physio_roster_for_date, uids, visit_date),
                            asyncio.to_thread(_load_physio_busy_state, uids, p_map, visit_date),
                        )
                        free_cands = [
                            p for p in auto_pool
                            if _roster_allows(roster_map.get(p["user_id"]), slot_min, cnt_map.get(p["user_id"], 0), p.get("max_daily_home_visits", DEFAULT_MAX_DAILY_HOME_VISITS), "home_visit")
                            and not any(_windows_overlap(slot_min, duration_minutes, bs, bd) for bs, bd in busy_map.get(p["user_id"], []))
                        ]
                        free_cands.sort(key=lambda p: (
                            0 if p.get("is_online") else 1,
                            round(p["distance_km"]) if p.get("distance_km") is not None else 999,
                        ))
                        free_cands = free_cands[:URGENT_MAX_OFFERS]
                        d_res = await _create_physio_auto_dispatch_with_offers(
                            booking=b,
                            patient_id=patient_id,
                            candidates=free_cands,
                            service_label=service_label,
                            service_id=service_id,
                            patient_lat=p_lat,
                            patient_lng=p_lng,
                            patient_address=p_addr,
                            visit_date=visit_date,
                            slot_hhmm=slot_hhmm,
                            dur_mins=duration_minutes,
                            assignment_mode="urgent",
                            window_mins=offer_window_minutes(),
                        )
                    else:
                        chosen = await asyncio.to_thread(
                            _pick_best_auto_physio,
                            auto_pool, visit_date, slot_min, duration_minutes, preferred_auto_uid,
                        )
                        if chosen and not preferred_auto_uid:
                            preferred_auto_uid = chosen["user_id"]
                        win_mins = _advance_offer_window_minutes(visit_date, slot_hhmm)
                        d_res = await _create_physio_auto_dispatch_with_offers(
                            booking=b,
                            patient_id=patient_id,
                            candidates=[chosen] if chosen else [],
                            service_label=service_label,
                            service_id=service_id,
                            patient_lat=p_lat,
                            patient_lng=p_lng,
                            patient_address=p_addr,
                            visit_date=visit_date,
                            slot_hhmm=slot_hhmm,
                            dur_mins=duration_minutes,
                            assignment_mode="advance",
                            window_mins=win_mins,
                        )
                        if chosen:
                            d_res["assigned_physio_id"] = chosen["user_id"]
                    dispatches_out.append(d_res)

            # Always send role-aware booking alerts (in_app + push + email)
            await _send_booking_party_alerts(
                booking=b,
                patient_id=patient_id,
                physio_user_id=named_physio["user_id"] if named_physio else b.get("provider_id"),
                mode=mode,
                is_series=is_series,
            )

        return dispatches_out

    @staticmethod
    async def activate_paid_physio_bookings(
        booking_id: str,
        target_payment_status: str = "paid",
    ) -> dict:
        """Idempotently confirm pending_payment booking(s) (single or series) and raise dispatches/alerts.

        Pass `target_payment_status='qr_submitted_unverified'` when activating via
        static Merchant UPI QR UTR submission so the booking is NEVER falsely marked 'paid'.
        """
        if not supabase:
            return {"success": False, "activated_count": 0, "message": "Database unavailable"}

        rows = _rows(supabase.table("bookings").select("*").eq("id", booking_id).limit(1).execute())
        if not rows:
            return {"success": False, "activated_count": 0, "message": "Booking not found"}
        primary = rows[0]
        if (primary.get("service_type") or "").lower() != "physiotherapy":
            return {"success": False, "activated_count": 0, "message": "Not a physiotherapy booking"}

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

        now_iso = datetime.now(timezone.utc).isoformat()
        to_activate: List[dict] = []
        mode = normalize_mode(primary.get("consultation_mode") or "home_visit")
        eff_pay_status = target_payment_status if target_payment_status in ("paid", "qr_submitted_unverified") else "paid"

        for b in series_rows:
            st = (b.get("status") or "").lower()
            if st in ("cancelled", "expired", "completed"):
                continue
            cur_pay = (b.get("payment_status") or "").lower()
            was_paid_confirmed = (st == "confirmed" and cur_pay in ("paid", eff_pay_status))

            if not was_paid_confirmed:
                # Never downgrade an already verified 'paid' booking back to 'qr_submitted_unverified'.
                next_pay = "paid" if cur_pay == "paid" else eff_pay_status
                supabase.table("bookings").update({
                    "status": "confirmed",
                    "payment_status": next_pay,
                    "updated_at": now_iso,
                }).eq("id", b["id"]).execute()
                b["status"] = "confirmed"
                b["payment_status"] = next_pay
                _record_booking_history(
                    b["id"],
                    st,
                    "confirmed",
                    "payment_capture" if next_pay == "paid" else "merchant_qr_utr_submit",
                    "Payment captured; booking confirmed."
                    if next_pay == "paid"
                    else "UTR submitted (unverified); booking activated pending bank verification.",
                )

            if mode == "home_visit":
                existing_d = _rows(
                    supabase.table("dispatch_requests")
                    .select("id")
                    .eq("booking_id", b["id"])
                    .not_.in_("status", list(CLOSED_DISPATCH_STATUSES))
                    .limit(1)
                    .execute()
                )
                if not existing_d:
                    to_activate.append(b)
            elif not was_paid_confirmed:
                to_activate.append(b)

        if not to_activate:
            return {
                "success": True,
                "idempotent_noop": True,
                "activated_count": 0,
                "booking_ids": [b["id"] for b in series_rows],
            }

        named_physio = None
        auto_pool: List[dict] = []
        if primary.get("provider_id"):
            found = await asyncio.to_thread(_load_verified_physios, primary["provider_id"])
            named_physio = found[0] if found else None
        elif mode == "home_visit":
            all_v = await asyncio.to_thread(_load_verified_physios)
            auto_pool = _match_physios_for_mode(
                all_v,
                "home_visit",
                lat=primary.get("collection_lat"),
                lng=primary.get("collection_lng"),
                city=primary.get("collection_city"),
                district=primary.get("collection_district"),
                service_id=primary.get("service_subtype"),
            )

        svc = resolve_physio_service(primary.get("service_subtype")) or get_physio_catalog()[0]
        dispatches = await PhysioDispatchService._dispatch_and_notify_bookings(
            bookings=to_activate,
            patient_id=primary.get("patient_id"),
            named_physio=named_physio,
            auto_pool=auto_pool,
            mode=mode,
            service_id=svc["id"],
            service_label=svc["service_name"],
            duration_minutes=int(svc.get("duration_minutes") or 45),
            is_first_urgent=(primary.get("priority") == "urgent"),
        )
        return {
            "success": True,
            "activated_count": len(to_activate),
            "booking_ids": [b["id"] for b in to_activate],
            "dispatches": dispatches,
        }

    @staticmethod
    def _compute_cancel_policy(booking: dict, actor_role: str, live_dispatch_status: Optional[str] = None) -> dict:
        """Appointment-time-relative cancellation policy evaluated in IST."""
        total = float(booking.get("final_amount") or booking.get("total_price") or 0)
        is_paid = (booking.get("payment_status") or "").lower() == "paid"

        if actor_role in ("physiotherapist", "provider", "admin"):
            return {
                "fee_pct": 0.0,
                "fee_amount": 0.0,
                "refund_eligible_pct": 100.0 if is_paid else 0.0,
                "refund_eligible_amount": round(total, 2) if is_paid else 0.0,
                "policy_tier": "provider_cancelled",
                "hours_until_slot": None,
            }

        slot_dt = _parse_datetime_ist(booking.get("slot_start"))
        hours_until = None
        if slot_dt:
            hours_until = round((slot_dt - now_ist()).total_seconds() / 3600.0, 2)

        if live_dispatch_status == "en_route":
            fee_pct = CANCEL_LATE_FEE_PCT
            tier = "en_route_late"
        elif hours_until is None or hours_until > CANCEL_FREE_HOURS:
            fee_pct = 0.0
            tier = "free_over_24h"
        elif hours_until >= CANCEL_MID_HOURS:
            fee_pct = CANCEL_MID_FEE_PCT
            tier = "partial_2h_to_24h"
        else:
            fee_pct = CANCEL_LATE_FEE_PCT
            tier = "late_under_2h"

        fee_amount = round(total * fee_pct, 2)
        refund_pct = round((1.0 - fee_pct) * 100.0, 2) if is_paid else 0.0
        refund_amt = round(max(0.0, total - fee_amount), 2) if is_paid else 0.0
        return {
            "fee_pct": round(fee_pct * 100.0, 2),
            "fee_amount": fee_amount,
            "refund_eligible_pct": refund_pct,
            "refund_eligible_amount": refund_amt,
            "policy_tier": tier,
            "hours_until_slot": hours_until,
        }

    @staticmethod
    async def cancel_physio_booking(
        *,
        booking_id: str,
        actor_user_id: str,
        actor_role: str,
        cancel_series: bool = False,
        reason: str = "",
    ) -> dict:
        if not supabase:
            raise PhysioServiceError("Database unavailable.", status_code=503)

        rows = _rows(supabase.table("bookings").select("*").eq("id", booking_id).limit(1).execute())
        if not rows:
            raise NotFoundPhysioError("Booking not found.")
        primary = rows[0]

        # Ownership check (patient, assigned physio user_id or profile_id, or admin)
        assigned_uid = None
        if primary.get("provider_id"):
            ident = _resolve_physio_identity(primary["provider_id"])
            assigned_uid = ident[0] if ident else primary["provider_id"]
        is_patient = primary.get("patient_id") == actor_user_id
        is_provider = assigned_uid is not None and assigned_uid == actor_user_id
        is_admin = actor_role == "admin"
        if not (is_patient or is_provider or is_admin):
            raise ForbiddenPhysioError("Not authorized to cancel this physiotherapy booking.")

        if cancel_series and primary.get("series_id"):
            all_targets = _rows(
                supabase.table("bookings")
                .select("*")
                .eq("series_id", primary["series_id"])
                .execute()
            )
            if not all_targets:
                all_targets = [primary]
        else:
            all_targets = [primary]

        # Idempotency check
        active_targets = [b for b in all_targets if (b.get("status") or "").lower() != "cancelled"]
        if not active_targets:
            return {
                "success": True,
                "already_cancelled": True,
                "cancelled_count": 0,
                "booking_ids": [b["id"] for b in all_targets],
                "message": "Booking was already cancelled.",
            }

        # Block cancellation for single booking if arrived/in_progress/completed
        now_iso = datetime.now(timezone.utc).isoformat()
        effective_role = "admin" if is_admin else ("physiotherapist" if is_provider and not is_patient else "patient")
        clean_reason = (reason or "").strip() or f"Cancelled by {effective_role}"

        cancellable: List[Tuple[dict, dict]] = []
        for b in active_targets:
            st = (b.get("status") or "").lower()
            live_dr_status = None
            drs = _rows(
                supabase.table("dispatch_requests")
                .select("id, status, assigned_provider_id")
                .eq("booking_id", b["id"])
                .execute()
            )
            for d in drs:
                ds = (d.get("status") or "").lower()
                if ds in ("en_route", "arrived", "in_progress", "completed"):
                    live_dr_status = ds
                    break
            eff_st = live_dr_status or st
            if eff_st in BLOCKED_CANCEL_STATUSES:
                if not cancel_series:
                    raise PhysioServiceError(f"Cannot cancel a physiotherapy session that is already '{eff_st}'.", status_code=400)
                continue
            policy = PhysioDispatchService._compute_cancel_policy(b, effective_role, live_dr_status)
            cancellable.append((b, policy))

        if not cancellable:
            raise PhysioServiceError("No cancellable sessions remain in this series.", status_code=400)

        total_fee = 0.0
        total_refund = 0.0
        cancelled_ids: List[str] = []
        transitioned_cancellable: List[Tuple[dict, dict]] = []

        for b, policy in cancellable:
            tid = b["id"]
            old_st = b.get("status") or ""

            note_suffix = f"\n[Cancelled] {clean_reason} (tier={policy['policy_tier']}, fee=₹{policy['fee_amount']:.2f}, refund_eligible=₹{policy['refund_eligible_amount']:.2f})"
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
            # Optimistic lock guard: only cascade & refund rows actually transitioned by THIS request
            if not _rows(upd_res):
                continue

            total_fee += policy["fee_amount"]
            total_refund += policy["refund_eligible_amount"]
            transitioned_cancellable.append((b, policy))

            # Cascade to dispatch_requests & pending dispatch_offers
            try:
                drs = _rows(
                    supabase.table("dispatch_requests")
                    .select("id, assigned_provider_id, status")
                    .eq("booking_id", tid)
                    .execute()
                )
                for dr in drs:
                    if (dr.get("status") or "").lower() not in CLOSED_DISPATCH_STATUSES:
                        _safe_update_dispatch(dr["id"], {
                            "status": "cancelled",
                            "cancel_reason": clean_reason,
                            "updated_at": now_iso,
                        })
                    supabase.table("dispatch_offers").update({
                        "status": "expired",
                        "responded_at": now_iso,
                    }).eq("dispatch_request_id", dr["id"]).eq("status", "pending").execute()
            except Exception as de:
                logger.warning(f"Cancel cascade to dispatch failed for booking {tid}: {de}")

            # Cascade to waiting/scheduled consultations (online tele-rehab)
            try:
                supabase.table("consultations").update({
                    "status": "cancelled",
                }).eq("booking_id", tid).in_("status", ["scheduled", "waiting"]).execute()
            except Exception as ce:
                logger.debug(f"Cancel cascade to consultations note for {tid}: {ce}")

            _record_booking_history(tid, old_st, "cancelled", actor_user_id, note_suffix.strip())
            cancelled_ids.append(tid)

        if not transitioned_cancellable:
            return {
                "success": True,
                "already_cancelled": True,
                "cancelled_count": 0,
                "booking_ids": [b["id"] for b, _ in cancellable],
                "message": "Booking was already cancelled.",
            }

        # Initiate refunds automatically for eligible paid bookings (idempotent & fail-honest),
        # and flag unverified Merchant UPI QR submissions so Accounts verifies bank receipts.
        # Never rolls back a cancellation if an upstream payment gateway fails.
        refund_results: List[dict] = []
        from app.services.payment import PaymentService
        for b, policy in transitioned_cancellable:
            b_pay_st = (b.get("payment_status") or "").lower()
            if float(policy.get("refund_eligible_amount") or 0) > 0 or b_pay_st == "qr_submitted_unverified":
                try:
                    rf = PaymentService.initiate_refund(
                        booking_id=b["id"],
                        reason=clean_reason,
                        actor_id=actor_user_id,
                        actor_role=effective_role,
                        cancel_fee_override=float(policy.get("fee_amount") or 0) if b_pay_st == "paid" else 0.0,
                    )
                    refund_results.append(rf)
                except Exception as rf_err:
                    logger.error(f"Auto-refund initiation failed for cancelled physio booking {b['id']}: {rf_err}")
                    refund_results.append({
                        "success": False,
                        "booking_id": b["id"],
                        "status": "failed",
                        "error": str(rf_err),
                    })

        # Notify counterparty via in_app + push + email
        from app.services.notification_engine import NotificationEngine
        from app.services.push import CHANNEL_APPOINTMENTS

        mode = normalize_mode(primary.get("consultation_mode") or "home_visit")
        counterparty_id = assigned_uid if effective_role == "patient" else primary.get("patient_id")
        if counterparty_id:
            if effective_role == "patient":
                title = "Physiotherapy Session Cancelled"
                body = f"A patient cancelled their {mode.replace('_', ' ')} physiotherapy session ({len(cancelled_ids)} session{'s' if len(cancelled_ids) > 1 else ''}). Reason: {clean_reason}"
                action_url = _physio_action_url(mode, booking_id)
            else:
                title = "Physiotherapist Cancelled — Full Refund Eligible"
                body = f"Your physiotherapist cancelled your session ({len(cancelled_ids)} session{'s' if len(cancelled_ids) > 1 else ''}). You are eligible for a 100% refund and can rebook anytime."
                action_url = "/dashboard/patient"
            try:
                await NotificationEngine.send_multi(
                    user_id=counterparty_id,
                    channels=["in_app", "push"],
                    title=title,
                    body=body,
                    data={
                        "booking_id": booking_id,
                        "cancelled_ids": cancelled_ids,
                        "service_type": "physiotherapy",
                        "type": "booking_cancelled",
                        "action_url": action_url,
                        "channel_id": CHANNEL_APPOINTMENTS,
                    },
                )
            except Exception as ne:
                logger.warning(f"Cancel notification failed for {counterparty_id}: {ne}")

            try:
                cp_rows = _rows(supabase.table("users").select("full_name, email").eq("id", counterparty_id).limit(1).execute())
                if cp_rows and cp_rows[0].get("email"):
                    EmailService.send_booking_alert_email(
                        to_email=cp_rows[0]["email"],
                        recipient_role="provider" if effective_role == "patient" else "patient",
                        recipient_name=cp_rows[0].get("full_name") or ("Physiotherapist" if effective_role == "patient" else "Patient"),
                        booking_details={
                            "booking_id": booking_id,
                            "service_type": "physiotherapy",
                            "slot_time": primary.get("slot_start") or "",
                            "notes": f"CANCELLED: {clean_reason}",
                            "amount": float(primary.get("final_amount") or primary.get("total_price") or 0),
                            "provider_role": "physiotherapist",
                            "action_url": action_url,
                        },
                    )
            except Exception as ee:
                logger.warning(f"Cancel email failed for {counterparty_id}: {ee}")

        first_policy = cancellable[0][1]
        return {
            "success": True,
            "already_cancelled": False,
            "cancelled_count": len(cancelled_ids),
            "booking_ids": cancelled_ids,
            "fee_applied": total_fee > 0,
            "fee_amount": round(total_fee, 2),
            "policy_tier": first_policy["policy_tier"],
            "refund_eligibility": {
                "refund_eligible_amount": round(total_refund, 2),
                "refund_eligible_pct": first_policy["refund_eligible_pct"],
                "fee_pct": first_policy["fee_pct"],
                "fee_amount": round(total_fee, 2),
                "policy_tier": first_policy["policy_tier"],
            },
            "refund_results": refund_results,
            "message": (
                f"Cancelled {len(cancelled_ids)} session(s). "
                + (f"Cancellation fee: ₹{total_fee:.2f}." if total_fee > 0 else "No cancellation fee applied.")
            ),
        }

    @staticmethod
    async def reschedule_physio_booking(
        *,
        booking_id: str,
        actor_user_id: str,
        actor_role: str,
        new_date: str,
        new_slot_time: str,
        reason: str = "",
    ) -> dict:
        if not supabase:
            raise PhysioServiceError("Database unavailable.", status_code=503)

        rows = _rows(supabase.table("bookings").select("*").eq("id", booking_id).limit(1).execute())
        if not rows:
            raise NotFoundPhysioError("Booking not found.")
        booking = rows[0]

        assigned_uid = None
        if booking.get("provider_id"):
            ident = _resolve_physio_identity(booking["provider_id"])
            assigned_uid = ident[0] if ident else booking["provider_id"]
        is_patient = booking.get("patient_id") == actor_user_id
        is_provider = assigned_uid is not None and assigned_uid == actor_user_id
        if not (is_patient or is_provider or actor_role == "admin"):
            raise ForbiddenPhysioError("Not authorized to reschedule this booking.")

        st = (booking.get("status") or "").lower()
        if st in ("cancelled", "completed", "arrived", "in_progress", "expired"):
            raise PhysioServiceError(f"Cannot reschedule a booking with status '{st}'.", status_code=400)
        if st == "pending_payment" and _is_stale_pending_payment(booking):
            raise PhysioServiceError(
                "This pending payment hold has expired. Please create a new booking.",
                status_code=409,
            )

        # Check live dispatch status — never allow rescheduling once provider is en_route/arrived/in_progress/completed
        live_drs = _rows(
            supabase.table("dispatch_requests")
            .select("id, status")
            .eq("booking_id", booking_id)
            .execute()
        )
        for ldr in live_drs:
            lds = (ldr.get("status") or "").lower()
            if lds in ("en_route", "arrived", "in_progress", "completed"):
                raise PhysioServiceError(
                    f"Cannot reschedule a session whose dispatch is already '{lds}'.",
                    status_code=409,
                )

        # Minimum 2-hour IST lead window before current slot for patient-initiated reschedules
        if actor_role not in ("admin", "physiotherapist") and is_patient and not is_provider:
            cur_slot_dt = _parse_datetime_ist(booking.get("slot_start"))
            if cur_slot_dt:
                hrs_left = (cur_slot_dt - now_ist()).total_seconds() / 3600.0
                if hrs_left < 2.0:
                    raise PhysioServiceError(
                        "Sessions cannot be rescheduled less than 2 hours before the scheduled IST slot. "
                        "Please cancel or contact support.",
                        status_code=409,
                    )

        try:
            d_obj = date.fromisoformat(new_date.strip())
        except ValueError:
            raise ValidationRuleError("Invalid new_date format. Use YYYY-MM-DD (IST).")
        if d_obj < today_ist_date():
            raise ValidationRuleError("Cannot reschedule a physiotherapy session to a past date (IST).")
        parsed_min = _parse_hhmm_to_minutes(new_slot_time)
        if parsed_min is None:
            raise ValidationRuleError("Invalid new_slot_time format. Use HH:MM.")
        norm_hhmm = f"{parsed_min // 60:02d}:{parsed_min % 60:02d}"

        mode = normalize_mode(booking.get("consultation_mode") or "home_visit")
        svc = resolve_physio_service(booking.get("service_subtype")) or get_physio_catalog()[0]
        dur_mins = int(svc.get("duration_minutes") or 45)

        named_physio = None
        seat_idx = 1
        if assigned_uid:
            found = await asyncio.to_thread(_load_verified_physios, assigned_uid)
            if not found:
                raise NotFoundPhysioError("Assigned physiotherapist is no longer available.")
            named_physio = found[0]
            seat_idx, dur_mins, _ = await asyncio.to_thread(
                _pick_free_seat,
                physio=named_physio,
                visit_date=d_obj,
                slot_time_str=norm_hhmm,
                mode=mode,
                duration_minutes=dur_mins,
                allow_now=False,
            )

        new_slot_start = f"{d_obj.isoformat()}T{norm_hhmm}:00+05:30"
        new_slot_end = (datetime.fromisoformat(new_slot_start) + timedelta(minutes=dur_mins)).isoformat()
        new_slot_id = f"{assigned_uid or 'physio_auto'}|{d_obj.isoformat()}|{norm_hhmm}|{mode}"
        now_iso = datetime.now(timezone.utc).isoformat()
        old_slot_start = booking.get("slot_start") or ""

        try:
            supabase.table("bookings").update({
                "slot_id": new_slot_id,
                "slot_start": new_slot_start,
                "slot_end": new_slot_end,
                "slot_seat_index": seat_idx,
                "collection_date": d_obj.isoformat(),
                "updated_at": now_iso,
            }).eq("id", booking_id).execute()
        except Exception as e:
            if "23505" in str(e) or "duplicate key" in str(e).lower():
                raise SlotConflictError("That new slot was just booked. Please select another time.")
            raise PhysioServiceError("Could not reschedule booking.", status_code=500)

        # Update home-visit dispatch only if already activated (not pending_payment!)
        new_dispatch = None
        if mode == "home_visit" and st not in ("pending_payment", "pending"):
            old_drs = _rows(
                supabase.table("dispatch_requests")
                .select("id, status, is_direct")
                .eq("booking_id", booking_id)
                .execute()
            )
            for dr in old_drs:
                if (dr.get("status") or "").lower() not in CLOSED_DISPATCH_STATUSES:
                    _safe_update_dispatch(dr["id"], {
                        "status": "cancelled",
                        "cancel_reason": "Rescheduled to a new time slot",
                        "updated_at": now_iso,
                    })
                    supabase.table("dispatch_offers").update({
                        "status": "expired",
                        "responded_at": now_iso,
                    }).eq("dispatch_request_id", dr["id"]).eq("status", "pending").execute()

            updated_b = {**booking, "slot_start": new_slot_start, "slot_end": new_slot_end, "collection_date": d_obj.isoformat(), "slot_id": new_slot_id}
            auto_pool = []
            if not named_physio:
                auto_pool = _match_physios_for_mode(
                    await asyncio.to_thread(_load_verified_physios),
                    "home_visit",
                    lat=booking.get("collection_lat"),
                    lng=booking.get("collection_lng"),
                    city=booking.get("collection_city"),
                    district=booking.get("collection_district"),
                    service_id=svc["id"],
                )
            d_list = await PhysioDispatchService._dispatch_and_notify_bookings(
                bookings=[updated_b],
                patient_id=booking["patient_id"],
                named_physio=named_physio,
                auto_pool=auto_pool,
                mode=mode,
                service_id=svc["id"],
                service_label=svc["service_name"],
                duration_minutes=dur_mins,
                is_first_urgent=False,
            )
            new_dispatch = d_list[0] if d_list else None
        else:
            counterparty_id = assigned_uid if is_patient else booking.get("patient_id")
            if counterparty_id:
                try:
                    from app.services.notification_engine import NotificationEngine
                    from app.services.push import CHANNEL_APPOINTMENTS
                    await NotificationEngine.send_multi(
                        user_id=counterparty_id,
                        channels=["in_app", "push"],
                        title="Physiotherapy Session Rescheduled",
                        body=f"Moved from {old_slot_start[:16].replace('T', ' ')} to {d_obj.isoformat()} {norm_hhmm} IST." + (f" Reason: {reason}" if reason else ""),
                        data={
                            "booking_id": booking_id,
                            "type": "booking_rescheduled",
                            "service_type": "physiotherapy",
                            "action_url": _physio_action_url(mode, booking_id) if is_patient else "/dashboard/patient",
                            "channel_id": CHANNEL_APPOINTMENTS,
                        },
                    )
                except Exception as ne:
                    logger.warning(f"Reschedule notification failed: {ne}")

        _record_booking_history(
            booking_id, st, st, actor_user_id,
            f"Rescheduled from {old_slot_start} to {new_slot_start}. {reason}".strip(),
        )
        return {
            "success": True,
            "booking_id": booking_id,
            "old_slot_start": old_slot_start,
            "new_slot_start": new_slot_start,
            "new_slot_end": new_slot_end,
            "slot_seat_index": seat_idx,
            "dispatch": new_dispatch,
            "message": f"Physiotherapy session rescheduled to {d_obj.isoformat()} at {norm_hhmm} IST.",
        }

    @staticmethod
    async def reassign_physio_dispatch(dispatch_id: str, declined_physio_id: Optional[str] = None) -> dict:
        """Cascade an auto-assigned (`is_direct=False`) home-visit physio dispatch to next free local therapist."""
        if not supabase:
            return {"reassigned": False}

        rows = _rows(supabase.table("dispatch_requests").select("*").eq("id", dispatch_id).limit(1).execute())
        if not rows:
            return {"reassigned": False}
        dr = rows[0]
        if dr.get("provider_type") != "physiotherapist":
            return {"reassigned": False}
        if dr.get("is_direct") is True:
            # NEVER silently swap a patient's chosen named physiotherapist!
            await UniversalDispatchEngine._cancel_declined_direct(dispatch_id)
            return {"reassigned": False, "cancelled_direct": True}

        visit_date = _extract_slot_date_ist(dr) or today_ist_str()
        slot_hhmm = _extract_slot_hhmm(dr) or "10:00"
        slot_min = _parse_hhmm_to_minutes(slot_hhmm) or 600
        dur_mins = int(dr.get("duration_minutes") or 45)
        now_utc = datetime.now(timezone.utc)
        now_iso = now_utc.isoformat()

        excluded = set(dr.get("declined_by") or [])
        if declined_physio_id:
            excluded.add(declined_physio_id)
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

        b_city, b_district = "", ""
        booking_id = dr.get("booking_id")
        if booking_id:
            b_res = _rows(
                supabase.table("bookings")
                .select("collection_city, collection_district")
                .eq("id", booking_id)
                .limit(1)
                .execute()
            )
            if b_res:
                b_city = b_res[0].get("collection_city") or ""
                b_district = b_res[0].get("collection_district") or ""

        all_verified = await asyncio.to_thread(_load_verified_physios)
        pool = [
            p for p in _match_physios_for_mode(
                all_verified,
                "home_visit",
                lat=dr.get("patient_lat"),
                lng=dr.get("patient_lng"),
                city=b_city,
                district=b_district,
                service_id=dr.get("service_subtype"),
            )
            if p["user_id"] not in excluded
        ]

        next_physio = await asyncio.to_thread(_pick_best_auto_physio, pool, visit_date, slot_min, dur_mins, None)
        if next_physio:
            try:
                supabase.table("dispatch_offers").update({
                    "status": "expired",
                    "responded_at": now_iso,
                }).eq("dispatch_request_id", dispatch_id).eq("status", "pending").execute()
            except Exception:
                pass

            win_mins = _advance_offer_window_minutes(visit_date, slot_hhmm)
            offer_id = str(uuid.uuid4())
            expires_at = (now_utc + timedelta(minutes=win_mins)).isoformat()
            supabase.table("dispatch_offers").insert({
                "id": offer_id,
                "dispatch_request_id": dispatch_id,
                "provider_id": next_physio["user_id"],
                "status": "pending",
                "distance_km": next_physio.get("distance_km"),
                "offered_at": now_iso,
                "responded_at": None,
                "expires_at": expires_at,
            }).execute()
            _safe_update_dispatch(dispatch_id, {
                "status": "provider_notified",
                "assigned_provider_id": next_physio["user_id"],
                "declined_by": list(excluded),
                "updated_at": now_iso,
            })
            await _notify_physio_offer(
                candidate=next_physio,
                offer_id=offer_id,
                dispatch_id=dispatch_id,
                service_label=dr.get("service_subtype") or "Physiotherapy Home Visit",
                patient_address=dr.get("patient_address") or "",
                notes=dr.get("notes") or "",
                priority=dr.get("priority") or "normal",
                window_minutes=win_mins,
            )
            return {
                "reassigned": True,
                "assigned_to": next_physio["user_id"],
                "physio_name": next_physio["name"],
            }

        _safe_update_dispatch(dispatch_id, {
            "status": "searching",
            "assigned_provider_id": None,
            "declined_by": list(excluded),
            "updated_at": now_iso,
        })
        from app.services.ops_alerts import OpsAlertService
        OpsAlertService.create_alert(
            alert_type="physio_advance_needs_coverage",
            entity_type="dispatch_request",
            entity_id=dispatch_id,
            severity="warning",
            details={"scheduled_for": visit_date, "slot_time": slot_hhmm, "booking_id": booking_id},
        )
        # Notify patient honestly when reassignment is delayed
        patient_uid = dr.get("patient_id")
        if patient_uid:
            try:
                from app.services.notification_engine import NotificationEngine
                from app.services.push import CHANNEL_APPOINTMENTS
                await NotificationEngine.send_multi(
                    user_id=patient_uid,
                    channels=["in_app", "push"],
                    title="Physiotherapist Reassignment Delayed",
                    body=(
                        f"Your original physiotherapist is unavailable for {visit_date} at {slot_hhmm} IST. "
                        "Support is arranging coverage — you may also cancel or rebook anytime."
                    ),
                    data={
                        "type": "physio_reassignment_delayed",
                        "booking_id": booking_id or "",
                        "dispatch_id": dispatch_id,
                        "service_type": "physiotherapy",
                        "action_url": "/dashboard/patient",
                        "channel_id": CHANNEL_APPOINTMENTS,
                    },
                )
            except Exception as pn_err:
                logger.warning(f"Could not notify patient {patient_uid} of delayed reassignment {dispatch_id}: {pn_err}")
        return {"reassigned": False, "escalated_to_ops": True}

    @staticmethod
    async def get_physio_roster(user_id: str, from_date: str = "", to_date: str = "") -> List[dict]:
        if not supabase:
            return []
        today_d = today_ist_date()
        f_date = from_date or today_d.isoformat()
        t_date = to_date or (today_d + timedelta(days=13)).isoformat()
        try:
            rows = _rows(
                supabase.table("physio_roster")
                .select("*")
                .eq("physio_user_id", user_id)
                .gte("roster_date", f_date)
                .lte("roster_date", t_date)
                .order("roster_date", desc=False)
                .execute()
            )
            return rows
        except Exception as e:
            logger.warning(f"get_physio_roster failed: {e}")
            return []

    @staticmethod
    async def set_physio_availability(
        *,
        physio_user_id: str,
        target_date_str: str,
        status: str,
        shift_window: str = "all_day",
        max_jobs: int = 8,
        notes: str = "",
    ) -> dict:
        if status not in ("available", "half_day", "leave", "unavailable"):
            raise ValidationRuleError(f"Invalid roster status '{status}'.")
        if shift_window not in ("all_day", "morning", "evening"):
            raise ValidationRuleError(f"Invalid shift_window '{shift_window}'.")

        try:
            target_d = date.fromisoformat(target_date_str)
        except ValueError:
            raise ValidationRuleError("Invalid date format. Use YYYY-MM-DD (IST).")

        ist_today = today_ist_date()
        if target_d < ist_today:
            raise ValidationRuleError("Cannot update roster availability for past dates (IST).")

        if not supabase:
            raise PhysioServiceError("Database unavailable.", status_code=503)

        now_iso = datetime.now(timezone.utc).isoformat()
        payload = {
            "status": status,
            "shift_window": shift_window if status == "half_day" else "all_day",
            "max_jobs": max(0, min(30, int(max_jobs))),
            "notes": notes or "",
            "updated_at": now_iso,
        }
        existing = _rows(
            supabase.table("physio_roster")
            .select("id")
            .eq("physio_user_id", physio_user_id)
            .eq("roster_date", target_date_str)
            .limit(1)
            .execute()
        )
        if existing:
            supabase.table("physio_roster").update(payload).eq("id", existing[0]["id"]).execute()
        else:
            supabase.table("physio_roster").insert({
                **payload,
                "physio_user_id": physio_user_id,
                "roster_date": target_date_str,
            }).execute()

        reassigned: List[dict] = []
        named_cancelled: List[dict] = []

        def _slot_conflicts_with_roster(slot_hhmm_val: Optional[str]) -> bool:
            if status in ("leave", "unavailable"):
                return True
            if status == "half_day":
                s_min = _parse_hhmm_to_minutes(slot_hhmm_val)
                if s_min is None:
                    return False
                if shift_window == "morning" and s_min >= 13 * 60 + 30:
                    return True
                if shift_window == "evening" and s_min < 13 * 60 + 30:
                    return True
            return False

        if status in ("leave", "unavailable", "half_day"):
            # Handle ALL future dates (no 3-day blind spot!) including half_day blocked windows.
            try:
                drs = _rows(
                    supabase.table("dispatch_requests")
                    .select("id, booking_id, is_direct, scheduled_for, slot_time, status")
                    .eq("provider_type", "physiotherapist")
                    .eq("assigned_provider_id", physio_user_id)
                    .eq("scheduled_for", target_date_str)
                    .in_("status", ["provider_notified", "provider_accepted"])
                    .execute()
                )
                for dr in drs:
                    if dr.get("is_direct") is True:
                        continue  # handled under named provider bookings below
                    if not _slot_conflicts_with_roster(dr.get("slot_time")):
                        continue
                    res = await PhysioDispatchService.reassign_physio_dispatch(dr["id"], declined_physio_id=physio_user_id)
                    reassigned.append({"dispatch_id": dr["id"], **res})
            except Exception as r_err:
                logger.warning(f"Physio leave/half_day auto-reassign failed for {physio_user_id}: {r_err}")

            # Named provider bookings: NEVER silently swap without patient consent!
            # Cancel with 0% patient fee / 100% refund eligibility and alert patient to rebook.
            try:
                ident = _resolve_physio_identity(physio_user_id)
                match_ids = [physio_user_id]
                if ident and ident[1] and ident[1] != physio_user_id:
                    match_ids.append(ident[1])
                b_rows = _rows(
                    supabase.table("bookings")
                    .select("*")
                    .in_("provider_id", match_ids)
                    .eq("service_type", "physiotherapy")
                    .in_("status", ["pending", "pending_payment", "confirmed", "provider_accepted"])
                    .execute()
                )
                for b in b_rows:
                    if _extract_slot_date_ist(b) != target_date_str:
                        continue
                    if not _slot_conflicts_with_roster(_extract_slot_hhmm(b)):
                        continue
                    reason_label = f"{status} ({shift_window})" if status == "half_day" else status
                    c_res = await PhysioDispatchService.cancel_physio_booking(
                        booking_id=b["id"],
                        actor_user_id=physio_user_id,
                        actor_role="physiotherapist",
                        cancel_series=False,
                        reason=f"Physiotherapist marked {reason_label} on {target_date_str}. Please rebook or pick another specialist.",
                    )
                    named_cancelled.append({"booking_id": b["id"], "refund_eligibility": c_res.get("refund_eligibility")})
            except Exception as nc_err:
                logger.warning(f"Physio leave/half_day named-booking cancel failed for {physio_user_id}: {nc_err}")

        return {
            "success": True,
            "ok": True,
            "date": target_date_str,
            "status": status,
            "shift_window": payload["shift_window"],
            "reassigned": reassigned,
            "named_bookings_cancelled": named_cancelled,
            "warning": (
                f"{len(reassigned)} auto-assigned visit(s) reassigned and "
                f"{len(named_cancelled)} named booking(s) cancelled with patient rebook alerts."
                if (reassigned or named_cancelled)
                else None
            ),
        }

    @staticmethod
    async def get_physio_bookings_queue(
        *,
        user_id: str,
        role: str,
        timeframe: str = "today",
        mode: str = "all",
        target_date: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict:
        if not supabase:
            return {"bookings": [], "date": today_ist_str(), "timeframe": timeframe}

        ist_today = today_ist_date()
        ident = _resolve_physio_identity(user_id)
        match_ids = [user_id]
        if ident and ident[1] and ident[1] != user_id:
            match_ids.append(ident[1])

        eff_limit = max(1, min(200, int(limit or 100)))
        eff_offset = max(0, int(offset or 0))
        tf = (timeframe or "today").strip().lower()
        date_filter = (target_date or "").strip()
        norm_filter_mode = (mode or "all").strip().lower()

        q = supabase.table("bookings").select("*").in_("provider_id", match_ids)
        if norm_filter_mode in VALID_MODES:
            q = q.eq("consultation_mode", norm_filter_mode)
        if date_filter:
            q = q.gte("slot_start", f"{date_filter}T00:00:00+05:30").lte("slot_start", f"{date_filter}T23:59:59+05:30")
        elif tf == "tomorrow":
            tmr = (ist_today + timedelta(days=1)).isoformat()
            q = q.gte("slot_start", f"{tmr}T00:00:00+05:30").lte("slot_start", f"{tmr}T23:59:59+05:30")
        elif tf == "completed":
            q = q.eq("status", "completed")
        elif tf == "cancelled":
            q = q.in_("status", ["cancelled", "expired"])

        try:
            rows = _rows(q.order("created_at", desc=True).limit(max(eff_limit + eff_offset, 200)).execute())
        except Exception:
            rows = _rows(supabase.table("bookings").select("*").in_("provider_id", match_ids).execute())

        # Include on-demand NULL slot_start rows on today/upcoming when date pushdown was applied
        if not date_filter and tf in ("today", "upcoming"):
            try:
                null_rows = _rows(
                    supabase.table("bookings")
                    .select("*")
                    .in_("provider_id", match_ids)
                    .is_("slot_start", "null")
                    .execute()
                )
                seen_ids = {r.get("id") for r in rows}
                for nr in null_rows:
                    if nr.get("id") not in seen_ids:
                        rows.append(nr)
            except Exception:
                pass

        def _matches_timeframe(b: dict) -> bool:
            st = (b.get("status") or "").lower()
            b_date_str = _extract_slot_date_ist(b)
            # On-demand visits with slot_start IS NULL match created_at IST date
            if not b_date_str and b.get("created_at"):
                c_dt = _parse_datetime_ist(b["created_at"])
                b_date_str = c_dt.date().isoformat() if c_dt else ""
            if date_filter:
                return b_date_str == date_filter
            tf = (timeframe or "today").strip().lower()
            if tf == "all":
                return True
            if tf == "completed":
                return st == "completed"
            if tf == "cancelled":
                return st in ("cancelled", "expired")
            if tf == "today":
                return b_date_str == ist_today.isoformat() or (b.get("slot_start") is None and st in ("confirmed", "provider_accepted", "in_progress", "searching", "provider_notified"))
            if tf == "tomorrow":
                return b_date_str == (ist_today + timedelta(days=1)).isoformat()
            if tf == "upcoming":
                if st in ("cancelled", "completed", "expired"):
                    return False
                if b.get("slot_start") is None:
                    return True
                return bool(b_date_str and ist_today.isoformat() <= b_date_str <= (ist_today + timedelta(days=14)).isoformat())
            return True

        filtered = []
        for b in rows:
            if norm_filter_mode in VALID_MODES and (b.get("consultation_mode") or "in_person").lower() != norm_filter_mode:
                continue
            if not _matches_timeframe(b):
                continue
            filtered.append(b)

        # Enrich with patient info
        from app.routers.bookings import _enrich_bookings_with_patient_info
        filtered = _enrich_bookings_with_patient_info(filtered)

        # Batch enrich dispatch status, assessment_id, and clinic branch address
        b_ids = [b["id"] for b in filtered if b.get("id")]
        dr_by_booking: Dict[str, dict] = {}
        assess_by_booking: Dict[str, str] = {}
        if b_ids:
            try:
                for dr in _rows(
                    supabase.table("dispatch_requests")
                    .select("id, booking_id, status, assignment_mode, is_direct")
                    .in_("booking_id", b_ids)
                    .execute()
                ):
                    if dr.get("booking_id"):
                        dr_by_booking[dr["booking_id"]] = dr
            except Exception:
                pass
            try:
                for a in _rows(
                    supabase.table("physio_assessments")
                    .select("id, booking_id")
                    .in_("booking_id", b_ids)
                    .execute()
                ):
                    if a.get("booking_id"):
                        assess_by_booking[a["booking_id"]] = a["id"]
            except Exception:
                pass

        # Resolve clinic branch address for physiotherapist
        clinic_addr = ""
        try:
            u_rows = _rows(supabase.table("users").select("address, city, district").eq("id", user_id).limit(1).execute())
            if u_rows:
                clinic_addr = ", ".join(p for p in [u_rows[0].get("address"), u_rows[0].get("city")] if p)
        except Exception:
            pass

        for b in filtered:
            dr = dr_by_booking.get(b["id"]) or {}
            b["dispatch_id"] = dr.get("id")
            b["dispatch_status"] = dr.get("status")
            b["assessment_id"] = assess_by_booking.get(b["id"])
            b["clinic_address"] = clinic_addr if b.get("consultation_mode") == "in_person" else ""

        filtered.sort(key=lambda b: str(b.get("slot_start") or b.get("created_at") or ""))
        total_count = len(filtered)
        paged = filtered[eff_offset:eff_offset + eff_limit]
        return {
            "success": True,
            "bookings": paged,
            "count": len(paged),
            "total": total_count,
            "limit": eff_limit,
            "offset": eff_offset,
            "date": ist_today.isoformat(),
            "timeframe": timeframe,
            "mode": norm_filter_mode,
        }

    @staticmethod
    async def get_booking_tracking(*, booking_id: str, actor_user_id: str, actor_role: str) -> dict:
        if not supabase:
            raise PhysioServiceError("Database unavailable.", status_code=503)
        rows = _rows(supabase.table("bookings").select("*").eq("id", booking_id).limit(1).execute())
        if not rows:
            raise NotFoundPhysioError("Booking not found.")
        b = rows[0]

        assigned_uid = None
        if b.get("provider_id"):
            ident = _resolve_physio_identity(b["provider_id"])
            assigned_uid = ident[0] if ident else b["provider_id"]
        is_patient = b.get("patient_id") == actor_user_id
        is_provider = assigned_uid is not None and assigned_uid == actor_user_id
        if not (is_patient or is_provider or actor_role == "admin"):
            raise ForbiddenPhysioError("Not authorized to view tracking for this booking.")

        # Dispatch state (patient_otp ONLY shown to patient!)
        dispatch_info = None
        try:
            drs = _rows(
                supabase.table("dispatch_requests")
                .select("*")
                .eq("booking_id", booking_id)
                .order("created_at", desc=True)
                .limit(1)
                .execute()
            )
            if drs:
                dr = dict(drs[0])
                dr.pop("verification_otp", None)
                if not is_patient:
                    dr.pop("patient_otp", None)
                # Redact exact doorstep address & GPS from provider until accepted
                if (
                    not is_patient
                    and actor_role != "admin"
                    and (dr.get("status") or "").lower() in ("searching", "provider_notified", "pending")
                ):
                    dr.pop("patient_address", None)
                    dr.pop("patient_lat", None)
                    dr.pop("patient_lng", None)
                    dr["address_redacted"] = True
                dispatch_info = dr
        except Exception:
            pass

        # Series siblings
        series_sessions: List[dict] = []
        if b.get("series_id"):
            try:
                sibs = _rows(
                    supabase.table("bookings")
                    .select("id, series_day, series_total_days, slot_start, status, payment_status, consultation_mode")
                    .eq("series_id", b["series_id"])
                    .order("series_day", desc=False)
                    .execute()
                )
                series_sessions = sibs
            except Exception:
                pass

        # Assessment & rehab plan availability
        assessment_id = None
        exercise_plan_id = None
        try:
            a_rows = _rows(supabase.table("physio_assessments").select("id").eq("booking_id", booking_id).limit(1).execute())
            if a_rows:
                assessment_id = a_rows[0]["id"]
        except Exception:
            pass
        try:
            ep_rows = _rows(supabase.table("physio_exercise_plans").select("id").eq("booking_id", booking_id).limit(1).execute())
            if ep_rows:
                exercise_plan_id = ep_rows[0]["id"]
        except Exception:
            pass

        # Clinic address (for in_person) & provider safe summary
        clinic_info = {}
        if assigned_uid:
            try:
                p_list = await asyncio.to_thread(_load_verified_physios, assigned_uid)
                if p_list:
                    clinic_info = {
                        "provider_name": p_list[0].get("name"),
                        "clinic_center_name": p_list[0].get("clinic_center_name"),
                        "clinic_address": p_list[0].get("clinic_address") if b.get("consultation_mode") == "in_person" else "",
                        "city": p_list[0].get("city"),
                        "district": p_list[0].get("district"),
                    }
            except Exception:
                pass

        return {
            "success": True,
            "booking": {
                "id": b["id"],
                "status": b.get("status"),
                "payment_status": b.get("payment_status"),
                "payment_method": b.get("payment_method"),
                "consultation_mode": b.get("consultation_mode"),
                "service_subtype": b.get("service_subtype"),
                "slot_start": b.get("slot_start"),
                "slot_end": b.get("slot_end"),
                "series_id": b.get("series_id"),
                "series_day": b.get("series_day"),
                "series_total_days": b.get("series_total_days"),
                "total_price": b.get("final_amount") or b.get("total_price"),
                "provider_id": assigned_uid,
            },
            "dispatch": dispatch_info,
            "series_sessions": series_sessions,
            "clinic": clinic_info,
            "assessment_id": assessment_id,
            "rehab_plan_available": bool(exercise_plan_id),
            "exercise_plan_id": exercise_plan_id,
        }
