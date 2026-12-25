-- ============================================================================
-- Migration: task19_physiotherapist_end_to_end.sql
-- Description: Production-grade Physiotherapist Module Database Foundation
--              (Phase 2 of 6 — Additive, Idempotent, Non-Destructive)
--
-- Prerequisites (must already exist on a fresh database):
--   1. complete_supabase_schema.sql
--   2. nextgen_phase6_payments.sql
--   3. nextgen_phase6_slots.sql
--   4. task1_processing_center_foundation.sql
--   5. phase1_sample_lifecycle.sql
--   6. mou_dietitian_physio_foundation.sql
--   7. dental_and_diagnostic_scope_foundation.sql
--   8. nurse_end_to_end_foundation.sql
--   9. provider_ratings.sql
--  10. task16_telemedicine_end_to_end.sql
--  11. task18_server_priced_bookings.sql
--  12. booking_consultation_mode.sql
--  13. task7_schema_migrations_tracking.sql (optional — guarded below)
--
-- Covers:
--   0. Hardened updated_at trigger helper + safe users/bookings constraint parity
--   1. Decouple consultations.doctor_id FK from doctors(id) -> users(id)
--      + provider_role, consultation_kind, intake/e-Rx parity columns & status CHECK
--   2. physiotherapists parity columns, unique user_id guard, updated_at trigger,
--      and tightened RLS (drops permissive USING (true) policy!)
--   3. physio_roster (14-day self-service availability & leave, deny-all RLS)
--   4. Dedicated physio clinical tables (zero allopathic drug mixing, deny-all RLS):
--        - physio_assessments
--        - physio_exercise_plans
--        - physio_session_logs
--   5. Supporting table constraints, indexes & race-proof double-booking guard:
--        - provider_quality_scores & slots provider_type CHECKs
--        - bookings parity columns + slot_seat_index + partial UNIQUE index
--        - dispatch_requests.is_direct + scheduling parity + partial index
--        - provider_ratings nullable dispatch_request_id + consultation_id + partial UNIQUEs
--        - organization_members (preserving organization_doctors 100% untouched)
--        - payments gateway/wallet columns + payment_refunds table (preserving refunds)
--   6. provider_directory view (preserves security_invoker = on, all 6 branches,
--      district as final column, and excludes inactive/test-persona users)
--   7. schema_migrations ledger entry + PostgREST schema cache reload
--
-- Security Note (AGENTS.md #2):
--   Backend uses SUPABASE_SERVICE_KEY (BYPASSRLS). Frontend has zero direct
--   Supabase client usage (verified: no @supabase/supabase-js in frontend/).
--   All new backend-only tables use explicit deny-all RLS:
--     FOR ALL TO public USING (false) WITH CHECK (false)
--   No permissive USING (true) policies are created on PII, license, or GPS tables.
--
-- Idempotent & safe to re-run on both fresh and existing production databases.
-- ============================================================================

BEGIN;

-- ─── 0. Helpers & Prerequisite Column/Constraint Parity ────────────────────

-- Hardened updated_at trigger function (SECURITY INVOKER, empty search_path
-- to satisfy Supabase Linter 0011; matches schema_sync_patch_lints.sql).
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

-- Ensure users.registrant_role and users.owner_email exist on fresh DBs
-- (used by backend/app/utils/personas.py and provider_directory below).
ALTER TABLE public.users ADD COLUMN IF NOT EXISTS registrant_role TEXT DEFAULT '';
ALTER TABLE public.users ADD COLUMN IF NOT EXISTS owner_email TEXT;

-- Ensure users_role_check preserves all roles including dentist, dietitian, physiotherapist.
ALTER TABLE public.users DROP CONSTRAINT IF EXISTS users_role_check;
ALTER TABLE public.users ADD CONSTRAINT users_role_check
    CHECK (role IN (
        'patient', 'doctor', 'phlebotomist', 'organization', 'staff', 'pharmacy',
        'nurse', 'ambulance', 'admin', 'supervisor', 'processing_center',
        'dietitian', 'physiotherapist', 'dentist'
    ));

-- Ensure bookings_service_type_check preserves all verticals including dental & physiotherapy.
ALTER TABLE public.bookings DROP CONSTRAINT IF EXISTS bookings_service_type_check;
ALTER TABLE public.bookings ADD CONSTRAINT bookings_service_type_check
    CHECK (service_type IN (
        'lab_test', 'imaging', 'health_package', 'video_consult', 'home_collection',
        'doctor_appointment', 'nurse_visit', 'ambulance', 'pharmacy_delivery',
        'physiotherapy', 'consultation', 'home_visit', 'nursing_care',
        'medicine_delivery', 'procedure', 'dental'
    ));

-- Ensure bookings_booking_kind_check preserves all existing kinds + physio_visit.
ALTER TABLE public.bookings DROP CONSTRAINT IF EXISTS bookings_booking_kind_check;
ALTER TABLE public.bookings ADD CONSTRAINT bookings_booking_kind_check
    CHECK (booking_kind IN (
        'legacy', 'home_collection', 'walk_in', 'nurse_visit', 'physio_visit'
    ));

-- Ensure bookings_status_check supports payment-gated holds ('pending_payment')
-- and sweep expiration ('expired') while preserving all existing lifecycle states.
ALTER TABLE public.bookings DROP CONSTRAINT IF EXISTS bookings_status_check;
ALTER TABLE public.bookings ADD CONSTRAINT bookings_status_check
    CHECK (status IN (
        'pending', 'pending_payment', 'pending_review',
        'slot_allotted', 'slot_accepted', 'slot_rejected',
        'searching', 'provider_notified', 'provider_accepted',
        'confirmed', 'checked_in', 'in_progress',
        'completed', 'cancelled', 'expired', 'no_show'
    ));


-- ─── 1. Decouple consultations.doctor_id FK from doctors(id) -> users(id) ──
-- P0 Video Consult Blocker: physiotherapists, dietitians, and nurses do not
-- have rows in `doctors`, so an FK to `doctors(id)` rejects their tele-rehab
-- consultations with 23503. Column name `doctor_id` is preserved so existing
-- doctor code and tests keep working untouched.

ALTER TABLE public.consultations
    ADD COLUMN IF NOT EXISTS provider_role TEXT NOT NULL DEFAULT 'doctor',
    ADD COLUMN IF NOT EXISTS consultation_kind TEXT NOT NULL DEFAULT 'medical',
    ADD COLUMN IF NOT EXISTS video_room_name TEXT DEFAULT '',
    ADD COLUMN IF NOT EXISTS chief_complaint TEXT DEFAULT '',
    ADD COLUMN IF NOT EXISTS intake_data JSONB DEFAULT '{}'::jsonb,
    ADD COLUMN IF NOT EXISTS prescription_json JSONB DEFAULT '{}'::jsonb,
    ADD COLUMN IF NOT EXISTS rx_sent_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS rx_sent_to_email TEXT DEFAULT '',
    ADD COLUMN IF NOT EXISTS ended_by UUID REFERENCES public.users(id) ON DELETE SET NULL;

-- Ensure doctor_id is nullable so ON DELETE SET NULL is valid.
ALTER TABLE public.consultations ALTER COLUMN doctor_id DROP NOT NULL;

-- Role & consultation kind CHECK constraints.
ALTER TABLE public.consultations DROP CONSTRAINT IF EXISTS consultations_provider_role_check;
ALTER TABLE public.consultations ADD CONSTRAINT consultations_provider_role_check
    CHECK (provider_role IN ('doctor', 'physiotherapist', 'dietitian', 'nurse', 'admin'));

ALTER TABLE public.consultations DROP CONSTRAINT IF EXISTS consultations_consultation_kind_check;
ALTER TABLE public.consultations ADD CONSTRAINT consultations_consultation_kind_check
    CHECK (consultation_kind IN ('medical', 'physiotherapy', 'dietetics'));

-- Status CHECK supporting full waiting/in_progress/ended/completed lifecycle.
ALTER TABLE public.consultations DROP CONSTRAINT IF EXISTS consultations_status_check;
ALTER TABLE public.consultations ADD CONSTRAINT consultations_status_check
    CHECK (status IN ('scheduled', 'waiting', 'in_progress', 'ended', 'completed', 'cancelled'));

-- Dynamically drop any FK on consultations(doctor_id) referencing doctors(id),
-- backfill legacy doctors.id values -> doctors.user_id, backfill provider_role /
-- consultation_kind for non-doctor rows, and add FK -> users(id) safely.
DO $$
DECLARE
    r               RECORD;
    v_dropped       INT := 0;
    v_backfilled    INT := 0;
    v_role_fixed    INT := 0;
    v_orphans       INT := 0;
    v_has_user_fk   BOOLEAN := false;
BEGIN
    -- 1a. Drop every single-column FK on consultations(doctor_id) pointing to doctors.
    FOR r IN
        SELECT c.conname
        FROM pg_constraint c
        JOIN pg_attribute a
          ON a.attrelid = c.conrelid
         AND a.attnum = c.conkey[1]
        WHERE c.conrelid = 'public.consultations'::regclass
          AND c.contype = 'f'
          AND array_length(c.conkey, 1) = 1
          AND a.attname = 'doctor_id'
          AND c.confrelid = 'public.doctors'::regclass
    LOOP
        EXECUTE format('ALTER TABLE public.consultations DROP CONSTRAINT IF EXISTS %I', r.conname);
        v_dropped := v_dropped + 1;
        RAISE NOTICE 'task19: Dropped legacy FK public.consultations.% (referenced public.doctors)', r.conname;
    END LOOP;

    IF v_dropped = 0 THEN
        RAISE NOTICE 'task19: No legacy FK on consultations(doctor_id) -> doctors found (already decoupled).';
    END IF;

    -- 1b. Backfill legacy rows storing doctors.id into doctors.user_id.
    -- Guard: only rewrite when doctor_id is NOT already a valid users.id.
    UPDATE public.consultations c
       SET doctor_id = d.user_id
      FROM public.doctors d
     WHERE c.doctor_id = d.id
       AND d.user_id IS NOT NULL
       AND NOT EXISTS (SELECT 1 FROM public.users u WHERE u.id = c.doctor_id);
    GET DIAGNOSTICS v_backfilled = ROW_COUNT;
    RAISE NOTICE 'task19: Backfilled % consultation row(s) from doctors.id to doctors.user_id.', v_backfilled;

    -- 1c. Backfill provider_role & consultation_kind for existing non-doctor consultations.
    UPDATE public.consultations c
       SET provider_role = u.role,
           consultation_kind = CASE u.role
               WHEN 'physiotherapist' THEN 'physiotherapy'
               WHEN 'dietitian'       THEN 'dietetics'
               ELSE 'medical'
           END
      FROM public.users u
     WHERE c.doctor_id = u.id
       AND u.role IN ('physiotherapist', 'dietitian', 'nurse', 'admin')
       AND (
           c.provider_role IS DISTINCT FROM u.role
           OR c.consultation_kind IS DISTINCT FROM CASE u.role
               WHEN 'physiotherapist' THEN 'physiotherapy'
               WHEN 'dietitian'       THEN 'dietetics'
               ELSE 'medical'
           END
       );
    GET DIAGNOSTICS v_role_fixed = ROW_COUNT;
    RAISE NOTICE 'task19: Synced provider_role/consultation_kind on % existing consultation row(s).', v_role_fixed;

    -- 1d. Check whether a FK consultations(doctor_id) -> users(id) already exists.
    SELECT EXISTS (
        SELECT 1
        FROM pg_constraint c
        JOIN pg_attribute a
          ON a.attrelid = c.conrelid
         AND a.attnum = c.conkey[1]
        WHERE c.conrelid = 'public.consultations'::regclass
          AND c.contype = 'f'
          AND array_length(c.conkey, 1) = 1
          AND a.attname = 'doctor_id'
          AND c.confrelid = 'public.users'::regclass
    ) INTO v_has_user_fk;

    -- 1e. Count any remaining orphan doctor_id values (never delete rows, never abort).
    SELECT COUNT(*) INTO v_orphans
    FROM public.consultations c
    WHERE c.doctor_id IS NOT NULL
      AND NOT EXISTS (SELECT 1 FROM public.users u WHERE u.id = c.doctor_id);

    IF v_has_user_fk THEN
        RAISE NOTICE 'task19: FK consultations(doctor_id) -> public.users(id) already exists (orphans: %).', v_orphans;
    ELSIF v_orphans = 0 THEN
        ALTER TABLE public.consultations
            ADD CONSTRAINT consultations_doctor_id_users_fkey
            FOREIGN KEY (doctor_id) REFERENCES public.users(id) ON DELETE SET NULL;
        RAISE NOTICE 'task19: Added validated FK consultations_doctor_id_users_fkey -> public.users(id).';
    ELSE
        -- Enforce FK for all future writes immediately without aborting on legacy orphans.
        ALTER TABLE public.consultations
            ADD CONSTRAINT consultations_doctor_id_users_fkey
            FOREIGN KEY (doctor_id) REFERENCES public.users(id) ON DELETE SET NULL NOT VALID;
        RAISE WARNING 'task19: Found % orphan consultations.doctor_id row(s) not in public.users! Added consultations_doctor_id_users_fkey as NOT VALID so new writes are guarded without aborting. Inspect via verify_physio_alignment.sql and run VALIDATE CONSTRAINT after cleanup.', v_orphans;
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_consultations_doctor_created
    ON public.consultations(doctor_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_consultations_patient_created
    ON public.consultations(patient_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_consultations_booking_id
    ON public.consultations(booking_id) WHERE booking_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_consultations_kind_status
    ON public.consultations(consultation_kind, status, created_at DESC);


-- ─── 2. physiotherapists Table Parity Columns, Indexes & Tightened RLS ────

ALTER TABLE public.physiotherapists
    ADD COLUMN IF NOT EXISTS base_lat DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS base_lng DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS home_visit_lead_minutes INT NOT NULL DEFAULT 60,
    ADD COLUMN IF NOT EXISTS max_daily_home_visits INT NOT NULL DEFAULT 8,
    ADD COLUMN IF NOT EXISTS bio TEXT DEFAULT '',
    ADD COLUMN IF NOT EXISTS profile_photo_url TEXT DEFAULT '',
    ADD COLUMN IF NOT EXISTS languages_spoken TEXT[] DEFAULT ARRAY['English']::TEXT[],
    ADD COLUMN IF NOT EXISTS walkin_fee REAL,
    ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ DEFAULT NOW();

ALTER TABLE public.physiotherapists DROP CONSTRAINT IF EXISTS physiotherapists_lead_minutes_check;
ALTER TABLE public.physiotherapists ADD CONSTRAINT physiotherapists_lead_minutes_check
    CHECK (home_visit_lead_minutes BETWEEN 15 AND 1440);

ALTER TABLE public.physiotherapists DROP CONSTRAINT IF EXISTS physiotherapists_max_daily_home_visits_check;
ALTER TABLE public.physiotherapists ADD CONSTRAINT physiotherapists_max_daily_home_visits_check
    CHECK (max_daily_home_visits BETWEEN 1 AND 30);

ALTER TABLE public.physiotherapists DROP CONSTRAINT IF EXISTS physiotherapists_walkin_fee_check;
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM public.physiotherapists WHERE walkin_fee IS NOT NULL AND walkin_fee < 0
    ) THEN
        ALTER TABLE public.physiotherapists ADD CONSTRAINT physiotherapists_walkin_fee_check
            CHECK (walkin_fee IS NULL OR walkin_fee >= 0);
    ELSE
        ALTER TABLE public.physiotherapists ADD CONSTRAINT physiotherapists_walkin_fee_check
            CHECK (walkin_fee IS NULL OR walkin_fee >= 0) NOT VALID;
        RAISE WARNING 'task19: Negative physiotherapists.walkin_fee row(s) detected; constraint added NOT VALID.';
    END IF;
END $$;

-- Enforce 1 profile row per user_id if no duplicates exist (never abort).
CREATE INDEX IF NOT EXISTS idx_physiotherapists_user
    ON public.physiotherapists(user_id);
CREATE INDEX IF NOT EXISTS idx_physiotherapists_verification
    ON public.physiotherapists(verification_status);
CREATE INDEX IF NOT EXISTS idx_physiotherapists_online_home
    ON public.physiotherapists(verification_status, is_online, available_for_home_visit)
    WHERE verification_status = 'verified';

DO $$
DECLARE
    v_has_unique BOOLEAN := false;
    v_dups       INT := 0;
BEGIN
    SELECT EXISTS (
        SELECT 1
        FROM pg_index ix
        JOIN pg_class tbl ON tbl.oid = ix.indrelid
        JOIN pg_attribute a ON a.attrelid = tbl.oid AND a.attnum = ix.indkey[0]
        WHERE tbl.relname = 'physiotherapists'
          AND tbl.relnamespace = 'public'::regnamespace
          AND ix.indisunique
          AND ix.indnatts = 1
          AND a.attname = 'user_id'
    ) INTO v_has_unique;

    IF v_has_unique THEN
        RAISE NOTICE 'task19: Unique index/constraint on physiotherapists(user_id) already exists.';
    ELSE
        SELECT COUNT(*) INTO v_dups
        FROM (
            SELECT user_id
            FROM public.physiotherapists
            WHERE user_id IS NOT NULL
            GROUP BY user_id
            HAVING COUNT(*) > 1
        ) dup;

        IF v_dups = 0 THEN
            CREATE UNIQUE INDEX IF NOT EXISTS uq_physiotherapists_user_id
                ON public.physiotherapists(user_id)
                WHERE user_id IS NOT NULL;
            RAISE NOTICE 'task19: Created unique partial index uq_physiotherapists_user_id.';
        ELSE
            RAISE WARNING 'task19: Found % duplicate user_id group(s) in physiotherapists; skipped unique index. Inspect via verify_physio_alignment.sql.', v_dups;
        END IF;
    END IF;
END $$;

-- updated_at trigger on physiotherapists.
DROP TRIGGER IF EXISTS trg_physiotherapists_updated_at ON public.physiotherapists;
CREATE TRIGGER trg_physiotherapists_updated_at
    BEFORE UPDATE ON public.physiotherapists
    FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();

-- Tighten RLS on physiotherapists: remove permissive USING (true) leak
-- (physio_license_number, current_lat/lng, base_lat/lng must never be exposed to anon).
-- Verified: frontend/src/ has zero Supabase client usage; all public marketplace
-- reads go through FastAPI service_role endpoints.
ALTER TABLE public.physiotherapists ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "physiotherapists_select_public" ON public.physiotherapists;
DROP POLICY IF EXISTS "physiotherapists_manage_own" ON public.physiotherapists;
CREATE POLICY "physiotherapists_manage_own" ON public.physiotherapists
    FOR ALL
    TO authenticated
    USING (auth.uid() = user_id)
    WITH CHECK (auth.uid() = user_id);


-- ─── 3. physio_roster Table (Mirror nurse_roster — 14-Day Availability) ────

CREATE TABLE IF NOT EXISTS public.physio_roster (
    id              UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    physio_user_id  UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    roster_date     DATE NOT NULL,
    status          TEXT NOT NULL DEFAULT 'available'
        CHECK (status IN ('available', 'unavailable', 'leave', 'half_day')),
    shift_window    TEXT NOT NULL DEFAULT 'all_day'
        CHECK (shift_window IN ('all_day', 'morning', 'evening')),
    max_jobs        INT NOT NULL DEFAULT 6 CHECK (max_jobs BETWEEN 0 AND 30),
    notes           TEXT DEFAULT '',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (physio_user_id, roster_date)
);

CREATE INDEX IF NOT EXISTS idx_physio_roster_user_date
    ON public.physio_roster(physio_user_id, roster_date);

DROP TRIGGER IF EXISTS trg_physio_roster_updated_at ON public.physio_roster;
CREATE TRIGGER trg_physio_roster_updated_at
    BEFORE UPDATE ON public.physio_roster
    FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();

ALTER TABLE public.physio_roster ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Deny direct anon access" ON public.physio_roster;
DROP POLICY IF EXISTS "Deny all access" ON public.physio_roster;
CREATE POLICY "Deny all access" ON public.physio_roster
    FOR ALL TO public USING (false) WITH CHECK (false);


-- ─── 4. Dedicated Physiotherapy Clinical Record Tables ─────────────────────
-- Strictly separated from allopathic e-prescriptions (`consultations.ai_medicines`
-- / `prescription_json`). Backend service_role enforces explicit patient_id and
-- physio_user_id scoping; direct PostgREST access is denied via RLS.

-- 4a. physio_assessments
CREATE TABLE IF NOT EXISTS public.physio_assessments (
    id                  UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    booking_id          UUID REFERENCES public.bookings(id) ON DELETE SET NULL,
    consultation_id     UUID REFERENCES public.consultations(id) ON DELETE SET NULL,
    dispatch_request_id UUID REFERENCES public.dispatch_requests(id) ON DELETE SET NULL,
    patient_id          UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    physio_user_id      UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    session_number      INT NOT NULL DEFAULT 1 CHECK (session_number >= 1),
    series_id           UUID,
    chief_complaint     TEXT DEFAULT '',
    affected_region     TEXT NOT NULL CHECK (length(trim(affected_region)) > 0),
    side                TEXT NOT NULL DEFAULT 'unspecified'
        CHECK (side IN ('left', 'right', 'bilateral', 'central', 'unspecified')),
    rom_measured_deg    REAL,
    rom_normal_deg      REAL,
    rom_motion          TEXT DEFAULT '',
    vas_pain_score      INT CHECK (vas_pain_score IS NULL OR vas_pain_score BETWEEN 0 AND 10),
    mmt_grade           TEXT DEFAULT '',
    red_flags_screened  BOOLEAN NOT NULL DEFAULT false,
    red_flags_notes     TEXT DEFAULT '',
    modalities_used     TEXT[] NOT NULL DEFAULT '{}',
    functional_notes    TEXT DEFAULT '',
    precautions         TEXT DEFAULT '',
    assessment_type     TEXT NOT NULL DEFAULT 'initial'
        CHECK (assessment_type IN ('initial', 'progress', 'discharge', 'home_session', 'tele_rehab')),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_physio_assessments_patient_created
    ON public.physio_assessments(patient_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_physio_assessments_physio_created
    ON public.physio_assessments(physio_user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_physio_assessments_booking
    ON public.physio_assessments(booking_id) WHERE booking_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_physio_assessments_consultation
    ON public.physio_assessments(consultation_id) WHERE consultation_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_physio_assessments_series
    ON public.physio_assessments(series_id) WHERE series_id IS NOT NULL;

DROP TRIGGER IF EXISTS trg_physio_assessments_updated_at ON public.physio_assessments;
CREATE TRIGGER trg_physio_assessments_updated_at
    BEFORE UPDATE ON public.physio_assessments
    FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();

ALTER TABLE public.physio_assessments ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Deny all access" ON public.physio_assessments;
CREATE POLICY "Deny all access" ON public.physio_assessments
    FOR ALL TO public USING (false) WITH CHECK (false);

-- 4b. physio_exercise_plans
-- `exercises` JSONB array element shape:
--   {name, sets, reps, hold_seconds, frequency_per_day, duration_weeks, instructions, precaution}
CREATE TABLE IF NOT EXISTS public.physio_exercise_plans (
    id                  UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    assessment_id       UUID REFERENCES public.physio_assessments(id) ON DELETE CASCADE,
    booking_id          UUID REFERENCES public.bookings(id) ON DELETE SET NULL,
    consultation_id     UUID REFERENCES public.consultations(id) ON DELETE SET NULL,
    patient_id          UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    physio_user_id      UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    title               TEXT NOT NULL CHECK (length(trim(title)) > 0),
    exercises           JSONB NOT NULL DEFAULT '[]'::jsonb
        CHECK (jsonb_typeof(exercises) = 'array'),
    home_care_advice    TEXT[] NOT NULL DEFAULT '{}',
    followup_in_days    INT CHECK (followup_in_days IS NULL OR followup_in_days BETWEEN 1 AND 365),
    next_session_goal   TEXT DEFAULT '',
    is_active           BOOLEAN NOT NULL DEFAULT true,
    emailed_at          TIMESTAMPTZ,
    emailed_to          TEXT DEFAULT '',
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_physio_exercise_plans_patient_created
    ON public.physio_exercise_plans(patient_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_physio_exercise_plans_physio_created
    ON public.physio_exercise_plans(physio_user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_physio_exercise_plans_assessment
    ON public.physio_exercise_plans(assessment_id) WHERE assessment_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_physio_exercise_plans_booking
    ON public.physio_exercise_plans(booking_id) WHERE booking_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_physio_exercise_plans_consultation
    ON public.physio_exercise_plans(consultation_id) WHERE consultation_id IS NOT NULL;

DROP TRIGGER IF EXISTS trg_physio_exercise_plans_updated_at ON public.physio_exercise_plans;
CREATE TRIGGER trg_physio_exercise_plans_updated_at
    BEFORE UPDATE ON public.physio_exercise_plans
    FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();

ALTER TABLE public.physio_exercise_plans ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Deny all access" ON public.physio_exercise_plans;
CREATE POLICY "Deny all access" ON public.physio_exercise_plans
    FOR ALL TO public USING (false) WITH CHECK (false);

-- 4c. physio_session_logs (Multi-session package progress & patient adherence)
CREATE TABLE IF NOT EXISTS public.physio_session_logs (
    id                      UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    series_id               UUID,
    booking_id              UUID REFERENCES public.bookings(id) ON DELETE SET NULL,
    assessment_id           UUID REFERENCES public.physio_assessments(id) ON DELETE SET NULL,
    patient_id              UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    physio_user_id          UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    session_index           INT CHECK (session_index IS NULL OR session_index >= 1),
    pre_vas                 INT CHECK (pre_vas IS NULL OR pre_vas BETWEEN 0 AND 10),
    post_vas                INT CHECK (post_vas IS NULL OR post_vas BETWEEN 0 AND 10),
    rom_deg                 REAL,
    session_notes           TEXT DEFAULT '',
    patient_adherence_note  TEXT DEFAULT '',
    completed_at            TIMESTAMPTZ,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_physio_session_logs_patient_created
    ON public.physio_session_logs(patient_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_physio_session_logs_physio_created
    ON public.physio_session_logs(physio_user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_physio_session_logs_booking
    ON public.physio_session_logs(booking_id) WHERE booking_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_physio_session_logs_assessment
    ON public.physio_session_logs(assessment_id) WHERE assessment_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_physio_session_logs_series
    ON public.physio_session_logs(series_id) WHERE series_id IS NOT NULL;

ALTER TABLE public.physio_session_logs ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Deny all access" ON public.physio_session_logs;
CREATE POLICY "Deny all access" ON public.physio_session_logs
    FOR ALL TO public USING (false) WITH CHECK (false);


-- ─── 5. Supporting Table Constraints, Indexes & Double-Booking Guard ──────

-- 5a. provider_quality_scores.provider_type CHECK
DO $$
DECLARE
    r RECORD;
BEGIN
    IF to_regclass('public.provider_quality_scores') IS NOT NULL THEN
        FOR r IN
            SELECT c.conname
            FROM pg_constraint c
            JOIN pg_attribute a
              ON a.attrelid = c.conrelid
             AND a.attnum = ANY(c.conkey)
            WHERE c.conrelid = 'public.provider_quality_scores'::regclass
              AND c.contype = 'c'
              AND a.attname = 'provider_type'
        LOOP
            EXECUTE format('ALTER TABLE public.provider_quality_scores DROP CONSTRAINT IF EXISTS %I', r.conname);
        END LOOP;

        ALTER TABLE public.provider_quality_scores
            ADD CONSTRAINT provider_quality_scores_provider_type_check
            CHECK (provider_type IN (
                'doctor', 'pharmacy', 'phlebotomist', 'nurse',
                'physiotherapist', 'dietitian', 'dentist'
            ));
        RAISE NOTICE 'task19: Updated provider_quality_scores_provider_type_check.';
    ELSE
        RAISE NOTICE 'task19: Table public.provider_quality_scores not found; skipped.';
    END IF;
END $$;

-- 5b. slots.provider_type CHECK (only if table exists)
DO $$
DECLARE
    r RECORD;
BEGIN
    IF to_regclass('public.slots') IS NOT NULL THEN
        FOR r IN
            SELECT c.conname
            FROM pg_constraint c
            JOIN pg_attribute a
              ON a.attrelid = c.conrelid
             AND a.attnum = ANY(c.conkey)
            WHERE c.conrelid = 'public.slots'::regclass
              AND c.contype = 'c'
              AND a.attname = 'provider_type'
        LOOP
            EXECUTE format('ALTER TABLE public.slots DROP CONSTRAINT IF EXISTS %I', r.conname);
        END LOOP;

        ALTER TABLE public.slots
            ADD CONSTRAINT slots_provider_type_check
            CHECK (provider_type IN (
                'organization', 'doctor', 'physiotherapist', 'dietitian', 'dentist'
            ));
        RAISE NOTICE 'task19: Updated slots_provider_type_check.';
    ELSE
        RAISE NOTICE 'task19: Table public.slots not found; skipped.';
    END IF;
END $$;

-- 5c. bookings parity columns + race-proof seat-indexed double-booking guard
-- `doctor_availability.max_patients_per_slot` permits 1..10 (group rehab classes).
-- Adding `slot_seat_index INT NOT NULL DEFAULT 1` with a partial UNIQUE index on
-- `(provider_id, slot_start, slot_seat_index)`:
--   - Automatically enforces strict 1:1 exclusivity when seat = 1 (all standard bookings).
--   - Allows Phase 3 group rehab bookings to assign seats 1..max_patients_per_slot
--     with DB-level retry-on-23505 safety under concurrent requests!
-- Does not touch doctor (`uq_bookings_doctor_live_slot`) or phlebotomist unique indexes.
ALTER TABLE public.bookings
    ADD COLUMN IF NOT EXISTS series_id UUID,
    ADD COLUMN IF NOT EXISTS series_day INT,
    ADD COLUMN IF NOT EXISTS series_total_days INT,
    ADD COLUMN IF NOT EXISTS payment_method TEXT DEFAULT 'online',
    ADD COLUMN IF NOT EXISTS payment_status TEXT DEFAULT 'pending',
    ADD COLUMN IF NOT EXISTS service_subtype TEXT DEFAULT '',
    ADD COLUMN IF NOT EXISTS priority TEXT DEFAULT 'normal',
    ADD COLUMN IF NOT EXISTS consultation_mode TEXT NOT NULL DEFAULT 'in_person',
    ADD COLUMN IF NOT EXISTS final_amount NUMERIC(10,2),
    ADD COLUMN IF NOT EXISTS slot_seat_index INT NOT NULL DEFAULT 1;

ALTER TABLE public.bookings DROP CONSTRAINT IF EXISTS bookings_consultation_mode_check;
ALTER TABLE public.bookings ADD CONSTRAINT bookings_consultation_mode_check
    CHECK (consultation_mode IN ('in_person', 'online', 'home_visit'));

ALTER TABLE public.bookings DROP CONSTRAINT IF EXISTS bookings_slot_seat_index_check;
ALTER TABLE public.bookings ADD CONSTRAINT bookings_slot_seat_index_check
    CHECK (slot_seat_index >= 1);

DO $$
DECLARE
    v_clashes INT := 0;
BEGIN
    SELECT COUNT(*) INTO v_clashes
    FROM (
        SELECT provider_id, slot_start, slot_seat_index
        FROM public.bookings
        WHERE provider_type = 'physiotherapist'
          AND slot_start IS NOT NULL
          AND status NOT IN ('cancelled', 'slot_rejected', 'expired', 'no_show')
          AND booking_kind IS DISTINCT FROM 'home_collection'
        GROUP BY provider_id, slot_start, slot_seat_index
        HAVING COUNT(*) > 1
    ) c;

    IF v_clashes = 0 THEN
        CREATE UNIQUE INDEX IF NOT EXISTS uq_bookings_physio_live_slot_seat
            ON public.bookings (provider_id, slot_start, slot_seat_index)
            WHERE provider_type = 'physiotherapist'
              AND slot_start IS NOT NULL
              AND status NOT IN ('cancelled', 'slot_rejected', 'expired', 'no_show')
              AND booking_kind IS DISTINCT FROM 'home_collection';
        RAISE NOTICE 'task19: Ensured unique index uq_bookings_physio_live_slot_seat.';
    ELSE
        RAISE WARNING 'task19: Found % duplicate live physiotherapist (provider_id, slot_start, slot_seat_index) group(s); skipped unique index creation. Resolve clashes via verify_physio_alignment.sql then re-run.', v_clashes;
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_bookings_physio_queue
    ON public.bookings(provider_id, consultation_mode, status, slot_start);
CREATE INDEX IF NOT EXISTS idx_bookings_series
    ON public.bookings(series_id) WHERE series_id IS NOT NULL;

-- 5d. dispatch_requests.is_direct + scheduling parity + partial index
-- Note: Existing rows default to is_direct = false intentionally so we do not
-- misclassify historical broadcast dispatches that lacked estimated_distance_km.
-- Phase 3 direct dispatch writes is_direct = true explicitly.
ALTER TABLE public.dispatch_requests
    ADD COLUMN IF NOT EXISTS is_direct BOOLEAN NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS slot_time TEXT,
    ADD COLUMN IF NOT EXISTS duration_minutes INT DEFAULT 45,
    ADD COLUMN IF NOT EXISTS series_id UUID,
    ADD COLUMN IF NOT EXISTS assignment_mode TEXT DEFAULT 'realtime',
    ADD COLUMN IF NOT EXISTS scheduled_for DATE,
    ADD COLUMN IF NOT EXISTS cancel_reason TEXT DEFAULT '';

CREATE INDEX IF NOT EXISTS idx_dispatch_provider_mode_sched_status
    ON public.dispatch_requests(provider_type, assignment_mode, scheduled_for, status)
    WHERE status NOT IN ('cancelled', 'completed', 'no_provider');

-- 5e. provider_ratings: allow rating online & walk-in sessions without dispatch_request_id
ALTER TABLE public.provider_ratings
    ALTER COLUMN dispatch_request_id DROP NOT NULL;

ALTER TABLE public.provider_ratings
    ADD COLUMN IF NOT EXISTS consultation_id UUID REFERENCES public.consultations(id) ON DELETE SET NULL;

-- Preserve existing provider_ratings_one_per_dispatch constraint and add partial
-- unique guards for booking_id and consultation_id (checking duplicates first).
DO $$
DECLARE
    v_b_dups INT := 0;
    v_c_dups INT := 0;
BEGIN
    SELECT COUNT(*) INTO v_b_dups
    FROM (
        SELECT booking_id, patient_user_id
        FROM public.provider_ratings
        WHERE booking_id IS NOT NULL
        GROUP BY booking_id, patient_user_id
        HAVING COUNT(*) > 1
    ) d;

    IF v_b_dups = 0 THEN
        CREATE UNIQUE INDEX IF NOT EXISTS uq_provider_ratings_booking_patient
            ON public.provider_ratings(booking_id, patient_user_id)
            WHERE booking_id IS NOT NULL;
        RAISE NOTICE 'task19: Ensured unique index uq_provider_ratings_booking_patient.';
    ELSE
        RAISE WARNING 'task19: Found % duplicate (booking_id, patient_user_id) rating group(s); skipped uq_provider_ratings_booking_patient.', v_b_dups;
    END IF;

    SELECT COUNT(*) INTO v_c_dups
    FROM (
        SELECT consultation_id, patient_user_id
        FROM public.provider_ratings
        WHERE consultation_id IS NOT NULL
        GROUP BY consultation_id, patient_user_id
        HAVING COUNT(*) > 1
    ) d;

    IF v_c_dups = 0 THEN
        CREATE UNIQUE INDEX IF NOT EXISTS uq_provider_ratings_consultation_patient
            ON public.provider_ratings(consultation_id, patient_user_id)
            WHERE consultation_id IS NOT NULL;
        RAISE NOTICE 'task19: Ensured unique index uq_provider_ratings_consultation_patient.';
    ELSE
        RAISE WARNING 'task19: Found % duplicate (consultation_id, patient_user_id) rating group(s); skipped uq_provider_ratings_consultation_patient.', v_c_dups;
    END IF;
END $$;

-- Ensure physiotherapists.rating carries no fabricated default (consistent with provider_ratings.sql).
ALTER TABLE public.physiotherapists ALTER COLUMN rating DROP DEFAULT;

-- 5f. organization_members (multi-disciplinary org roster; organization_doctors untouched!)
CREATE TABLE IF NOT EXISTS public.organization_members (
    id                  UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    organization_id     UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    member_user_id      UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    member_role         TEXT NOT NULL
        CHECK (member_role IN ('doctor', 'physiotherapist', 'dietitian', 'dentist')),
    specialization      TEXT DEFAULT '',
    consultation_fee    REAL DEFAULT 0,
    walkin_fee          REAL,
    home_visit_fee      REAL,
    is_active           BOOLEAN NOT NULL DEFAULT true,
    joined_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (organization_id, member_user_id)
);

CREATE INDEX IF NOT EXISTS idx_org_members_org_role
    ON public.organization_members(organization_id, member_role, is_active);
CREATE INDEX IF NOT EXISTS idx_org_members_user
    ON public.organization_members(member_user_id);

DROP TRIGGER IF EXISTS trg_organization_members_updated_at ON public.organization_members;
CREATE TRIGGER trg_organization_members_updated_at
    BEFORE UPDATE ON public.organization_members
    FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();

ALTER TABLE public.organization_members ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Deny all access" ON public.organization_members;
CREATE POLICY "Deny all access" ON public.organization_members
    FOR ALL TO public USING (false) WITH CHECK (false);

-- 5g. payments parity columns & payment_refunds table (legacy `refunds` table untouched!)
DO $$
BEGIN
    IF to_regclass('public.payments') IS NOT NULL THEN
        ALTER TABLE public.payments
            ADD COLUMN IF NOT EXISTS gateway TEXT,
            ADD COLUMN IF NOT EXISTS gateway_payment_id TEXT,
            ADD COLUMN IF NOT EXISTS wallet_credited BOOLEAN NOT NULL DEFAULT false;

        IF to_regclass('public.wallet_transactions') IS NOT NULL THEN
            IF NOT EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name = 'payments'
                  AND column_name = 'wallet_tx_id'
            ) THEN
                ALTER TABLE public.payments
                    ADD COLUMN wallet_tx_id UUID REFERENCES public.wallet_transactions(id) ON DELETE SET NULL;
            END IF;
        ELSE
            ALTER TABLE public.payments
                ADD COLUMN IF NOT EXISTS wallet_tx_id UUID;
        END IF;

        ALTER TABLE public.payments DROP CONSTRAINT IF EXISTS payments_gateway_check;
        ALTER TABLE public.payments ADD CONSTRAINT payments_gateway_check
            CHECK (gateway IS NULL OR gateway IN (
                'razorpay', 'cashfree', 'phonepe', 'test_bypass', 'waived', 'cash'
            ));

        -- Backfill gateway column cleanly from existing payment_method / razorpay_order_id.
        UPDATE public.payments
           SET gateway = payment_method
         WHERE gateway IS NULL
           AND payment_method IN ('razorpay', 'cashfree', 'phonepe', 'test_bypass', 'waived', 'cash');

        UPDATE public.payments
           SET gateway = 'razorpay'
         WHERE gateway IS NULL
           AND razorpay_order_id IS NOT NULL
           AND razorpay_order_id NOT LIKE 'test_bypass_%';

        CREATE INDEX IF NOT EXISTS idx_payments_gateway_status
            ON public.payments(gateway, status)
            WHERE gateway IS NOT NULL;
        RAISE NOTICE 'task19: Updated public.payments gateway and wallet columns.';
    ELSE
        RAISE NOTICE 'task19: Table public.payments not found; skipped column additions.';
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS public.payment_refunds (
    id                  UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    payment_id          UUID REFERENCES public.payments(id) ON DELETE SET NULL,
    booking_id          UUID REFERENCES public.bookings(id) ON DELETE SET NULL,
    patient_id          UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    gateway             TEXT NOT NULL
        CHECK (gateway IN ('razorpay', 'cashfree', 'phonepe', 'test_bypass', 'waived', 'cash')),
    gateway_refund_id   TEXT,
    amount              NUMERIC(10,2) NOT NULL CHECK (amount >= 0),
    reason              TEXT DEFAULT '',
    status              TEXT NOT NULL DEFAULT 'initiated'
        CHECK (status IN ('initiated', 'processing', 'completed', 'failed')),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_payment_refunds_payment
    ON public.payment_refunds(payment_id) WHERE payment_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_payment_refunds_booking
    ON public.payment_refunds(booking_id) WHERE booking_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_payment_refunds_patient
    ON public.payment_refunds(patient_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_payment_refunds_status
    ON public.payment_refunds(status);

DROP TRIGGER IF EXISTS trg_payment_refunds_updated_at ON public.payment_refunds;
CREATE TRIGGER trg_payment_refunds_updated_at
    BEFORE UPDATE ON public.payment_refunds
    FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();

ALTER TABLE public.payment_refunds ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Deny all access" ON public.payment_refunds;
CREATE POLICY "Deny all access" ON public.payment_refunds
    FOR ALL TO public USING (false) WITH CHECK (false);


-- ─── 6. provider_directory View (All 6 Branches + Persona/Active Guards) ────
-- Preserves:
--   - WITH (security_invoker = on) (Supabase Linter 0010)
--   - Exact column order with `district` as the final column
--   - All 6 provider branches: organization, doctor, pharmacy, dietitian,
--     physiotherapist, dentist
--   - COALESCE(ps.is_listed, true) and home_service_enabled semantics
-- Adds:
--   - Excludes deactivated accounts (users.is_active = false)
--   - Excludes stamped internal test personas (users.registrant_role IN
--     ('master_persona', 'test_persona', 'sandbox'))
--   - Prefers physiotherapists.base_lat/base_lng over live current_lat/current_lng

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
  AND LOWER(COALESCE(u.registrant_role, '')) NOT IN ('master_persona', 'test_persona', 'sandbox');


-- ─── 7. Record Migration Ledger Entry ──────────────────────────────────────
DO $$
BEGIN
    IF to_regclass('public.schema_migrations') IS NOT NULL THEN
        INSERT INTO public.schema_migrations (filename, applied_by, notes)
        VALUES (
            'task19_physiotherapist_end_to_end.sql',
            current_user,
            'Phase 2 Physio E2E: consultations FK->users, physio parity/RLS, physio_roster, physio clinical tables, slot seat guard, ratings/org_members/refunds, provider_directory persona filter.'
        )
        ON CONFLICT (filename) DO NOTHING;
    END IF;
END $$;

COMMIT;

NOTIFY pgrst, 'reload schema';
