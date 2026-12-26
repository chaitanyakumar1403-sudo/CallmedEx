-- ============================================================================
-- Migration: task26_samples_constraints_and_cleanup.sql
-- Description: Reconcile public.samples.status and public.sample_events.event
--              CHECK constraints, add non-destructive cleanup backfill for
--              orphaned pending_collection ghost tubes, and add PC queue index
--              (Additive, Idempotent, Non-Destructive)
--
-- Fixes confirmed schema bugs:
--   1. P0-1: task1 created samples_status_check without 'cancelled', 'delivered',
--      or 'completed'. task4 added a second CHECK constraint chk_samples_status
--      without dropping samples_status_check, causing PostgreSQL 23514 on every
--      UPDATE samples SET status = 'cancelled'. Drops ALL single-column CHECK
--      constraints on public.samples.status dynamically and creates ONE canonical
--      samples_status_check constraint.
--   2. P0-5: sample_events_event_check lacked 'cancelled', causing custody log
--      writes on booking/sample cancellation to fail. Replaces dynamically with
--      every task1 + task24 event plus 'cancelled'.
--   3. Non-destructive one-time cleanup backfill (UPDATE status only — NEVER
--      deletes history):
--        - pending_collection rows whose parent booking is cancelled, expired,
--          slot_rejected, or no_show -> status = 'cancelled'.
--        - pending_collection rows whose parent booking has collection_date in
--          the past (IST), is not completed/in_progress, is not
--          qr_submitted_unverified, and has no active non-cancelled dispatch ->
--          status = 'cancelled'.
--   4. Adds idx_samples_pc_status_created ON public.samples
--      (processing_center_id, status, created_at DESC).
--   5. Preserves hardened public.set_updated_at() (SECURITY INVOKER,
--      SET search_path = '', REVOKE EXECUTE), records migration ledger entry,
--      and reloads PostgREST schema cache.
--
-- Prerequisites:
--   - database/phase1_sample_lifecycle.sql applied.
--   - database/task1_processing_center_foundation.sql applied.
--   - database/task4_sample_verification_and_custody.sql applied.
--   - database/task24_samples_pc_report_columns.sql applied.
-- ============================================================================

BEGIN;

-- Ensure shared updated_at trigger helper stays hardened (Supabase Linter 0011)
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

-- ─── 1. Reconcile ALL single-column CHECK constraints on public.samples.status ─

DO $$
DECLARE
    v_con RECORD;
BEGIN
    IF to_regclass('public.samples') IS NULL THEN
        RAISE NOTICE 'task26: Table public.samples not found; skipped status constraint update.';
        RETURN;
    END IF;

    FOR v_con IN
        SELECT c.conname
        FROM pg_constraint c
        JOIN pg_attribute a
          ON a.attrelid = c.conrelid
         AND a.attnum = ANY(c.conkey)
        WHERE c.conrelid = 'public.samples'::regclass
          AND c.contype = 'c'
          AND a.attname = 'status'
          AND array_length(c.conkey, 1) = 1
    LOOP
        EXECUTE format('ALTER TABLE public.samples DROP CONSTRAINT IF EXISTS %I', v_con.conname);
    END LOOP;

    ALTER TABLE public.samples
        ADD CONSTRAINT samples_status_check
        CHECK (status IN (
            'pending_collection',
            'collected',
            'in_transit',
            'handover_requested',
            'received',
            'verified',
            'rejected',
            'batched',
            'sent_to_lab',
            'processing',
            'report_pending',
            'report_ready',
            'delivered',
            'completed',
            'cancelled'
        ));

    RAISE NOTICE 'task26: Replaced legacy samples.status CHECK constraints with canonical samples_status_check.';
END $$;

-- ─── 2. Widen sample_events.event CHECK constraint to include 'cancelled' ────

DO $$
DECLARE
    v_con RECORD;
BEGIN
    IF to_regclass('public.sample_events') IS NULL THEN
        RAISE NOTICE 'task26: Table public.sample_events not found; skipped event constraint update.';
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
            'report_delivered',
            'cancelled'
        ));

    RAISE NOTICE 'task26: Replaced sample_events_event_check to include ''cancelled''.';
END $$;

-- ─── 3. Non-destructive one-time backfill for orphaned ghost tubes ───────────

DO $$
DECLARE
    v_closed_parent_count INTEGER := 0;
    v_past_date_count INTEGER := 0;
BEGIN
    IF to_regclass('public.samples') IS NULL OR to_regclass('public.bookings') IS NULL THEN
        RAISE NOTICE 'task26: public.samples or public.bookings missing; skipped ghost-tube cleanup.';
        RETURN;
    END IF;

    -- 3a. Close pending_collection tubes whose parent booking is already terminal/closed.
    UPDATE public.samples s
       SET status = 'cancelled',
           updated_at = NOW()
      FROM public.bookings b
     WHERE s.booking_id = b.id
       AND s.status = 'pending_collection'
       AND b.status IN ('cancelled', 'expired', 'slot_rejected', 'no_show');
    GET DIAGNOSTICS v_closed_parent_count = ROW_COUNT;

    -- 3b. Close past-date IST pending_collection tubes with no active non-cancelled
    --     dispatch and not awaiting Merchant UPI QR bank verification.
    IF to_regclass('public.dispatch_requests') IS NOT NULL THEN
        UPDATE public.samples s
           SET status = 'cancelled',
               updated_at = NOW()
          FROM public.bookings b
         WHERE s.booking_id = b.id
           AND s.status = 'pending_collection'
           AND b.collection_date IS NOT NULL
           AND b.collection_date < (NOW() AT TIME ZONE 'Asia/Kolkata')::date
           AND b.status NOT IN ('completed', 'in_progress')
           AND b.payment_status IS DISTINCT FROM 'qr_submitted_unverified'
           AND NOT EXISTS (
               SELECT 1
                 FROM public.dispatch_requests dr
                WHERE dr.booking_id = b.id
                  AND COALESCE(dr.status, '') NOT IN ('cancelled', 'expired', 'no_provider', 'rejected')
           );
        GET DIAGNOSTICS v_past_date_count = ROW_COUNT;
    ELSE
        UPDATE public.samples s
           SET status = 'cancelled',
               updated_at = NOW()
          FROM public.bookings b
         WHERE s.booking_id = b.id
           AND s.status = 'pending_collection'
           AND b.collection_date IS NOT NULL
           AND b.collection_date < (NOW() AT TIME ZONE 'Asia/Kolkata')::date
           AND b.status NOT IN ('completed', 'in_progress')
           AND b.payment_status IS DISTINCT FROM 'qr_submitted_unverified';
        GET DIAGNOSTICS v_past_date_count = ROW_COUNT;
    END IF;

    RAISE NOTICE 'task26: Backfilled % pending_collection tube(s) from closed bookings and % past-date IST orphan tube(s) to status=''cancelled'' (no rows deleted).',
        v_closed_parent_count, v_past_date_count;
END $$;

-- ─── 4. PC Queue performance index ───────────────────────────────────────────

DO $$
BEGIN
    IF to_regclass('public.samples') IS NULL THEN
        RETURN;
    END IF;

    CREATE INDEX IF NOT EXISTS idx_samples_pc_status_created
        ON public.samples (processing_center_id, status, created_at DESC);

    RAISE NOTICE 'task26: Ensured idx_samples_pc_status_created on public.samples.';
END $$;

-- ─── 5. Record Migration Ledger Entry ────────────────────────────────────────

DO $$
BEGIN
    IF to_regclass('public.schema_migrations') IS NOT NULL THEN
        INSERT INTO public.schema_migrations (filename, applied_by, notes)
        VALUES (
            'task26_samples_constraints_and_cleanup.sql',
            current_user,
            'Reconciled samples_status_check (dropped colliding chk_samples_status), added ''cancelled'' to sample_events_event_check, non-destructively cancelled orphaned pending_collection tubes, and added idx_samples_pc_status_created.'
        )
        ON CONFLICT (filename) DO NOTHING;
    END IF;
END $$;

COMMIT;

NOTIFY pgrst, 'reload schema';
