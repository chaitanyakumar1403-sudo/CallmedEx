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
import re
import threading
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from app.config import settings
from app.database import supabase

logger = logging.getLogger(__name__)

UPI_VPA_RE = re.compile(r"^[a-zA-Z0-9._-]{2,}@[a-zA-Z0-9.-]{2,}$")


def is_valid_upi_vpa(vpa: str) -> bool:
    """Basic NPCI UPI VPA format check (e.g., merchant@bank)."""
    cleaned = (vpa or "").strip()
    if not cleaned or len(cleaned) > 100:
        return False
    return bool(UPI_VPA_RE.match(cleaned))


def is_safe_qr_image_url(url: str) -> bool:
    """Allow empty, https:// URLs, or single-slash relative paths.
    Rejects javascript:, data:text/html, vbscript:, protocol-relative //, etc."""
    cleaned = (url or "").strip()
    if not cleaned:
        return True
    if len(cleaned) > 1000:
        return False
    lower = cleaned.lower()
    if lower.startswith(("javascript:", "vbscript:", "data:", "http://", "//")):
        return False
    if lower.startswith("https://"):
        return " " not in cleaned and "\n" not in cleaned and "\r" not in cleaned
    if cleaned.startswith("/"):
        return ".." not in cleaned and "\\" not in cleaned and " " not in cleaned
    return False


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
    # Static Bank Merchant UPI QR rail — dynamic in platform_settings, never hardcoded.
    "merchant_qr_enabled": False,
    "merchant_qr_merchant_name": "",
    "merchant_qr_upi_id": "",
    "merchant_qr_image_url": "",
    "merchant_qr_allow_immediate_access": True,
    "merchant_qr_instructions": "",
    "require_upfront_payment": {
        "nurse_visit": False,
        "lab_test": False,
        "consultation": False,
        "therapy": False,
        "pharmacy": False,
    },
}

_BOOL_KEYS = (
    "payments_enabled",
    "testing_bypass_enabled",
    "online_razorpay_enabled",
    "cashfree_enabled",
    "phonepe_enabled",
    "cash_on_visit_enabled",
    "show_payment_options",
    "show_price_breakdown",
    "merchant_qr_enabled",
    "merchant_qr_allow_immediate_access",
)

_STRING_LIMITS = {
    "merchant_qr_merchant_name": 150,
    "merchant_qr_upi_id": 100,
    "merchant_qr_image_url": 1000,
    "merchant_qr_instructions": 500,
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

    for bool_key in _BOOL_KEYS:
        if bool_key in raw and isinstance(raw[bool_key], bool):
            merged[bool_key] = raw[bool_key]

    for str_key, max_len in _STRING_LIMITS.items():
        if str_key in raw and isinstance(raw[str_key], str):
            val = raw[str_key].strip()[:max_len]
            if str_key == "merchant_qr_image_url" and not is_safe_qr_image_url(val):
                val = ""
            merged[str_key] = val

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
        for bool_key in _BOOL_KEYS:
            if bool_key in updates and updates[bool_key] is not None:
                merged[bool_key] = bool(updates[bool_key])

        for str_key, max_len in _STRING_LIMITS.items():
            if str_key in updates and updates[str_key] is not None:
                if not isinstance(updates[str_key], str):
                    raise ValueError(f"{str_key} must be a string.")
                val = updates[str_key].strip()
                if len(val) > max_len:
                    raise ValueError(f"{str_key} must be at most {max_len} characters.")
                if str_key == "merchant_qr_upi_id" and val and not is_valid_upi_vpa(val):
                    raise ValueError("Invalid UPI ID format. Expected format like merchant@bank.")
                if str_key == "merchant_qr_image_url" and not is_safe_qr_image_url(val):
                    raise ValueError(
                        "Invalid merchant QR image URL. Use an https:// URL or safe relative path."
                    )
                merged[str_key] = val

        # Refuse enabling Merchant UPI QR without a valid configured UPI VPA.
        if merged.get("merchant_qr_enabled") and not is_valid_upi_vpa(merged.get("merchant_qr_upi_id", "")):
            raise ValueError(
                "A valid Merchant UPI ID (VPA, e.g. merchant@bank) is required before enabling Merchant UPI QR."
            )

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
                    "description": "Platform Admin payment switches: testing bypass, online gateways, merchant UPI QR, cash on visit, UI display.",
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
                logger.error(f"Could not persist payment_controls to platform_settings: {exc}")
                raise RuntimeError("Failed to persist payment controls to database.") from exc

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


def is_booking_payment_access_allowed(booking: Optional[Dict[str, Any]]) -> tuple[bool, str]:
    """Single authoritative gate enforcing `merchant_qr_allow_immediate_access`
    and `pending_payment` / `payment_rejected` across ALL service verticals.

    Preserves zero regressions for legacy bookings (`payment_status` unset),
    `cash_on_visit` / `pay_on_visit`, `waived`, `test_bypass`, and already
    in-progress / completed post-service sessions (so ongoing clinical care is
    never locked mid-visit).
    """
    if not booking or not isinstance(booking, dict):
        return True, ""

    controls = PaymentControlsService.get_controls()
    if not controls.get("payments_enabled", True):
        return True, ""

    b_status = str(booking.get("status") or "").strip().lower()
    pay_status = str(booking.get("payment_status") or "").strip().lower()

    if pay_status in (
        "paid",
        "captured",
        "waived",
        "test_bypass",
        "pay_on_visit",
        "cash_pending",
        "cash_collected",
    ):
        return True, ""

    # Already-underway or completed sessions are never blocked mid-care;
    # post-service rejections are escalated via ops alerts instead.
    if b_status in ("in_progress", "completed"):
        return True, ""

    if pay_status == "qr_submitted_unverified":
        qr_allowed = bool(
            controls.get("merchant_qr_enabled", False)
            and controls.get("merchant_qr_allow_immediate_access", True)
        )
        if qr_allowed:
            return True, ""
        return (
            False,
            "Payment is awaiting bank verification by our accounts team before this service can proceed.",
        )

    if pay_status == "payment_rejected":
        return (
            False,
            "Payment verification failed. Please retry payment before this service can proceed.",
        )

    if b_status == "pending_payment":
        return (
            False,
            "Payment is required before this service can proceed.",
        )

    return True, ""
