"""
Provider Scope of Services & Tariff Management Router
Supports Doctors, Dietitians, Physiotherapists, and Nurses.
Allows providers to view and update their scope of services and custom prices,
and allows patients to search active verified providers by specialty, modality, and district.
"""
import logging
import math
import re
from fastapi import APIRouter, Depends, HTTPException, Query
from typing import Optional, List
from app.models.schemas import APIResponse, ProviderScopeUpdateRequest, UserRole
from app.middleware.auth import get_current_user
from app.services.scope_catalogs import (
    get_master_catalog_for_role,
    sanitize_selected_scope,
    compute_commercial_split,
)
from app.database import supabase
from app.routers.auth import _local_profiles, _unknown_column
from app.utils.personas import is_test_persona

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/providers", tags=["Provider Scope & Directory"])

ROLE_TABLE_MAP = {
    "doctor": "doctors",
    "dietitian": "dietitians",
    "physiotherapist": "physiotherapists",
    "nurse": "nurses",
    "dentist": "dentists",
}

VALID_CONSULTATION_MODES = {"online", "clinic", "both", "home_visit"}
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


def _matches_district(user: dict, district: Optional[str]) -> bool:
    """Case/alphanumeric-insensitive match against district and city without
    false substring collisions such as 'north' matching 'North Goa'."""
    if not district or not district.strip():
        return True

    def _norm(val: Optional[str]) -> str:
        raw = "".join(ch for ch in (val or "").lower() if ch.isalnum())
        return _DISTRICT_ALIASES.get(raw, raw)

    def _tokens(val: Optional[str]) -> List[str]:
        parts = [p for p in re.split(r"[^a-z0-9]+", (val or "").lower()) if p]
        return [_DISTRICT_ALIASES.get(p, p) for p in parts]

    want_norm = _norm(district)
    if not want_norm:
        return True
    want_tokens = _tokens(district)
    candidates = [user.get("district") or "", user.get("city") or ""]
    non_empty = [c for c in candidates if _norm(c)]
    if not non_empty:
        return False

    for cand in non_empty:
        cand_norm = _norm(cand)
        if cand_norm == want_norm:
            return True
        if want_tokens and not set(want_tokens).issubset(_GENERIC_DISTRICT_TOKENS):
            cand_tokens = set(_tokens(cand))
            if len(want_norm) >= 4 and all(t in cand_tokens for t in want_tokens):
                return True
    return False


def _commercial_split() -> dict:
    """The MOU split, quoted from the one place that defines the fee.

    Every partner agreement fixes 20% platform / 80% provider. Restating the
    numbers here meant a provider could be shown a share that no longer matched
    what payment.py actually credited them.
    """
    from app.services.marketplace import PricingService

    fee_pct = PricingService.platform_fee_pct()
    return {
        "provider_share_pct": round(100.0 - fee_pct, 2),
        "platform_fee_pct": round(fee_pct, 2),
    }


@router.get("/catalog/{role}", response_model=APIResponse)
async def get_role_catalog(role: str):
    """Return the master reference service catalog and 80/20 fee benchmarks for a role."""
    catalog = get_master_catalog_for_role(role)
    return APIResponse(
        success=True,
        message=f"Master scope catalog for {role}",
        data={
            "role": role,
            "catalog": catalog,
            "commercial_split": _commercial_split(),
        },
    )


@router.get("/me/scope", response_model=APIResponse)
async def get_my_scope(current_user: dict = Depends(get_current_user)):
    """Fetch current provider's active scope of services, custom rates, and modalities."""
    role = current_user.get("role", "")
    table = ROLE_TABLE_MAP.get(role)
    if not table:
        raise HTTPException(status_code=400, detail=f"Role '{role}' does not have a scope catalog")

    profile: Optional[dict] = None
    if supabase:
        try:
            res = supabase.table(table).select("*").eq("user_id", current_user["sub"]).execute()
            if res.data:
                profile = res.data[0]
        except Exception as e:
            logger.error(f"Failed to load scope profile from {table} for {current_user['sub']}: {e}")
            raise HTTPException(status_code=503, detail="Could not load your provider profile. Please retry.")

    if not profile:
        # Check local fallback (when running without Supabase)
        for p in _local_profiles.get(table, []):
            if p.get("user_id") == current_user["sub"]:
                profile = p
                break

    scope = profile.get("scope_of_services") if profile else None
    if not scope:
        # Default to master catalog
        scope = sanitize_selected_scope(role, [])
    else:
        scope = sanitize_selected_scope(role, scope)

    raw_consult_fee = profile.get("consultation_fee") if profile else None
    raw_walkin_fee = profile.get("walkin_fee") if profile else None
    raw_home_fee = profile.get("home_visit_fee") if profile else None
    raw_online = profile.get("available_for_online") if profile else None
    raw_home = profile.get("available_for_home_visit") if profile else None

    data = {
        "role": role,
        "scope_of_services": scope,
        "consultation_fee": None if raw_consult_fee is None else float(raw_consult_fee),
        "consultation_fee_configured": raw_consult_fee is not None,
        "walkin_fee": None if raw_walkin_fee is None else float(raw_walkin_fee),
        "walkin_fee_configured": raw_walkin_fee is not None,
        "home_visit_fee": None if raw_home_fee is None else float(raw_home_fee),
        "home_visit_fee_configured": raw_home_fee is not None,
        "available_for_online": True if raw_online is None else bool(raw_online),
        "available_for_home_visit": False if role == "dietitian" else (True if raw_home is None else bool(raw_home)),
        "consultation_mode": (profile.get("consultation_mode") if profile else None) or "both",
        "clinic_center_name": ((profile.get("clinic_center_name") or profile.get("clinic_name") or "") if profile else ""),
        "specializations": list(profile.get("specializations") or []) if profile else [],
        "service_radius_km": (float(profile["service_radius_km"]) if profile and profile.get("service_radius_km") is not None else None),
        "is_online": bool(profile.get("is_online")) if profile else False,
        "verification_status": (profile.get("verification_status") if profile else None) or "pending",
        "commercial_split": _commercial_split(),
    }
    if role == "physiotherapist":
        data["physio_license_number"] = (profile.get("physio_license_number") or "") if profile else ""

    return APIResponse(
        success=True,
        message="Active provider scope of services retrieved",
        data=data,
    )


@router.put("/me/scope", response_model=APIResponse)
async def update_my_scope(
    req: ProviderScopeUpdateRequest,
    current_user: dict = Depends(get_current_user),
):
    """Update active services, modalities, and custom agreed tariffs with 80/20 calculation."""
    role = current_user.get("role", "")
    table = ROLE_TABLE_MAP.get(role)
    if not table:
        raise HTTPException(status_code=400, detail=f"Role '{role}' does not support scope updates")

    try:
        sanitized = sanitize_selected_scope(role, req.scope_of_services)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    update_data: dict = {"scope_of_services": sanitized}

    if req.consultation_fee is not None:
        val = float(req.consultation_fee)
        if not math.isfinite(val) or val < 0 or val > 100000:
            raise HTTPException(status_code=400, detail="consultation_fee must be a finite amount between 0 and 100000")
        update_data["consultation_fee"] = round(val, 2)
    if req.walkin_fee is not None:
        val = float(req.walkin_fee)
        if not math.isfinite(val) or val < 0 or val > 100000:
            raise HTTPException(status_code=400, detail="walkin_fee must be a finite amount between 0 and 100000")
        update_data["walkin_fee"] = round(val, 2)
    if req.home_visit_fee is not None:
        val = float(req.home_visit_fee)
        if not math.isfinite(val) or val < 0 or val > 100000:
            raise HTTPException(status_code=400, detail="home_visit_fee must be a finite amount between 0 and 100000")
        update_data["home_visit_fee"] = round(val, 2)
    if req.available_for_online is not None:
        update_data["available_for_online"] = bool(req.available_for_online)
    if req.available_for_home_visit is not None:
        update_data["available_for_home_visit"] = False if role == "dietitian" else bool(req.available_for_home_visit)
    if req.consultation_mode is not None:
        mode_val = req.consultation_mode.strip().lower()
        if mode_val not in VALID_CONSULTATION_MODES:
            raise HTTPException(
                status_code=400,
                detail=f"consultation_mode must be one of {sorted(VALID_CONSULTATION_MODES)}",
            )
        update_data["consultation_mode"] = mode_val
    if req.clinic_center_name is not None:
        update_data["clinic_center_name"] = req.clinic_center_name.strip()
    if req.specializations is not None:
        update_data["specializations"] = [s.strip() for s in req.specializations if isinstance(s, str) and s.strip()]
    if req.service_radius_km is not None:
        radius = float(req.service_radius_km)
        if not math.isfinite(radius) or radius < 1 or radius > 50:
            raise HTTPException(status_code=400, detail="service_radius_km must be between 1 and 50 km")
        update_data["service_radius_km"] = round(radius, 2)

    if supabase:
        payload = dict(update_data)
        res = None
        optional_cols = {"consultation_mode", "clinic_center_name", "specializations", "service_radius_km", "walkin_fee"}
        for _ in range(len(optional_cols) + 1):
            try:
                res = supabase.table(table).update(payload).eq("user_id", current_user["sub"]).execute()
                break
            except Exception as e:
                bad = _unknown_column(str(e), payload)
                if bad and bad in optional_cols:
                    logger.warning(f"Dropping optional column {bad!r} absent on {table}")
                    payload.pop(bad, None)
                    continue
                # Reporting success here told providers their services were saved
                # when nothing was, so dispatch kept matching the old list.
                logger.error(f"Scope update failed for {current_user['sub']}: {e}")
                raise HTTPException(status_code=500, detail="Could not save your services. Please try again.")
        if res is None or not res.data:
            raise HTTPException(status_code=404, detail="Your provider profile was not found. Complete registration first.")
        update_data = payload

    # Update local fallback
    for p in _local_profiles.get(table, []):
        if p.get("user_id") == current_user["sub"]:
            p.update(update_data)
            break

    return APIResponse(
        success=True,
        message="Scope of services and rates updated successfully",
        data={"updated_scope": sanitized, "fields_updated": list(update_data.keys())},
    )


@router.get("/search", response_model=APIResponse)
async def search_providers(
    role: str = Query(..., description="doctor, dietitian, physiotherapist, nurse"),
    modality: Optional[str] = Query(None, description="online, home, clinic"),
    district: Optional[str] = Query(None, description="Filter by district"),
    q: Optional[str] = Query(None, description="Search query by name or specialty"),
):
    """Search verified healthcare providers for patient booking.

    Only genuinely verified, real providers are returned. This endpoint used to
    fall back to a hardcoded roster of invented specialists ("Dr. Rajesh Varma,
    MPT", "Dt. Ananya Sharma, RD") whenever the table was empty, so a patient
    could book — and pay for — a consultation with a person who does not exist.
    An empty list is honest; a plausible fake is not recoverable once someone
    has booked against it. Same reasoning as the telemedicine doctor list.
    """
    role_norm = role.strip().lower()
    table = ROLE_TABLE_MAP.get(role_norm)
    if not table:
        raise HTTPException(status_code=400, detail=f"Invalid provider role: {role}")

    if not supabase:
        return APIResponse(
            success=True,
            message="Provider directory unavailable",
            data={"providers": [], "count": 0},
        )

    if modality == "home" and role_norm == "dietitian":
        return APIResponse(
            success=True,
            message="Found 0 verified dietitian provider(s)",
            data={"providers": [], "count": 0},
        )

    providers = []
    try:
        query = (
            supabase.table(table)
            .select(
                "*, users(id, full_name, email, owner_email, registrant_role, "
                "role, is_active, registration_status, city, state, district)"
            )
            # A patient must never be offered someone the platform has not
            # verified — this filter was missing entirely.
            .eq("verification_status", "verified")
        )
        if modality == "online":
            query = query.eq("available_for_online", True)
        elif modality == "home":
            query = query.eq("available_for_home_visit", True)
        # "clinic" (walk-in) is not a column on the role tables — it is
        # expressed as an in_person availability block, so it is resolved
        # below against doctor_availability rather than silently ignored.

        res = query.execute()
        rows = res.data or []
        candidate_uids = list({r.get("user_id") for r in rows if r.get("user_id")})

        # Batch fetch provider_settings so unlisted (is_listed=False) accounts
        # — including master developer preview personas — never leak to patients.
        unlisted_ids = _unlisted_provider_ids(candidate_uids)

        clinic_only_ids = None
        if modality == "clinic" and role_norm in ("doctor", "physiotherapist", "dietitian"):
            clinic_only_ids = _providers_with_walkin_availability(candidate_uids)

        for row in rows:
            u = row.get("users") or {}
            user_id = row.get("user_id")

            # Enforce verification, active status, suspension, test-persona, and listing checks in Python
            if (row.get("verification_status") or "").lower() != "verified":
                continue
            if u.get("is_active") is False:
                continue
            if (u.get("registration_status") or "").lower() == "suspended":
                continue
            if is_test_persona(u) or is_test_persona(row):
                continue
            if user_id and user_id in unlisted_ids:
                continue

            if modality == "online" and row.get("available_for_online") is not True:
                continue
            if modality == "home":
                if row.get("available_for_home_visit") is not True:
                    continue
                if (row.get("consultation_mode") or "").lower() == "online":
                    continue

            if clinic_only_ids is not None and user_id not in clinic_only_ids:
                continue

            # Match district case/alphanumeric-insensitively across district and city
            # without false substring collisions (e.g. "north" != "North Goa").
            if district and not _matches_district(u, district):
                continue

            specialization = (
                row.get("specialization")
                or ", ".join(row.get("specializations") or [])
                or ""
            )
            full_name = u.get("full_name") or ""

            if q:
                haystack = f"{full_name} {specialization}".lower()
                if q.strip().lower() not in haystack:
                    continue

            # Explicitly exclude sensitive fields (email, mobile, owner_email, registrant_role)
            providers.append({
                "id": row.get("id"),
                "user_id": user_id,
                "full_name": full_name or "Healthcare Specialist",
                "role": role_norm,
                "specialization": specialization or "General Practice",
                "qualification": row.get("qualification", ""),
                "years_of_experience": row.get("years_of_experience", 0),
                "consultation_fee": row.get("consultation_fee"),
                "home_visit_fee": row.get("home_visit_fee"),
                # No invented 4.9. An unrated provider is unrated, and the UI
                # omits the badge rather than manufacturing trust.
                "rating": row.get("rating"),
                "total_reviews": row.get("total_reviews", 0),
                "city": u.get("city") or "",
                "district": u.get("district") or "",
                "state": u.get("state") or "",
                "available_for_online": row.get("available_for_online", False),
                "available_for_home_visit": row.get("available_for_home_visit", False),
                "clinic_center_name": row.get("clinic_name") or row.get("clinic_center_name") or "",
                "scope_of_services": row.get("scope_of_services", []),
            })
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"search_providers({role_norm}) failed: {e}")
        raise HTTPException(
            status_code=503,
            detail="Could not load the provider directory. Please retry.",
        )

    return APIResponse(
        success=True,
        message=f"Found {len(providers)} verified {role_norm} provider(s)",
        data={"providers": providers, "count": len(providers)},
    )


def _unlisted_provider_ids(user_ids: List[str]) -> set:
    """User ids among *user_ids* explicitly marked is_listed=False in provider_settings.

    Fails closed (raises 503) on DB errors so unlisted/test personas never leak
    during a transient database failure.
    """
    if not user_ids or not supabase:
        return set()
    try:
        rows = (
            supabase.table("provider_settings")
            .select("provider_user_id, is_listed")
            .in_("provider_user_id", list({u for u in user_ids if u}))
            .execute()
        ).data or []
        return {
            r["provider_user_id"]
            for r in rows
            if r.get("provider_user_id") and r.get("is_listed") is False
        }
    except Exception as e:
        logger.error(f"provider_settings lookup failed: {e}")
        raise HTTPException(
            status_code=503,
            detail="Could not verify provider directory visibility. Please retry.",
        )


def _providers_with_walkin_availability(user_ids: List[str]) -> set:
    """User ids among *user_ids* that publish at least one active in-person
    (walk-in centre) availability block."""
    if not user_ids or not supabase:
        return set()
    try:
        rows = (
            supabase.table("doctor_availability")
            .select("doctor_id, consultation_mode, is_active")
            .in_("doctor_id", list({u for u in user_ids if u}))
            .in_("consultation_mode", ["in_person", "both"])
            .eq("is_active", True)
            .execute()
        ).data or []
        return {
            r["doctor_id"]
            for r in rows
            if r.get("doctor_id")
            and r.get("is_active", True) is not False
            and (r.get("consultation_mode") or "in_person") in ("in_person", "both")
        }
    except Exception as e:
        logger.warning(f"walk-in availability lookup failed: {e}")
        return set()
