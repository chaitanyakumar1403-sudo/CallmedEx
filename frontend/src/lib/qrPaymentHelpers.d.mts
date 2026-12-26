import type { Tone } from "@/components/ui/Pill";

export interface QrRejectPreset {
  code: string;
  label: string;
}

export const QR_REJECT_PRESETS: QrRejectPreset[];

export function csvCellSafe(val: unknown): string;

export interface QrSlaClassification {
  level: "closed" | "normal" | "warning" | "critical";
  tone: Tone;
  label: string;
}

export function classifyQrSla(
  ageMinutes: number | null | undefined,
  status: string | null | undefined,
): QrSlaClassification;

export function formatAgeMinutes(mins: number | null | undefined): string;

export interface ApproveChecklist {
  amountMatches?: boolean;
  utrMatches?: boolean;
  beneficiaryMatches?: boolean;
}

export function isApproveChecklistComplete(
  checklist: ApproveChecklist | null | undefined,
): boolean;

export type RejectValidationResult =
  | { ok: false; error: string }
  | { ok: true; rejection_code: string | null; reason: string };

export function validateRejectPayload(
  code: string | null | undefined,
  reason: string | null | undefined,
): RejectValidationResult;

export function sortQrItems<T extends { submitted_at?: string | null }>(
  items: T[],
  order?: "oldest_first" | "newest_first",
): T[];

export interface PatientPaymentBadge {
  key:
    | "qr_submitted_unverified"
    | "payment_rejected"
    | "refund_pending"
    | "paid"
    | "refunded"
    | "pending_payment";
  label: string;
  tone: Tone;
  detail: string;
  canRetry: boolean;
  locked: boolean;
}

export interface PatientPaymentBookingInput {
  payment_status?: string | null;
  status?: string | null;
  payment_method?: string | null;
  qr_retry_locked?: boolean | null;
  utr_number?: string | null;
  qr_rejection_reason?: string | null;
}

export function getPatientPaymentBadge(
  booking: PatientPaymentBookingInput | null | undefined,
): PatientPaymentBadge | null;

export type PaymentServiceKey =
  | "nurse_visit"
  | "therapy"
  | "pharmacy"
  | "lab_test"
  | "consultation";

export function resolvePaymentServiceKey(
  serviceType: string | null | undefined,
): PaymentServiceKey;
