-- ============================================================================
-- CallMedex — Physiotherapist Module End-to-End Verification (Read-Only)
--
-- Run in the Supabase SQL Editor AFTER applying:
--   database/task19_physiotherapist_end_to_end.sql
--   database/task20_physio_hardening_constraints.sql
--   database/task21_settlement_wallet_idempotency.sql
--   database/task22_merchant_qr_and_unified_wallet.sql
--   database/task23_accounts_role_and_payout_details.sql
--
-- Performs zero writes (pure SELECT audit). Returns a tabular PASS/FAIL/WARN
-- report across tables, columns, FKs, constraints, indexes, RLS policies,
-- provider_directory view, service_catalog physio count, and unhidden test
-- personas.
-- ============================================================================

WITH audit_items AS (
    -- 1. Consultations FK decoupled from doctors(id) -> users(id)
    SELECT
        '01. Consultations' AS category,
        'consultations.doctor_id has NO FK to doctors' AS check_name,
        CASE WHEN NOT EXISTS (
            SELECT 1
            FROM pg_constraint c
            JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
            WHERE c.conrelid = 'public.consultations'::regclass
              AND c.contype = 'f'
              AND array_length(c.conkey, 1) = 1
              AND a.attname = 'doctor_id'
              AND c.confrelid = 'public.doctors'::regclass
        ) THEN 'PASS' ELSE 'FAIL' END AS status,
        'Allows physiotherapists, dietitians & nurses to host video consults' AS details

    UNION ALL

    SELECT
        '01. Consultations',
        'consultations.doctor_id FK references public.users(id)',
        CASE
            WHEN EXISTS (
                SELECT 1
                FROM pg_constraint c
                JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
                WHERE c.conrelid = 'public.consultations'::regclass
                  AND c.contype = 'f'
                  AND array_length(c.conkey, 1) = 1
                  AND a.attname = 'doctor_id'
                  AND c.confrelid = 'public.users'::regclass
                  AND c.convalidated = true
            ) THEN 'PASS'
            WHEN EXISTS (
                SELECT 1
                FROM pg_constraint c
                JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
                WHERE c.conrelid = 'public.consultations'::regclass
                  AND c.contype = 'f'
                  AND array_length(c.conkey, 1) = 1
                  AND a.attname = 'doctor_id'
                  AND c.confrelid = 'public.users'::regclass
                  AND c.convalidated = false
            ) THEN 'WARN'
            ELSE 'FAIL'
        END,
        'WARN means FK is NOT VALID due to legacy orphan rows — inspect below'

    UNION ALL

    SELECT
        '01. Consultations',
        'zero orphan consultations.doctor_id rows',
        CASE WHEN (
            SELECT COUNT(*) FROM public.consultations c
            WHERE c.doctor_id IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM public.users u WHERE u.id = c.doctor_id)
        ) = 0 THEN 'PASS' ELSE 'FAIL' END,
        'Count=' || (
            SELECT COUNT(*)::text FROM public.consultations c
            WHERE c.doctor_id IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM public.users u WHERE u.id = c.doctor_id)
        )

    UNION ALL

    SELECT
        '01. Consultations',
        'consultations parity columns & CHECKs present',
        CASE WHEN (
            SELECT COUNT(*) FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = 'consultations'
              AND column_name IN (
                  'provider_role', 'consultation_kind', 'video_room_name',
                  'chief_complaint', 'intake_data', 'prescription_json',
                  'rx_sent_at', 'rx_sent_to_email', 'ended_by'
              )
        ) = 9
        AND EXISTS (
            SELECT 1 FROM pg_constraint c
            WHERE c.conrelid = 'public.consultations'::regclass
              AND c.conname = 'consultations_status_check'
              AND pg_get_constraintdef(c.oid) LIKE '%waiting%'
              AND pg_get_constraintdef(c.oid) LIKE '%ended%'
        )
        AND EXISTS (
            SELECT 1 FROM pg_constraint c
            WHERE c.conrelid = 'public.consultations'::regclass
              AND c.conname = 'consultations_provider_role_check'
              AND pg_get_constraintdef(c.oid) LIKE '%physiotherapist%'
        )
        AND EXISTS (
            SELECT 1 FROM pg_constraint c
            WHERE c.conrelid = 'public.consultations'::regclass
              AND c.conname = 'consultations_consultation_kind_check'
              AND pg_get_constraintdef(c.oid) LIKE '%physiotherapy%'
        )
        THEN 'PASS' ELSE 'FAIL' END,
        'Checks all 9 columns + status, provider_role & consultation_kind constraints'

    UNION ALL

    -- 2. physiotherapists parity, unique user_id & tightened RLS
    SELECT
        '02. Physiotherapists',
        'physiotherapists parity columns present (9 cols)',
        CASE WHEN (
            SELECT COUNT(*) FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = 'physiotherapists'
              AND column_name IN (
                  'base_lat', 'base_lng', 'home_visit_lead_minutes',
                  'max_daily_home_visits', 'bio', 'profile_photo_url',
                  'languages_spoken', 'walkin_fee', 'updated_at'
              )
        ) = 9 THEN 'PASS' ELSE 'FAIL' END,
        'Includes walkin_fee, base coords, lead minutes, daily cap, bio, photo, languages'

    UNION ALL

    SELECT
        '02. Physiotherapists',
        'physiotherapists updated_at trigger exists',
        CASE WHEN EXISTS (
            SELECT 1 FROM pg_trigger tg
            WHERE tg.tgrelid = 'public.physiotherapists'::regclass
              AND tg.tgname = 'trg_physiotherapists_updated_at'
        ) THEN 'PASS' ELSE 'FAIL' END,
        'Uses hardened public.set_updated_at() with empty search_path'

    UNION ALL

    SELECT
        '02. Physiotherapists',
        'unique user_id index & zero duplicate user_id rows',
        CASE
            WHEN (
                SELECT COUNT(*) FROM (
                    SELECT user_id FROM public.physiotherapists
                    WHERE user_id IS NOT NULL
                    GROUP BY user_id HAVING COUNT(*) > 1
                ) d
            ) > 0 THEN 'FAIL'
            WHEN EXISTS (
                SELECT 1
                FROM pg_index ix
                JOIN pg_class tbl ON tbl.oid = ix.indrelid
                JOIN pg_attribute a ON a.attrelid = tbl.oid AND a.attnum = ix.indkey[0]
                WHERE tbl.relname = 'physiotherapists'
                  AND tbl.relnamespace = 'public'::regnamespace
                  AND ix.indisunique
                  AND ix.indnatts = 1
                  AND a.attname = 'user_id'
            ) THEN 'PASS'
            ELSE 'FAIL'
        END,
        'Prevents duplicate physiotherapist profiles per user account'

    UNION ALL

    SELECT
        '02. Physiotherapists',
        'RLS tightened: no physiotherapists_select_public or USING(true)',
        CASE WHEN EXISTS (
            SELECT 1 FROM pg_class
            WHERE relnamespace = 'public'::regnamespace
              AND relname = 'physiotherapists'
              AND relrowsecurity = true
        )
        AND NOT EXISTS (
            SELECT 1 FROM pg_policies
            WHERE schemaname = 'public'
              AND tablename = 'physiotherapists'
              AND (policyname = 'physiotherapists_select_public' OR qual = 'true')
        )
        AND EXISTS (
            SELECT 1 FROM pg_policies
            WHERE schemaname = 'public'
              AND tablename = 'physiotherapists'
              AND policyname = 'physiotherapists_manage_own'
        )
        THEN 'PASS' ELSE 'FAIL' END,
        'Closes license/GPS leak on anon PostgREST role'

    UNION ALL

    -- 3. New tables exist with RLS enabled & deny-all policy (no USING(true))
    SELECT
        '03. New Tables & RLS',
        'all 6 new tables exist with RLS + deny-all policy',
        CASE WHEN (
            SELECT COUNT(*) FROM (
                VALUES
                    ('physio_roster'),
                    ('physio_assessments'),
                    ('physio_exercise_plans'),
                    ('physio_session_logs'),
                    ('organization_members'),
                    ('payment_refunds')
            ) AS req(tname)
            WHERE EXISTS (
                SELECT 1 FROM pg_class c
                WHERE c.relnamespace = 'public'::regnamespace
                  AND c.relname = req.tname
                  AND c.relkind = 'r'
                  AND c.relrowsecurity = true
            )
            AND EXISTS (
                SELECT 1 FROM pg_policies p
                WHERE p.schemaname = 'public'
                  AND p.tablename = req.tname
                  AND p.qual = 'false'
            )
            AND NOT EXISTS (
                SELECT 1 FROM pg_policies p
                WHERE p.schemaname = 'public'
                  AND p.tablename = req.tname
                  AND p.qual = 'true'
            )
        ) = 6 THEN 'PASS' ELSE 'FAIL' END,
        'physio_roster, physio_assessments, physio_exercise_plans, physio_session_logs, organization_members, payment_refunds'

    UNION ALL

    SELECT
        '03. New Tables & RLS',
        'physio clinical tables have key indexes',
        CASE WHEN (
            SELECT COUNT(*) FROM pg_indexes
            WHERE schemaname = 'public'
              AND indexname IN (
                  'idx_physio_roster_user_date',
                  'idx_physio_assessments_patient_created',
                  'idx_physio_assessments_physio_created',
                  'idx_physio_assessments_booking',
                  'idx_physio_assessments_consultation',
                  'idx_physio_assessments_series',
                  'idx_physio_exercise_plans_patient_created',
                  'idx_physio_exercise_plans_physio_created',
                  'idx_physio_session_logs_patient_created',
                  'idx_physio_session_logs_series',
                  'idx_org_members_org_role',
                  'idx_payment_refunds_payment'
              )
        ) = 12 THEN 'PASS' ELSE 'FAIL' END,
        'Verifies all 12 core indexes across roster, clinical, org & refund tables'

    UNION ALL

    -- 4. Role / service / provider_type CHECK constraints
    SELECT
        '04. Constraints',
        'users_role_check includes dentist, dietitian & physiotherapist',
        CASE WHEN EXISTS (
            SELECT 1 FROM pg_constraint
            WHERE conrelid = 'public.users'::regclass
              AND conname = 'users_role_check'
              AND pg_get_constraintdef(oid) LIKE '%dentist%'
              AND pg_get_constraintdef(oid) LIKE '%dietitian%'
              AND pg_get_constraintdef(oid) LIKE '%physiotherapist%'
        ) THEN 'PASS' ELSE 'FAIL' END,
        'Prevents schema_sync_patch.sql regression on dental & physio signups'

    UNION ALL

    SELECT
        '04. Constraints',
        'bookings_service_type_check includes dental & physiotherapy',
        CASE WHEN EXISTS (
            SELECT 1 FROM pg_constraint
            WHERE conrelid = 'public.bookings'::regclass
              AND conname = 'bookings_service_type_check'
              AND pg_get_constraintdef(oid) LIKE '%dental%'
              AND pg_get_constraintdef(oid) LIKE '%physiotherapy%'
              AND pg_get_constraintdef(oid) LIKE '%home_visit%'
        ) THEN 'PASS' ELSE 'FAIL' END,
        'Preserves all booking service verticals'

    UNION ALL

    SELECT
        '04. Constraints',
        'provider_quality_scores & slots include physio, dietitian, dentist',
        CASE WHEN (
            to_regclass('public.provider_quality_scores') IS NULL
            OR EXISTS (
                SELECT 1 FROM pg_constraint c
                JOIN pg_class t ON t.oid = c.conrelid
                WHERE t.relnamespace = 'public'::regnamespace
                  AND t.relname = 'provider_quality_scores'
                  AND c.conname = 'provider_quality_scores_provider_type_check'
                  AND pg_get_constraintdef(c.oid) LIKE '%physiotherapist%'
                  AND pg_get_constraintdef(c.oid) LIKE '%dietitian%'
                  AND pg_get_constraintdef(c.oid) LIKE '%dentist%'
            )
        )
        AND (
            to_regclass('public.slots') IS NULL
            OR EXISTS (
                SELECT 1 FROM pg_constraint c
                JOIN pg_class t ON t.oid = c.conrelid
                WHERE t.relnamespace = 'public'::regnamespace
                  AND t.relname = 'slots'
                  AND c.conname = 'slots_provider_type_check'
                  AND pg_get_constraintdef(c.oid) LIKE '%physiotherapist%'
                  AND pg_get_constraintdef(c.oid) LIKE '%dietitian%'
                  AND pg_get_constraintdef(c.oid) LIKE '%dentist%'
            )
        ) THEN 'PASS' ELSE 'FAIL' END,
        'Checks only tables present in this environment'

    UNION ALL

    -- 5. Bookings parity & double-booking guard
    SELECT
        '05. Bookings',
        'bookings parity columns incl. slot_seat_index & final_amount',
        CASE WHEN (
            SELECT COUNT(*) FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = 'bookings'
              AND column_name IN (
                  'series_id', 'series_day', 'series_total_days',
                  'payment_method', 'payment_status', 'service_subtype',
                  'priority', 'consultation_mode', 'final_amount', 'slot_seat_index'
              )
        ) = 10 THEN 'PASS' ELSE 'FAIL' END,
        'Supports multi-session series, payment tracking & seat-indexed slots'

    UNION ALL

    SELECT
        '05. Bookings',
        'uq_bookings_physio_live_slot_seat & zero clashes',
        CASE WHEN EXISTS (
            SELECT 1 FROM pg_indexes
            WHERE schemaname = 'public' AND indexname = 'uq_bookings_physio_live_slot_seat'
        )
        AND EXISTS (
            SELECT 1 FROM pg_indexes
            WHERE schemaname = 'public' AND indexname = 'idx_bookings_physio_queue'
        )
        AND (
            SELECT COUNT(*) FROM (
                SELECT provider_id, slot_start, slot_seat_index
                FROM public.bookings
                WHERE provider_type = 'physiotherapist'
                  AND slot_start IS NOT NULL
                  AND status NOT IN ('cancelled', 'slot_rejected', 'expired', 'no_show')
                  AND booking_kind IS DISTINCT FROM 'home_collection'
                GROUP BY provider_id, slot_start, slot_seat_index
                HAVING COUNT(*) > 1
            ) c
        ) = 0 THEN 'PASS' ELSE 'FAIL' END,
        'Race-proof backstop for both 1:1 (seat=1) and group rehab (seats 1..K)'

    UNION ALL

    -- 6. Dispatch requests
    SELECT
        '06. Dispatch',
        'dispatch_requests.is_direct + scheduling cols + partial index',
        CASE WHEN (
            SELECT COUNT(*) FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = 'dispatch_requests'
              AND column_name IN (
                  'is_direct', 'slot_time', 'duration_minutes',
                  'series_id', 'assignment_mode', 'scheduled_for', 'cancel_reason'
              )
        ) = 7
        AND EXISTS (
            SELECT 1 FROM pg_indexes
            WHERE schemaname = 'public'
              AND indexname = 'idx_dispatch_provider_mode_sched_status'
        ) THEN 'PASS' ELSE 'FAIL' END,
        'Replaces fragile estimated_distance_km IS NULL heuristic'

    UNION ALL

    -- 7. Ratings
    SELECT
        '07. Ratings',
        'provider_ratings supports online/walk-in (nullable dispatch + consultation_id)',
        CASE WHEN EXISTS (
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = 'provider_ratings'
              AND column_name = 'dispatch_request_id' AND is_nullable = 'YES'
        )
        AND EXISTS (
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = 'provider_ratings'
              AND column_name = 'consultation_id'
        )
        AND EXISTS (
            SELECT 1 FROM pg_constraint
            WHERE conrelid = 'public.provider_ratings'::regclass
              AND conname = 'provider_ratings_one_per_dispatch'
        )
        AND EXISTS (
            SELECT 1 FROM pg_indexes
            WHERE schemaname = 'public' AND indexname = 'uq_provider_ratings_booking_patient'
        )
        AND EXISTS (
            SELECT 1 FROM pg_indexes
            WHERE schemaname = 'public' AND indexname = 'uq_provider_ratings_consultation_patient'
        ) THEN 'PASS' ELSE 'FAIL' END,
        'Preserves dispatch uniqueness while guarding booking & consult ratings'

    UNION ALL

    -- 8. Payments & legacy tables preserved
    SELECT
        '08. Payments & Org',
        'payments gateway/wallet columns & organization_doctors intact',
        CASE WHEN (
            to_regclass('public.payments') IS NULL
            OR (
                SELECT COUNT(*) FROM information_schema.columns
                WHERE table_schema = 'public' AND table_name = 'payments'
                  AND column_name IN ('gateway', 'gateway_payment_id', 'wallet_credited', 'wallet_tx_id')
            ) = 4
        )
        AND to_regclass('public.organization_doctors') IS NOT NULL
        THEN 'PASS' ELSE 'FAIL' END,
        'organization_doctors and legacy refunds table remain untouched'

    UNION ALL

    -- 9. provider_directory view integrity
    SELECT
        '09. Directory View',
        'provider_directory security_invoker=on, district last, 6 branches + persona guard',
        CASE WHEN EXISTS (
            SELECT 1 FROM pg_class
            WHERE relnamespace = 'public'::regnamespace
              AND relname = 'provider_directory'
              AND relkind = 'v'
              AND (reloptions::text LIKE '%security_invoker=on%'
                   OR reloptions::text LIKE '%security_invoker=true%')
        )
        AND (
            SELECT column_name FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = 'provider_directory'
            ORDER BY ordinal_position DESC LIMIT 1
        ) = 'district'
        AND (
            SELECT CASE
                WHEN COALESCE(pg_get_viewdef(to_regclass('public.provider_directory')), '') LIKE '%organization%'
                 AND COALESCE(pg_get_viewdef(to_regclass('public.provider_directory')), '') LIKE '%doctor%'
                 AND COALESCE(pg_get_viewdef(to_regclass('public.provider_directory')), '') LIKE '%pharmacy%'
                 AND COALESCE(pg_get_viewdef(to_regclass('public.provider_directory')), '') LIKE '%dietitian%'
                 AND COALESCE(pg_get_viewdef(to_regclass('public.provider_directory')), '') LIKE '%physiotherapist%'
                 AND COALESCE(pg_get_viewdef(to_regclass('public.provider_directory')), '') LIKE '%dentist%'
                 AND COALESCE(pg_get_viewdef(to_regclass('public.provider_directory')), '') LIKE '%registrant_role%'
                 AND COALESCE(pg_get_viewdef(to_regclass('public.provider_directory')), '') LIKE '%is_active%'
                 AND COALESCE(pg_get_viewdef(to_regclass('public.provider_directory')), '') LIKE '%is_listed%'
                THEN true ELSE false END
        ) THEN 'PASS' ELSE 'FAIL' END,
        'All 6 provider branches preserved, inactive & stamped test personas excluded'

    UNION ALL

    -- 10. Physiotherapy service_catalog check
    SELECT
        '10. Service Catalog',
        'service_catalog has >= 94 active physiotherapy services',
        CASE
            WHEN to_regclass('public.service_catalog') IS NULL THEN 'WARN'
            WHEN (
                SELECT COUNT(*) FROM public.service_catalog
                WHERE category = 'physiotherapy' AND is_active = true
            ) >= 94 THEN 'PASS'
            ELSE 'WARN'
        END,
        CASE
            WHEN to_regclass('public.service_catalog') IS NULL THEN 'service_catalog table absent'
            ELSE 'Active physiotherapy rows=' || (
                SELECT COUNT(*)::text FROM public.service_catalog
                WHERE category = 'physiotherapy' AND is_active = true
            ) || ' (expected 94 from catalog_master_data.sql; task17 leaves physio untouched)'
        END

    UNION ALL

    -- 11. Unhidden @callmedex.internal non-patient test personas
    SELECT
        '11. Test Personas',
        'no unhidden @callmedex.internal non-patient accounts',
        CASE WHEN (
            SELECT COUNT(*) FROM public.users
            WHERE LOWER(COALESCE(email, '')) LIKE '%@callmedex.internal'
              AND LOWER(COALESCE(email, '')) NOT LIKE '%@patients.callmedex.internal'
              AND COALESCE(role, '') <> 'patient'
              AND COALESCE(is_active, true) = true
              AND LOWER(COALESCE(registrant_role, '')) NOT IN ('master_persona', 'test_persona', 'sandbox')
        ) = 0 THEN 'PASS' ELSE 'WARN' END,
        'Unhidden count=' || (
            SELECT COUNT(*)::text FROM public.users
            WHERE LOWER(COALESCE(email, '')) LIKE '%@callmedex.internal'
              AND LOWER(COALESCE(email, '')) NOT LIKE '%@patients.callmedex.internal'
              AND COALESCE(role, '') <> 'patient'
              AND COALESCE(is_active, true) = true
              AND LOWER(COALESCE(registrant_role, '')) NOT IN ('master_persona', 'test_persona', 'sandbox')
        ) || ' (stamp registrant_role=''test_persona'' or set is_active=false)'

    UNION ALL

    -- 12. Migration ledger entry
    SELECT
        '12. Ledger',
        'schema_migrations records task19_physiotherapist_end_to_end.sql',
        CASE
            WHEN to_regclass('public.schema_migrations') IS NULL THEN 'WARN'
            WHEN EXISTS (
                SELECT 1 FROM public.schema_migrations
                WHERE filename = 'task19_physiotherapist_end_to_end.sql'
            ) THEN 'PASS'
            ELSE 'FAIL'
        END,
        'Tracks migration execution across staging and production environments'

    UNION ALL

    -- 13. Phase 7 Hardening (task20)
    SELECT
        '13. Phase 7 Hardening',
        'wallet_transactions double-payout & clawback unique indexes + reason CHECK',
        CASE WHEN to_regclass('public.wallet_transactions') IS NULL THEN 'WARN'
        WHEN EXISTS (
            SELECT 1 FROM pg_indexes
            WHERE schemaname = 'public' AND indexname = 'uq_wallet_tx_booking_service_payout'
        )
        AND EXISTS (
            SELECT 1 FROM pg_indexes
            WHERE schemaname = 'public' AND indexname = 'uq_wallet_tx_booking_refund_clawback'
        )
        AND EXISTS (
            SELECT 1 FROM pg_constraint
            WHERE conrelid = 'public.wallet_transactions'::regclass
              AND conname = 'wallet_transactions_reason_check'
              AND pg_get_constraintdef(oid) LIKE '%refund_clawback%'
        ) THEN 'PASS' ELSE 'FAIL' END,
        'Prevents concurrent double-payouts and duplicate refund clawbacks'

    UNION ALL

    SELECT
        '13. Phase 7 Hardening',
        'settlements_status_check includes pending_payout',
        CASE WHEN to_regclass('public.settlements') IS NULL THEN 'WARN'
        WHEN EXISTS (
            SELECT 1 FROM pg_constraint
            WHERE conrelid = 'public.settlements'::regclass
              AND conname = 'settlements_status_check'
              AND pg_get_constraintdef(oid) LIKE '%pending_payout%'
        ) THEN 'PASS' ELSE 'FAIL' END,
        'Allows honest pending_payout settlement queueing before real payout confirmation'

    UNION ALL

    SELECT
        '13. Phase 7 Hardening',
        'payment_refunds partial unique indexes present',
        CASE WHEN to_regclass('public.payment_refunds') IS NULL THEN 'FAIL'
        WHEN EXISTS (
            SELECT 1 FROM pg_indexes
            WHERE schemaname = 'public' AND indexname = 'uq_payment_refunds_active_payment_booking'
        )
        AND EXISTS (
            SELECT 1 FROM pg_indexes
            WHERE schemaname = 'public' AND indexname = 'uq_payment_refunds_gateway_refund_id'
        ) THEN 'PASS' ELSE 'FAIL' END,
        'Prevents concurrent duplicate active refunds and duplicate gateway_refund_id rows'

    UNION ALL

    SELECT
        '13. Phase 7 Hardening',
        'provider_directory excludes owner_email & @callmedex.internal non-patients',
        CASE WHEN (
            COALESCE(pg_get_viewdef(to_regclass('public.provider_directory')), '') LIKE '%chaitanyakumarf11@gmail.com%'
            AND COALESCE(pg_get_viewdef(to_regclass('public.provider_directory')), '') LIKE '%@callmedex.internal%'
            AND COALESCE(pg_get_viewdef(to_regclass('public.provider_directory')), '') LIKE '%@patients.callmedex.internal%'
            AND COALESCE(pg_get_viewdef(to_regclass('public.provider_directory')), '') LIKE '%registrant_role%'
        ) THEN 'PASS' ELSE 'FAIL' END,
        'Mirrors backend is_test_persona() at the SQL view layer'

    UNION ALL

    SELECT
        '13. Phase 7 Hardening',
        'DPDP retention: ON DELETE RESTRICT on clinical & refund users(id) FKs',
        CASE WHEN (
            SELECT COUNT(*) FROM pg_constraint c
            JOIN pg_class tbl ON tbl.oid = c.conrelid
            JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
            WHERE tbl.relnamespace = 'public'::regnamespace
              AND c.contype = 'f'
              AND array_length(c.conkey, 1) = 1
              AND c.confrelid = 'public.users'::regclass
              AND c.confdeltype = 'r'
              AND (tbl.relname, a.attname) IN (
                  ('physio_assessments', 'patient_id'),
                  ('physio_assessments', 'physio_user_id'),
                  ('physio_exercise_plans', 'patient_id'),
                  ('physio_exercise_plans', 'physio_user_id'),
                  ('physio_session_logs', 'patient_id'),
                  ('physio_session_logs', 'physio_user_id'),
                  ('payment_refunds', 'patient_id')
              )
        ) = 7 THEN 'PASS' ELSE 'FAIL' END,
        'Prevents deleting a user from wiping clinical rehab or refund audit records'

    UNION ALL

    SELECT
        '13. Phase 7 Hardening',
        'ROM 0..360 CHECK constraints on assessments & session logs',
        CASE WHEN EXISTS (
            SELECT 1 FROM pg_constraint
            WHERE conrelid = 'public.physio_assessments'::regclass
              AND conname = 'physio_assessments_rom_measured_deg_check'
        )
        AND EXISTS (
            SELECT 1 FROM pg_constraint
            WHERE conrelid = 'public.physio_assessments'::regclass
              AND conname = 'physio_assessments_rom_normal_deg_check'
        )
        AND EXISTS (
            SELECT 1 FROM pg_constraint
            WHERE conrelid = 'public.physio_session_logs'::regclass
              AND conname = 'physio_session_logs_rom_deg_check'
        ) THEN 'PASS' ELSE 'FAIL' END,
        'Rejects negative or >360 degree ROM measurements'

    UNION ALL

    SELECT
        '13. Phase 7 Hardening',
        'provider_commission_receivables table with deny-all RLS & trigger',
        CASE WHEN EXISTS (
            SELECT 1 FROM pg_class c
            WHERE c.relnamespace = 'public'::regnamespace
              AND c.relname = 'provider_commission_receivables'
              AND c.relkind = 'r'
              AND c.relrowsecurity = true
        )
        AND EXISTS (
            SELECT 1 FROM pg_policies p
            WHERE p.schemaname = 'public'
              AND p.tablename = 'provider_commission_receivables'
              AND p.qual = 'false'
        )
        AND EXISTS (
            SELECT 1 FROM pg_trigger tg
            WHERE tg.tgrelid = 'public.provider_commission_receivables'::regclass
              AND tg.tgname = 'trg_provider_commission_receivables_updated_at'
        ) THEN 'PASS' ELSE 'FAIL' END,
        'Tracks 20% commission owed on cash_on_visit bookings'

    UNION ALL

    SELECT
        '13. Phase 7 Hardening',
        'physio_roster.max_jobs default aligned to 8',
        CASE WHEN (
            SELECT column_default FROM information_schema.columns
            WHERE table_schema = 'public'
              AND table_name = 'physio_roster'
              AND column_name = 'max_jobs'
        ) LIKE '8%' THEN 'PASS' ELSE 'FAIL' END,
        'Matches physiotherapists.max_daily_home_visits default (8)'

    UNION ALL

    SELECT
        '13. Phase 7 Hardening',
        'schema_migrations records task20_physio_hardening_constraints.sql',
        CASE
            WHEN to_regclass('public.schema_migrations') IS NULL THEN 'WARN'
            WHEN EXISTS (
                SELECT 1 FROM public.schema_migrations
                WHERE filename = 'task20_physio_hardening_constraints.sql'
            ) THEN 'PASS'
            ELSE 'FAIL'
        END,
        'Tracks Phase 7 hardening migration execution'

    UNION ALL

    -- 14. Phase 7.1 Closure (task21)
    SELECT
        '14. Phase 7.1 Closure',
        'wallet_transactions.settlement_id & uq_wallet_tx_settlement_debit',
        CASE WHEN to_regclass('public.wallet_transactions') IS NULL THEN 'WARN'
        WHEN EXISTS (
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = 'public'
              AND table_name = 'wallet_transactions'
              AND column_name = 'settlement_id'
        )
        AND EXISTS (
            SELECT 1 FROM pg_indexes
            WHERE schemaname = 'public'
              AND indexname = 'uq_wallet_tx_settlement_debit'
        ) THEN 'PASS' ELSE 'FAIL' END,
        'Prevents retried confirm-transfer calls from double-debiting provider wallets'

    UNION ALL

    SELECT
        '14. Phase 7.1 Closure',
        'schema_migrations records task21_settlement_wallet_idempotency.sql',
        CASE
            WHEN to_regclass('public.schema_migrations') IS NULL THEN 'WARN'
            WHEN EXISTS (
                SELECT 1 FROM public.schema_migrations
                WHERE filename = 'task21_settlement_wallet_idempotency.sql'
            ) THEN 'PASS'
            ELSE 'FAIL'
        END,
        'Tracks Phase 7.1 settlement wallet idempotency migration execution'

    UNION ALL

    -- 15. Phase B-D Payments, Merchant QR, Accounts Role & Payout Details
    SELECT
        '15. Payments & Accounts',
        'payments supports merchant_upi_qr, verification_pending & uq_payments_utr_number',
        CASE WHEN to_regclass('public.payments') IS NULL THEN 'WARN'
        WHEN EXISTS (
            SELECT 1 FROM pg_constraint c
            WHERE c.conrelid = 'public.payments'::regclass
              AND c.conname = 'payments_status_check'
              AND pg_get_constraintdef(c.oid) LIKE '%verification_pending%'
              AND pg_get_constraintdef(c.oid) LIKE '%rejected%'
        )
        AND EXISTS (
            SELECT 1 FROM pg_constraint c
            WHERE c.conrelid = 'public.payments'::regclass
              AND c.conname = 'payments_gateway_check'
              AND pg_get_constraintdef(c.oid) LIKE '%merchant_upi_qr%'
        )
        AND EXISTS (
            SELECT 1 FROM pg_indexes
            WHERE schemaname = 'public'
              AND indexname = 'uq_payments_utr_number'
        ) THEN 'PASS' ELSE 'FAIL' END,
        'Phase B Merchant UPI QR rail & active UTR uniqueness guard'

    UNION ALL

    SELECT
        '15. Payments & Accounts',
        'payment_refunds supports merchant_upi_qr & manual_pending',
        CASE WHEN to_regclass('public.payment_refunds') IS NULL THEN 'WARN'
        WHEN EXISTS (
            SELECT 1 FROM pg_constraint c
            WHERE c.conrelid = 'public.payment_refunds'::regclass
              AND c.conname = 'payment_refunds_gateway_check'
              AND pg_get_constraintdef(c.oid) LIKE '%merchant_upi_qr%'
        )
        AND EXISTS (
            SELECT 1 FROM pg_constraint c
            WHERE c.conrelid = 'public.payment_refunds'::regclass
              AND c.conname = 'payment_refunds_status_check'
              AND pg_get_constraintdef(c.oid) LIKE '%manual_pending%'
        ) THEN 'PASS' ELSE 'FAIL' END,
        'Manual UPI QR refunds tracked separately from gateway API refunds'

    UNION ALL

    SELECT
        '15. Payments & Accounts',
        'users_role_check includes dedicated accounts role',
        CASE WHEN EXISTS (
            SELECT 1 FROM pg_constraint c
            WHERE c.conrelid = 'public.users'::regclass
              AND c.conname = 'users_role_check'
              AND pg_get_constraintdef(c.oid) LIKE '%accounts%'
        ) THEN 'PASS' ELSE 'FAIL' END,
        'Finance / Settlement Staff role isolated from clinic front-desk staff'

    UNION ALL

    SELECT
        '15. Payments & Accounts',
        'provider_payout_accounts table with deny-all RLS & trigger',
        CASE WHEN EXISTS (
            SELECT 1 FROM pg_class c
            WHERE c.relnamespace = 'public'::regnamespace
              AND c.relname = 'provider_payout_accounts'
              AND c.relkind = 'r'
              AND c.relrowsecurity = true
        )
        AND EXISTS (
            SELECT 1 FROM pg_policies p
            WHERE p.schemaname = 'public'
              AND p.tablename = 'provider_payout_accounts'
              AND p.qual = 'false'
        )
        AND EXISTS (
            SELECT 1 FROM pg_trigger tg
            WHERE tg.tgrelid = 'public.provider_payout_accounts'::regclass
              AND tg.tgname = 'trg_provider_payout_accounts_updated_at'
        ) THEN 'PASS' ELSE 'FAIL' END,
        'Stores masked & encrypted provider settlement payout accounts'

    UNION ALL

    SELECT
        '15. Payments & Accounts',
        'schema_migrations records task22 & task23',
        CASE
            WHEN to_regclass('public.schema_migrations') IS NULL THEN 'WARN'
            WHEN (
                SELECT COUNT(*) FROM public.schema_migrations
                WHERE filename IN (
                    'task22_merchant_qr_and_unified_wallet.sql',
                    'task23_accounts_role_and_payout_details.sql'
                )
            ) = 2 THEN 'PASS'
            ELSE 'FAIL'
        END,
        'Tracks Phase B & Phase D migration execution'

    UNION ALL

    -- 16. Merchant UPI QR Two-Step Verification Hardening (task25)
    SELECT
        '16. QR Verification Hardening',
        'payments carries bank-audit, retry, cancel & SLA columns (8 cols)',
        CASE WHEN to_regclass('public.payments') IS NULL THEN 'WARN'
        WHEN (
            SELECT COUNT(*) FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = 'payments'
              AND column_name IN (
                  'bank_statement_checked', 'bank_credit_date', 'bank_statement_ref',
                  'rejection_code', 'attempt_number', 'cancelled_while_pending',
                  'sla_warning_sent_at', 'sla_breached_sent_at'
              )
        ) = 8
        AND EXISTS (
            SELECT 1 FROM pg_indexes
            WHERE schemaname = 'public'
              AND indexname = 'idx_payments_qr_sla_pending'
        )
        AND EXISTS (
            SELECT 1 FROM pg_indexes
            WHERE schemaname = 'public'
              AND indexname = 'idx_payments_booking_gateway_status'
        )
        AND EXISTS (
            SELECT 1 FROM pg_indexes
            WHERE schemaname = 'public'
              AND indexname = 'uq_payments_utr_number'
        ) THEN 'PASS' ELSE 'FAIL' END,
        'Verifies task25 audit fields, FIFO SLA index, and active UTR unique index'

    UNION ALL

    SELECT
        '16. QR Verification Hardening',
        'schema_migrations records task25_merchant_qr_verification_hardening.sql',
        CASE
            WHEN to_regclass('public.schema_migrations') IS NULL THEN 'WARN'
            WHEN EXISTS (
                SELECT 1 FROM public.schema_migrations
                WHERE filename = 'task25_merchant_qr_verification_hardening.sql'
            ) THEN 'PASS'
            ELSE 'FAIL'
        END,
        'Tracks task25 two-step Merchant UPI QR hardening migration execution'
)
SELECT category, check_name, status, details
FROM audit_items
ORDER BY category, check_name;

-- ============================================================================
-- OPTIONAL READ-ONLY INSPECTION QUERIES (run separately if any check warns/fails)
-- ============================================================================
-- 1. Unhidden internal non-patient test personas:
--    SELECT id, full_name, email, role, registrant_role, is_active
--      FROM public.users
--     WHERE LOWER(COALESCE(email, '')) LIKE '%@callmedex.internal'
--       AND LOWER(COALESCE(email, '')) NOT LIKE '%@patients.callmedex.internal'
--       AND COALESCE(role, '') <> 'patient'
--       AND COALESCE(is_active, true) = true
--       AND LOWER(COALESCE(registrant_role, '')) NOT IN ('master_persona', 'test_persona', 'sandbox');
--
-- 2. Orphan consultations.doctor_id rows blocking FK validation:
--    SELECT c.id, c.doctor_id, c.patient_id, c.booking_id, c.status, c.created_at
--      FROM public.consultations c
--     WHERE c.doctor_id IS NOT NULL
--       AND NOT EXISTS (SELECT 1 FROM public.users u WHERE u.id = c.doctor_id);
--
-- 3. Duplicate physiotherapists.user_id rows:
--    SELECT user_id, COUNT(*), array_agg(id ORDER BY created_at) AS profile_ids
--      FROM public.physiotherapists
--     WHERE user_id IS NOT NULL
--     GROUP BY user_id
--    HAVING COUNT(*) > 1;
--
-- 4. Duplicate live physiotherapist booking slots:
--    SELECT provider_id, slot_start, slot_seat_index, array_agg(id ORDER BY created_at) AS booking_ids
--      FROM public.bookings
--     WHERE provider_type = 'physiotherapist'
--       AND slot_start IS NOT NULL
--       AND status NOT IN ('cancelled', 'slot_rejected', 'expired', 'no_show')
--       AND booking_kind IS DISTINCT FROM 'home_collection'
--     GROUP BY provider_id, slot_start, slot_seat_index
--    HAVING COUNT(*) > 1;
--
-- 5. Confirm zero permissive USING(true) policies on physio/sensitive tables:
--    SELECT tablename, policyname, cmd, roles, qual, with_check
--      FROM pg_policies
--     WHERE schemaname = 'public'
--       AND tablename IN (
--           'physiotherapists', 'physio_roster', 'physio_assessments',
--           'physio_exercise_plans', 'physio_session_logs',
--           'organization_members', 'payment_refunds'
--       )
--     ORDER BY tablename, policyname;
--
-- 6. Verify provider_directory row counts by vertical:
--    SELECT provider_type, verification_status, COUNT(*)
--      FROM public.provider_directory
--     GROUP BY 1, 2
--     ORDER BY 1, 2;
