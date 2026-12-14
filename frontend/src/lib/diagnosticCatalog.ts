import {
  DIAGNOSTIC_CENTER_SCOPE_ITEMS,
  DIAGNOSTIC_SCOPE_CATEGORIES,
  DiagnosticScopeItem,
} from '@/data/diagnosticCenterScope';
import LAB_TEST_PRICES from '@/data/lab-test-prices.json';

export interface DiagnosticCatalogTest {
  id: string;
  name: string;
  category: string;
  categoryKey: string;
  price?: number;
  synonyms?: string[];
}

const REMOTE_SUBCAT_MAP: Record<string, { categoryKey: DiagnosticCatalogTest['categoryKey']; category: string }> = {
  blood_test: { categoryKey: 'blood_tests', category: 'Blood & Lab Tests' },
  blood_tests: { categoryKey: 'blood_tests', category: 'Blood & Lab Tests' },
  lab: { categoryKey: 'blood_tests', category: 'Blood & Lab Tests' },
  lab_test: { categoryKey: 'blood_tests', category: 'Blood & Lab Tests' },
  pathology: { categoryKey: 'blood_tests', category: 'Blood & Lab Tests' },
  xray: { categoryKey: 'xrays', category: 'Digital X-Rays' },
  xrays: { categoryKey: 'xrays', category: 'Digital X-Rays' },
  'x-ray': { categoryKey: 'xrays', category: 'Digital X-Rays' },
  mri: { categoryKey: 'mri', category: 'MRI Scans' },
  ct: { categoryKey: 'ct_scans', category: 'CT Scans' },
  ct_scan: { categoryKey: 'ct_scans', category: 'CT Scans' },
  ct_scans: { categoryKey: 'ct_scans', category: 'CT Scans' },
  ultrasound: { categoryKey: 'scans', category: 'Ultrasound Scans' },
  usg: { categoryKey: 'scans', category: 'Ultrasound Scans' },
  scans: { categoryKey: 'scans', category: 'Ultrasound Scans' },
  specialized_scan: { categoryKey: 'scans', category: 'Ultrasound Scans' },
  doppler: { categoryKey: 'dopplers', category: 'Doppler Studies' },
  dopplers: { categoryKey: 'dopplers', category: 'Doppler Studies' },
  cardiology: { categoryKey: 'cardiology', category: 'Cardiology' },
  ecg_echo: { categoryKey: 'cardiology', category: 'Cardiology' },
  ecg: { categoryKey: 'cardiology', category: 'Cardiology' },
  echo: { categoryKey: 'cardiology', category: 'Cardiology' },
  pft: { categoryKey: 'cardiology', category: 'Cardiology' },
  audiometry: { categoryKey: 'cardiology', category: 'Cardiology' },
};

function normalizeRemoteCategory(rt: any, name: string): { categoryKey: string; category: string } {
  const sub = String(rt?.sub_category || '').trim().toLowerCase();
  if (sub && REMOTE_SUBCAT_MAP[sub]) {
    return REMOTE_SUBCAT_MAP[sub];
  }
  const lowName = name.toLowerCase();
  if (/\bmri\b/.test(lowName)) return { categoryKey: 'mri', category: 'MRI Scans' };
  if (/\bct\b|ct scan/.test(lowName)) return { categoryKey: 'ct_scans', category: 'CT Scans' };
  if (/x[\-\s]?ray/.test(lowName)) return { categoryKey: 'xrays', category: 'Digital X-Rays' };
  if (/doppler/.test(lowName)) return { categoryKey: 'dopplers', category: 'Doppler Studies' };
  if (/\becg\b|\becho\b|tmt|holter|pft|spirometry/.test(lowName)) return { categoryKey: 'cardiology', category: 'Cardiology' };
  if (/ultrasound|\busg\b|sonography/.test(lowName)) return { categoryKey: 'scans', category: 'Ultrasound Scans' };
  if (rt?.category === 'imaging') return { categoryKey: 'scans', category: 'Ultrasound Scans' };
  return { categoryKey: 'blood_tests', category: 'Blood & Lab Tests' };
}

const COMMON_SYNONYMS: Array<[string, string[]]> = [
  ['complete blood', ['cbc', 'cbp', 'hemogram', 'blood count', 'hb', 'platelet']],
  ['hemoglobin', ['hb', 'haemoglobin', 'cbc']],
  ['glycated', ['hba1c', 'a1c', 'diabetes', '3 month sugar']],
  ['fasting', ['fbs', 'sugar', 'glucose']],
  ['post prandial', ['ppbs', 'pp glucose', 'sugar']],
  ['liver function', ['lft', 'sgot', 'sgpt', 'bilirubin']],
  ['kidney', ['kft', 'rft', 'renal', 'creatinine', 'urea']],
  ['creatinine', ['kft', 'rft', 'kidney']],
  ['lipid', ['cholesterol', 'triglyceride', 'hdl', 'ldl', 'heart']],
  ['thyroid', ['tsh', 't3', 't4', 'tft']],
  ['c-reactive', ['crp', 'inflammation', 'infection']],
  ['sedimentation', ['esr', 'inflammation']],
  ['vitamin d', ['25-oh', 'cholecalciferol', 'vit d']],
  ['vitamin b12', ['b12', 'cyanocobalamin', 'vit b12']],
  ['urine routine', ['cue', 'urinalysis', 'urine examination']],
  ['dengue', ['ns1', 'dengue fever']],
  ['widal', ['typhoid', 'enteric']],
  ['electrolytes', ['sodium', 'potassium', 'chloride', 'na', 'k']],
  ['electrocardiogram', ['ecg', 'ekg', '12 lead']],
  ['echocardiography', ['echo', '2d echo']],
];

function inferSynonyms(name: string): string[] {
  const low = name.toLowerCase();
  const syns: string[] = [];
  for (const [needle, tags] of COMMON_SYNONYMS) {
    if (low.includes(needle)) {
      syns.push(...tags);
    }
  }
  return syns;
}

const LOCAL_CATALOG: DiagnosticCatalogTest[] = (() => {
  const map = new Map<string, DiagnosticCatalogTest>();

  for (const item of DIAGNOSTIC_CENTER_SCOPE_ITEMS as DiagnosticScopeItem[]) {
    const key = item.name.trim().toLowerCase();
    if (!key) continue;
    map.set(key, {
      id: item.id,
      name: item.name,
      category: item.category,
      categoryKey: item.category_key,
      price: item.price,
      synonyms: inferSynonyms(item.name),
    });
  }

  for (const lp of LAB_TEST_PRICES as Array<{ name: string; mrp?: number; price?: number }>) {
    const key = (lp.name || '').trim().toLowerCase();
    if (!key || map.has(key)) continue;
    map.set(key, {
      id: `lab-${key.replace(/[^a-z0-9]+/g, '-')}`,
      name: lp.name,
      category: 'Blood & Lab Tests',
      categoryKey: 'blood_tests',
      price: lp.price ?? lp.mrp,
      synonyms: inferSynonyms(lp.name),
    });
  }

  return Array.from(map.values()).sort((a, b) => a.name.localeCompare(b.name));
})();

export const DIAGNOSTIC_CATEGORY_FILTERS = DIAGNOSTIC_SCOPE_CATEGORIES.map((cat) => {
  const baseLabel = cat.label.replace(/\s*\(\d+\)\s*$/, '');
  const count =
    cat.key === 'all'
      ? LOCAL_CATALOG.length
      : LOCAL_CATALOG.filter((item) => item.categoryKey === cat.key).length;
  return {
    key: cat.key,
    label: `${baseLabel} (${count})`,
  };
});

export function getAllLocalDiagnosticTests(): DiagnosticCatalogTest[] {
  return LOCAL_CATALOG;
}

export function searchLocalDiagnosticTests(
  query: string,
  categoryKey: string = 'all',
  limit?: number
): DiagnosticCatalogTest[] {
  const q = (query || '').trim().toLowerCase();
  let pool = LOCAL_CATALOG;
  if (categoryKey && categoryKey !== 'all') {
    pool = pool.filter((t) => t.categoryKey === categoryKey);
  }
  if (!q) {
    return typeof limit === 'number' && limit > 0 ? pool.slice(0, limit) : pool;
  }

  const tokens = q.split(/\s+/).filter(Boolean);
  const scored: Array<{ score: number; item: DiagnosticCatalogTest }> = [];

  for (const item of pool) {
    const nameLow = item.name.toLowerCase();
    const synText = (item.synonyms || []).join(' ').toLowerCase();
    const hay = `${nameLow} ${synText} ${item.category.toLowerCase()}`;
    if (!tokens.every((tok) => hay.includes(tok))) continue;

    let score = 3;
    if (nameLow === q || (item.synonyms || []).some((s) => s.toLowerCase() === q)) {
      score = 0;
    } else if (nameLow.startsWith(q) || (item.synonyms || []).some((s) => s.toLowerCase().startsWith(q))) {
      score = 1;
    } else if (nameLow.includes(q)) {
      score = 2;
    }
    scored.push({ score, item });
  }

  scored.sort((a, b) => a.score - b.score || a.item.name.localeCompare(b.item.name));
  const items = scored.map((s) => s.item);
  return typeof limit === 'number' && limit > 0 ? items.slice(0, limit) : items;
}

export function mergeRemoteDiagnosticTests(
  localResults: DiagnosticCatalogTest[],
  remoteTests: Array<any>,
  limit?: number
): DiagnosticCatalogTest[] {
  const seen = new Set(localResults.map((r) => r.name.trim().toLowerCase()));
  const merged = [...localResults];
  for (const rt of remoteTests || []) {
    const name = String(rt?.name || '').trim();
    if (!name) continue;
    const key = name.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    const normCat = normalizeRemoteCategory(rt, name);
    merged.push({
      id: String(rt.id || `remote-${key}`),
      name,
      category: normCat.category,
      categoryKey: normCat.categoryKey,
      price: typeof rt.reference_offer_price === 'number'
        ? rt.reference_offer_price
        : typeof rt.reference_mrp === 'number'
        ? rt.reference_mrp
        : typeof rt.mrp === 'number'
        ? rt.mrp
        : undefined,
      synonyms: Array.isArray(rt.synonyms) ? rt.synonyms : [],
    });
  }
  return typeof limit === 'number' && limit > 0 ? merged.slice(0, limit) : merged;
}
