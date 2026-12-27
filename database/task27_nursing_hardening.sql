-- ============================================================================
-- CallMedex Task 27 — Home Nursing Production Hardening (Additive & Idempotent)
-- Safe to re-run in Supabase SQL Editor. Does NOT drop tables or valid values.
-- ============================================================================

BEGIN;

-- ─── 1. Ensure optional address columns on public.family_members ────────────
ALTER TABLE public.family_members
    ADD COLUMN IF NOT EXISTS address  TEXT DEFAULT '',
    ADD COLUMN IF NOT EXISTS city     TEXT DEFAULT '',
    ADD COLUMN IF NOT EXISTS district TEXT DEFAULT '',
    ADD COLUMN IF NOT EXISTS state    TEXT DEFAULT '',
    ADD COLUMN IF NOT EXISTS pincode  TEXT DEFAULT '',
    ADD COLUMN IF NOT EXISTS lat      DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS lng      DOUBLE PRECISION;

-- ─── 2. Allow unassigned nurse_visit / physio_visit rows (no fake sentinel) ─
ALTER TABLE public.bookings
    ALTER COLUMN provider_id DROP NOT NULL;

-- ─── 3. Ensure public.nurse_roster exists with strict deny-all RLS ──────────
CREATE TABLE IF NOT EXISTS public.nurse_roster (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    nurse_user_id UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    roster_date   DATE NOT NULL,
    status        TEXT NOT NULL DEFAULT 'available'
        CHECK (status IN ('available', 'unavailable', 'leave', 'half_day')),
    shift_window  TEXT DEFAULT 'all_day'
        CHECK (shift_window IN ('all_day', 'morning', 'evening')),
    max_jobs      INT DEFAULT 6,
    created_at    TIMESTAMPTZ DEFAULT NOW(),
    updated_at    TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE (nurse_user_id, roster_date)
);

CREATE INDEX IF NOT EXISTS idx_nurse_roster_user_date
    ON public.nurse_roster(nurse_user_id, roster_date);

ALTER TABLE public.nurse_roster ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Deny direct anon access" ON public.nurse_roster;
DROP POLICY IF EXISTS "Deny all access" ON public.nurse_roster;
CREATE POLICY "Deny all access" ON public.nurse_roster
    FOR ALL TO public USING (false) WITH CHECK (false);

-- ─── 4. Ensure public.nurse_visit_logs exists with strict deny-all RLS ──────
CREATE TABLE IF NOT EXISTS public.nurse_visit_logs (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    booking_id       UUID NOT NULL REFERENCES public.bookings(id) ON DELETE CASCADE,
    patient_id       UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    nurse_id         UUID NOT NULL REFERENCES public.users(id),
    vitals           JSONB NOT NULL DEFAULT '{}'::jsonb,
    wound_care_notes TEXT,
    iv_logs          JSONB,
    procedure_notes  TEXT,
    attachment_url   TEXT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_nurse_visit_logs_booking
    ON public.nurse_visit_logs(booking_id);

CREATE INDEX IF NOT EXISTS idx_nurse_visit_logs_patient
    ON public.nurse_visit_logs(patient_id, created_at DESC);

ALTER TABLE public.nurse_visit_logs ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Deny all access" ON public.nurse_visit_logs;
CREATE POLICY "Deny all access" ON public.nurse_visit_logs
    FOR ALL TO public USING (false) WITH CHECK (false);

-- ─── 5. Preserve canonical CHECK constraints (additive superset only) ───────
ALTER TABLE public.bookings
    DROP CONSTRAINT IF EXISTS bookings_booking_kind_check;
ALTER TABLE public.bookings
    ADD CONSTRAINT bookings_booking_kind_check
    CHECK (booking_kind IN (
        'legacy', 'home_collection', 'walk_in', 'nurse_visit', 'physio_visit'
    ));

ALTER TABLE public.dispatch_requests
    DROP CONSTRAINT IF EXISTS dispatch_requests_assignment_mode_check;
ALTER TABLE public.dispatch_requests
    ADD CONSTRAINT dispatch_requests_assignment_mode_check
    CHECK (assignment_mode IN ('advance', 'realtime', 'urgent'));

ALTER TABLE public.dispatch_requests
    DROP CONSTRAINT IF EXISTS dispatch_requests_status_check;
ALTER TABLE public.dispatch_requests
    ADD CONSTRAINT dispatch_requests_status_check
    CHECK (status IN (
        'searching', 'provider_notified', 'provider_accepted', 'en_route',
        'arrived', 'in_progress', 'samples_delivered_to_lab', 'completed',
        'cancelled', 'no_provider', 'needs_manual_assignment'
    ));

COMMIT;

NOTIFY pgrst, 'reload schema';
