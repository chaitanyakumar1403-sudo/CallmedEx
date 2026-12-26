-- ============================================================================
-- Migration: task24_samples_pc_report_columns.sql
-- Description: Align public.samples and public.sample_events with Processing
--              Center lab testing & report delivery endpoints
--              (Additive, Idempotent, Non-Destructive)
--
-- Fixes confirmed schema mismatches in backend/app/routers/pc_operations.py:
--   1. Adds missing columns on public.samples written by
--      POST /api/pc/samples/{id}/start-processing and
--      POST /api/pc/samples/{id}/upload-report | deliver-report:
--        - processing_started_at TIMESTAMPTZ
--        - processing_by         UUID REFERENCES public.users(id) ON DELETE SET NULL
--        - report_delivered_at   TIMESTAMPTZ
--        - delivered_by          UUID REFERENCES public.users(id) ON DELETE SET NULL
--        - lab_notes             TEXT DEFAULT ''
--   2. Safely widens public.sample_events.sample_events_event_check to retain
--      every existing event plus 'processing' and 'report_delivered' for
--      compatibility with historical/external rows.
--   3. Ensures idx_samples_booking_status exists for sibling completion checks.
--   4. Records migration in public.schema_migrations + reloads PostgREST cache.
--
-- Prerequisites:
--   - database/phase1_sample_lifecycle.sql applied.
--   - database/task1_processing_center_foundation.sql applied.
--   - database/task4_sample_verification_and_custody.sql applied.
-- ============================================================================

BEGIN;

-- ─── 1. public.samples PC processing & report delivery columns ──────────────

DO $$
BEGIN
    IF to_regclass('public.samples') IS NULL THEN
        RAISE NOTICE 'task24: Table public.samples not found; skipped.';
        RETURN;
    END IF;

    ALTER TABLE public.samples
        ADD COLUMN IF NOT EXISTS processing_started_at TIMESTAMPTZ,
        ADD COLUMN IF NOT EXISTS processing_by UUID REFERENCES public.users(id) ON DELETE SET NULL,
        ADD COLUMN IF NOT EXISTS report_delivered_at TIMESTAMPTZ,
        ADD COLUMN IF NOT EXISTS delivered_by UUID REFERENCES public.users(id) ON DELETE SET NULL,
        ADD COLUMN IF NOT EXISTS lab_notes TEXT DEFAULT '';

    -- Backfill report_delivered_at / report_uploaded_at where only one is set
    UPDATE public.samples
       SET report_delivered_at = report_uploaded_at
     WHERE report_delivered_at IS NULL
       AND report_uploaded_at IS NOT NULL;

    UPDATE public.samples
       SET report_uploaded_at = report_delivered_at
     WHERE report_uploaded_at IS NULL
       AND report_delivered_at IS NOT NULL;

    -- Backfill report_status for samples already marked report_ready
    UPDATE public.samples
       SET report_status = 'ready'
     WHERE status IN ('report_ready', 'delivered', 'completed')
       AND (report_status IS NULL OR report_status = 'pending')
       AND COALESCE(report_url, '') <> '';

    CREATE INDEX IF NOT EXISTS idx_samples_booking_status
        ON public.samples (booking_id, status);

    RAISE NOTICE 'task24: Added PC processing/report columns and idx_samples_booking_status on public.samples.';
END $$;

-- ─── 2. Widen sample_events_event_check safely ──────────────────────────────

DO $$
DECLARE
    v_con RECORD;
BEGIN
    IF to_regclass('public.sample_events') IS NULL THEN
        RAISE NOTICE 'task24: Table public.sample_events not found; skipped.';
        RETURN;
    END IF;

    FOR v_con IN
        SELECT c.conname
        FROM pg_constraint c
        JOIN pg_attribute a
          ON a.attrelid = c.conrelid
         AND a.attnum = ANY(c.conkey)
        WHERE c.conrelid = 'public.sample_events'::regclass
          AND c.contype = 'c'
          AND a.attname = 'event'
          AND array_length(c.conkey, 1) = 1
    LOOP
        EXECUTE format('ALTER TABLE public.sample_events DROP CONSTRAINT IF EXISTS %I', v_con.conname);
    END LOOP;

    ALTER TABLE public.sample_events
        ADD CONSTRAINT sample_events_event_check
        CHECK (event IN (
            'registered',
            'assigned',
            'collected',
            'barcode_bound',
            'scanned_transit',
            'in_transit',
            'handover_requested',
            'received',
            'verified',
            'rejected',
            'batched',
            'sent_to_lab',
            'processing_started',
            'processing',
            'report_uploaded',
            'report_delivered'
        ));

    RAISE NOTICE 'task24: Widened sample_events_event_check on public.sample_events.';
END $$;

-- ─── 3. Record Migration Ledger Entry ───────────────────────────────────────

DO $$
BEGIN
    IF to_regclass('public.schema_migrations') IS NOT NULL THEN
        INSERT INTO public.schema_migrations (filename, applied_by, notes)
        VALUES (
            'task24_samples_pc_report_columns.sql',
            current_user,
            'Added processing_started_at, processing_by, report_delivered_at, delivered_by, lab_notes to samples and widened sample_events_event_check.'
        )
        ON CONFLICT (filename) DO NOTHING;
    END IF;
END $$;

COMMIT;

NOTIFY pgrst, 'reload schema';
