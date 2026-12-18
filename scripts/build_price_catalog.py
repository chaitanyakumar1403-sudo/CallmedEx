"""Build every CallMedex diagnostic catalogue file from the owner's price sheet.

Input: a CSV export of "CALL MEDEX PRICES" with columns CODE, Investigation Name, OP Price.
Outputs (overwritten):
  frontend/src/data/lab-test-prices.json          lab tests only (public price list)
  frontend/src/data/callmedex_master_catalog.json  every item, grouped by modality
  frontend/src/data/diagnosticCenterScope.ts       every item (doctor picker, centre scope)
  database/task17_callmedex_price_list.sql         service_catalog + home_services sync
  backend/app/data/lab_price_list.json            server-side pricing (tests + packages)

The sheet carries one price, so MRP == price everywhere: no saving is advertised
that the sheet does not state. Rows priced 0 are skipped (not bookable at Rs 0).

Usage: python3 scripts/build_price_catalog.py /path/to/prices.csv
"""
import csv
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Order matters: first match wins.
RULES = [
    ("dopplers", "Doppler Studies", r"DOPPLER"),
    ("mri", "MRI Scans", r"\bMRI\b|\bMRA\b|\bMRCP\b|\bMR\b"),
    ("ct_scans", "CT Scans", r"(?<!\()\bCT\b(?!\))|\bCECT\b|\bHRCT\b|\bNCCT\b|\bCTA\b|PET"),
    ("xrays", "Digital X-Rays", r"X\s*-?\s*RAY|XRAY|\bOPG\b|MAMMOGRA|\bAP\s*/\s*LAT\b|\bAP VIEW\b|\bLAT VIEW\b|\bPA VIEW\b|\bIVP\b|\bHSG\b|BARIUM|^BMD\b|DEXA SCAN"),
    ("scans", "Ultrasound Scans", r"ULTRASOUND|ULTRASONO|\bUSG\b|SONOGRA|\bNT SCAN\b|ANOMALY SCAN|FOLLICULAR|\bSCAN\b"),
    ("cardiology", "Cardiology", r"\bECG\b|\bEKG\b|\bECHO\b|2D ECHO|\bTMT\b|HOLTER|\bPFT\b|SPIROMETRY|AUDIOMETRY|\bEEG\b|\bNCV\b|\bEMG\b|\bABPM\b"),
]
MASTER_KEYS = {  # master-catalog group names already read by booking/page.tsx etc.
    "blood_tests": "lab_tests", "xrays": "xrays", "scans": "ultrasounds",
    "dopplers": "dopplers", "cardiology": "cardiology", "mri": "mri", "ct_scans": "ct_scans",
}
SQL_SUB = {"xrays": "xray", "mri": "mri", "ct_scans": "ct_scan", "scans": "ultrasound",
           "dopplers": "doppler", "cardiology": "ecg_echo"}
TAT = {"blood_tests": 24, "xrays": 12, "scans": 12, "dopplers": 24, "cardiology": 12, "mri": 24, "ct_scans": 24}


def classify(name: str):
    up = name.upper()
    for key, label, pat in RULES:
        if re.search(pat, up):
            return key, label
    return "blood_tests", "Blood & Lab Tests"


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def tidy(name: str) -> str:
    return re.sub(r"\s+", " ", name).strip()


def sql_str(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def load(csv_path: str):
    items, skipped, seen_names = [], [], {}
    with open(csv_path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            code = (row.get("CODE") or "").strip()
            name = tidy(row.get("Investigation Name") or "")
            raw = (row.get("OP Price") or "").strip()
            if not code or not name:
                continue
            price = float(raw) if raw else 0.0
            if price <= 0:
                skipped.append((code, name))
                continue
            key, label = classify(name)
            base = slug(name)
            # Two different investigations can share a printed name (e.g. OBESITY PANEL);
            # keep both, disambiguated by the sheet code so neither price is lost.
            s = base if base not in seen_names else f"{base}-{slug(code)}"
            seen_names.setdefault(base, code)
            items.append({
                "code": code, "name": name, "slug": s, "price": round(price, 2),
                "category_key": key, "category": label,
            })
    return items, skipped


def write_frontend(items):
    data = ROOT / "frontend" / "src" / "data"
    labs = [i for i in items if i["category_key"] == "blood_tests"]
    (data / "lab-test-prices.json").write_text(json.dumps(
        [{"code": i["code"], "name": i["name"], "mrp": i["price"], "price": i["price"]}
         for i in sorted(labs, key=lambda i: i["name"].lower())], indent=2) + "\n")

    master = {k: [] for k in MASTER_KEYS.values()}
    for i in sorted(items, key=lambda i: i["name"].lower()):
        master[MASTER_KEYS[i["category_key"]]].append({
            "id": i["code"], "name": i["name"], "category": i["category"],
            "category_key": i["category_key"], "price": i["price"], "mrp": i["price"],
            "turnaround_hours": TAT[i["category_key"]],
        })
    (data / "callmedex_master_catalog.json").write_text(json.dumps(master, indent=2) + "\n")

    counts = {}
    for i in items:
        counts[i["category_key"]] = counts.get(i["category_key"], 0) + 1
    cats = [("blood_tests", "Blood & Lab Tests"), ("xrays", "Digital X-Rays"), ("mri", "MRI Scans"),
            ("ct_scans", "CT Scans"), ("scans", "Ultrasound Scans"), ("dopplers", "Doppler Studies"),
            ("cardiology", "Cardiology")]
    scope = [{
        "id": i["code"], "name": i["name"],
        "type": "lab_test" if i["category_key"] == "blood_tests" else "imaging",
        "category": i["category"], "category_key": i["category_key"], "price": i["price"],
        "description": f"CallMedex price Rs. {i['price']:g}.",
    } for i in sorted(items, key=lambda i: i["name"].lower())]
    lines = [
        "// CallMedex Canonical Diagnostic Scope — GENERATED by scripts/build_price_catalog.py",
        "// from the owner's CALL MEDEX PRICES sheet. Do not edit by hand; re-run the script.",
        f"// Total {len(items)} items.",
        "",
        "export interface DiagnosticScopeItem {",
        "  id: string;",
        "  name: string;",
        '  type: "imaging" | "lab_test";',
        "  category: string;",
        '  category_key: "mri" | "ct_scans" | "xrays" | "scans" | "dopplers" | "cardiology" | "blood_tests";',
        "  price: number;",
        "  description: string;",
        "}",
        "",
        "export const DIAGNOSTIC_SCOPE_CATEGORIES = [",
        f'  {{ key: "all", label: "All Services ({len(items)})" }},',
        *[f'  {{ key: "{k}", label: "{l} ({counts.get(k, 0)})" }},' for k, l in cats],
        "] as const;",
        "",
        "export const DIAGNOSTIC_CENTER_SCOPE_ITEMS: DiagnosticScopeItem[] = " + json.dumps(scope, indent=2) + ";",
        "",
    ]
    (data / "diagnosticCenterScope.ts").write_text("\n".join(lines))


def write_sql(items):
    svc_rows = ",\n".join(
        f" ({sql_str(i['name'])}, {sql_str(i['slug'])}, "
        f"{sql_str('lab_test' if i['category_key'] == 'blood_tests' else 'imaging')}, "
        f"{sql_str(SQL_SUB.get(i['category_key'], ''))}, {i['price']:.2f}, {TAT[i['category_key']]})"
        for i in items)
    hs_rows = ",\n".join(
        f" ({sql_str(i['code'])}, {sql_str(i['name'])}, {i['price']:.2f})"
        for i in items if i["category_key"] == "blood_tests")
    sql = f"""-- ============================================================================
-- Migration: task17_callmedex_price_list.sql   (GENERATED — scripts/build_price_catalog.py)
-- Description: The owner's CALL MEDEX PRICES sheet ({len(items)} priced investigations)
--              becomes the ONLY bookable lab / imaging list, at the sheet's OP price.
--
--   service_catalog  lab_test + imaging rows: upserted by slug, priced
--                    reference_mrp = reference_offer_price = OP price (the sheet
--                    states one price, so no saving is advertised). Every other
--                    lab_test / imaging row is DEACTIVATED (not deleted), so old
--                    bookings and provider_services.catalog_id links stay intact.
--   home_services    blood_test rows (home sample collection) upserted by code
--                    with base_price = OP price; any other blood_test row is
--                    deactivated. Nursing / physio / dental / packages untouched.
--
-- Idempotent: safe to re-run. AFTER this, re-run task12_tube_requirements_full_catalog.sql
-- (idempotent) so newly added tests get their tube/container mapping.
-- ============================================================================
BEGIN;

CREATE TEMP TABLE _sheet_catalog (name TEXT, slug TEXT, category TEXT, sub_category TEXT,
                                  price NUMERIC(10,2), tat INT) ON COMMIT DROP;
INSERT INTO _sheet_catalog VALUES
{svc_rows};

INSERT INTO service_catalog (name, slug, category, sub_category, reference_mrp,
                             reference_offer_price, typical_turnaround_hours, is_active)
SELECT name, slug, category, sub_category, price, price, tat, true FROM _sheet_catalog
ON CONFLICT (slug) DO UPDATE
   SET name = EXCLUDED.name, category = EXCLUDED.category,
       sub_category = EXCLUDED.sub_category,
       reference_mrp = EXCLUDED.reference_mrp,
       reference_offer_price = EXCLUDED.reference_offer_price,
       typical_turnaround_hours = COALESCE(service_catalog.typical_turnaround_hours, EXCLUDED.typical_turnaround_hours),
       is_active = true
-- 'procedure': phase1_sample_lifecycle.sql seeded ECG (slug 'ecg') under it.
-- Consultation rows are never overwritten.
 WHERE service_catalog.category IN ('lab_test', 'imaging', 'health_package', 'procedure');

UPDATE service_catalog SET is_active = false
 WHERE category IN ('lab_test', 'imaging')
   AND slug NOT IN (SELECT slug FROM _sheet_catalog)
   AND is_active;

CREATE TEMP TABLE _sheet_home (code TEXT, name TEXT, price NUMERIC(10,2), norm TEXT) ON COMMIT DROP;
INSERT INTO _sheet_home (code, name, price) VALUES
{hs_rows};
UPDATE _sheet_home SET norm = regexp_replace(lower(name), '[^a-z0-9]+', '', 'g');
-- Some sheet names differ only by punctuation (A/G RATIO vs AG RATIO, the two
-- OBESITY PANEL rows). Same draw, so keep ONE home row per name, at the lower
-- price; otherwise the name-matched UPDATE below picks a price at random.
DELETE FROM _sheet_home a USING _sheet_home b
 WHERE a.norm = b.norm AND (a.price, a.code) > (b.price, b.code);

-- Existing rows are matched by normalised name and re-priced IN PLACE, so their
-- home_service_tubes mapping (what the collector draws) is kept.
UPDATE home_services h
   SET name = s.name, base_price = s.price, is_active = true
  FROM _sheet_home s
 WHERE h.service_kind = 'blood_test'
   AND regexp_replace(lower(h.name), '[^a-z0-9]+', '', 'g') = s.norm;

INSERT INTO home_services (code, name, service_kind, category, base_price, is_active)
SELECT s.code, s.name, 'blood_test', 'blood_test', s.price, true
  FROM _sheet_home s
 WHERE NOT EXISTS (SELECT 1 FROM home_services h
                    WHERE h.service_kind = 'blood_test'
                      AND regexp_replace(lower(h.name), '[^a-z0-9]+', '', 'g') = s.norm)
ON CONFLICT (code) DO UPDATE
   SET name = EXCLUDED.name, base_price = EXCLUDED.base_price, is_active = true;

UPDATE home_services SET is_active = false
 WHERE service_kind = 'blood_test'
   AND regexp_replace(lower(name), '[^a-z0-9]+', '', 'g') NOT IN (SELECT norm FROM _sheet_home)
   AND is_active;

-- Post-check: the active list must match the sheet exactly.
DO $$
DECLARE n INT; missing TEXT;
BEGIN
  SELECT count(*) INTO n FROM service_catalog WHERE is_active AND category IN ('lab_test','imaging');
  IF n <> {len(items)} THEN
    SELECT string_agg(s.slug || ' (now ' || coalesce(c.category, 'absent') || ')', ', ')
      INTO missing
      FROM _sheet_catalog s
      LEFT JOIN service_catalog c ON c.slug = s.slug
     WHERE c.slug IS NULL OR NOT c.is_active OR c.category NOT IN ('lab_test','imaging');
    RAISE EXCEPTION 'task17: expected {len(items)} active lab/imaging catalogue rows, found %. Not applied: %',
      n, coalesce(missing, 'none from the sheet; extra active rows exist');
  END IF;
END $$;

INSERT INTO schema_migrations (filename, applied_by, notes)
VALUES ('task17_callmedex_price_list.sql', current_user,
        'CALL MEDEX PRICES sheet is the only active lab/imaging list')
ON CONFLICT (filename) DO NOTHING;

COMMIT;
"""
    (ROOT / "database" / "task17_callmedex_price_list.sql").write_text(sql)


def write_backend(items):
    """The server prices every lab booking from this file, never from the browser.
    Packages are not on the sheet; they are copied from the public package list."""
    packages = json.loads((ROOT / "frontend" / "src" / "data" / "health-packages.json").read_text())
    tests = {}
    for i in sorted(items, key=lambda i: i["name"].lower()):
        # Same printed name, two prices (OBESITY PANEL): charge the lower, never overcharge.
        tests[i["name"]] = min(i["price"], tests.get(i["name"], i["price"]))
    out = {
        "tests": tests,
        "packages": {p["name"]: {"single": p.get("single_price") or p["price"],
                                 "couple": p.get("couple_price")} for p in packages},
    }
    dest = ROOT / "backend" / "app" / "data" / "lab_price_list.json"
    dest.parent.mkdir(exist_ok=True)
    dest.write_text(json.dumps(out, indent=1) + "\n")


def main():
    items, skipped = load(sys.argv[1])
    write_frontend(items)
    write_sql(items)
    write_backend(items)
    by = {}
    for i in items:
        by[i["category_key"]] = by.get(i["category_key"], 0) + 1
    print(f"{len(items)} items written {by}")
    print(f"skipped (price 0): {skipped}")


if __name__ == "__main__":
    main()
