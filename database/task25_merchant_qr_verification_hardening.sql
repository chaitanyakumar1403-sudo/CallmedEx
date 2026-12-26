-- ============================================================================
-- Migration: task25_merchant_qr_verification_hardening.sql
-- Description: Harden CallMedex's two-step Merchant UPI QR payment verification
--              workflow (Additive, Idempotent, Non-Destructive)
--
-- Prerequisites:
--   - database/task19_physiotherapist_end_to_end.sql applied.
--   - database/task20_physio_hardening_constraints.sql applied.
--   - database/task21_settlement_wallet_idempotency.sql applied.
--   - database/task22_merchant_qr_and_unified_wallet.sql applied.
--   - database/task23_accounts_role_and_payout_details.sql applied.
--   - database/task24_samples_pc_report_columns.sql applied.
--
-- Covers:
--   1. Additive verification audit, attempt tracking, cancellation flag, and
--      SLA reminder dedupe columns on public.payments:
--        - bank_statement_checked  BOOLEAN NOT NULL DEFAULT false
--        - bank_credit_date        DATE
--        - bank_statement_ref      TEXT
--        - rejection_code          TEXT
--        - attempt_number          INTEGER NOT NULL DEFAULT 1
--        - cancelled_while_pending BOOLEAN NOT NULL DEFAULT false
--        - sla_warning_sent_at     TIMESTAMPTZ
--        - sla_breached_sent_at    TIMESTAMPTZ
--   2. Safe CHECK constraints on payments.rejection_code and attempt_number.
--   3. FIFO SLA index & booking/gateway/status lookup index on public.payments.
--   4. Confirm partial unique index uq_payments_utr_number matches Python check
--      (status NOT IN ('failed', 'rejected')).
--   5. Safely widen public.bookings payment_status CHECK (if present) to add
--      'refund_pending' for late bank verification on cancelled bookings.
--   6. Record migration in public.schema_migrations + reload PostgREST cache.
--
-- Security Note (AGENTS.md #2):
--   Backend uses SUPABASE_SERVICE_KEY (BYPASSRLS). Do NOT rely on RLS alone;
--   all Python endpoints enforce explicit patient_id / provider_id / role checks.
--   No merchant VPA or legal beneficiary name is ever hardcoded in migrations.
-- ============================================================================

BEGIN;

-- Ensure shared updated_at trigger helper exists (hardened: Supabase Linter 0011)
CREATE OR REPLACE FUNCTION public.set_updated_at()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = ''
AS $$
BEGIN
    NEW.updated_at := pg_catalog.now();
    RETURN NEW;
END;
$$;

REVOKE EXECUTE ON FUNCTION public.set_updated_at() FROM PUBLIC, anon, authenticated;

-- ─── 1–4. public.payments verification hardening columns & indexes ──────────

DO $$
DECLARE
    v_con RECORD;
    v_dups INT := 0;
BEGIN
    IF to_regclass('public.payments') IS NULL THEN
        RAISE NOTICE 'task25: Table public.payments not found; skipped.';
        RETURN;
    END IF;

    ALTER TABLE public.payments
        ADD COLUMN IF NOT EXISTS bank_statement_checked  BOOLEAN NOT NULL DEFAULT false,
        ADD COLUMN IF NOT EXISTS bank_credit_date        DATE,
        ADD COLUMN IF NOT EXISTS bank_statement_ref      TEXT,
        ADD COLUMN IF NOT EXISTS rejection_code          TEXT,
        ADD COLUMN IF NOT EXISTS attempt_number          INTEGER NOT NULL DEFAULT 1,
        ADD COLUMN IF NOT EXISTS cancelled_while_pending BOOLEAN NOT NULL DEFAULT false,
        ADD COLUMN IF NOT EXISTS sla_warning_sent_at     TIMESTAMPTZ,
        ADD COLUMN IF NOT EXISTS sla_breached_sent_at    TIMESTAMPTZ;

    -- Keep existing CHECK constraints idempotent and safe
    FOR v_con IN
        SELECT c.conname
        FROM pg_constraint c
        JOIN pg_attribute a
          ON a.attrelid = c.conrelid
         AND a.attnum = ANY(c.conkey)
        WHERE c.conrelid = 'public.payments'::regclass
          AND c.contype = 'c'
          AND a.attname = 'rejection_code'
          AND array_length(c.conkey, 1) = 1
    LOOP
        EXECUTE format('ALTER TABLE public.payments DROP CONSTRAINT IF EXISTS %I', v_con.conname);
    END LOOP;

    ALTER TABLE public.payments
        ADD CONSTRAINT payments_rejection_code_check
        CHECK (rejection_code IS NULL OR rejection_code IN (
            'utr_not_found',
            'amount_mismatch',
            'wrong_beneficiary',
            'duplicate_or_tampered_proof',
            'payment_reversed',
            'cancelled_no_funds',
            'other'
        ));

    FOR v_con IN
        SELECT c.conname
        FROM pg_constraint c
        JOIN pg_attribute a
          ON a.attrelid = c.conrelid
         AND a.attnum = ANY(c.conkey)
        WHERE c.conrelid = 'public.payments'::regclass
          AND c.contype = 'c'
          AND a.attname = 'attempt_number'
          AND array_length(c.conkey, 1) = 1
    LOOP
        EXECUTE format('ALTER TABLE public.payments DROP CONSTRAINT IF EXISTS %I', v_con.conname);
    END LOOP;

    ALTER TABLE public.payments
        ADD CONSTRAINT payments_attempt_number_check
        CHECK (attempt_number >= 1 AND attempt_number <= 100);

    -- FIFO SLA scan index for Celery Beat escalation & Accounts queue sorting
    CREATE INDEX IF NOT EXISTS idx_payments_qr_sla_pending
        ON public.payments (submitted_at ASC)
        WHERE gateway = 'merchant_upi_qr' AND status = 'verification_pending';

    -- Fast per-booking attempt counting & status checks
    CREATE INDEX IF NOT EXISTS idx_payments_booking_gateway_status
        ON public.payments (booking_id, gateway, status);

    -- Ensure active UTR uniqueness index exists (matches Python _find_active_utr_conflict)
    SELECT COUNT(*) INTO v_dups
    FROM (
        SELECT LOWER(TRIM(utr_number)) AS norm_utr
        FROM public.payments
        WHERE utr_number IS NOT NULL
          AND TRIM(utr_number) <> ''
          AND status NOT IN ('failed', 'rejected')
        GROUP BY LOWER(TRIM(utr_number))
        HAVING COUNT(*) > 1
    ) d;

    IF v_dups = 0 THEN
        CREATE UNIQUE INDEX IF NOT EXISTS uq_payments_utr_number
            ON public.payments (LOWER(TRIM(utr_number)))
            WHERE utr_number IS NOT NULL
              AND TRIM(utr_number) <> ''
              AND status NOT IN ('failed', 'rejected');
    ELSE
        RAISE WARNING 'task25: Found % duplicate active UTR group(s) in payments; skipped uq_payments_utr_number.', v_dups;
    END IF;

    RAISE NOTICE 'task25: Hardened public.payments for two-step Merchant UPI QR verification.';
END $$;

-- ─── 5. Widen public.bookings.payment_status CHECK to include refund_pending ─

DO $$
DECLARE
    v_con RECORD;
    v_expr TEXT;
    v_vals TEXT;
    v_new_vals TEXT;
BEGIN
    IF to_regclass('public.bookings') IS NULL THEN
        RAISE NOTICE 'task25: Table public.bookings not found; skipped.';
        RETURN;
    END IF;

    FOR v_con IN
        SELECT c.conname, pg_get_constraintdef(c.oid) AS condef
        FROM pg_constraint c
        JOIN pg_attribute a
          ON a.attrelid = c.conrelid
         AND a.attnum = ANY(c.conkey)
        WHERE c.conrelid = 'public.bookings'::regclass
          AND c.contype = 'c'
          AND a.attname = 'payment_status'
          AND array_length(c.conkey, 1) = 1
    LOOP
        v_expr := v_con.condef;
        IF v_expr NOT ILIKE '%refund_pending%' THEN
            EXECUTE format('ALTER TABLE public.bookings DROP CONSTRAINT IF EXISTS %I', v_con.conname);
            v_vals := NULL;
            IF v_expr ~ 'ARRAY\[(.*)\]' THEN
                v_vals := substring(v_expr from 'ARRAY\[(.*)\]');
            END IF;
            IF v_vals IS NOT NULL THEN
                v_new_vals := v_vals || ', ''refund_pending''::text';
                EXECUTE format(
                    'ALTER TABLE public.bookings ADD CONSTRAINT bookings_payment_status_check CHECK (payment_status IS NULL OR payment_status = ANY (ARRAY[%s]))',
                    v_new_vals
                );
            ELSE
                ALTER TABLE public.bookings
                    ADD CONSTRAINT bookings_payment_status_check
                    CHECK (payment_status IS NULL OR payment_status IN (
                        'pending',
                        'paid',
                        'captured',
                        'failed',
                        'refunded',
                        'refund_pending',
                        'waived',
                        'test_bypass',
                        'pay_on_visit',
                        'cash_pending',
                        'cash_collected',
                        'qr_submitted_unverified',
                        'payment_rejected'
                    ));
            END IF;
            RAISE NOTICE 'task25: Widened bookings payment_status CHECK to include refund_pending.';
        END IF;
    END LOOP;
END $$;

-- ─── 6. Record Migration Ledger Entry ───────────────────────────────────────

DO $$
BEGIN
    IF to_regclass('public.schema_migrations') IS NOT NULL THEN
        INSERT INTO public.schema_migrations (filename, applied_by, notes)
        VALUES (
            'task25_merchant_qr_verification_hardening.sql',
            current_user,
            'Added bank-statement verification audit columns, structured rejection_code, attempt_number, cancelled_while_pending, SLA dedupe timestamps, FIFO SLA index, and bookings.payment_status refund_pending.'
        )
        ON CONFLICT (filename) DO NOTHING;
    END IF;
END $$;

COMMIT;

NOTIFY pgrst, 'reload schema';
