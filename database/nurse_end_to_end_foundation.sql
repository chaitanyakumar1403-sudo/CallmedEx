-- ============================================================================
-- CallMedex Home Nursing End-to-End Foundation (Additive & Idempotent)
-- Supports:
--   1. Full-Time vs Part-Time nurse classification & base-location anchoring
--   2. 14-day nurse roster & shift/leave availability (`nurse_roster`)
--   3. Recurring / Multi-Day nursing series (e.g., daily wound dressing)
--   4. Payment method & urgency metadata on nursing bookings & dispatches
-- ============================================================================

BEGIN;

-- ─── 1. Nurses Table Enhancements ──────────────────────────────────────────
ALTER TABLE nurses ADD COLUMN IF NOT EXISTS nurse_type TEXT DEFAULT 'part_time'
    CHECK (nurse_type IN ('full_time', 'part_time'));
ALTER TABLE nurses ADD COLUMN IF NOT EXISTS base_lat DOUBLE PRECISION;
ALTER TABLE nurses ADD COLUMN IF NOT EXISTS base_lng DOUBLE PRECISION;
ALTER TABLE nurses ADD COLUMN IF NOT EXISTS base_pincode TEXT DEFAULT '';
ALTER TABLE nurses ADD COLUMN IF NOT EXISTS city TEXT DEFAULT '';
ALTER TABLE nurses ADD COLUMN IF NOT EXISTS district TEXT DEFAULT '';
ALTER TABLE nurses ADD COLUMN IF NOT EXISTS scope_of_services JSONB DEFAULT '[]';

CREATE INDEX IF NOT EXISTS idx_nurses_type ON nurses(nurse_type);
CREATE INDEX IF NOT EXISTS idx_nurses_city ON nurses(city);

-- ─── 2. Nurse Roster & Availability Table (Next-14-Days Scheduling) ────────
CREATE TABLE IF NOT EXISTS nurse_roster (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    nurse_user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    roster_date DATE NOT NULL,
    status TEXT NOT NULL DEFAULT 'available'
        CHECK (status IN ('available', 'unavailable', 'leave', 'half_day')),
    shift_window TEXT DEFAULT 'all_day'
        CHECK (shift_window IN ('all_day', 'morning', 'evening')),
    max_jobs INT DEFAULT 6,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE (nurse_user_id, roster_date)
);

CREATE INDEX IF NOT EXISTS idx_nurse_roster_user_date
    ON nurse_roster(nurse_user_id, roster_date);

ALTER TABLE public.nurse_roster ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Deny direct anon access" ON public.nurse_roster;
CREATE POLICY "Deny direct anon access" ON public.nurse_roster
    FOR ALL USING (false);

-- ─── 3. Bookings Enhancements for Recurring Series & Nursing Visits ────────
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS series_id UUID;
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS series_day INT;
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS series_total_days INT;
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS payment_method TEXT DEFAULT 'online';
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS payment_status TEXT DEFAULT 'pending';
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS service_subtype TEXT DEFAULT '';
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS priority TEXT DEFAULT 'normal';

CREATE INDEX IF NOT EXISTS idx_bookings_series ON bookings(series_id) WHERE series_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_bookings_service_date ON bookings(service_type, collection_date);

-- ─── 4. Dispatch Requests Enhancements for Slot-Aware Nursing ─────────────
ALTER TABLE dispatch_requests ADD COLUMN IF NOT EXISTS slot_time TEXT;
ALTER TABLE dispatch_requests ADD COLUMN IF NOT EXISTS duration_minutes INT DEFAULT 45;
ALTER TABLE dispatch_requests ADD COLUMN IF NOT EXISTS series_id UUID;

CREATE INDEX IF NOT EXISTS idx_dispatch_nurse_sched
    ON dispatch_requests(provider_type, scheduled_for, status);

COMMIT;

NOTIFY pgrst, 'reload schema';
