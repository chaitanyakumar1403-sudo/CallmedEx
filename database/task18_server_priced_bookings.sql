-- ============================================================================
-- Migration: task18_server_priced_bookings.sql
-- Description: bookings.final_amount holds the amount the SERVER priced
--              (lab / imaging / package bookings in bookings.create_booking,
--              nurse visits in nurse_dispatch). PaymentService bills it ahead of
--              any client-sent figure. The code already reads this column; no
--              earlier migration in the repo declared it.
-- Idempotent: safe to re-run.
-- ============================================================================
BEGIN;

ALTER TABLE bookings ADD COLUMN IF NOT EXISTS final_amount NUMERIC(10,2);

INSERT INTO schema_migrations (filename, applied_by, notes)
VALUES ('task18_server_priced_bookings.sql', current_user,
        'bookings.final_amount = server-priced amount billed at checkout')
ON CONFLICT (filename) DO NOTHING;

COMMIT;
