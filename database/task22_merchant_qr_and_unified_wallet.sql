-- ============================================================================
-- Migration: task22_merchant_qr_and_unified_wallet.sql
-- Description: Phase B — Platform-Wide Merchant UPI QR Payment Rail, UTR
--              Uniqueness Guard, Manual Refund Status, and Settlements Timestamp
--              (Additive, Idempotent, Non-Destructive)
--
-- Prerequisites:
--   - database/nextgen_phase6_payments.sql applied.
--   - database/task19_physiotherapist_end_to_end.sql applied.
--   - database/task20_physio_hardening_constraints.sql applied.
--   - database/task21_settlement_wallet_idempotency.sql applied.
--
-- Covers:
--   1. Widen public.payments status CHECK to include 'verification_pending' and
--      'rejected' (preserving all existing statuses).
--   2. Widen public.payments gateway CHECK to include 'merchant_upi_qr'.
--   3. Add additive UTR & verification columns on public.payments:
--        utr_number, payer_upi_id, payment_proof_url, submitted_at,
--        verified_by, verified_at, rejection_reason.
--   4. Partial UNIQUE index uq_payments_utr_number preventing reuse of any
--      active (non-failed, non-rejected) UTR across two bookings.
--   5. Widen public.payment_refunds gateway CHECK ('merchant_upi_qr') and
--      status CHECK ('manual_pending').
--   6. Ensure public.settlements.updated_at TIMESTAMPTZ DEFAULT NOW() and
--      trg_settlements_updated_at exist.
--   7. Safely widen any public.bookings.payment_status CHECK constraint to
--      include 'qr_submitted_unverified' and 'payment_rejected' (and any
--      payment_method CHECK to include 'merchant_upi_qr').
--   8. Provision private 'payment-proofs' Supabase Storage bucket (deny-all
--      RLS; backend service-role writes and mints short-lived signed URLs for
--      Admin/Accounts only) and public-read 'merchant-assets' bucket for static
--      merchant QR images (no patient PII).
--   9. schema_migrations ledger entry + PostgREST schema cache reload.
--
-- Security Note (AGENTS.md #2):
--   Backend uses SUPABASE_SERVICE_KEY (BYPASSRLS). Do NOT rely on RLS alone;
--   all Python endpoints enforce explicit patient_id / role filtering.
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

-- ─── 1–4. public.payments status, gateway, UTR columns & unique index ───────

DO $$
DECLARE
    v_con RECORD;
    v_dups INT := 0;
BEGIN
    IF to_regclass('public.payments') IS NULL THEN
        RAISE NOTICE 'task22: Table public.payments not found; skipped.';
        RETURN;
    END IF;

    -- 1. Drop any existing CHECK constraint on payments.status (named or inline)
    --    and recreate widened constraint preserving all existing values.
    FOR v_con IN
        SELECT c.conname
        FROM pg_constraint c
        JOIN pg_attribute a
          ON a.attrelid = c.conrelid
         AND a.attnum = ANY(c.conkey)
        WHERE c.conrelid = 'public.payments'::regclass
          AND c.contype = 'c'
          AND a.attname = 'status'
          AND array_length(c.conkey, 1) = 1
    LOOP
        EXECUTE format('ALTER TABLE public.payments DROP CONSTRAINT IF EXISTS %I', v_con.conname);
    END LOOP;

    ALTER TABLE public.payments
        ADD CONSTRAINT payments_status_check
        CHECK (status IN (
            'created',
            'authorized',
            'captured',
            'settled',
            'refunded',
            'failed',
            'verification_pending',
            'rejected'
        ));

    -- 2. Widen payments_gateway_check to include 'merchant_upi_qr'
    FOR v_con IN
        SELECT c.conname
        FROM pg_constraint c
        JOIN pg_attribute a
          ON a.attrelid = c.conrelid
         AND a.attnum = ANY(c.conkey)
        WHERE c.conrelid = 'public.payments'::regclass
          AND c.contype = 'c'
          AND a.attname = 'gateway'
          AND array_length(c.conkey, 1) = 1
    LOOP
        EXECUTE format('ALTER TABLE public.payments DROP CONSTRAINT IF EXISTS %I', v_con.conname);
    END LOOP;

    ALTER TABLE public.payments
        ADD CONSTRAINT payments_gateway_check
        CHECK (gateway IS NULL OR gateway IN (
            'razorpay',
            'cashfree',
            'phonepe',
            'test_bypass',
            'waived',
            'cash',
            'merchant_upi_qr'
        ));

    -- 3. Additive columns for static Merchant UPI QR + UTR verification
    ALTER TABLE public.payments
        ADD COLUMN IF NOT EXISTS utr_number TEXT,
        ADD COLUMN IF NOT EXISTS payer_upi_id TEXT,
        ADD COLUMN IF NOT EXISTS payment_proof_url TEXT,
        ADD COLUMN IF NOT EXISTS submitted_at TIMESTAMPTZ,
        ADD COLUMN IF NOT EXISTS verified_at TIMESTAMPTZ,
        ADD COLUMN IF NOT EXISTS rejection_reason TEXT;

    IF to_regclass('public.users') IS NOT NULL THEN
        IF NOT EXISTS (
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = 'public'
              AND table_name = 'payments'
              AND column_name = 'verified_by'
        ) THEN
            ALTER TABLE public.payments
                ADD COLUMN verified_by UUID REFERENCES public.users(id) ON DELETE SET NULL;
        END IF;
    ELSE
        ALTER TABLE public.payments
            ADD COLUMN IF NOT EXISTS verified_by UUID;
    END IF;

    -- 4. Partial UNIQUE index preventing one active UTR from being reused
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
        RAISE NOTICE 'task22: Ensured uq_payments_utr_number.';
    ELSE
        RAISE WARNING 'task22: Found % duplicate active UTR group(s) in payments; skipped unique index.', v_dups;
    END IF;

    CREATE INDEX IF NOT EXISTS idx_payments_verification_queue
        ON public.payments (submitted_at DESC)
        WHERE status = 'verification_pending';

    RAISE NOTICE 'task22: Updated public.payments constraints and UTR columns.';
END $$;

-- ─── 5. public.payment_refunds gateway & status CHECKs ──────────────────────

DO $$
DECLARE
    v_con RECORD;
BEGIN
    IF to_regclass('public.payment_refunds') IS NULL THEN
        RAISE NOTICE 'task22: Table public.payment_refunds not found; skipped.';
        RETURN;
    END IF;

    FOR v_con IN
        SELECT c.conname
        FROM pg_constraint c
        JOIN pg_attribute a
          ON a.attrelid = c.conrelid
         AND a.attnum = ANY(c.conkey)
        WHERE c.conrelid = 'public.payment_refunds'::regclass
          AND c.contype = 'c'
          AND a.attname = 'gateway'
          AND array_length(c.conkey, 1) = 1
    LOOP
        EXECUTE format('ALTER TABLE public.payment_refunds DROP CONSTRAINT IF EXISTS %I', v_con.conname);
    END LOOP;

    ALTER TABLE public.payment_refunds
        ADD CONSTRAINT payment_refunds_gateway_check
        CHECK (gateway IN (
            'razorpay',
            'cashfree',
            'phonepe',
            'test_bypass',
            'waived',
            'cash',
            'merchant_upi_qr'
        ));

    FOR v_con IN
        SELECT c.conname
        FROM pg_constraint c
        JOIN pg_attribute a
          ON a.attrelid = c.conrelid
         AND a.attnum = ANY(c.conkey)
        WHERE c.conrelid = 'public.payment_refunds'::regclass
          AND c.contype = 'c'
          AND a.attname = 'status'
          AND array_length(c.conkey, 1) = 1
    LOOP
        EXECUTE format('ALTER TABLE public.payment_refunds DROP CONSTRAINT IF EXISTS %I', v_con.conname);
    END LOOP;

    ALTER TABLE public.payment_refunds
        ADD CONSTRAINT payment_refunds_status_check
        CHECK (status IN (
            'initiated',
            'processing',
            'completed',
            'failed',
            'manual_pending'
        ));

    RAISE NOTICE 'task22: Widened public.payment_refunds gateway & status CHECKs.';
END $$;

-- ─── 6. public.settlements updated_at column & trigger ──────────────────────

DO $$
BEGIN
    IF to_regclass('public.settlements') IS NULL THEN
        RAISE NOTICE 'task22: Table public.settlements not found; skipped.';
        RETURN;
    END IF;

    ALTER TABLE public.settlements
        ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ DEFAULT NOW();

    DROP TRIGGER IF EXISTS trg_settlements_updated_at ON public.settlements;
    CREATE TRIGGER trg_settlements_updated_at
        BEFORE UPDATE ON public.settlements
        FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();

    RAISE NOTICE 'task22: Ensured public.settlements.updated_at and trg_settlements_updated_at.';
END $$;

-- ─── 7. public.bookings payment_status & payment_method CHECKs (if present) ─

DO $$
DECLARE
    v_con RECORD;
    v_expr TEXT;
    v_vals TEXT;
    v_new_vals TEXT;
BEGIN
    IF to_regclass('public.bookings') IS NULL THEN
        RAISE NOTICE 'task22: Table public.bookings not found; skipped.';
        RETURN;
    END IF;

    -- Widen payment_status CHECK safely without dropping any existing values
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
        IF v_expr NOT ILIKE '%qr_submitted_unverified%' OR v_expr NOT ILIKE '%payment_rejected%' THEN
            EXECUTE format('ALTER TABLE public.bookings DROP CONSTRAINT IF EXISTS %I', v_con.conname);
            v_vals := NULL;
            IF v_expr ~ 'ARRAY\[(.*)\]' THEN
                v_vals := substring(v_expr from 'ARRAY\[(.*)\]');
            END IF;
            IF v_vals IS NOT NULL THEN
                v_new_vals := v_vals;
                IF v_new_vals NOT ILIKE '%qr_submitted_unverified%' THEN
                    v_new_vals := v_new_vals || ', ''qr_submitted_unverified''::text';
                END IF;
                IF v_new_vals NOT ILIKE '%payment_rejected%' THEN
                    v_new_vals := v_new_vals || ', ''payment_rejected''::text';
                END IF;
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
                        'waived',
                        'test_bypass',
                        'pay_on_visit',
                        'cash_pending',
                        'cash_collected',
                        'qr_submitted_unverified',
                        'payment_rejected'
                    ));
            END IF;
            RAISE NOTICE 'task22: Widened bookings payment_status CHECK.';
        END IF;
    END LOOP;

    -- Widen payment_method CHECK safely if one exists
    FOR v_con IN
        SELECT c.conname, pg_get_constraintdef(c.oid) AS condef
        FROM pg_constraint c
        JOIN pg_attribute a
          ON a.attrelid = c.conrelid
         AND a.attnum = ANY(c.conkey)
        WHERE c.conrelid = 'public.bookings'::regclass
          AND c.contype = 'c'
          AND a.attname = 'payment_method'
          AND array_length(c.conkey, 1) = 1
    LOOP
        v_expr := v_con.condef;
        IF v_expr NOT ILIKE '%merchant_upi_qr%' THEN
            EXECUTE format('ALTER TABLE public.bookings DROP CONSTRAINT IF EXISTS %I', v_con.conname);
            v_vals := NULL;
            IF v_expr ~ 'ARRAY\[(.*)\]' THEN
                v_vals := substring(v_expr from 'ARRAY\[(.*)\]');
            END IF;
            IF v_vals IS NOT NULL THEN
                v_new_vals := v_vals || ', ''merchant_upi_qr''::text';
                EXECUTE format(
                    'ALTER TABLE public.bookings ADD CONSTRAINT bookings_payment_method_check CHECK (payment_method IS NULL OR payment_method = ANY (ARRAY[%s]))',
                    v_new_vals
                );
            ELSE
                ALTER TABLE public.bookings
                    ADD CONSTRAINT bookings_payment_method_check
                    CHECK (payment_method IS NULL OR payment_method IN (
                        'online',
                        'razorpay',
                        'cashfree',
                        'phonepe',
                        'cash',
                        'cash_on_visit',
                        'test_bypass',
                        'waived',
                        'merchant_upi_qr'
                    ));
            END IF;
            RAISE NOTICE 'task22: Widened bookings payment_method CHECK.';
        END IF;
    END LOOP;
END $$;

-- ─── 8. Supabase Storage buckets (private proofs + public merchant QR) ─────

DO $$
BEGIN
    IF to_regclass('storage.buckets') IS NOT NULL THEN
        INSERT INTO storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
        VALUES (
            'payment-proofs',
            'payment-proofs',
            false,
            5242880,
            ARRAY['image/jpeg', 'image/png', 'image/webp', 'application/pdf']
        )
        ON CONFLICT (id) DO UPDATE SET
            public = false,
            file_size_limit = EXCLUDED.file_size_limit,
            allowed_mime_types = EXCLUDED.allowed_mime_types;

        INSERT INTO storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
        VALUES (
            'merchant-assets',
            'merchant-assets',
            true,
            5242880,
            ARRAY['image/jpeg', 'image/png', 'image/webp']
        )
        ON CONFLICT (id) DO NOTHING;

        RAISE NOTICE 'task22: Ensured storage buckets payment-proofs (private) and merchant-assets (public).';
    ELSE
        RAISE NOTICE 'task22: storage.buckets not present; skipping bucket provisioning.';
    END IF;
EXCEPTION WHEN OTHERS THEN
    RAISE NOTICE 'task22: Skipped storage bucket provisioning (%).', SQLERRM;
END $$;

-- Deny direct client access to private payment-proofs objects (service role only).
-- AS RESTRICTIVE ensures anon/authenticated cannot access payment-proofs even
-- if another permissive storage.objects policy exists, without granting access
-- to any other bucket.
DO $$
BEGIN
    IF to_regclass('storage.objects') IS NOT NULL THEN
        DROP POLICY IF EXISTS "Deny direct payment-proofs access" ON storage.objects;
        CREATE POLICY "Deny direct payment-proofs access" ON storage.objects
            AS RESTRICTIVE
            FOR ALL TO anon, authenticated
            USING (bucket_id <> 'payment-proofs')
            WITH CHECK (bucket_id <> 'payment-proofs');
    END IF;
EXCEPTION WHEN OTHERS THEN
    RAISE NOTICE 'task22: Skipped storage.objects policy (%).', SQLERRM;
END $$;

-- ─── 9. Record Migration Ledger Entry ───────────────────────────────────────

DO $$
BEGIN
    IF to_regclass('public.schema_migrations') IS NOT NULL THEN
        INSERT INTO public.schema_migrations (filename, applied_by, notes)
        VALUES (
            'task22_merchant_qr_and_unified_wallet.sql',
            current_user,
            'Phase B: Merchant UPI QR payment rail, payments UTR columns & partial unique index, payment_refunds manual_pending status, settlements.updated_at trigger, bookings payment_status widening, and private payment-proofs bucket.'
        )
        ON CONFLICT (filename) DO NOTHING;
    END IF;
END $$;

COMMIT;

NOTIFY pgrst, 'reload schema';
