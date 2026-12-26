import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const here = dirname(fileURLToPath(import.meta.url));
const translationsPath = join(
  here,
  "../src/app/(app)/dashboard/patient/patientTranslations.ts",
);
const patientPagePath = join(
  here,
  "../src/app/(app)/dashboard/patient/page.tsx",
);
const trackingPagePath = join(
  here,
  "../src/app/(app)/tracking/[dispatch_id]/page.tsx",
);

const {
  PATIENT_TRANSLATIONS,
  getTrackingRoleCopy,
  resolveTrackingRoleKey,
} = await import(translationsPath);

const NON_PHLEBO_ROLES = [
  "nurse",
  "nursing",
  "nurse_visit",
  "physiotherapist",
  "physiotherapy",
  "doctor",
  "home_visit",
  "dietitian",
  "ambulance",
  "pharmacy_delivery",
  "unknown_future_role",
  null,
  undefined,
];

test("non-phlebotomist roles never leak phlebotomist copy across EN/TE/HI", () => {
  const forbidden = [
    /phlebo/i,
    /vacutainer/i,
    /sterile vacuum/i,
    /collections\b/i,
    /collector/i,
    /ఫ్లెబో/,
    /వాక్యుటైనర్/,
    /फ्लेबो/,
    /वैक्यूटेनर/,
  ];

  for (const lang of ["en", "te", "hi"]) {
    const t = PATIENT_TRANSLATIONS[lang];
    for (const role of NON_PHLEBO_ROLES) {
      const copy = getTrackingRoleCopy(t, role, null);
      const blob = Object.values(copy).join(" | ");
      for (const re of forbidden) {
        assert.doesNotMatch(
          blob,
          re,
          `lang=${lang} role=${String(role)} leaked ${re} in: ${blob}`,
        );
      }
    }
  }
});

test("unknown roles fall back to Care Provider, never phlebotomist", () => {
  assert.equal(resolveTrackingRoleKey("something_else", null), "default");
  assert.equal(resolveTrackingRoleKey(null, null), "default");
  const fallback = getTrackingRoleCopy(PATIENT_TRANSLATIONS.en, "something_else");
  assert.equal(fallback.roleName, "Care Provider");
  assert.equal(fallback.enRouteBadge, "Provider En Route");
});

test("phlebotomist retains NABL / vacutainer / cold-chain copy unchanged", () => {
  const phlebo = getTrackingRoleCopy(PATIENT_TRANSLATIONS.en, "phlebotomist");
  assert.equal(phlebo.enRouteBadge, "Phlebo En Route");
  assert.equal(phlebo.callLabel, "Call Phlebo");
  assert.equal(phlebo.searchStep, "Phlebo Search");
  assert.match(phlebo.otpDesc, /vacutainer/i);
  assert.equal(phlebo.otpAssured, "Sterile Vacuum Seal Assured");
  assert.equal(phlebo.visitsUnit, "collections");
});

test("patient dashboard page has no hardcoded phlebo fallbacks on shared live tracker", () => {
  const src = readFileSync(patientPagePath, "utf8");
  assert.doesNotMatch(src, /"Your phlebotomist"/);
  assert.doesNotMatch(src, /t\.rapido\.callPhlebo/);
  assert.doesNotMatch(src, /No phlebotomist is on the way yet/);
  assert.doesNotMatch(src, /Doorstep Sample Verification/);
  assert.doesNotMatch(src, /collections`/);
});

test("dispatch tracking page maps all provider roles and handles unavailable masked calls", () => {
  const src = readFileSync(trackingPagePath, "utf8");
  assert.match(src, /Certified Phlebotomist/);
  assert.match(src, /Certified Home Nurse/);
  assert.match(src, /Verified Physiotherapist/);
  assert.match(src, /Home-Visit Doctor/);
  assert.match(src, /Emergency Ambulance/);
  assert.match(src, /Pharmacy Delivery Partner/);
  assert.match(src, /available === false/);
  assert.match(src, /callNotice/);
});
