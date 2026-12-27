import { test } from "node:test";
import assert from "node:assert/strict";
import {
  getNurseSubmitLabel,
  parseAndValidateVitals,
  resolvePaymentMethodForConfig,
} from "../src/lib/nurseBookingHelpers.mjs";

test("payment method transitions cleanly from unloaded state to merchant_upi_qr without sticky test_bypass", () => {
  const unloaded = {
    loaded: false,
    payments_enabled: true,
    testing_bypass_enabled: false,
    online_razorpay_enabled: true,
    cash_on_visit_enabled: true,
  };
  assert.equal(resolvePaymentMethodForConfig("razorpay", unloaded, "nurse_visit"), "razorpay");

  const prodQrOnly = {
    loaded: true,
    payments_enabled: true,
    testing_bypass_enabled: false,
    online_razorpay_enabled: false,
    razorpay_configured: false,
    cashfree_enabled: false,
    phonepe_enabled: false,
    merchant_qr_enabled: true,
    cash_on_visit_enabled: false,
  };
  assert.equal(resolvePaymentMethodForConfig("test_bypass", prodQrOnly, "nurse_visit"), "merchant_upi_qr");
  assert.equal(resolvePaymentMethodForConfig("razorpay", prodQrOnly, "nurse_visit"), "merchant_upi_qr");
  assert.equal(resolvePaymentMethodForConfig("cash", prodQrOnly, "nurse_visit"), "merchant_upi_qr");

  assert.equal(
    getNurseSubmitLabel({
      submitting: false,
      payConfig: unloaded,
      paymentMethod: "razorpay",
      totalAmount: 200,
    }),
    "Loading payment options…",
  );
  assert.equal(
    getNurseSubmitLabel({
      submitting: false,
      payConfig: prodQrOnly,
      paymentMethod: "merchant_upi_qr",
      totalAmount: 200,
    }),
    "Pay via UPI QR (₹200) & Dispatch Nurse",
  );
});

test("testing mode label appears only when payments waived or testing bypass explicitly selected", () => {
  const testingCfg = {
    loaded: true,
    payments_enabled: true,
    testing_bypass_enabled: true,
    online_razorpay_enabled: true,
    razorpay_configured: false,
    merchant_qr_enabled: true,
    cash_on_visit_enabled: true,
  };
  // User explicitly chose merchant_upi_qr even while testing bypass is enabled: must preserve choice
  assert.equal(resolvePaymentMethodForConfig("merchant_upi_qr", testingCfg, "nurse_visit"), "merchant_upi_qr");
  assert.equal(
    getNurseSubmitLabel({
      submitting: false,
      payConfig: testingCfg,
      paymentMethod: "merchant_upi_qr",
      totalAmount: 200,
    }),
    "Pay via UPI QR (₹200) & Dispatch Nurse",
  );
  assert.equal(
    getNurseSubmitLabel({
      submitting: false,
      payConfig: testingCfg,
      paymentMethod: "test_bypass",
      totalAmount: 200,
    }),
    "Confirm Test Booking & Dispatch Nurse",
  );
  assert.equal(
    getNurseSubmitLabel({
      submitting: false,
      payConfig: { ...testingCfg, payments_enabled: false },
      paymentMethod: "cash",
      totalAmount: 200,
    }),
    "Confirm Test Booking & Dispatch Nurse",
  );
});

test("parseAndValidateVitals parses valid readings and rejects malformed or inverted BP", () => {
  assert.deepEqual(
    parseAndValidateVitals({ bp: "120/80", pulse: "74", temp: "98.6", spo2: "98" }),
    {
      ok: true,
      vitals: { bp_systolic: 120, bp_diastolic: 80, heart_rate: 74, temperature_f: 98.6, spo2: 98 },
    },
  );
  assert.deepEqual(parseAndValidateVitals({ bp: "", pulse: "", temp: "", spo2: "" }), {
    ok: true,
    vitals: {},
  });
  assert.equal(parseAndValidateVitals({ bp: "80/120" }).ok, false);
  assert.equal(parseAndValidateVitals({ bp: "abc" }).ok, false);
  assert.equal(parseAndValidateVitals({ bp: "120" }).ok, false);
  assert.equal(parseAndValidateVitals({ spo2: "105" }).ok, false);
  assert.equal(parseAndValidateVitals({ temp: "130" }).ok, false);
  assert.equal(parseAndValidateVitals({ pulse: "10" }).ok, false);
});
