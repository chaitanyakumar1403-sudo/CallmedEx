"""
Provider Payout Accounts Service — Phase D.

Handles validation, masking, and optional Fernet encryption for provider bank
account numbers and UPI VPAs stored in `public.provider_payout_accounts`.

Security invariants:
  - Raw bank account numbers are NEVER logged, NEVER stored in plaintext, and
    NEVER returned from standard list/summary endpoints.
  - Encryption uses `cryptography.fernet.Fernet` keyed strictly by
    `settings.PAYOUT_ENCRYPTION_KEY`. If unset, saving or revealing raw bank
    account numbers fails closed (HTTP 503 / `PayoutEncryptionUnavailableError`),
    while UPI VPAs continue to work cleanly.
  - Every reveal of a decrypted bank account number MUST be audit-logged by the
    calling finance endpoint.
"""
from __future__ import annotations

import base64
import hashlib
import logging
import re
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from app.config import settings
from app.database import supabase
from app.services.payment_controls import is_valid_upi_vpa
from app.utils.db_helpers import _rows

logger = logging.getLogger(__name__)

_IFSC_RE = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")
_ACCT_DIGITS_RE = re.compile(r"^\d{9,18}$")
VALID_PAYOUT_MODES = frozenset({"bank_transfer", "upi"})


class PayoutEncryptionUnavailableError(RuntimeError):
    """Raised when PAYOUT_ENCRYPTION_KEY is missing and bank account encryption/decryption is requested."""


class PayoutAccountError(RuntimeError):
    """Raised when provider_payout_accounts cannot be accessed reliably."""


def _get_fernet():
    """Return a Fernet instance if PAYOUT_ENCRYPTION_KEY is configured, else None."""
    raw_key = (getattr(settings, "PAYOUT_ENCRYPTION_KEY", "") or "").strip()
    if not raw_key:
        return None
    from cryptography.fernet import Fernet

    try:
        return Fernet(raw_key.encode("utf-8"))
    except Exception:
        derived = base64.urlsafe_b64encode(hashlib.sha256(raw_key.encode("utf-8")).digest())
        return Fernet(derived)


def is_encryption_configured() -> bool:
    return _get_fernet() is not None


def mask_account_number(raw: str) -> str:
    """Return a masked representation keeping only the last 4 digits."""
    digits = re.sub(r"\D", "", str(raw or ""))
    if not digits:
        return ""
    if len(digits) <= 4:
        return "X" * len(digits)
    return ("X" * (len(digits) - 4)) + digits[-4:]


def mask_phone(phone: Optional[str]) -> str:
    """Mask phone number for finance review screens (keep last 4 digits only)."""
    digits = re.sub(r"\D", "", str(phone or ""))
    if not digits:
        return ""
    if len(digits) <= 4:
        return "X" * len(digits)
    return ("X" * max(4, len(digits) - 4)) + digits[-4:]


def encrypt_account_number(raw: str) -> str:
    """Encrypt a validated bank account number with Fernet."""
    f = _get_fernet()
    if not f:
        raise PayoutEncryptionUnavailableError(
            "Bank account encryption key (PAYOUT_ENCRYPTION_KEY) is not configured. "
            "You can save a UPI VPA now or ask Platform Admin to configure PAYOUT_ENCRYPTION_KEY."
        )
    return f.encrypt(raw.encode("utf-8")).decode("utf-8")


def decrypt_account_number(token: str) -> str:
    """Decrypt a Fernet-encrypted bank account number."""
    if not token:
        return ""
    f = _get_fernet()
    if not f:
        raise PayoutEncryptionUnavailableError(
            "Bank account encryption key (PAYOUT_ENCRYPTION_KEY) is not configured; cannot reveal full account number."
        )
    from cryptography.fernet import InvalidToken

    try:
        return f.decrypt(token.encode("utf-8")).decode("utf-8")
    except InvalidToken as exc:
        raise PayoutAccountError("Stored bank account number could not be decrypted with the current key.") from exc


def sanitize_payout_row(row: Optional[dict], *, reveal_account_number: bool = False) -> Optional[Dict[str, Any]]:
    """Convert a DB row into an API-safe dict (NEVER exposes ciphertext)."""
    if not row:
        return None
    enc = row.get("account_number_enc") or ""
    result: Dict[str, Any] = {
        "provider_user_id": row.get("provider_user_id"),
        "payout_mode": row.get("payout_mode") or "",
        "account_holder_name": row.get("account_holder_name") or "",
        "bank_name": row.get("bank_name") or "",
        "account_number_masked": row.get("account_number_masked") or "",
        "ifsc_code": row.get("ifsc_code") or "",
        "upi_vpa": row.get("upi_vpa") or "",
        "verified": bool(row.get("verified")),
        "has_encrypted_account_number": bool(enc),
        "updated_at": row.get("updated_at"),
    }
    if reveal_account_number and enc:
        result["account_number"] = decrypt_account_number(enc)
    return result


def validate_and_build_payload(
    *,
    provider_user_id: str,
    payout_mode: str,
    account_holder_name: Optional[str] = None,
    bank_name: Optional[str] = None,
    account_number: Optional[str] = None,
    ifsc_code: Optional[str] = None,
    upi_vpa: Optional[str] = None,
    existing_row: Optional[dict] = None,
) -> Dict[str, Any]:
    """Validate payout details strictly and build the DB upsert payload."""
    mode = (payout_mode or "").strip().lower()
    if mode not in VALID_PAYOUT_MODES:
        raise ValueError("payout_mode must be either 'bank_transfer' or 'upi'.")

    holder = re.sub(r"\s+", " ", (account_holder_name or "")).strip()
    if not holder or len(holder) < 2 or len(holder) > 120:
        raise ValueError("Account holder name is required (2–120 characters).")

    clean_bank = re.sub(r"\s+", " ", (bank_name or "")).strip()[:120]
    clean_ifsc = re.sub(r"\s+", "", (ifsc_code or "")).upper()
    clean_upi = (upi_vpa or "").strip()
    clean_acct = re.sub(r"[\s\-]", "", (account_number or ""))

    if clean_ifsc and not _IFSC_RE.match(clean_ifsc):
        raise ValueError("Invalid IFSC code format (expected 11 chars, e.g. SBIN0001234).")

    if clean_upi and not is_valid_upi_vpa(clean_upi):
        raise ValueError("Invalid UPI VPA format (expected e.g. name@bank).")

    acct_masked = (existing_row or {}).get("account_number_masked") or ""
    acct_enc = (existing_row or {}).get("account_number_enc") or None

    if clean_acct:
        if not _ACCT_DIGITS_RE.match(clean_acct):
            raise ValueError("Bank account number must contain 9 to 18 digits.")
        acct_enc = encrypt_account_number(clean_acct)
        acct_masked = mask_account_number(clean_acct)

    if mode == "upi":
        if not clean_upi:
            raise ValueError("A valid UPI VPA is required when payout_mode is 'upi'.")
    elif mode == "bank_transfer":
        if not clean_ifsc:
            raise ValueError("IFSC code is required when payout_mode is 'bank_transfer'.")
        if not clean_bank:
            raise ValueError("Bank name is required when payout_mode is 'bank_transfer'.")
        if not acct_masked:
            raise ValueError("Bank account number is required when payout_mode is 'bank_transfer'.")

    now_iso = datetime.now(timezone.utc).isoformat()
    return {
        "provider_user_id": provider_user_id,
        "payout_mode": mode,
        "account_holder_name": holder,
        "bank_name": clean_bank or None,
        "account_number_masked": acct_masked or None,
        "account_number_enc": acct_enc,
        "ifsc_code": clean_ifsc or None,
        "upi_vpa": clean_upi or None,
        # Any edit resets verified flag until Accounts reviews again.
        "verified": False,
        "updated_at": now_iso,
    }


def _is_missing_table_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return (
        "pgrst205" in msg
        or "42p01" in msg
        or "could not find the table" in msg
        or ("relation " in msg and "does not exist" in msg)
    )


def get_payout_account_raw(provider_user_id: str) -> Optional[dict]:
    if not supabase or not provider_user_id:
        return None
    try:
        rows = _rows(
            supabase.table("provider_payout_accounts")
            .select("*")
            .eq("provider_user_id", provider_user_id)
            .limit(1)
            .execute()
        )
        return rows[0] if rows else None
    except Exception as exc:
        if _is_missing_table_error(exc):
            logger.warning("provider_payout_accounts table missing; run task23 migration.")
            raise PayoutAccountError(
                "Payout accounts storage is not initialized yet. Ask Admin to apply task23 migration."
            ) from exc
        raise PayoutAccountError("Could not read payout account right now.") from exc


def upsert_payout_account(payload: Dict[str, Any]) -> dict:
    if not supabase:
        raise PayoutAccountError("Database unavailable.")
    provider_uid = payload["provider_user_id"]
    try:
        existing = (
            supabase.table("provider_payout_accounts")
            .select("provider_user_id")
            .eq("provider_user_id", provider_uid)
            .limit(1)
            .execute()
        ).data or []
        if existing:
            res = (
                supabase.table("provider_payout_accounts")
                .update({k: v for k, v in payload.items() if k != "provider_user_id"})
                .eq("provider_user_id", provider_uid)
                .execute()
            )
        else:
            res = supabase.table("provider_payout_accounts").insert(payload).execute()
        rows = _rows(res)
        return rows[0] if rows else payload
    except Exception as exc:
        if _is_missing_table_error(exc):
            raise PayoutAccountError(
                "Payout accounts storage is not initialized yet. Ask Admin to apply task23 migration."
            ) from exc
        logger.error(f"Failed to upsert payout account for {provider_uid}: {type(exc).__name__}")
        raise PayoutAccountError("Could not save payout account details.") from exc
