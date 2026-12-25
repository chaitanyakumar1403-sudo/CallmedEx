"""
Platform Payment Controls & Testing Mode Governance Service.

Persists dynamic payment toggles in `platform_settings` (`key = 'payment_controls'`)
so the Platform Admin can enable/disable payment collection, testing bypass,
online Razorpay checkout, Pay After Visit (Cash/UPI), and UI fee displays live
without redeploying.
"""
from __future__ import annotations

import copy
import logging
import threading
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from app.config import settings
from app.database import supabase

logger = logging.getLogger(__name__)

def is_production_env() -> bool:
    return (settings.APP_ENV or "").strip().lower() == "production"


def is_testing_bypass_default_allowed() -> bool:
    return (settings.APP_ENV or "").strip().lower() in ("development", "staging")


DEFAULT_PAYMENT_CONTROLS: Dict[str, Any] = {
    "payments_enabled": True,
    "testing_bypass_enabled": is_testing_bypass_default_allowed(),
    "online_razorpay_enabled": True,
    # New gateways ship OFF; the owner turns them on from the admin switchboard.
    "cashfree_enabled": False,
    "phonepe_enabled": False,
    "cash_on_visit_enabled": True,
    "show_payment_options": True,
    "show_price_breakdown": True,
    "platform_fee_percent": 20,
    "require_upfront_payment": {
        "nurse_visit": False,
        "lab_test": False,
        "consultation": False,
        "therapy": False,
        "pharmacy": False,
    },
}

_lock = threading.Lock()
_memory_controls: Dict[str, Any] = copy.deepcopy(DEFAULT_PAYMENT_CONTROLS)


def _normalize_controls(raw: Any) -> Dict[str, Any]:
    merged = copy.deepcopy(DEFAULT_PAYMENT_CONTROLS)
    merged["testing_bypass_enabled"] = is_testing_bypass_default_allowed()
    if not isinstance(raw, dict):
        if is_production_env():
            merged["testing_bypass_enabled"] = False
        return merged

    for bool_key in (
        "payments_enabled",
        "testing_bypass_enabled",
        "online_razorpay_enabled",
        "cashfree_enabled",
        "phonepe_enabled",
        "cash_on_visit_enabled",
        "show_payment_options",
        "show_price_breakdown",
    ):
        if bool_key in raw and isinstance(raw[bool_key], bool):
            merged[bool_key] = raw[bool_key]

    # Hard-lock testing bypass OFF in production regardless of stale DB settings.
    if is_production_env():
        merged["testing_bypass_enabled"] = False

    if "platform_fee_percent" in raw:
        try:
            pct = float(raw["platform_fee_percent"])
            if 0 <= pct <= 50:
                merged["platform_fee_percent"] = round(pct, 2)
        except (TypeError, ValueError):
            pass

    req_upfront = raw.get("require_upfront_payment")
    if isinstance(req_upfront, dict):
        for k in merged["require_upfront_payment"]:
            if k in req_upfront and isinstance(req_upfront[k], bool):
                merged["require_upfront_payment"][k] = req_upfront[k]

    return merged


class PaymentControlsService:
    """Thread-safe reader/writer for platform-wide payment & testing controls."""

    @staticmethod
    def get_controls() -> Dict[str, Any]:
        global _memory_controls
        if supabase:
            try:
                res = (
                    supabase.table("platform_settings")
                    .select("value, updated_at")
                    .eq("key", "payment_controls")
                    .limit(1)
                    .execute()
                )
                if res.data and isinstance(res.data[0].get("value"), dict):
                    normalized = _normalize_controls(res.data[0]["value"])
                    normalized["updated_at"] = res.data[0].get("updated_at")
                    with _lock:
                        _memory_controls = copy.deepcopy(normalized)
                    return copy.deepcopy(normalized)
            except Exception as exc:
                logger.debug(f"platform_settings payment_controls read fallback: {exc}")

        with _lock:
            out = copy.deepcopy(_memory_controls)
        if is_production_env():
            out["testing_bypass_enabled"] = False
        return out

    @staticmethod
    def update_controls(updates: Dict[str, Any], admin_id: Optional[str] = None) -> Dict[str, Any]:
        global _memory_controls
        if is_production_env() and updates.get("testing_bypass_enabled") is True:
            raise PermissionError("testing_bypass_enabled cannot be enabled when APP_ENV=production.")
        current = PaymentControlsService.get_controls()

        merged = copy.deepcopy(current)
        for bool_key in (
            "payments_enabled",
            "testing_bypass_enabled",
            "online_razorpay_enabled",
            "cashfree_enabled",
            "phonepe_enabled",
            "cash_on_visit_enabled",
            "show_payment_options",
            "show_price_breakdown",
        ):
            if bool_key in updates and updates[bool_key] is not None:
                merged[bool_key] = bool(updates[bool_key])

        if "platform_fee_percent" in updates and updates["platform_fee_percent"] is not None:
            pct = float(updates["platform_fee_percent"])
            if pct < 0 or pct > 50:
                raise ValueError("platform_fee_percent must be between 0 and 50.")
            merged["platform_fee_percent"] = round(pct, 2)

        if isinstance(updates.get("require_upfront_payment"), dict):
            req = merged.setdefault("require_upfront_payment", {})
            for svc_key, val in updates["require_upfront_payment"].items():
                if svc_key in DEFAULT_PAYMENT_CONTROLS["require_upfront_payment"] and val is not None:
                    req[svc_key] = bool(val)

        normalized = _normalize_controls(merged)
        now_iso = datetime.now(timezone.utc).isoformat()
        normalized["updated_at"] = now_iso

        with _lock:
            _memory_controls = copy.deepcopy(normalized)

        if supabase:
            db_value = {k: v for k, v in normalized.items() if k != "updated_at"}
            try:
                existing = (
                    supabase.table("platform_settings")
                    .select("key")
                    .eq("key", "payment_controls")
                    .limit(1)
                    .execute()
                )
                row_payload = {
                    "value": db_value,
                    "description": "Platform Admin payment switches: testing bypass, online Razorpay, cash on visit, UI display.",
                    "updated_by": admin_id,
                    "updated_at": now_iso,
                }
                if existing.data:
                    supabase.table("platform_settings").update(row_payload).eq("key", "payment_controls").execute()
                else:
                    supabase.table("platform_settings").insert({"key": "payment_controls", **row_payload}).execute()

                # Keep default_platform_fee_pct aligned when commission changes
                supabase.table("platform_settings").update({
                    "value": {"percent": normalized["platform_fee_percent"]},
                    "updated_by": admin_id,
                    "updated_at": now_iso,
                }).eq("key", "default_platform_fee_pct").execute()
            except Exception as exc:
                logger.warning(f"Could not persist payment_controls to platform_settings: {exc}")

        return copy.deepcopy(normalized)

    @staticmethod
    def get_public_config() -> Dict[str, Any]:
        controls = PaymentControlsService.get_controls()
        from app.services.payment_gateways import cashfree_configured, phonepe_configured

        razorpay_configured = bool(settings.RAZORPAY_KEY_ID and settings.RAZORPAY_KEY_SECRET)
        return {
            **controls,
            "razorpay_configured": razorpay_configured,
            "cashfree_configured": cashfree_configured(),
            "phonepe_configured": phonepe_configured(),
            "app_env": settings.APP_ENV,
        }
