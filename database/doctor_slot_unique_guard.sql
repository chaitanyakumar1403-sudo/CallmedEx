-- One live booking per doctor slot (race-proof backstop for the check in
-- bookings.create_booking). Idempotent.
--
-- STEP 1 (read-only): any existing clashes must be resolved first, or STEP 2 fails.
SELECT provider_id, slot_start, array_agg(id ORDER BY created_at) AS booking_ids
  FROM bookings
 WHERE provider_type = 'doctor'
   AND slot_id::text NOT LIKE '%|pending'
   AND status NOT IN ('cancelled', 'slot_rejected', 'expired')
 GROUP BY provider_id, slot_start
HAVING COUNT(*) > 1;

-- STEP 2
CREATE UNIQUE INDEX IF NOT EXISTS uq_bookings_doctor_live_slot
    ON bookings (provider_id, slot_start)
 WHERE provider_type = 'doctor'
   AND slot_id::text NOT LIKE '%|pending'
   AND status NOT IN ('cancelled', 'slot_rejected', 'expired');
