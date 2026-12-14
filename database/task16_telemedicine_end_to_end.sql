-- ============================================================================
-- Migration: task16_telemedicine_end_to_end.sql
-- Description: End-to-End Video Consultation Pre-Intake, Patient Document
--              Attachments, and Persisted Digital e-Prescription Fields.
--
-- 1. consultation_attachments:
--    Stores photos/PDFs uploaded by patients before or during a video
--    consultation (prior prescriptions, lab reports, symptom photos).
--    Files live in private Supabase Storage; signed URLs are minted on read.
--
-- 2. consultations columns:
--    - video_room_name, chief_complaint, intake_data (structured concerns,
--      vitals, allergies, active medications)
--    - ai_diagnosis, ai_medicines, ai_investigations, ai_advice,
--      followup_in_days, clinical_notes, vitals_recorded
--    - prescription_json, rx_sent_at, rx_sent_to_email
--
-- Idempotent; safe to re-run.
-- ============================================================================

BEGIN;

-- ─── 1. Extend consultations table ──────────────────────────────────────────
ALTER TABLE consultations ADD COLUMN IF NOT EXISTS video_room_name TEXT DEFAULT '';
ALTER TABLE consultations ADD COLUMN IF NOT EXISTS chief_complaint TEXT DEFAULT '';
ALTER TABLE consultations ADD COLUMN IF NOT EXISTS intake_data JSONB DEFAULT '{}'::jsonb;
ALTER TABLE consultations ADD COLUMN IF NOT EXISTS ai_diagnosis TEXT DEFAULT '';
ALTER TABLE consultations ADD COLUMN IF NOT EXISTS ai_medicines JSONB DEFAULT '[]'::jsonb;
ALTER TABLE consultations ADD COLUMN IF NOT EXISTS ai_investigations JSONB DEFAULT '[]'::jsonb;
ALTER TABLE consultations ADD COLUMN IF NOT EXISTS ai_advice JSONB DEFAULT '[]'::jsonb;
ALTER TABLE consultations ADD COLUMN IF NOT EXISTS followup_in_days INT;
ALTER TABLE consultations ADD COLUMN IF NOT EXISTS clinical_notes TEXT DEFAULT '';
ALTER TABLE consultations ADD COLUMN IF NOT EXISTS vitals_recorded JSONB DEFAULT '{}'::jsonb;
ALTER TABLE consultations ADD COLUMN IF NOT EXISTS prescription_json JSONB DEFAULT '{}'::jsonb;
ALTER TABLE consultations ADD COLUMN IF NOT EXISTS rx_sent_at TIMESTAMPTZ;
ALTER TABLE consultations ADD COLUMN IF NOT EXISTS rx_sent_to_email TEXT DEFAULT '';

-- Ensure status constraint supports full lifecycle
ALTER TABLE consultations DROP CONSTRAINT IF EXISTS consultations_status_check;
ALTER TABLE consultations ADD CONSTRAINT consultations_status_check
  CHECK (status IN ('scheduled', 'waiting', 'in_progress', 'ended', 'completed', 'cancelled'));

CREATE INDEX IF NOT EXISTS idx_consultations_booking_id
    ON consultations(booking_id) WHERE booking_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_consultations_patient_created
    ON consultations(patient_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_consultations_doctor_created
    ON consultations(doctor_id, created_at DESC);

-- ─── 2. Consultation Attachments (Prescriptions, Reports, Symptom Photos) ─
CREATE TABLE IF NOT EXISTS consultation_attachments (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    consultation_id UUID REFERENCES consultations(id) ON DELETE CASCADE,
    booking_id UUID REFERENCES bookings(id) ON DELETE CASCADE,
    patient_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    uploaded_by UUID REFERENCES users(id) ON DELETE SET NULL,
    category TEXT NOT NULL DEFAULT 'other'
        CHECK (category IN ('prescription', 'lab_report', 'symptom_photo', 'other')),
    title TEXT DEFAULT '',
    notes TEXT DEFAULT '',
    file_path TEXT NOT NULL,
    mime_type TEXT DEFAULT '',
    file_size_bytes INT DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_consult_attachments_booking
    ON consultation_attachments(booking_id, created_at DESC) WHERE booking_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_consult_attachments_consult
    ON consultation_attachments(consultation_id, created_at DESC) WHERE consultation_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_consult_attachments_patient
    ON consultation_attachments(patient_id, created_at DESC);

-- Deny-all RLS matching backend service-role architecture (AGENTS.md #2)
ALTER TABLE public.consultation_attachments ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Deny all access" ON public.consultation_attachments;
CREATE POLICY "Deny all access" ON public.consultation_attachments
    FOR ALL TO public USING (false) WITH CHECK (false);

INSERT INTO schema_migrations (filename, applied_by, notes)
VALUES (
    'task16_telemedicine_end_to_end.sql',
    'antigravity',
    'Adds consultation_attachments table and structured intake/e-prescription columns on consultations.'
)
ON CONFLICT (filename) DO NOTHING;

COMMIT;

NOTIFY pgrst, 'reload schema';
