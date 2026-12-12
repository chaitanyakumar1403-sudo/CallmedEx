-- Doorstep-OTP columns used by app/services/otp.py that no earlier migration
-- created. IF NOT EXISTS makes this a no-op where they already exist.
ALTER TABLE dispatch_requests
    ADD COLUMN IF NOT EXISTS verification_otp TEXT,
    ADD COLUMN IF NOT EXISTS otp_hash TEXT,
    ADD COLUMN IF NOT EXISTS otp_generated_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS otp_verified BOOLEAN DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS otp_verified_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS otp_active BOOLEAN DEFAULT TRUE,
    ADD COLUMN IF NOT EXISTS otp_attempts INTEGER DEFAULT 0,
    ADD COLUMN IF NOT EXISTS otp_locked_until TIMESTAMPTZ;
