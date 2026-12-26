-- ============================================================================
-- Migration: task23_accounts_role_and_payout_details.sql
-- Description: Phase D — Dedicated 'accounts' (Finance / Settlement Staff) Role
--              and Provider Payout Accounts Table (Deny-All RLS)
--              (Additive, Idempotent, Non-Destructive)
--
-- Prerequisites:
--   - database/task19_physiotherapist_end_to_end.sql applied.
--   - database/task20_physio_hardening_constraints.sql applied.
--   - database/task21_settlement_wallet_idempotency.sql applied.
--   - database/task22_merchant_qr_and_unified_wallet.sql applied.
--
-- Covers:
--   1. Widen public.users.users_role_check to add 'accounts' while preserving
--      EVERY existing platform role.
--   2. Create public.provider_payout_accounts (deny-all RLS; backend-only via
--      SUPABASE_SERVICE_KEY; stores masked account numbers + Fernet-encrypted
--      ciphertext when PAYOUT_ENCRYPTION_KEY is configured).
--   3. Add updated_at trigger using public.set_updated_at().
--   4. Record migration in public.schema_migrations + reload PostgREST schema.
--
-- Security Note (AGENTS.md #2):
--   Backend uses SUPABASE_SERVICE_KEY (BYPASSRLS). Do NOT rely on RLS alone;
--   all Python endpoints enforce explicit provider_user_id / role filtering.
--   NEVER expose raw account_number_enc or decrypt without audit logging.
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

-- ─── 1. Widen public.users users_role_check to include 'accounts' ───────────

DO $$
DECLARE
    v_con RECORD;
BEGIN
    IF to_regclass('public.users') IS NULL THEN
        RAISE NOTICE 'task23: Table public.users not found; skipped.';
        RETURN;
    END IF;

    -- Drop any single-column CHECK constraint on users.role (named or inline)
    FOR v_con IN
        SELECT c.conname
        FROM pg_constraint c
        JOIN pg_attribute a
          ON a.attrelid = c.conrelid
         AND a.attnum = ANY(c.conkey)
        WHERE c.conrelid = 'public.users'::regclass
          AND c.contype = 'c'
          AND a.attname = 'role'
          AND array_length(c.conkey, 1) = 1
    LOOP
        EXECUTE format('ALTER TABLE public.users DROP CONSTRAINT IF EXISTS %I', v_con.conname);
    END LOOP;

    ALTER TABLE public.users
        ADD CONSTRAINT users_role_check
        CHECK (role IN (
            'patient',
            'doctor',
            'phlebotomist',
            'organization',
            'staff',
            'pharmacy',
            'nurse',
            'ambulance',
            'admin',
            'supervisor',
            'processing_center',
            'dietitian',
            'physiotherapist',
            'dentist',
            'accounts'
        ));

    RAISE NOTICE 'task23: Widened users_role_check to include accounts.';
END $$;

-- ─── 2. public.provider_payout_accounts (deny-all RLS) ──────────────────────

CREATE TABLE IF NOT EXISTS public.provider_payout_accounts (
    provider_user_id      UUID PRIMARY KEY REFERENCES public.users(id) ON DELETE RESTRICT,
    account_holder_name   TEXT,
    bank_name             TEXT,
    account_number_masked TEXT,
    account_number_enc    TEXT,
    ifsc_code             TEXT,
    upi_vpa               TEXT,
    payout_mode           TEXT CHECK (payout_mode IN ('bank_transfer', 'upi')),
    verified              BOOLEAN NOT NULL DEFAULT false,
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Ensure columns exist if table was partially created earlier
ALTER TABLE public.provider_payout_accounts
    ADD COLUMN IF NOT EXISTS account_holder_name TEXT,
    ADD COLUMN IF NOT EXISTS bank_name TEXT,
    ADD COLUMN IF NOT EXISTS account_number_masked TEXT,
    ADD COLUMN IF NOT EXISTS account_number_enc TEXT,
    ADD COLUMN IF NOT EXISTS ifsc_code TEXT,
    ADD COLUMN IF NOT EXISTS upi_vpa TEXT,
    ADD COLUMN IF NOT EXISTS payout_mode TEXT,
    ADD COLUMN IF NOT EXISTS verified BOOLEAN NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW();

-- Ensure payout_mode CHECK exists
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint c
        JOIN pg_attribute a
          ON a.attrelid = c.conrelid
         AND a.attnum = ANY(c.conkey)
        WHERE c.conrelid = 'public.provider_payout_accounts'::regclass
          AND c.contype = 'c'
          AND a.attname = 'payout_mode'
    ) THEN
        ALTER TABLE public.provider_payout_accounts
            ADD CONSTRAINT provider_payout_accounts_payout_mode_check
            CHECK (payout_mode IS NULL OR payout_mode IN ('bank_transfer', 'upi'));
    END IF;
END $$;

DROP TRIGGER IF EXISTS trg_provider_payout_accounts_updated_at
    ON public.provider_payout_accounts;
CREATE TRIGGER trg_provider_payout_accounts_updated_at
    BEFORE UPDATE ON public.provider_payout_accounts
    FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();

-- Strict deny-all RLS: backend service role only (never readable/writable via anon/authenticated PostgREST)
ALTER TABLE public.provider_payout_accounts ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Deny all access" ON public.provider_payout_accounts;
CREATE POLICY "Deny all access" ON public.provider_payout_accounts
    FOR ALL TO public USING (false) WITH CHECK (false);

COMMENT ON TABLE public.provider_payout_accounts IS
    'Provider settlement bank/UPI payout details. Backend service-role access only (deny-all RLS). Raw bank account numbers are never stored in plaintext.';

-- ─── 3. Record Migration Ledger Entry ───────────────────────────────────────

DO $$
BEGIN
    IF to_regclass('public.schema_migrations') IS NOT NULL THEN
        INSERT INTO public.schema_migrations (filename, applied_by, notes)
        VALUES (
            'task23_accounts_role_and_payout_details.sql',
            current_user,
            'Phase D: Added dedicated accounts (Finance/Settlement Staff) role to users_role_check and deny-all RLS provider_payout_accounts table.'
        )
        ON CONFLICT (filename) DO NOTHING;
    END IF;
END $$;

COMMIT;

NOTIFY pgrst, 'reload schema';
