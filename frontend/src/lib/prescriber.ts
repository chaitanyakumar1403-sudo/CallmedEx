/**
 * Prescriber identity helpers.
 *
 * A registration number is shown or sent only if it exists on the provider's
 * own profile (GET /api/auth/me). Never substitute a placeholder — NMC
 * guidelines require the real number on every prescription, and the backend
 * refuses to issue one without it.
 */

type ProviderProfile = Record<string, unknown> | null | undefined;

// Doctors keep it in medical_license_number; allied roles in their own column.
const REG_FIELDS = [
  "medical_license_number",
  "license_number",
  "dietitian_license_number",
  "physio_license_number",
  "dental_license_number",
  "registration_number",
] as const;

export function prescriberRegNumber(profile: ProviderProfile): string {
  if (!profile) return "";
  for (const f of REG_FIELDS) {
    const v = profile[f];
    if (typeof v === "string" && v.trim()) return v.trim();
  }
  return "";
}

export function formatDoctorName(name?: string | null, fallback = "Dr. Verified Medical Specialist"): string {
  if (!name) return fallback;
  const trimmed = name.trim();
  return /^Dr\.?\s+/i.test(trimmed) || /^Doctor\s+/i.test(trimmed) ? trimmed : `Dr. ${trimmed}`;
}

const MEDICAL_RMP_ROLES = new Set(["doctor", "dentist"]);
const ALLIED_THERAPY_ROLES = new Set(["physiotherapist", "dietitian"]);

/** True for medical/dental RMP prescribers who use "Dr." prefix and issue drug e-Rx. */
export function isMedicalPrescriberRole(role?: string | null): boolean {
  return MEDICAL_RMP_ROLES.has(String(role || "").trim().toLowerCase());
}

/** True for allied health therapists who do NOT issue drug prescriptions or require "Dr." prefix. */
export function isAlliedHealthRole(role?: string | null): boolean {
  return ALLIED_THERAPY_ROLES.has(String(role || "").trim().toLowerCase());
}

/** Format provider name without forcing "Dr." onto allied health therapists. */
export function formatProviderDisplayName(
  name?: string | null,
  role?: string | null,
  fallback?: string
): string {
  const normRole = String(role || "").trim().toLowerCase();
  if (isMedicalPrescriberRole(normRole)) {
    return formatDoctorName(name, fallback || "Dr. Verified Medical Specialist");
  }
  const trimmed = (name || "").trim();
  if (trimmed) return trimmed;
  if (fallback) return fallback;
  if (normRole === "physiotherapist") return "Physiotherapist";
  if (normRole === "dietitian") return "Clinical Dietitian";
  return "Healthcare Specialist";
}

export function missingRegistrationMessage(role?: string | null): string {
  const normRole = String(role || "").trim().toLowerCase();
  if (normRole === "physiotherapist") {
    return "Your physiotherapy license/council registration number is not on file. Add it in Practitioner Profile.";
  }
  if (normRole === "dietitian") {
    return "Your dietitian registration number is not on file. Add it in Practitioner Profile.";
  }
  return REG_MISSING_MESSAGE;
}

export const REG_MISSING_MESSAGE =
  "Your medical registration number is not on file. Add it in Doctor Profile before issuing e-prescriptions.";
