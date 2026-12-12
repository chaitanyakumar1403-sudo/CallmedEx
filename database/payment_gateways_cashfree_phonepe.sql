-- Cashfree + PhonePe gateways (idempotent).
-- Our merchant order id lives in payments.receipt_number; the gateway's own
-- transaction id lands in gateway_payment_id on capture.
ALTER TABLE payments ADD COLUMN IF NOT EXISTS gateway_payment_id TEXT;
CREATE INDEX IF NOT EXISTS idx_payments_receipt_number ON payments(receipt_number);

-- Both gateways ship OFF; the owner enables them from Admin > Payments.
UPDATE platform_settings
SET value = value || '{"cashfree_enabled": false, "phonepe_enabled": false}'::jsonb
WHERE key = 'payment_controls'
  AND NOT (value ? 'cashfree_enabled');
