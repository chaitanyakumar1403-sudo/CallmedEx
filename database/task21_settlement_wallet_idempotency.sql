-- ============================================================================
-- Migration: task21_settlement_wallet_idempotency.sql
-- Description: Phase 7.1 Settlement Wallet Debit Idempotency Guard
--              (Additive, Idempotent, Non-Destructive)
--
-- Prerequisites:
--   - database/task19_physiotherapist_end_to_end.sql applied first.
--   - database/task20_physio_hardening_constraints.sql applied second.
--   - Keep task19 and task20 intact.
--
-- Covers:
--   1. Ensure public.wallet_transactions.settlement_id UUID column exists
--      with FK to public.settlements(id) ON DELETE SET NULL.
--   2. Partial UNIQUE index uq_wallet_tx_settlement_debit on
--      public.wallet_transactions(settlement_id)
--      WHERE settlement_id IS NOT NULL AND direction = 'debit' AND reason = 'settlement'
--      so retried confirm-transfer requests can never double-debit a wallet.
--   3. schema_migrations ledger entry + PostgREST schema cache reload.
--
-- Security Note (AGENTS.md #2):
--   Backend uses SUPABASE_SERVICE_KEY (BYPASSRLS). Existing RLS policies on
--   public.wallet_transactions remain untouched.
-- ============================================================================

BEGIN;

DO $$
DECLARE
    v_dups INT := 0;
BEGIN
    IF to_regclass('public.wallet_transactions') IS NULL THEN
        RAISE NOTICE 'task21: Table public.wallet_transactions not found; skipped.';
        RETURN;
    END IF;

    -- 1. Ensure settlement_id column exists
    IF NOT EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name = 'wallet_transactions'
          AND column_name = 'settlement_id'
    ) THEN
        IF to_regclass('public.settlements') IS NOT NULL THEN
            ALTER TABLE public.wallet_transactions
                ADD COLUMN settlement_id UUID REFERENCES public.settlements(id) ON DELETE SET NULL;
        ELSE
            ALTER TABLE public.wallet_transactions
                ADD COLUMN settlement_id UUID;
        END IF;
        RAISE NOTICE 'task21: Added wallet_transactions.settlement_id column.';
    ELSE
        RAISE NOTICE 'task21: wallet_transactions.settlement_id column already present.';
    END IF;

    -- Ensure FK to public.settlements(id) ON DELETE SET NULL exists when settlements table is present
    IF to_regclass('public.settlements') IS NOT NULL AND NOT EXISTS (
        SELECT 1
        FROM pg_constraint c
        JOIN pg_attribute a
          ON a.attrelid = c.conrelid
         AND a.attnum = c.conkey[1]
        WHERE c.conrelid = 'public.wallet_transactions'::regclass
          AND c.contype = 'f'
          AND array_length(c.conkey, 1) = 1
          AND a.attname = 'settlement_id'
          AND c.confrelid = 'public.settlements'::regclass
    ) THEN
        ALTER TABLE public.wallet_transactions
            ADD CONSTRAINT wallet_transactions_settlement_id_fkey
            FOREIGN KEY (settlement_id) REFERENCES public.settlements(id) ON DELETE SET NULL;
        RAISE NOTICE 'task21: Added FK wallet_transactions.settlement_id -> public.settlements(id).';
    END IF;

    -- 2. Partial UNIQUE index preventing duplicate settlement debits per settlement_id
    SELECT COUNT(*) INTO v_dups
    FROM (
        SELECT settlement_id
        FROM public.wallet_transactions
        WHERE settlement_id IS NOT NULL
          AND direction = 'debit'
          AND reason = 'settlement'
        GROUP BY settlement_id
        HAVING COUNT(*) > 1
    ) d;

    IF v_dups = 0 THEN
        CREATE UNIQUE INDEX IF NOT EXISTS uq_wallet_tx_settlement_debit
            ON public.wallet_transactions (settlement_id)
            WHERE settlement_id IS NOT NULL
              AND direction = 'debit'
              AND reason = 'settlement';
        RAISE NOTICE 'task21: Ensured uq_wallet_tx_settlement_debit.';
    ELSE
        RAISE WARNING 'task21: Found % duplicate settlement debit group(s) in wallet_transactions; skipped unique index.', v_dups;
    END IF;
END $$;

-- ─── 3. Record Migration Ledger Entry ───────────────────────────────────────

DO $$
BEGIN
    IF to_regclass('public.schema_migrations') IS NOT NULL THEN
        INSERT INTO public.schema_migrations (filename, applied_by, notes)
        VALUES (
            'task21_settlement_wallet_idempotency.sql',
            current_user,
            'Phase 7.1 Closure: wallet_transactions.settlement_id FK and partial unique index uq_wallet_tx_settlement_debit.'
        )
        ON CONFLICT (filename) DO NOTHING;
    END IF;
END $$;

COMMIT;

NOTIFY pgrst, 'reload schema';
