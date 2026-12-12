-- Processing-centre control over its phlebotomists: active / paused / suspended.
-- Paused or suspended collectors get no new home collections. Safe to re-run.
ALTER TABLE phlebotomists ADD COLUMN IF NOT EXISTS pc_status TEXT NOT NULL DEFAULT 'active';
DO $$ BEGIN
  ALTER TABLE phlebotomists ADD CONSTRAINT phlebotomists_pc_status_check
    CHECK (pc_status IN ('active', 'paused', 'suspended'));
EXCEPTION WHEN duplicate_object THEN NULL; END $$;
CREATE INDEX IF NOT EXISTS idx_phlebotomists_centre_status
  ON phlebotomists (processing_center_id, pc_status);
