-- ============================================================================
-- Platform Admin Payment Controls & Testing Mode Toggle
-- Idempotent seed into existing platform_settings table
-- ============================================================================

INSERT INTO platform_settings (key, value, description)
VALUES (
  'payment_controls',
  '{
    "payments_enabled": true,
    "testing_bypass_enabled": true,
    "online_razorpay_enabled": true,
    "cash_on_visit_enabled": true,
    "show_payment_options": true,
    "show_price_breakdown": true,
    "platform_fee_percent": 20,
    "require_upfront_payment": {
      "nurse_visit": false,
      "lab_test": false,
      "consultation": false,
      "therapy": false,
      "pharmacy": false
    }
  }'::jsonb,
  'Platform Admin payment switches: testing bypass, online Razorpay, cash on visit, UI display, and upfront enforcement.'
)
ON CONFLICT (key) DO NOTHING;
