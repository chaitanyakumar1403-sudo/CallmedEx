"""
Provider Wallet Service — CallMedex

Implements the wallet settlement model from the partner MOUs:
  - Phlebotomist (part time): Rs150 per verified collection, monthly settlement.
  - Phlebotomist (full time): salaried, so no per-collection accrual.
  - Doctors / physio / nursing / dental: platform deducts its fee and credits
    the remainder to the provider wallet (MOU "Method 1 - Wallet Settlement").

The wallet is a LEDGER, not a mutable counter. `provider_wallets.balance` is a
cached projection that is always recomputed from `wallet_transactions`, so a
disputed collection is undone with a compensating entry rather than by editing
a balance. That keeps the audit trail intact, which the MOUs require before
monthly settlement ("penalties, deductions, disputes or adjustments will be
reflected before monthly settlement").
"""
import logging
import uuid
from datetime import datetime, timezone
from typing import List, Optional

from app.database import supabase

logger = logging.getLogger(__name__)

class WalletLedgerError(RuntimeError):
    """Raised when the wallet ledger cannot be read reliably (surfaces HTTP 503)."""


VALID_REASONS = {
    "collection_payout", "service_payout", "incentive",
    "penalty", "adjustment", "settlement", "reversal",
    "refund_clawback",
}


def _is_missing_table_or_col_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return (
        "pgrst204" in msg
        or "pgrst205" in msg
        or "42p01" in msg
        or "42703" in msg
        or "could not find the table" in msg
        or "does not exist" in msg
    )


def _fetch_all_rows(query_builder, page_size: int = 1000) -> List[dict]:
    """Fetch all rows without silently truncating at PostgREST's default 1000-row cap.

    Falls back gracefully to a single `.execute()` for lightweight test fakes
    that do not implement `.range()`.
    """
    if hasattr(query_builder, "range"):
        all_rows: List[dict] = []
        offset = 0
        while True:
            page = _rows(query_builder.range(offset, offset + page_size - 1).execute())
            all_rows.extend(page)
            if len(page) < page_size:
                break
            offset += page_size
        return all_rows
    return _rows(query_builder.execute())


def _rows(result) -> List[dict]:
    """Coerce a Supabase response into a plain list of dicts.

    The client returns loosely-typed JSON, so normalising once here keeps every
    caller free of defensive `or []` / index guards.
    """
    data = getattr(result, "data", None) or []
    return [dict(r) for r in data if isinstance(r, dict)]


def _first(result) -> dict:
    """First row of a Supabase response, or {} when empty."""
    rows = _rows(result)
    return rows[0] if rows else {}


def _num(value) -> float:
    """Best-effort numeric coercion for ledger amounts."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


class WalletService:
    """Ledger-backed provider wallet."""

    # ── Wallet lifecycle ──────────────────────────────────────────────────

    @staticmethod
    def ensure_wallet(provider_user_id: str) -> dict:
        """Return the provider's wallet, creating it on first use."""
        if not supabase:
            return {"provider_user_id": provider_user_id, "balance": 0.0}

        try:
            existing = (
                supabase.table("provider_wallets")
                .select("*")
                .eq("provider_user_id", provider_user_id)
                .execute()
            )
            if existing.data:
                return _first(existing)

            supabase.table("provider_wallets").insert({
                "provider_user_id": provider_user_id,
                "balance": 0.00,
                "lifetime_earned": 0.00,
                "lifetime_paid": 0.00,
            }).execute()
            return {"provider_user_id": provider_user_id, "balance": 0.0}
        except Exception as e:
            logger.error(f"ensure_wallet failed for {provider_user_id}: {e}")
            return {"provider_user_id": provider_user_id, "balance": 0.0}

    # ── Ledger writes ─────────────────────────────────────────────────────

    @staticmethod
    def credit(
        provider_user_id: str,
        amount: float,
        reason: str,
        sample_id: Optional[str] = None,
        booking_id: Optional[str] = None,
        settlement_id: Optional[str] = None,
        notes: str = "",
        created_by: Optional[str] = None,
    ) -> dict:
        """
        Credit the provider's wallet.

        Idempotent for sample-linked AND booking-linked (`service_payout`) credits:
        prevents retried handover acceptances or double session completions from
        ever paying twice.
        """
        return WalletService._write(
            provider_user_id, "credit", amount, reason,
            sample_id=sample_id, booking_id=booking_id,
            settlement_id=settlement_id,
            notes=notes, created_by=created_by,
        )

    @staticmethod
    def debit(
        provider_user_id: str,
        amount: float,
        reason: str,
        sample_id: Optional[str] = None,
        booking_id: Optional[str] = None,
        settlement_id: Optional[str] = None,
        notes: str = "",
        created_by: Optional[str] = None,
    ) -> dict:
        """Debit the wallet (penalty, settlement payout, reversal)."""
        return WalletService._write(
            provider_user_id, "debit", amount, reason,
            sample_id=sample_id, booking_id=booking_id,
            settlement_id=settlement_id,
            notes=notes, created_by=created_by,
        )

    @staticmethod
    def _write(
        provider_user_id: str,
        direction: str,
        amount: float,
        reason: str,
        sample_id: Optional[str] = None,
        booking_id: Optional[str] = None,
        settlement_id: Optional[str] = None,
        notes: str = "",
        created_by: Optional[str] = None,
    ) -> dict:
        if reason not in VALID_REASONS:
            return {"success": False, "message": f"Invalid wallet reason: {reason}"}
        if amount is None or float(amount) < 0:
            return {"success": False, "message": "Amount must be non-negative"}

        amount = round(float(amount), 2)
        if amount == 0:
            # Full-time phlebotomists are salaried, so their per-collection rate
            # is 0. Skip silently rather than writing noise into the ledger.
            return {"success": True, "skipped": True, "message": "Zero-value entry skipped"}

        if not supabase:
            return {"success": True, "simulated": True, "amount": amount}

        WalletService.ensure_wallet(provider_user_id)

        # Idempotent guard for settlement debits (protect against retried confirm-transfer
        # on both task21 DBs with settlement_id and pre-task21 DBs using [settlement:<id>] tag).
        if settlement_id and direction == "debit" and reason == "settlement":
            settlement_tag = f"[settlement:{settlement_id}]"
            try:
                existing_rows = _rows(
                    supabase.table("wallet_transactions")
                    .select("id, amount, settlement_id, notes")
                    .eq("provider_user_id", provider_user_id)
                    .eq("reason", "settlement")
                    .eq("direction", "debit")
                    .execute()
                )
            except Exception as chk_err:
                err_l = str(chk_err).lower()
                if "settlement_id" in err_l and ("pgrst204" in err_l or "42703" in err_l or "does not exist" in err_l or "could not find" in err_l):
                    try:
                        existing_rows = _rows(
                            supabase.table("wallet_transactions")
                            .select("id, amount, notes")
                            .eq("provider_user_id", provider_user_id)
                            .eq("reason", "settlement")
                            .eq("direction", "debit")
                            .execute()
                        )
                    except Exception as inner_err:
                        logger.warning(f"Wallet settlement idempotency pre-check failed for {settlement_id}: {inner_err}")
                        existing_rows = []
                else:
                    logger.warning(f"Wallet settlement idempotency pre-check failed for {settlement_id}: {chk_err}")
                    existing_rows = []

            for ex in existing_rows:
                if (
                    str(ex.get("settlement_id") or "") == str(settlement_id)
                    or settlement_tag in str(ex.get("notes") or "")
                ):
                    logger.info(
                        f"Wallet debit already recorded for settlement={settlement_id}; "
                        f"treating as idempotent success"
                    )
                    return {
                        "success": True,
                        "duplicate": True,
                        "transaction_id": ex.get("id"),
                        "amount": _num(ex.get("amount")),
                        "message": "Already recorded settlement debit",
                    }

        # Idempotent guard for booking-linked service payouts (double completion safety)
        # and refund clawbacks (never double-debit on retried refund webhook/request).
        # Keyed on (booking_id, reason, direction) to match partial unique indexes
        # uq_wallet_tx_booking_service_payout / uq_wallet_tx_booking_refund_clawback (task20).
        if booking_id and (
            (direction == "credit" and reason == "service_payout")
            or (direction == "debit" and reason == "refund_clawback")
        ):
            try:
                existing_tx = _rows(
                    supabase.table("wallet_transactions")
                    .select("id, amount, provider_user_id")
                    .eq("booking_id", booking_id)
                    .eq("reason", reason)
                    .eq("direction", direction)
                    .limit(1)
                    .execute()
                )
                if existing_tx:
                    logger.info(
                        f"Wallet {direction} already recorded for booking={booking_id} "
                        f"reason={reason}; treating as idempotent success"
                    )
                    return {
                        "success": True,
                        "duplicate": True,
                        "transaction_id": existing_tx[0].get("id"),
                        "amount": _num(existing_tx[0].get("amount")),
                        "message": f"Already recorded {reason} for this booking",
                    }
            except Exception as chk_err:
                logger.warning(f"Wallet booking idempotency pre-check failed for {booking_id}: {chk_err}")

        # Idempotent guard for sample-linked credits (e.g. collection_payout, incentive)
        # matching the DB unique constraint on (sample_id, reason).
        if sample_id and direction == "credit":
            try:
                existing_sample_tx = _rows(
                    supabase.table("wallet_transactions")
                    .select("id, amount, provider_user_id")
                    .eq("sample_id", sample_id)
                    .eq("reason", reason)
                    .eq("direction", "credit")
                    .limit(1)
                    .execute()
                )
                if existing_sample_tx:
                    logger.info(
                        f"Wallet credit already recorded for sample={sample_id} "
                        f"reason={reason}; treating as idempotent success"
                    )
                    return {
                        "success": True,
                        "duplicate": True,
                        "transaction_id": existing_sample_tx[0].get("id"),
                        "amount": _num(existing_sample_tx[0].get("amount")),
                        "message": "Already credited for this sample",
                    }
            except Exception as chk_err:
                logger.warning(f"Wallet sample idempotency pre-check failed for {sample_id}: {chk_err}")

        tx_id = str(uuid.uuid4())
        record = {
            "id": tx_id,
            "provider_user_id": provider_user_id,
            "direction": direction,
            "amount": amount,
            "reason": reason,
            "sample_id": sample_id,
            "booking_id": booking_id,
            "notes": notes,
            "created_by": created_by,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        if settlement_id is not None:
            record["settlement_id"] = settlement_id

        try:
            supabase.table("wallet_transactions").insert(record).execute()
        except Exception as e:
            err_str = str(e)
            err_lower = err_str.lower()
            # Pre-task21 schema fallback: drop settlement_id if the column does not exist yet.
            # The deterministic [settlement:<id>] tag remains in `notes`.
            if (
                settlement_id is not None
                and "settlement_id" in err_lower
                and (
                    "pgrst204" in err_lower
                    or "42703" in err_lower
                    or "does not exist" in err_lower
                    or "could not find" in err_lower
                )
            ):
                fallback_record = {k: v for k, v in record.items() if k != "settlement_id"}
                try:
                    supabase.table("wallet_transactions").insert(fallback_record).execute()
                except Exception as fe:
                    if "23505" in str(fe) or "duplicate key" in str(fe).lower():
                        logger.info(
                            f"Wallet {direction} already recorded for settlement={settlement_id}; "
                            f"treating as success"
                        )
                        return {
                            "success": True,
                            "duplicate": True,
                            "message": "Already recorded settlement debit",
                        }
                    logger.error(f"Wallet {direction} failed for {provider_user_id}: {fe}")
                    return {"success": False, "message": str(fe)}
            # 23505 = unique_violation on (sample_id, reason), (booking_id, reason), or (settlement_id).
            elif "23505" in err_str or "duplicate key" in err_lower:
                logger.info(
                    f"Wallet {direction} already recorded for sample={sample_id} booking={booking_id} "
                    f"settlement={settlement_id} reason={reason}; treating as success"
                )
                msg = (
                    "Already recorded settlement debit"
                    if settlement_id and reason == "settlement"
                    else ("Already credited for this booking" if booking_id else "Already credited for this sample")
                )
                return {
                    "success": True,
                    "duplicate": True,
                    "message": msg,
                }
            else:
                logger.error(f"Wallet {direction} failed for {provider_user_id}: {e}")
                return {"success": False, "message": err_str}

        balance = WalletService.recompute_balance(provider_user_id)

        # Record the resulting balance on the row for statement rendering.
        try:
            supabase.table("wallet_transactions").update(
                {"balance_after": balance}
            ).eq("id", tx_id).execute()
        except Exception:
            pass

        return {
            "success": True,
            "transaction_id": tx_id,
            "amount": amount,
            "direction": direction,
            "balance": balance,
        }

    # ── Projection ────────────────────────────────────────────────────────

    @staticmethod
    def recompute_balance(provider_user_id: str) -> float:
        """
        Recompute the cached balance from the ledger and persist it.

        Deriving rather than incrementing means a partially-failed write can
        never leave the wallet permanently wrong: the next entry self-heals it.
        """
        if not supabase:
            return 0.0

        try:
            rows = _rows(
                supabase.table("wallet_transactions")
                .select("direction, amount")
                .eq("provider_user_id", provider_user_id)
                .execute()
            )
        except Exception as e:
            logger.error(f"recompute_balance read failed for {provider_user_id}: {e}")
            return 0.0

        earned = sum(_num(r.get("amount")) for r in rows if r.get("direction") == "credit")
        paid = sum(_num(r.get("amount")) for r in rows if r.get("direction") == "debit")
        balance = round(earned - paid, 2)

        try:
            supabase.table("provider_wallets").update({
                "balance": balance,
                "lifetime_earned": round(earned, 2),
                "lifetime_paid": round(paid, 2),
            }).eq("provider_user_id", provider_user_id).execute()
        except Exception as e:
            logger.error(f"recompute_balance write failed for {provider_user_id}: {e}")

        return balance

    # ── Reads ─────────────────────────────────────────────────────────────

    @staticmethod
    def _compute_pending_bank_verification(provider_user_id: str, fee_pct: float) -> float:
        """Sum expected provider share for completed sessions paid via unverified UPI QR UTR.

        Clearly excluded from withdrawable `balance` / `available_to_settle` until
        Accounts Staff verifies the UTR and moves the payment to `captured`.
        """
        if not supabase:
            return 0.0
        from app.services.wallet_accrual import (
            TERMINAL_EXCLUDED_SIBLINGS,
            is_cash_payment,
            is_test_or_waived_payment,
        )

        try:
            pending_payments = _fetch_all_rows(
                supabase.table("payments")
                .select("*")
                .eq("provider_id", provider_user_id)
                .eq("status", "verification_pending")
            )
        except Exception as exc:
            if _is_missing_table_or_col_error(exc):
                return 0.0
            raise WalletLedgerError(f"Could not read pending bank verifications: {exc}") from exc

        total = 0.0
        for p in pending_payments:
            if is_test_or_waived_payment(p) or is_cash_payment(p):
                continue
            bid = p.get("booking_id")
            if not bid:
                continue
            try:
                b_rows = _rows(
                    supabase.table("bookings")
                    .select("id, status, series_id, service_type, final_amount, total_price")
                    .eq("id", bid)
                    .limit(1)
                    .execute()
                )
            except Exception as exc:
                raise WalletLedgerError(f"Could not read booking for pending verification: {exc}") from exc
            if not b_rows:
                continue
            primary_b = b_rows[0]
            series_id = primary_b.get("series_id")
            if series_id:
                try:
                    sibs = _rows(
                        supabase.table("bookings")
                        .select("id, status, service_type, final_amount, total_price")
                        .eq("series_id", series_id)
                        .not_.in_("status", list(TERMINAL_EXCLUDED_SIBLINGS))
                        .execute()
                    )
                except Exception as exc:
                    raise WalletLedgerError(f"Could not read series bookings for pending verification: {exc}") from exc
                active_sibs = sibs or [primary_b]
                fallback_each = round(_num(p.get("amount")) / max(1, len(active_sibs)), 2)
                for sib in active_sibs:
                    if str(sib.get("status") or "").strip().lower() != "completed":
                        continue
                    gross = round(_num(
                        sib.get("final_amount")
                        if sib.get("final_amount") is not None
                        else sib.get("total_price")
                    ), 2)
                    if gross <= 0:
                        gross = fallback_each
                    if gross > 0:
                        fee = round(gross * (fee_pct / 100.0), 2)
                        total += round(gross - fee, 2)
            else:
                b_status = str(primary_b.get("status") or "").strip().lower()
                is_done = b_status == "completed"
                if not is_done and str(primary_b.get("service_type") or "").strip().lower() == "home_collection":
                    try:
                        s_rows = _rows(
                            supabase.table("samples")
                            .select("status")
                            .eq("booking_id", bid)
                            .execute()
                        )
                        active_s = [s for s in s_rows if str(s.get("status") or "").strip().lower() != "rejected"]
                        if active_s and all(
                            str(s.get("status") or "").strip().lower() in ("report_ready", "delivered", "completed")
                            for s in active_s
                        ):
                            is_done = True
                    except Exception:
                        pass
                if not is_done:
                    continue
                gross = round(_num(
                    p.get("amount")
                    or (primary_b.get("final_amount") if primary_b.get("final_amount") is not None else primary_b.get("total_price"))
                ), 2)
                if gross > 0:
                    fee = round(gross * (fee_pct / 100.0), 2)
                    total += round(gross - fee, 2)

        return round(total, 2)

    @staticmethod
    def get_summary(provider_user_id: str, limit: int = 50) -> dict:
        """Authoritative wallet balance, honest buckets, hold status, and recent ledger entries.

        ALL totals are computed across the full ledger/tables (never truncated to `limit`).
        Raises `WalletLedgerError` on database errors so callers return HTTP 503
        instead of showing fake ₹0 during an outage.
        """
        from app.services.marketplace import PricingService

        try:
            fee_pct = round(float(PricingService.platform_fee_pct()), 2)
        except Exception:
            fee_pct = 20.0

        if not supabase:
            return {
                "balance": 0.0,
                "available_to_settle": 0.0,
                "pending_bank_verification": 0.0,
                "pending_payout_queued": 0.0,
                "lifetime_earned": 0.0,
                "lifetime_paid": 0.0,
                "pending_settlement": 0.0,
                "settled_amount": 0.0,
                "cash_commission_owed": 0.0,
                "on_hold": False,
                "hold_reason": "",
                "last_settled_at": None,
                "incentive_month": 0.0,
                "platform_fee_pct": fee_pct,
                "transactions": [],
            }

        # 1. Read (or lazily create) provider_wallets row strictly without swallowing outage errors.
        try:
            existing_w = _rows(
                supabase.table("provider_wallets")
                .select("*")
                .eq("provider_user_id", provider_user_id)
                .execute()
            )
            if existing_w:
                wallet = existing_w[0]
            else:
                wallet = {
                    "provider_user_id": provider_user_id,
                    "balance": 0.00,
                    "lifetime_earned": 0.00,
                    "lifetime_paid": 0.00,
                    "on_hold": False,
                    "hold_reason": "",
                    "last_settled_at": None,
                }
                supabase.table("provider_wallets").insert({
                    "provider_user_id": provider_user_id,
                    "balance": 0.00,
                    "lifetime_earned": 0.00,
                    "lifetime_paid": 0.00,
                }).execute()
        except Exception as exc:
            logger.error(f"get_summary wallet read failed for {provider_user_id}: {exc}")
            raise WalletLedgerError("Unable to load wallet account right now. Please retry.") from exc

        # 2. Full wallet_transactions ledger (NO limit truncation on totals!).
        try:
            all_txns = _fetch_all_rows(
                supabase.table("wallet_transactions")
                .select("*")
                .eq("provider_user_id", provider_user_id)
                .order("created_at", desc=True)
            )
        except Exception as exc:
            logger.error(f"get_summary ledger read failed for {provider_user_id}: {exc}")
            raise WalletLedgerError("Unable to load wallet transaction ledger right now. Please retry.") from exc

        now = datetime.now(timezone.utc)
        month_start_iso = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat()

        total_credits = round(sum(_num(t.get("amount")) for t in all_txns if t.get("direction") == "credit"), 2)
        total_debits = round(sum(_num(t.get("amount")) for t in all_txns if t.get("direction") == "debit"), 2)
        settlement_debits = round(
            sum(
                _num(t.get("amount"))
                for t in all_txns
                if t.get("direction") == "debit" and t.get("reason") == "settlement"
            ),
            2,
        )
        incentive_month = round(
            sum(
                _num(t.get("amount"))
                for t in all_txns
                if t.get("reason") == "incentive"
                and t.get("direction") == "credit"
                and str(t.get("created_at") or "") >= month_start_iso
            ),
            2,
        )

        # Derive authoritative balance from ledger when entries exist; fallback to cached wallet row.
        if all_txns:
            balance = round(total_credits - total_debits, 2)
            lifetime_earned = total_credits
            lifetime_paid = total_debits
        else:
            balance = round(_num(wallet.get("balance")), 2)
            lifetime_earned = round(_num(wallet.get("lifetime_earned")), 2)
            lifetime_paid = round(_num(wallet.get("lifetime_paid")), 2)

        # 3. Settlements buckets (queued vs completed bank transfers).
        pending_payout_queued = 0.0
        completed_settlements = 0.0
        try:
            settlements = _fetch_all_rows(
                supabase.table("settlements")
                .select("amount, status")
                .eq("provider_id", provider_user_id)
            )
            for s in settlements:
                st = str(s.get("status") or "").strip().lower()
                amt = _num(s.get("amount"))
                if st in ("pending", "pending_payout", "processing"):
                    pending_payout_queued += amt
                elif st == "completed":
                    completed_settlements += amt
            pending_payout_queued = round(pending_payout_queued, 2)
            completed_settlements = round(completed_settlements, 2)
        except Exception as exc:
            if not _is_missing_table_or_col_error(exc):
                logger.error(f"get_summary settlements read failed for {provider_user_id}: {exc}")
                raise WalletLedgerError("Unable to load settlement status right now. Please retry.") from exc

        # 4. Pending bank verification (completed sessions paid via unverified UPI QR UTR).
        pending_bank_verification = WalletService._compute_pending_bank_verification(
            provider_user_id, fee_pct
        )

        # 5. Cash commission owed by provider to CallMedex (`provider_commission_receivables`).
        cash_commission_owed = 0.0
        try:
            recv_rows = _fetch_all_rows(
                supabase.table("provider_commission_receivables")
                .select("commission_amount, status")
                .eq("provider_user_id", provider_user_id)
                .eq("status", "pending")
            )
            cash_commission_owed = round(
                sum(_num(r.get("commission_amount")) for r in recv_rows),
                2,
            )
        except Exception as exc:
            if not _is_missing_table_or_col_error(exc):
                logger.error(f"get_summary receivables read failed for {provider_user_id}: {exc}")
                raise WalletLedgerError("Unable to load commission receivables right now. Please retry.") from exc

        safe_limit = max(1, min(int(limit or 50), 200))
        transactions = [
            {
                "id": t.get("id"),
                "reason": t.get("reason"),
                "direction": t.get("direction"),
                "amount": round(_num(t.get("amount")), 2),
                "booking_id": t.get("booking_id"),
                "sample_id": t.get("sample_id"),
                "settlement_id": t.get("settlement_id"),
                "notes": t.get("notes") or "",
                "created_at": t.get("created_at"),
                "balance_after": t.get("balance_after"),
            }
            for t in all_txns[:safe_limit]
        ]

        settled_amount = max(completed_settlements, settlement_debits)
        available_to_settle = round(max(0.0, balance), 2)

        return {
            "balance": balance,
            "available_to_settle": available_to_settle,
            "pending_bank_verification": pending_bank_verification,
            "pending_payout_queued": pending_payout_queued,
            "lifetime_earned": lifetime_earned,
            "lifetime_paid": lifetime_paid,
            "pending_settlement": available_to_settle,
            "settled_amount": round(settled_amount, 2),
            "cash_commission_owed": cash_commission_owed,
            "on_hold": bool(wallet.get("on_hold")),
            "hold_reason": wallet.get("hold_reason") or "",
            "last_settled_at": wallet.get("last_settled_at"),
            "incentive_month": incentive_month,
            "platform_fee_pct": fee_pct,
            "transactions": transactions,
        }

    @staticmethod
    def set_hold(provider_user_id: str, on_hold: bool, reason: str = "") -> dict:
        """
        Place or lift a payment hold.

        The phlebotomist MOUs make payment conditional on the 05:15 selfie and
        on clean collection records, so earnings still accrue to the ledger while
        the payout is withheld. Holding blocks settlement, not accrual.
        """
        if not supabase:
            return {"success": True, "simulated": True}

        WalletService.ensure_wallet(provider_user_id)
        try:
            supabase.table("provider_wallets").update({
                "on_hold": on_hold,
                "hold_reason": reason if on_hold else "",
            }).eq("provider_user_id", provider_user_id).execute()
            return {"success": True, "on_hold": on_hold, "reason": reason}
        except Exception as e:
            logger.error(f"set_hold failed for {provider_user_id}: {e}")
            return {"success": False, "message": str(e)}
