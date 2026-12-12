-- Allow nurse home-visit bookings to record their kind. Safe to re-run.
ALTER TABLE bookings DROP CONSTRAINT IF EXISTS bookings_booking_kind_check;
ALTER TABLE bookings ADD CONSTRAINT bookings_booking_kind_check
    CHECK (booking_kind IN ('legacy', 'home_collection', 'walk_in', 'nurse_visit'));
