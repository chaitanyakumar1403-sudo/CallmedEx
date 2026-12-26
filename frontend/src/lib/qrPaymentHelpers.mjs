/**
 * Pure helpers for CallMedex two-step Merchant UPI QR verification UI.
 * Shared by AccountsSettlementsConsole, Patient Bookings, and unit tests.
 */

export const QR_REJECT_PRESETS = [
  { code: "utr_not_found", label: "UTR not found in bank statement" },
  { code: "amount_mismatch", label: "Amount mismatch / short payment" },
  { code: "wrong_beneficiary", label: "Wrong beneficiary account" },
  { code: "duplicate_or_tampered_proof", label: "Duplicate / tampered proof" },
  { code: "payment_reversed", label: "Reversed / failed in bank" },
  { code: "cancelled_no_funds", label: "Booking cancelled — no funds received" },
  { code: "other", label: "Other (specify reason)" },
];

/**
 * Formula-injection-safe CSV cell escaping (RFC 4180 + OWASP spreadsheet defense).
 */
export function csvCellSafe(val) {
  let s = String(val ?? "");
  if (/^[=+\-@\t\r]/.test(s)) {
    s = `'${s}`;
  }
  return `"${s.replace(/"/g, '""')}"`;
}

/**
 * Classify a pending QR payment's SLA age for honest badge display.
 */
export function classifyQrSla(ageMinutes, status) {
  const st = String(status || "").toLowerCase();
  if (st !== "verification_pending") {
    return { level: "closed", tone: "done", label: "" };
  }
  const mins = Number(ageMinutes);
  if (!Number.isFinite(mins) || mins < 0) {
    return { level: "normal", tone: "active", label: "Age unknown" };
  }
  const label = formatAgeMinutes(mins);
  if (mins >= 720) {
    return { level: "critical", tone: "halted", label: `Urgent · ${label}` };
  }
  if (mins >= 120) {
    return { level: "warning", tone: "waiting", label: `SLA Due · ${label}` };
  }
  return { level: "normal", tone: "active", label };
}

export function formatAgeMinutes(mins) {
  const m = Math.max(0, Math.floor(Number(mins) || 0));
  if (m < 60) return `${m}m waiting`;
  const hrs = Math.floor(m / 60);
  const rem = m % 60;
  if (hrs < 24) return rem > 0 ? `${hrs}h ${rem}m waiting` : `${hrs}h waiting`;
  const days = Math.floor(hrs / 24);
  const remH = hrs % 24;
  return remH > 0 ? `${days}d ${remH}h waiting` : `${days}d waiting`;
}

/**
 * Enforce all three mandatory bank-statement checks before Accounts approves.
 */
export function isApproveChecklistComplete(checklist) {
  if (!checklist || typeof checklist !== "object") return false;
  return Boolean(
    checklist.amountMatches &&
    checklist.utrMatches &&
    checklist.beneficiaryMatches
  );
}

/**
 * Validate structured rejection selection & reason length.
 */
export function validateRejectPayload(code, reason) {
  const cleanCode = String(code || "").trim().toLowerCase();
  const cleanReason = String(reason || "").trim();
  if (cleanCode === "other" && cleanReason.length < 5) {
    return { ok: false, error: "Enter a detailed reason (at least 5 characters) when selecting Other." };
  }
  if (cleanReason.length < 3) {
    return { ok: false, error: "Enter a rejection reason (at least 3 characters)." };
  }
  return { ok: true, rejection_code: cleanCode || null, reason: cleanReason };
}

/**
 * Sort QR verification rows FIFO (`oldest_first`) or LIFO (`newest_first`).
 */
export function sortQrItems(items, order = "oldest_first") {
  const list = Array.isArray(items) ? [...items] : [];
  list.sort((a, b) => {
    const ta = new Date(a?.submitted_at || 0).getTime() || 0;
    const tb = new Date(b?.submitted_at || 0).getTime() || 0;
    return order === "oldest_first" ? ta - tb : tb - ta;
  });
  return list;
}

/**
 * Patient-facing honest payment status badge metadata.
 * Never labels unverified UTR submissions as "Paid" or "Unpaid".
 */
export function getPatientPaymentBadge(booking) {
  if (!booking || typeof booking !== "object") return null;
  const ps = String(booking.payment_status || "").trim().toLowerCase();
  const st = String(booking.status || "").trim().toLowerCase();
  const pm = String(booking.payment_method || "").trim().toLowerCase();
  const locked = Boolean(booking.qr_retry_locked);
  const utr = String(booking.utr_number || "").trim();
  const reason = String(booking.qr_rejection_reason || "").trim();
  const isCancelled = st === "cancelled" || st === "expired" || st === "slot_rejected";

  if (ps === "qr_submitted_unverified") {
    return {
      key: "qr_submitted_unverified",
      label: "Payment Submitted — Bank Verification Pending",
      tone: "waiting",
      detail: utr
        ? `UTR: ${utr}. Our accounts team verifies payments against the bank statement (typically within 2 hours during business hours).`
        : "Our accounts team verifies payments against the bank statement (typically within 2 hours during business hours).",
      canRetry: false,
      locked: false,
    };
  }

  if (ps === "payment_rejected") {
    return {
      key: "payment_rejected",
      label: locked
        ? "Payment Verification Locked — Contact Support"
        : "Payment Verification Failed",
      tone: "urgent",
      detail: reason || "We could not verify your submitted UTR against our bank statement.",
      canRetry: !locked && !isCancelled,
      locked,
    };
  }

  if (ps === "refund_pending") {
    return {
      key: "refund_pending",
      label: "Refund Pending (Manual Bank / UPI Transfer)",
      tone: "waiting",
      detail: utr
        ? `Funds for UTR ${utr} were received on a cancelled booking and are queued for manual refund.`
        : "Your verified payment is queued for manual refund by CallMedex Accounts.",
      canRetry: false,
      locked: false,
    };
  }

  if (ps === "paid" || ps === "captured" || ps === "settled") {
    return {
      key: "paid",
      label: "Payment Verified",
      tone: "done",
      detail: utr ? `Verified UTR: ${utr}` : "",
      canRetry: false,
      locked: false,
    };
  }

  if (ps === "refunded") {
    return {
      key: "refunded",
      label: "Payment Refunded",
      tone: "halted",
      detail: "",
      canRetry: false,
      locked: false,
    };
  }

  if (
    !isCancelled &&
    (st === "pending_payment" || (ps === "pending" && (pm === "online" || pm === "merchant_upi_qr")))
  ) {
    return {
      key: "pending_payment",
      label: "Payment Pending",
      tone: "waiting",
      detail: "Complete payment to confirm and activate your booking.",
      canRetry: !locked,
      locked,
    };
  }

  return null;
}

/**
 * Derive PaymentModeSelector `serviceKey` accurately from a booking row.
 */
export function resolvePaymentServiceKey(serviceType) {
  const s = String(serviceType || "").trim().toLowerCase();
  if (s === "nurse_visit" || s === "nursing" || s === "home_nursing") return "nurse_visit";
  if (s === "physiotherapy" || s.startsWith("physio") || s === "therapy") return "therapy";
  if (s === "pharmacy" || s === "pharmacy_order") return "pharmacy";
  if (s === "lab_test" || s === "home_collection" || s === "health_package" || s === "imaging" || s === "diagnostic") {
    return "lab_test";
  }
  return "consultation";
}
