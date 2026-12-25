-- ============================================================================
-- Migration: task20_physio_hardening_constraints.sql
-- Description: Phase 7 Production-Level Hardening & Financial/Safety Closure
--              (Additive, Idempotent, Non-Destructive)
--
-- Prerequisites:
--   - database/task19_physiotherapist_end_to_end.sql applied first.
--   - Keep task19_physiotherapist_end_to_end.sql intact.
--
-- Covers:
--   1. Partial unique indexes on wallet_transactions:
--        - uq_wallet_tx_booking_service_payout (prevent concurrent double payout)
--        - uq_wallet_tx_booking_refund_clawback (prevent duplicate refund clawback)
--      + widen wallet_transactions_reason_check to include 'refund_clawback'
--   2. Widen settlements_status_check to include 'pending_payout'
--   3. Partial unique indexes on payment_refunds:
--        - uq_payment_refunds_active_payment_booking
--        - uq_payment_refunds_gateway_refund_id
--   4. Tighten provider_directory view (all 6 branches, security_invoker = on,
--      district as final column) mirroring is_test_persona():
--        - excludes owner_email='chaitanyakumarf11@gmail.com' when role <> 'admin'
--        - excludes @callmedex.internal (allowing @patients.callmedex.internal)
--        - preserves existing is_active and registrant_role guards
--   5. DPDP clinical & financial retention safety:
--        - ON DELETE CASCADE -> ON DELETE RESTRICT on users(id) FKs for
--          physio_assessments, physio_exercise_plans, physio_session_logs,
--          and payment_refunds
--   6. SQL CHECK constraints for ROM bounds (0..360 deg) on:
--        - physio_assessments (rom_measured_deg, rom_normal_deg)
--        - physio_session_logs (rom_deg)
--   7. public.provider_commission_receivables table (deny-all RLS) for
--      tracking 20% platform commission owed on cash_on_visit bookings
--   8. Align physio_roster.max_jobs default to 8 (matching
--      physiotherapists.max_daily_home_visits) + document per-day override
--   9. schema_migrations ledger entry + PostgREST schema cache reload
--
-- Security Note (AGENTS.md #2):
--   Backend uses SUPABASE_SERVICE_KEY (BYPASSRLS). All backend-only tables
--   enforce explicit deny-all RLS: FOR ALL TO public USING (false) WITH CHECK (false).
-- ============================================================================

BEGIN;

-- ─── 1. Wallet Ledger Constraints & Double-Payout Guards ────────────────────

DO $$
DECLARE
    r        RECORD;
    v_dups   INT := 0;
    v_cdups  INT := 0;
BEGIN
    IF to_regclass('public.wallet_transactions') IS NOT NULL THEN
        -- Widen reason CHECK to support idempotent post-settlement refund clawbacks.
        FOR r IN
            SELECT c.conname
            FROM pg_constraint c
            JOIN pg_attribute a
              ON a.attrelid = c.conrelid
             AND a.attnum = ANY(c.conkey)
            WHERE c.conrelid = 'public.wallet_transactions'::regclass
              AND c.contype = 'c'
              AND a.attname = 'reason'
        LOOP
            EXECUTE format('ALTER TABLE public.wallet_transactions DROP CONSTRAINT IF EXISTS %I', r.conname);
        END LOOP;

        ALTER TABLE public.wallet_transactions
            ADD CONSTRAINT wallet_transactions_reason_check
            CHECK (reason IN (
                'collection_payout', 'service_payout', 'incentive',
                'penalty', 'adjustment', 'settlement', 'reversal',
                'refund_clawback'
            ));

        -- Partial UNIQUE guard against concurrent double-payout credits.
        SELECT COUNT(*) INTO v_dups
        FROM (
            SELECT booking_id, reason
            FROM public.wallet_transactions
            WHERE booking_id IS NOT NULL
              AND direction = 'credit'
              AND reason = 'service_payout'
            GROUP BY booking_id, reason
            HAVING COUNT(*) > 1
        ) d;

        IF v_dups = 0 THEN
            CREATE UNIQUE INDEX IF NOT EXISTS uq_wallet_tx_booking_service_payout
                ON public.wallet_transactions (booking_id, reason)
                WHERE booking_id IS NOT NULL
                  AND direction = 'credit'
                  AND reason = 'service_payout';
            RAISE NOTICE 'task20: Ensured uq_wallet_tx_booking_service_payout.';
        ELSE
            RAISE WARNING 'task20: Found % duplicate service_payout credit group(s) in wallet_transactions; skipped unique index.', v_dups;
        END IF;

        -- Partial UNIQUE guard against duplicate refund clawback debits.
        SELECT COUNT(*) INTO v_cdups
        FROM (
            SELECT booking_id, reason
            FROM public.wallet_transactions
            WHERE booking_id IS NOT NULL
              AND direction = 'debit'
              AND reason = 'refund_clawback'
            GROUP BY booking_id, reason
            HAVING COUNT(*) > 1
        ) cd;

        IF v_cdups = 0 THEN
            CREATE UNIQUE INDEX IF NOT EXISTS uq_wallet_tx_booking_refund_clawback
                ON public.wallet_transactions (booking_id, reason)
                WHERE booking_id IS NOT NULL
                  AND direction = 'debit'
                  AND reason = 'refund_clawback';
            RAISE NOTICE 'task20: Ensured uq_wallet_tx_booking_refund_clawback.';
        ELSE
            RAISE WARNING 'task20: Found % duplicate refund_clawback debit group(s) in wallet_transactions; skipped unique index.', v_cdups;
        END IF;
    ELSE
        RAISE NOTICE 'task20: Table public.wallet_transactions not found; skipped.';
    END IF;
END $$;


-- ─── 2. Settlements Status CHECK ('pending_payout' for honest queueing) ─────

DO $$
DECLARE
    r RECORD;
BEGIN
    IF to_regclass('public.settlements') IS NOT NULL THEN
        FOR r IN
            SELECT c.conname
            FROM pg_constraint c
            JOIN pg_attribute a
              ON a.attrelid = c.conrelid
             AND a.attnum = ANY(c.conkey)
            WHERE c.conrelid = 'public.settlements'::regclass
              AND c.contype = 'c'
              AND a.attname = 'status'
        LOOP
            EXECUTE format('ALTER TABLE public.settlements DROP CONSTRAINT IF EXISTS %I', r.conname);
        END LOOP;

        ALTER TABLE public.settlements
            ADD CONSTRAINT settlements_status_check
            CHECK (status IN (
                'pending', 'pending_payout', 'processing',
                'completed', 'failed', 'reversed'
            ));
        RAISE NOTICE 'task20: Updated settlements_status_check to include pending_payout.';
    ELSE
        RAISE NOTICE 'task20: Table public.settlements not found; skipped.';
    END IF;
END $$;


-- ─── 3. Payment Refunds Partial Unique Indexes ──────────────────────────────

DO $$
DECLARE
    v_pb_dups INT := 0;
    v_gw_dups INT := 0;
BEGIN
    IF to_regclass('public.payment_refunds') IS NOT NULL THEN
        SELECT COUNT(*) INTO v_pb_dups
        FROM (
            SELECT payment_id, booking_id
            FROM public.payment_refunds
            WHERE payment_id IS NOT NULL
              AND booking_id IS NOT NULL
              AND status IN ('initiated', 'processing', 'completed')
            GROUP BY payment_id, booking_id
            HAVING COUNT(*) > 1
        ) d;

        IF v_pb_dups = 0 THEN
            CREATE UNIQUE INDEX IF NOT EXISTS uq_payment_refunds_active_payment_booking
                ON public.payment_refunds (payment_id, booking_id)
                WHERE payment_id IS NOT NULL
                  AND booking_id IS NOT NULL
                  AND status IN ('initiated', 'processing', 'completed');
            RAISE NOTICE 'task20: Ensured uq_payment_refunds_active_payment_booking.';
        ELSE
            RAISE WARNING 'task20: Found % duplicate active (payment_id, booking_id) refund group(s); skipped unique index.', v_pb_dups;
        END IF;

        SELECT COUNT(*) INTO v_gw_dups
        FROM (
            SELECT gateway_refund_id
            FROM public.payment_refunds
            WHERE gateway_refund_id IS NOT NULL
            GROUP BY gateway_refund_id
            HAVING COUNT(*) > 1
        ) g;

        IF v_gw_dups = 0 THEN
            CREATE UNIQUE INDEX IF NOT EXISTS uq_payment_refunds_gateway_refund_id
                ON public.payment_refunds (gateway_refund_id)
                WHERE gateway_refund_id IS NOT NULL;
            RAISE NOTICE 'task20: Ensured uq_payment_refunds_gateway_refund_id.';
        ELSE
            RAISE WARNING 'task20: Found % duplicate gateway_refund_id group(s) in payment_refunds; skipped unique index.', v_gw_dups;
        END IF;
    ELSE
        RAISE NOTICE 'task20: Table public.payment_refunds not found; skipped.';
    END IF;
END $$;


-- ─── 4. Tighten provider_directory View (Mirror is_test_persona()) ─────────
-- Preserves:
--   - WITH (security_invoker = on)
--   - All 6 branches: organization, doctor, pharmacy, dietitian, physiotherapist, dentist
--   - Exact column order with `district` as the final column
--   - Existing is_active and registrant_role filters
-- Adds:
--   - Excludes owner_email = 'chaitanyakumarf11@gmail.com' when role <> 'admin'
--   - Excludes @callmedex.internal (while allowing @patients.callmedex.internal)

CREATE OR REPLACE VIEW public.provider_directory WITH (security_invoker = on) AS
SELECT
    u.id AS provider_user_id,
    'organization' AS provider_type,
    o.organization_name AS display_name,
    o.organization_type AS subtype,
    u.city, u.state,
    NULL::double precision AS lat,
    NULL::double precision AS lng,
    5.0::real AS rating,
    o.verification_status,
    COALESCE(ps.is_listed, true) AS is_listed,
    COALESCE(ps.home_service_enabled, false) AS home_service_enabled,
    u.district
FROM public.organizations o
JOIN public.users u ON u.id = o.user_id
LEFT JOIN public.provider_settings ps ON ps.provider_user_id = u.id
WHERE COALESCE(NULLIF(TRIM(o.organization_name), ''), '') <> ''
  AND COALESCE(u.is_active, true) = true
  AND LOWER(COALESCE(u.registrant_role, '')) NOT IN ('master_persona', 'test_persona', 'sandbox')
  AND NOT (LOWER(COALESCE(u.owner_email, '')) = 'chaitanyakumarf11@gmail.com' AND LOWER(COALESCE(u.role, '')) <> 'admin')
  AND NOT (
      LOWER(COALESCE(u.email, '')) LIKE '%@callmedex.internal'
      AND LOWER(COALESCE(u.email, '')) NOT LIKE '%@patients.callmedex.internal'
  )
UNION ALL
SELECT
    u.id, 'doctor', u.full_name, d.specialization,
    u.city, u.state, NULL, NULL, d.rating, d.verification_status,
    COALESCE(ps.is_listed, true), COALESCE(ps.home_service_enabled, false),
    u.district
FROM public.doctors d
JOIN public.users u ON u.id = d.user_id
LEFT JOIN public.provider_settings ps ON ps.provider_user_id = u.id
WHERE COALESCE(NULLIF(TRIM(u.full_name), ''), '') <> ''
  AND COALESCE(u.is_active, true) = true
  AND LOWER(COALESCE(u.registrant_role, '')) NOT IN ('master_persona', 'test_persona', 'sandbox')
  AND NOT (LOWER(COALESCE(u.owner_email, '')) = 'chaitanyakumarf11@gmail.com' AND LOWER(COALESCE(u.role, '')) <> 'admin')
  AND NOT (
      LOWER(COALESCE(u.email, '')) LIKE '%@callmedex.internal'
      AND LOWER(COALESCE(u.email, '')) NOT LIKE '%@patients.callmedex.internal'
  )
UNION ALL
SELECT
    u.id, 'pharmacy', ph.pharmacy_name, ph.pharmacy_type,
    u.city, u.state, NULL, NULL, 5.0, ph.verification_status,
    COALESCE(ps.is_listed, true), COALESCE(ps.home_service_enabled, ph.home_delivery),
    u.district
FROM public.pharmacies ph
JOIN public.users u ON u.id = ph.user_id
LEFT JOIN public.provider_settings ps ON ps.provider_user_id = u.id
WHERE COALESCE(NULLIF(TRIM(ph.pharmacy_name), ''), '') <> ''
  AND COALESCE(u.is_active, true) = true
  AND LOWER(COALESCE(u.registrant_role, '')) NOT IN ('master_persona', 'test_persona', 'sandbox')
  AND NOT (LOWER(COALESCE(u.owner_email, '')) = 'chaitanyakumarf11@gmail.com' AND LOWER(COALESCE(u.role, '')) <> 'admin')
  AND NOT (
      LOWER(COALESCE(u.email, '')) LIKE '%@callmedex.internal'
      AND LOWER(COALESCE(u.email, '')) NOT LIKE '%@patients.callmedex.internal'
  )
UNION ALL
SELECT
    u.id, 'dietitian', u.full_name, array_to_string(dt.specializations, ', '),
    u.city, u.state, NULL, NULL, dt.rating, dt.verification_status,
    COALESCE(ps.is_listed, true), COALESCE(ps.home_service_enabled, dt.available_for_home_visit),
    u.district
FROM public.dietitians dt
JOIN public.users u ON u.id = dt.user_id
LEFT JOIN public.provider_settings ps ON ps.provider_user_id = u.id
WHERE COALESCE(NULLIF(TRIM(u.full_name), ''), '') <> ''
  AND COALESCE(u.is_active, true) = true
  AND LOWER(COALESCE(u.registrant_role, '')) NOT IN ('master_persona', 'test_persona', 'sandbox')
  AND NOT (LOWER(COALESCE(u.owner_email, '')) = 'chaitanyakumarf11@gmail.com' AND LOWER(COALESCE(u.role, '')) <> 'admin')
  AND NOT (
      LOWER(COALESCE(u.email, '')) LIKE '%@callmedex.internal'
      AND LOWER(COALESCE(u.email, '')) NOT LIKE '%@patients.callmedex.internal'
  )
UNION ALL
SELECT
    u.id, 'physiotherapist', u.full_name, array_to_string(pt.specializations, ', '),
    u.city, u.state,
    COALESCE(pt.base_lat, pt.current_lat),
    COALESCE(pt.base_lng, pt.current_lng),
    pt.rating, pt.verification_status,
    COALESCE(ps.is_listed, true), COALESCE(ps.home_service_enabled, pt.available_for_home_visit),
    u.district
FROM public.physiotherapists pt
JOIN public.users u ON u.id = pt.user_id
LEFT JOIN public.provider_settings ps ON ps.provider_user_id = u.id
WHERE COALESCE(NULLIF(TRIM(u.full_name), ''), '') <> ''
  AND COALESCE(u.is_active, true) = true
  AND LOWER(COALESCE(u.registrant_role, '')) NOT IN ('master_persona', 'test_persona', 'sandbox')
  AND NOT (LOWER(COALESCE(u.owner_email, '')) = 'chaitanyakumarf11@gmail.com' AND LOWER(COALESCE(u.role, '')) <> 'admin')
  AND NOT (
      LOWER(COALESCE(u.email, '')) LIKE '%@callmedex.internal'
      AND LOWER(COALESCE(u.email, '')) NOT LIKE '%@patients.callmedex.internal'
  )
UNION ALL
SELECT
    u.id, 'dentist', u.full_name, COALESCE(NULLIF(dnt.clinic_name, ''), array_to_string(dnt.specializations, ', ')),
    u.city, u.state, NULL, NULL, dnt.rating, dnt.verification_status,
    COALESCE(ps.is_listed, true), false,
    u.district
FROM public.dentists dnt
JOIN public.users u ON u.id = dnt.user_id
LEFT JOIN public.provider_settings ps ON ps.provider_user_id = u.id
WHERE COALESCE(NULLIF(TRIM(u.full_name), ''), '') <> ''
  AND COALESCE(u.is_active, true) = true
  AND LOWER(COALESCE(u.registrant_role, '')) NOT IN ('master_persona', 'test_persona', 'sandbox')
  AND NOT (LOWER(COALESCE(u.owner_email, '')) = 'chaitanyakumarf11@gmail.com' AND LOWER(COALESCE(u.role, '')) <> 'admin')
  AND NOT (
      LOWER(COALESCE(u.email, '')) LIKE '%@callmedex.internal'
      AND LOWER(COALESCE(u.email, '')) NOT LIKE '%@patients.callmedex.internal'
  );


-- ─── 5. DPDP Clinical & Financial Retention (ON DELETE RESTRICT) ───────────
-- Prevent silent cascading deletion of clinical rehab history or refund audit
-- rows when a user record is deleted; require explicit anonymization/archival.

DO $$
DECLARE
    spec RECORD;
    fk   RECORD;
BEGIN
    FOR spec IN
        SELECT * FROM (VALUES
            ('physio_assessments',    'patient_id',     'physio_assessments_patient_id_fkey'),
            ('physio_assessments',    'physio_user_id', 'physio_assessments_physio_user_id_fkey'),
            ('physio_exercise_plans', 'patient_id',     'physio_exercise_plans_patient_id_fkey'),
            ('physio_exercise_plans', 'physio_user_id', 'physio_exercise_plans_physio_user_id_fkey'),
            ('physio_session_logs',   'patient_id',     'physio_session_logs_patient_id_fkey'),
            ('physio_session_logs',   'physio_user_id', 'physio_session_logs_physio_user_id_fkey'),
            ('payment_refunds',       'patient_id',     'payment_refunds_patient_id_fkey')
        ) AS t(tbl, col, cname)
    LOOP
        IF to_regclass('public.' || spec.tbl) IS NULL THEN
            CONTINUE;
        END IF;

        -- Drop any existing FK on (tbl.col) -> public.users
        FOR fk IN
            SELECT c.conname
            FROM pg_constraint c
            JOIN pg_attribute a
              ON a.attrelid = c.conrelid
             AND a.attnum = c.conkey[1]
            WHERE c.conrelid = ('public.' || spec.tbl)::regclass
              AND c.contype = 'f'
              AND array_length(c.conkey, 1) = 1
              AND a.attname = spec.col
              AND c.confrelid = 'public.users'::regclass
              AND c.confdeltype <> 'r'
        LOOP
            EXECUTE format('ALTER TABLE public.%I DROP CONSTRAINT IF EXISTS %I', spec.tbl, fk.conname);
        END LOOP;

        IF NOT EXISTS (
            SELECT 1
            FROM pg_constraint c
            JOIN pg_attribute a
              ON a.attrelid = c.conrelid
             AND a.attnum = c.conkey[1]
            WHERE c.conrelid = ('public.' || spec.tbl)::regclass
              AND c.contype = 'f'
              AND array_length(c.conkey, 1) = 1
              AND a.attname = spec.col
              AND c.confrelid = 'public.users'::regclass
              AND c.confdeltype = 'r'
        ) THEN
            EXECUTE format(
                'ALTER TABLE public.%I ADD CONSTRAINT %I FOREIGN KEY (%I) REFERENCES public.users(id) ON DELETE RESTRICT',
                spec.tbl, spec.cname, spec.col
            );
            RAISE NOTICE 'task20: Set ON DELETE RESTRICT on public.%.% (%).', spec.tbl, spec.col, spec.cname;
        END IF;
    END LOOP;
END $$;


-- ─── 6. ROM Bounds CHECK Constraints (0..360 deg) ───────────────────────────

DO $$
BEGIN
    IF to_regclass('public.physio_assessments') IS NOT NULL THEN
        ALTER TABLE public.physio_assessments DROP CONSTRAINT IF EXISTS physio_assessments_rom_measured_deg_check;
        IF NOT EXISTS (
            SELECT 1 FROM public.physio_assessments
            WHERE rom_measured_deg IS NOT NULL AND (rom_measured_deg < 0 OR rom_measured_deg > 360)
        ) THEN
            ALTER TABLE public.physio_assessments
                ADD CONSTRAINT physio_assessments_rom_measured_deg_check
                CHECK (rom_measured_deg IS NULL OR (rom_measured_deg >= 0 AND rom_measured_deg <= 360));
        ELSE
            ALTER TABLE public.physio_assessments
                ADD CONSTRAINT physio_assessments_rom_measured_deg_check
                CHECK (rom_measured_deg IS NULL OR (rom_measured_deg >= 0 AND rom_measured_deg <= 360)) NOT VALID;
            RAISE WARNING 'task20: Out-of-range rom_measured_deg rows detected; constraint added NOT VALID.';
        END IF;

        ALTER TABLE public.physio_assessments DROP CONSTRAINT IF EXISTS physio_assessments_rom_normal_deg_check;
        IF NOT EXISTS (
            SELECT 1 FROM public.physio_assessments
            WHERE rom_normal_deg IS NOT NULL AND (rom_normal_deg < 0 OR rom_normal_deg > 360)
        ) THEN
            ALTER TABLE public.physio_assessments
                ADD CONSTRAINT physio_assessments_rom_normal_deg_check
                CHECK (rom_normal_deg IS NULL OR (rom_normal_deg >= 0 AND rom_normal_deg <= 360));
        ELSE
            ALTER TABLE public.physio_assessments
                ADD CONSTRAINT physio_assessments_rom_normal_deg_check
                CHECK (rom_normal_deg IS NULL OR (rom_normal_deg >= 0 AND rom_normal_deg <= 360)) NOT VALID;
            RAISE WARNING 'task20: Out-of-range rom_normal_deg rows detected; constraint added NOT VALID.';
        END IF;
    END IF;

    IF to_regclass('public.physio_session_logs') IS NOT NULL THEN
        ALTER TABLE public.physio_session_logs DROP CONSTRAINT IF EXISTS physio_session_logs_rom_deg_check;
        IF NOT EXISTS (
            SELECT 1 FROM public.physio_session_logs
            WHERE rom_deg IS NOT NULL AND (rom_deg < 0 OR rom_deg > 360)
        ) THEN
            ALTER TABLE public.physio_session_logs
                ADD CONSTRAINT physio_session_logs_rom_deg_check
                CHECK (rom_deg IS NULL OR (rom_deg >= 0 AND rom_deg <= 360));
        ELSE
            ALTER TABLE public.physio_session_logs
                ADD CONSTRAINT physio_session_logs_rom_deg_check
                CHECK (rom_deg IS NULL OR (rom_deg >= 0 AND rom_deg <= 360)) NOT VALID;
            RAISE WARNING 'task20: Out-of-range physio_session_logs.rom_deg rows detected; constraint added NOT VALID.';
        END IF;
    END IF;
END $$;


-- ─── 7. Provider Commission Receivables (cash_on_visit 20% Ledger) ──────────

CREATE TABLE IF NOT EXISTS public.provider_commission_receivables (
    id                  UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    provider_user_id    UUID NOT NULL REFERENCES public.users(id) ON DELETE RESTRICT,
    booking_id          UUID NOT NULL UNIQUE REFERENCES public.bookings(id) ON DELETE RESTRICT,
    gross_amount        NUMERIC(10,2) NOT NULL CHECK (gross_amount >= 0),
    commission_pct      NUMERIC(5,2) NOT NULL CHECK (commission_pct >= 0 AND commission_pct <= 50),
    commission_amount   NUMERIC(10,2) NOT NULL CHECK (commission_amount >= 0),
    status              TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'settled', 'waived')),
    notes               TEXT DEFAULT '',
    settled_at          TIMESTAMPTZ,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_provider_comm_recv_provider_status
    ON public.provider_commission_receivables(provider_user_id, status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_provider_comm_recv_status
    ON public.provider_commission_receivables(status);

DROP TRIGGER IF EXISTS trg_provider_commission_receivables_updated_at
    ON public.provider_commission_receivables;
CREATE TRIGGER trg_provider_commission_receivables_updated_at
    BEFORE UPDATE ON public.provider_commission_receivables
    FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();

ALTER TABLE public.provider_commission_receivables ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Deny all access" ON public.provider_commission_receivables;
CREATE POLICY "Deny all access" ON public.provider_commission_receivables
    FOR ALL TO public USING (false) WITH CHECK (false);


-- ─── 8. Align physio_roster.max_jobs Default With Profile Cap (8) ───────────

DO $$
BEGIN
    IF to_regclass('public.physio_roster') IS NOT NULL THEN
        ALTER TABLE public.physio_roster ALTER COLUMN max_jobs SET DEFAULT 8;
        COMMENT ON COLUMN public.physio_roster.max_jobs IS
            'Per-day roster cap override for physiotherapists.max_daily_home_visits (both default to 8).';
    END IF;
    IF to_regclass('public.physiotherapists') IS NOT NULL THEN
        ALTER TABLE public.physiotherapists ALTER COLUMN max_daily_home_visits SET DEFAULT 8;
        COMMENT ON COLUMN public.physiotherapists.max_daily_home_visits IS
            'Profile default daily home-visit cap (8). Can be overridden per date via physio_roster.max_jobs.';
    END IF;
END $$;


-- ─── 9. Record Migration Ledger Entry ───────────────────────────────────────

DO $$
BEGIN
    IF to_regclass('public.schema_migrations') IS NOT NULL THEN
        INSERT INTO public.schema_migrations (filename, applied_by, notes)
        VALUES (
            'task20_physio_hardening_constraints.sql',
            current_user,
            'Phase 7 Hardening: wallet double-payout/clawback unique guards, pending_payout settlement status, refund unique guards, tightened provider_directory persona guard, ON DELETE RESTRICT retention, ROM 0..360 CHECKs, provider_commission_receivables, aligned max_jobs=8 default.'
        )
        ON CONFLICT (filename) DO NOTHING;
    END IF;
END $$;

COMMIT;

NOTIFY pgrst, 'reload schema';
