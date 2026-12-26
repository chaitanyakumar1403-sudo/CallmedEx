"""
Shared DPDP-safe Account Deletion & Retention Anonymization helpers.

Used by both self-service deletion (`backend/app/routers/auth.py`) and
super-admin deletion (`backend/app/routers/admin.py`) so both paths enforce
the exact same retention checks, PII anonymization, and safe deletion ordering.
"""
import logging
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from app.utils.db_helpers import _rows

logger = logging.getLogger(__name__)

# Tables carrying ON DELETE RESTRICT FKs to public.users(id) (task20).
# Checked FIRST, before deleting a single row or revoking Auth login.
PROTECTED_RETENTION_TABLES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("physio_assessments", ("patient_id", "physio_user_id")),
    ("physio_exercise_plans", ("patient_id", "physio_user_id")),
    ("physio_session_logs", ("patient_id", "physio_user_id")),
    ("payment_refunds", ("patient_id",)),
    ("provider_commission_receivables", ("provider_user_id",)),
    ("provider_payout_accounts", ("provider_user_id",)),
)

PROVIDER_ONLINE_TABLES: tuple[str, ...] = (
    "physiotherapists",
    "doctors",
    "nurses",
    "dietitians",
    "dentists",
    "phlebotomists",
)


def _is_missing_table_error(err: Exception) -> bool:
    """Return True only when the error clearly indicates an absent table."""
    msg = str(err).lower()
    return (
        "pgrst205" in msg
        or "42p01" in msg
        or "could not find the table" in msg
        or ("relation " in msg and "does not exist" in msg)
    )


def _unknown_column(message: str, payload: dict) -> Optional[str]:
    """Return the payload key PostgREST/Postgres rejected as unknown, if any."""
    lowered = message.lower()
    if (
        "pgrst204" not in lowered
        and "could not find the" not in lowered
        and "42703" not in lowered
        and "does not exist" not in lowered
    ):
        return None
    for key in sorted(payload, key=len, reverse=True):
        if f"'{key}'" in message or f'"{key}"' in message or f".{key} " in message:
            return key
    return None


def _not_null_column(message: str, payload: dict) -> Optional[str]:
    """Return the payload key that violated a NOT NULL constraint, if any."""
    lowered = message.lower()
    if "23502" not in lowered and "not-null" not in lowered and "null value in column" not in lowered:
        return None
    for key in sorted(payload, key=len, reverse=True):
        if f'"{key}"' in message or f"'{key}'" in message or f"column {key} " in lowered:
            return key
    return None


def check_protected_retention_records(supabase_client: Any, user_id: str) -> Dict[str, int]:
    """Inspect all ON DELETE RESTRICT clinical & financial tables for `user_id`.

    Returns `{table_name: row_count}` containing only tables with >= 1 row.
    Tolerates missing tables on pre-task19/task20 schemas, and fails closed
    (raises RuntimeError) on any other database error.
    """
    retained: Dict[str, int] = {}
    if not supabase_client:
        return retained

    for table_name, cols in PROTECTED_RETENTION_TABLES:
        try:
            pk_col = "provider_user_id" if table_name == "provider_payout_accounts" else "id"
            q = supabase_client.table(table_name).select(pk_col)
            if len(cols) > 1:
                expr = ",".join(f"{col}.eq.{user_id}" for col in cols)
                res = q.or_(expr).execute()
            else:
                res = q.eq(cols[0], user_id).execute()
            matched_rows = _rows(res)
            if matched_rows:
                retained[table_name] = len(matched_rows)
        except Exception as exc:
            if _is_missing_table_error(exc):
                logger.warning(
                    f"Retention check skipped missing table '{table_name}' for user {user_id}: {exc}"
                )
                continue
            logger.error(f"Retention check failed on '{table_name}' for user {user_id}: {exc}")
            raise RuntimeError(f"Retention check failed for {table_name}: {exc}") from exc

    return retained


def _update_user_with_drift_fallback(
    supabase_client: Any, user_id: str, anon_payload: dict
) -> None:
    """Update `public.users` dropping unknown columns and handling NOT NULL fallbacks."""
    payload = dict(anon_payload)
    patched_not_null: set[str] = set()
    max_attempts = len(payload) + 5

    for _ in range(max_attempts):
        try:
            supabase_client.table("users").update(payload).eq("id", user_id).execute()
            return
        except Exception as exc:
            msg = str(exc)
            bad_col = _unknown_column(msg, payload)
            if bad_col:
                payload.pop(bad_col, None)
                continue
            nn_col = _not_null_column(msg, payload)
            if nn_col and nn_col not in patched_not_null:
                patched_not_null.add(nn_col)
                if nn_col == "mobile":
                    payload[nn_col] = f"DEL-{user_id[:12]}"
                else:
                    payload[nn_col] = ""
                continue
            raise RuntimeError(f"Failed to anonymize public.users row for {user_id}: {exc}") from exc

    raise RuntimeError(f"Failed to anonymize public.users row for {user_id}: exceeded retry budget.")


def _deactivate_provider_visibility(
    supabase_client: Any, user_id: str, role: Optional[str], now_iso: str
) -> None:
    """Hide deactivated provider from search, listings, and live dispatch."""
    ps_payload = {
        "is_listed": False,
        "home_service_enabled": False,
        "updated_at": now_iso,
    }
    try:
        upd_payload = dict(ps_payload)
        updated_rows = []
        for _ in range(4):
            try:
                upd_res = (
                    supabase_client.table("provider_settings")
                    .update(upd_payload)
                    .eq("provider_user_id", user_id)
                    .execute()
                )
                updated_rows = _rows(upd_res)
                break
            except Exception as ue:
                bad = _unknown_column(str(ue), upd_payload)
                if bad:
                    upd_payload.pop(bad, None)
                    continue
                raise

        if not updated_rows and (role or "").lower() != "patient":
            ins_payload = {"provider_user_id": user_id, **upd_payload}
            for _ in range(4):
                try:
                    supabase_client.table("provider_settings").insert(ins_payload).execute()
                    break
                except Exception as ie:
                    bad = _unknown_column(str(ie), ins_payload)
                    if bad:
                        ins_payload.pop(bad, None)
                        continue
                    if "23505" in str(ie) or "duplicate key" in str(ie).lower():
                        break
                    raise
    except Exception as exc:
        logger.warning(f"Could not hide provider_settings for anonymized user {user_id}: {exc}")

    try:
        supabase_client.table("provider_locations").update({
            "is_online": False,
        }).eq("user_id", user_id).execute()
    except Exception as exc:
        logger.debug(f"Could not set provider_locations offline for {user_id}: {exc}")

    for tbl in PROVIDER_ONLINE_TABLES:
        try:
            supabase_client.table(tbl).update({
                "is_online": False,
            }).eq("user_id", user_id).execute()
        except Exception as exc:
            logger.debug(f"Could not set {tbl}.is_online=False for {user_id}: {exc}")


def anonymize_user_for_retention(
    supabase_client: Any,
    user_id: str,
    retained_tables: Dict[str, int],
    *,
    role: Optional[str] = None,
    reason: Optional[str] = None,
    actor_id: Optional[str] = None,
    action: str = "user.anonymized_dpdp_retention",
) -> dict:
    """Anonymize PII and deactivate account while retaining regulatory records.

    Preserves `public.users.id`, clinical rehab records, bookings, dispatch
    history, audit logs, refunds, and cash receivables. Revokes Supabase Auth
    login ONLY AFTER `public.users` anonymization succeeds.
    """
    now_iso = datetime.now(timezone.utc).isoformat()

    resolved_role = role
    if not resolved_role and supabase_client:
        try:
            u_res = (
                supabase_client.table("users")
                .select("role")
                .eq("id", user_id)
                .limit(1)
                .execute()
            )
            u_rows = _rows(u_res)
            if u_rows:
                resolved_role = u_rows[0].get("role")
        except Exception as exc:
            logger.debug(f"Could not read user role prior to anonymization for {user_id}: {exc}")

    # 1. Audit trail entry first (strictly non-PII reason and retained counts)
    try:
        supabase_client.table("audit_log").insert({
            "actor_id": actor_id or user_id,
            "action": action,
            "entity_type": "users",
            "entity_id": user_id,
            "details": {
                "role": resolved_role,
                "reason": reason,
                "retained_tables": dict(retained_tables),
                "anonymized_at": now_iso,
            },
        }).execute()
    except Exception as exc:
        logger.warning(f"Audit log write during retention anonymization for {user_id}: {exc}")

    # 2. Anonymize public.users while preserving UUID & FKs (fails closed before Auth revocation)
    display_name = "Deleted User" if (resolved_role or "").lower() == "patient" else "Former Provider"
    anon_payload = {
        "full_name": display_name,
        "email": f"deleted+{user_id}@anonymized.callmedex.invalid",
        "mobile": None,
        "address": None,
        "date_of_birth": None,
        "pincode": None,
        "password_hash": "",
        "is_active": False,
        "registration_status": "deactivated",
        "updated_at": now_iso,
    }
    _update_user_with_drift_fallback(supabase_client, user_id, anon_payload)

    # 3. Hide provider from directory listings and live dispatch
    _deactivate_provider_visibility(supabase_client, user_id, resolved_role, now_iso)

    # 4. Revoke Supabase Auth login ONLY AFTER public.users anonymization succeeded
    try:
        supabase_client.auth.admin.delete_user(user_id)
    except Exception as exc:
        logger.warning(f"Supabase Auth revocation after anonymization for {user_id}: {exc}")

    return {
        "success": True,
        "mode": "anonymized_retained",
        "message": (
            "Account deactivated and personal details anonymized. "
            "Clinical and financial records were retained per regulatory requirements."
        ),
        "retained_tables": sorted(retained_tables.keys()),
    }
