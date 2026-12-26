import { test } from "node:test";
import assert from "node:assert/strict";
import {
  QR_REJECT_PRESETS,
  classifyQrSla,
  csvCellSafe,
  formatAgeMinutes,
  getPatientPaymentBadge,
  isApproveChecklistComplete,
  resolvePaymentServiceKey,
  sortQrItems,
  validateRejectPayload,
} from "../src/lib/qrPaymentHelpers.mjs";

test("csvCellSafe neutralizes spreadsheet formula injection and escapes quotes", () => {
  assert.equal(csvCellSafe('=HYPERLINK("http://evil")'), '"\'=HYPERLINK(""http://evil"")"');
  assert.equal(csvCellSafe("+12345"), '"\'+12345"');
  assert.equal(csvCellSafe("-cmd"), '"\'-cmd"');
  assert.equal(csvCellSafe("@SUM(A1)"), '"\'@SUM(A1)"');
  assert.equal(csvCellSafe("Normal UTR 436123456789"), '"Normal UTR 436123456789"');
});

test("classifyQrSla and formatAgeMinutes label thresholds honestly", () => {
  assert.equal(formatAgeMinutes(45), "45m waiting");
  assert.equal(formatAgeMinutes(135), "2h 15m waiting");
  assert.equal(formatAgeMinutes(1500), "1d 1h waiting");

  assert.equal(classifyQrSla(30, "verification_pending").level, "normal");
  assert.equal(classifyQrSla(120, "verification_pending").level, "warning");
  assert.equal(classifyQrSla(720, "verification_pending").level, "critical");
  assert.equal(classifyQrSla(900, "captured").label, "");
});

test("isApproveChecklistComplete requires all three confirmations", () => {
  assert.equal(isApproveChecklistComplete({}), false);
  assert.equal(
    isApproveChecklistComplete({ amountMatches: true, utrMatches: true, beneficiaryMatches: false }),
    false,
  );
  assert.equal(
    isApproveChecklistComplete({ amountMatches: true, utrMatches: true, beneficiaryMatches: true }),
    true,
  );
});

test("validateRejectPayload enforces detailed note for Other and presets include expected codes", () => {
  assert.ok(QR_REJECT_PRESETS.some((p) => p.code === "utr_not_found"));
  assert.ok(QR_REJECT_PRESETS.some((p) => p.code === "amount_mismatch"));
  assert.ok(QR_REJECT_PRESETS.some((p) => p.code === "cancelled_no_funds"));

  assert.equal(validateRejectPayload("other", "bad").ok, false);
  assert.equal(validateRejectPayload("other", "Reversed by bank").ok, true);
  assert.equal(validateRejectPayload("utr_not_found", "no").ok, false);
  assert.deepEqual(validateRejectPayload("utr_not_found", "Not on PNB statement"), {
    ok: true,
    rejection_code: "utr_not_found",
    reason: "Not on PNB statement",
  });
});

test("sortQrItems orders oldest_first for FIFO SLA discipline", () => {
  const rows = [
    { id: "new", submitted_at: "2026-12-26T10:00:00Z" },
    { id: "old", submitted_at: "2026-12-26T04:00:00Z" },
  ];
  assert.deepEqual(sortQrItems(rows, "oldest_first").map((r) => r.id), ["old", "new"]);
  assert.deepEqual(sortQrItems(rows, "newest_first").map((r) => r.id), ["new", "old"]);
});

test("getPatientPaymentBadge never labels unverified UTR as Paid or Unpaid", () => {
  const pending = getPatientPaymentBadge({
    status: "confirmed",
    payment_status: "qr_submitted_unverified",
    utr_number: "436100001111",
  });
  assert.equal(pending.label, "Payment Submitted — Bank Verification Pending");
  assert.equal(pending.canRetry, false);
  assert.match(pending.detail, /436100001111/);

  const rejected = getPatientPaymentBadge({
    status: "completed",
    payment_status: "payment_rejected",
    qr_rejection_reason: "Amount mismatch",
    qr_retry_locked: false,
  });
  assert.equal(rejected.label, "Payment Verification Failed");
  assert.equal(rejected.canRetry, true);
  assert.match(rejected.detail, /Amount mismatch/);

  const locked = getPatientPaymentBadge({
    status: "pending_payment",
    payment_status: "payment_rejected",
    qr_retry_locked: true,
  });
  assert.equal(locked.canRetry, false);
  assert.match(locked.label, /Locked/);

  const verified = getPatientPaymentBadge({
    status: "confirmed",
    payment_status: "paid",
    utr_number: "999988887777",
  });
  assert.equal(verified.label, "Payment Verified");
  assert.equal(verified.tone, "done");

  const refundPending = getPatientPaymentBadge({
    status: "cancelled",
    payment_status: "refund_pending",
    utr_number: "222233334444",
  });
  assert.match(refundPending.label, /Refund Pending/);
});

test("resolvePaymentServiceKey maps every service vertical accurately", () => {
  assert.equal(resolvePaymentServiceKey("nurse_visit"), "nurse_visit");
  assert.equal(resolvePaymentServiceKey("physiotherapy"), "therapy");
  assert.equal(resolvePaymentServiceKey("lab_test"), "lab_test");
  assert.equal(resolvePaymentServiceKey("home_collection"), "lab_test");
  assert.equal(resolvePaymentServiceKey("pharmacy"), "pharmacy");
  assert.equal(resolvePaymentServiceKey("video_consult"), "consultation");
  assert.equal(resolvePaymentServiceKey("dental"), "consultation");
});
