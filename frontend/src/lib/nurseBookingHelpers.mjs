/**
 * Pure helpers for CallMedex Home Nursing booking, payment config resolution,
 * and bedside vitals parsing/validation.
 */

export function isPaymentOptionAvailable(method, cfg, serviceKey = "nurse_visit") {
  if (!cfg) return false;
  if (!cfg.payments_enabled) return method === "test_bypass";
  const upfrontRequired = Boolean(cfg.require_upfront_payment?.[serviceKey]);
  switch (method) {
    case "razorpay":
      return Boolean(
        cfg.online_razorpay_enabled &&
        (cfg.razorpay_configured !== false || cfg.testing_bypass_enabled)
      );
    case "cashfree":
      return Boolean(cfg.cashfree_enabled && cfg.cashfree_configured);
    case "phonepe":
      return Boolean(cfg.phonepe_enabled && cfg.phonepe_configured);
    case "merchant_upi_qr":
      return Boolean(cfg.merchant_qr_enabled);
    case "cash":
      return Boolean(cfg.cash_on_visit_enabled && (!upfrontRequired || cfg.testing_bypass_enabled));
    case "test_bypass":
      return Boolean(cfg.testing_bypass_enabled);
    default:
      return false;
  }
}

export function defaultLiveMethodForService(cfg, serviceKey = "nurse_visit") {
  if (!cfg) return "cash";
  if (cfg.online_razorpay_enabled && cfg.razorpay_configured !== false) return "razorpay";
  if (cfg.cashfree_enabled && cfg.cashfree_configured) return "cashfree";
  if (cfg.phonepe_enabled && cfg.phonepe_configured) return "phonepe";
  if (cfg.merchant_qr_enabled) return "merchant_upi_qr";
  const upfrontRequired = Boolean(cfg.require_upfront_payment?.[serviceKey]);
  if (cfg.cash_on_visit_enabled && (!upfrontRequired || cfg.testing_bypass_enabled)) return "cash";
  return "cash";
}

/**
 * Resolve the effective SelectedPaymentMethod when server payment config arrives.
 * Guarantees sticky "test_bypass" is ALWAYS cleared once testing_bypass_enabled === false.
 */
export function resolvePaymentMethodForConfig(prevMethod, cfg, serviceKey = "nurse_visit") {
  if (!cfg || !cfg.loaded) return prevMethod;
  if (!cfg.payments_enabled) return "test_bypass";

  if (!cfg.testing_bypass_enabled) {
    if (prevMethod === "test_bypass" || !isPaymentOptionAvailable(prevMethod, cfg, serviceKey)) {
      return defaultLiveMethodForService(cfg, serviceKey);
    }
    return prevMethod;
  }

  // Testing bypass is explicitly ON by server config
  if (prevMethod === "razorpay" && cfg.razorpay_configured === false) {
    return "test_bypass";
  }
  if (isPaymentOptionAvailable(prevMethod, cfg, serviceKey)) {
    return prevMethod;
  }
  if (cfg.razorpay_configured === false) {
    return "test_bypass";
  }
  return defaultLiveMethodForService(cfg, serviceKey);
}

/**
 * Compute accurate submit button copy for /booking/nurse Step 4.
 */
export function getNurseSubmitLabel({ submitting, payConfig, paymentMethod, totalAmount }) {
  if (submitting) return "Confirming & Dispatching…";
  if (!payConfig?.loaded) return "Loading payment options…";
  if (
    !payConfig.payments_enabled ||
    (payConfig.testing_bypass_enabled && paymentMethod === "test_bypass")
  ) {
    return "Confirm Test Booking & Dispatch Nurse";
  }
  if (paymentMethod === "cash") return "Confirm & Dispatch Nurse";
  if (paymentMethod === "merchant_upi_qr") {
    return `Pay via UPI QR (₹${totalAmount}) & Dispatch Nurse`;
  }
  return `Pay ₹${totalAmount} & Dispatch Nurse`;
}

/**
 * Parse and validate nurse bedside vitals before sending to /api/nurse/sessions/{id}/complete.
 * Accepts string inputs from VitalsModal ({ bp, pulse, temp, spo2 }).
 */
export function parseAndValidateVitals(raw) {
  const out = {};
  const v = raw && typeof raw === "object" ? raw : {};

  const bpRaw = String(v.bp ?? "").trim();
  if (bpRaw) {
    const m = bpRaw.match(/^(\d{2,3})\s*\/\s*(\d{2,3})$/);
    if (!m) {
      return { ok: false, error: "Blood pressure must be formatted as systolic/diastolic (e.g. 120/80)." };
    }
    const sys = Number(m[1]);
    const dia = Number(m[2]);
    if (!Number.isFinite(sys) || sys < 40 || sys > 300) {
      return { ok: false, error: "Systolic BP must be between 40 and 300 mmHg." };
    }
    if (!Number.isFinite(dia) || dia < 20 || dia > 200) {
      return { ok: false, error: "Diastolic BP must be between 20 and 200 mmHg." };
    }
    if (sys <= dia) {
      return { ok: false, error: "Systolic BP must be greater than diastolic BP." };
    }
    out.bp_systolic = sys;
    out.bp_diastolic = dia;
  }

  const numericSpecs = [
    ["pulse", "heart_rate", 20, 260, "Pulse rate (bpm)"],
    ["temp", "temperature_f", 85, 115, "Body temperature (°F)"],
    ["spo2", "spo2", 0, 100, "SpO2 (%)"],
  ];
  for (const [srcKey, dstKey, lo, hi, label] of numericSpecs) {
    const s = String(v[srcKey] ?? "").trim();
    if (!s) continue;
    const n = Number(s);
    if (!Number.isFinite(n)) {
      return { ok: false, error: `${label} must be a valid number.` };
    }
    if (n < lo || n > hi) {
      return { ok: false, error: `${label} must be between ${lo} and ${hi}.` };
    }
    out[dstKey] = n;
  }

  return { ok: true, vitals: out };
}
