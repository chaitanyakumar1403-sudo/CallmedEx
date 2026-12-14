'use client';

import { useState, useEffect, useRef, useMemo } from 'react';
import {
  Plus,
  Trash2,
  Mic,
  MicOff,
  Sparkles,
  Search,
  Check,
  Edit3,
  AlertTriangle,
  Syringe,
  Pill,
  FlaskConical,
  Calendar,
  Loader2,
  X,
} from 'lucide-react';
import { telemedAPI, marketplaceAPI } from '@/lib/api';
import {
  DIAGNOSTIC_CATEGORY_FILTERS,
  DiagnosticCatalogTest,
  getAllLocalDiagnosticTests,
  searchLocalDiagnosticTests,
  mergeRemoteDiagnosticTests,
} from '@/lib/diagnosticCatalog';

export interface ERxMedicine {
  generic_name: string;
  name?: string;
  form?: string;
  route?: string;
  dosage: string;
  dose?: string;
  frequency: string;
  freq?: string;
  duration: string;
  days?: string;
  instructions: string;
  notes?: string;
}

interface ERxPadProps {
  diagnosis: string;
  onDiagnosisChange: (v: string) => void;
  medicines: ERxMedicine[];
  onMedicinesChange: (meds: ERxMedicine[]) => void;
  labTests: string[];
  onLabTestsChange: (tests: string[]) => void;
  clinicalNotes: string;
  onClinicalNotesChange: (v: string) => void;
  advice?: string[];
  onAdviceChange?: (adv: string[]) => void;
  followupDays?: number | null;
  onFollowupDaysChange?: (days: number | null) => void;
  vitalsRecorded?: Record<string, string>;
  onVitalsRecordedChange?: (v: Record<string, string>) => void;
  showVitalsEditor?: boolean;
  onDraftPendingChange?: (pendingMed: ERxMedicine | null) => void;
  clearDraftSignal?: number;
  patientAllergies?: string;
}

const MED_FORMS = [
  'Tablet',
  'Capsule',
  'Injection',
  'Syrup',
  'Drops',
  'Inhaler',
  'Ointment',
  'IV Fluid',
  'Sachet',
];

const ROUTE_BY_FORM: Record<string, string> = {
  Tablet: 'Oral',
  Capsule: 'Oral',
  Injection: 'IV',
  Syrup: 'Oral',
  Drops: 'Drops',
  Inhaler: 'Inhalation',
  Ointment: 'Topical',
  'IV Fluid': 'IV',
  Sachet: 'Oral',
};

const DOSE_BY_FORM: Record<string, string> = {
  Tablet: '1 tablet',
  Capsule: '1 capsule',
  Injection: '1 vial / ampoule',
  Syrup: '5 ml',
  Drops: '2 drops',
  Inhaler: '2 puffs',
  Ointment: 'Apply thin layer',
  'IV Fluid': '500 ml',
  Sachet: '1 sachet',
};

const COMMON_DIAGNOSES = [
  'Acute Upper Respiratory Infection (J06.9)',
  'Acute Viral Pharyngitis (J02.9)',
  'Acute Bronchitis (J20.9)',
  'Acute Gastroenteritis (A09)',
  'Essential Hypertension (I10)',
  'Type 2 Diabetes Mellitus (E11.9)',
  'Migraine without aura (G43.0)',
  'Allergic Rhinitis (J30.9)',
  'Urinary Tract Infection (N39.0)',
  'Gastritis / GERD (K29.7)',
];

const QUICK_RX_PRESETS: Array<Partial<ERxMedicine> & { label: string }> = [
  { label: 'Tab. Paracetamol 650mg', generic_name: 'Paracetamol 650mg', form: 'Tablet', route: 'Oral', dosage: '1 tablet', frequency: 'TID (3 times daily)', duration: '3 days', instructions: 'After meals / SOS fever' },
  { label: 'Tab. Azithromycin 500mg', generic_name: 'Azithromycin 500mg', form: 'Tablet', route: 'Oral', dosage: '1 tablet', frequency: 'OD (Once daily)', duration: '5 days', instructions: 'After meals' },
  { label: 'Tab. Amoxicillin + Clavulanate 625mg', generic_name: 'Amoxicillin + Clavulanic Acid 625mg', form: 'Tablet', route: 'Oral', dosage: '1 tablet', frequency: 'BD (Twice daily)', duration: '5 days', instructions: 'After meals' },
  { label: 'Tab. Pantoprazole 40mg', generic_name: 'Pantoprazole 40mg', form: 'Tablet', route: 'Oral', dosage: '1 tablet', frequency: 'OD (Once daily)', duration: '5 days', instructions: 'Before breakfast (Empty stomach)' },
  { label: 'Inj. Ceftriaxone 1g IV', generic_name: 'Ceftriaxone 1g', form: 'Injection', route: 'IV', dosage: '1 vial (1g)', frequency: 'BD (Twice daily)', duration: '5 days', instructions: 'Slow IV over 15 mins' },
  { label: 'Inj. Pantoprazole 40mg IV', generic_name: 'Pantoprazole 40mg', form: 'Injection', route: 'IV', dosage: '1 vial (40mg)', frequency: 'OD (Once daily)', duration: '3 days', instructions: 'Slow IV' },
  { label: 'Inj. Ondansetron 4mg IV/IM', generic_name: 'Ondansetron 4mg', form: 'Injection', route: 'IV', dosage: '2 ml (4mg)', frequency: 'Stat (Single dose)', duration: '1 day', instructions: 'Slow IV / IM for vomiting' },
  { label: 'Inj. Diclofenac 75mg IM', generic_name: 'Diclofenac Sodium 75mg/3ml', form: 'Injection', route: 'IM', dosage: '3 ml (1 amp)', frequency: 'Stat (Single dose)', duration: '1 day', instructions: 'Deep IM gluteal' },
  { label: 'Syp. Ambroxol + Terbutaline', generic_name: 'Ambroxol + Guaifenesin + Terbutaline', form: 'Syrup', route: 'Oral', dosage: '5 ml', frequency: 'TID (3 times daily)', duration: '5 days', instructions: 'After meals' },
  { label: 'Tab. Cetirizine 10mg', generic_name: 'Cetirizine 10mg', form: 'Tablet', route: 'Oral', dosage: '1 tablet', frequency: 'HS (At bedtime)', duration: '5 days', instructions: 'At bedtime' },
];

const SCHEDULE_X_TERMS = [
  'morphine', 'fentanyl', 'ketamine', 'pethidine', 'oxycodone', 'methadone',
  'buprenorphine', 'secobarbital', 'amphetamine', 'methylphenidate', 'codeine phosphate',
];

const ROUTE_OPTIONS = ['Oral', 'IV', 'IM', 'IV / IM', 'SC', 'Topical', 'Inhalation', 'Drops', 'Sublingual'];
const FREQ_OPTIONS = [
  'OD (Once daily)',
  'BD (Twice daily)',
  'TID (3 times daily)',
  'QID (4 times daily)',
  'HS (At bedtime)',
  'Stat (Single dose)',
  'SOS (As needed)',
];

const ALLERGY_CLASS_SYNONYMS: Array<[string, string[]]> = [
  ['penicillin', ['amoxicillin', 'ampicillin', 'augmentin', 'clavulan', 'piperacillin', 'penicillin']],
  ['sulfa', ['sulfa', 'sulfamethoxazole', 'cotrimoxazole', 'trimethoprim', 'bactrim']],
  ['nsaid', ['diclofenac', 'ibuprofen', 'aceclofenac', 'naproxen', 'ketorolac', 'aspirin', 'piroxicam']],
  ['cephalosporin', ['ceftriaxone', 'cefixime', 'cefuroxime', 'cefpodoxime', 'cephalexin']],
  ['fluoroquinolone', ['ciprofloxacin', 'levofloxacin', 'ofloxacin', 'moxifloxacin']],
];

const QUICK_ADVICE = [
  'Maintain hydration (2.5–3 L water/day)',
  'Light, easily digestible home-cooked meals',
  'Adequate rest; avoid strenuous exertion',
  'Steam inhalation twice daily & warm saline gargles',
  'Report immediately if fever >102°F or breathing difficulty',
];

export default function ERxPad({
  diagnosis,
  onDiagnosisChange,
  medicines,
  onMedicinesChange,
  labTests,
  onLabTestsChange,
  clinicalNotes,
  onClinicalNotesChange,
  advice = [],
  onAdviceChange,
  followupDays = null,
  onFollowupDaysChange,
  vitalsRecorded = {},
  onVitalsRecordedChange,
  showVitalsEditor = true,
  onDraftPendingChange,
  clearDraftSignal = 0,
  patientAllergies = '',
}: ERxPadProps) {
  // Medicine draft state
  const [newMed, setNewMed] = useState<ERxMedicine>({
    generic_name: '',
    form: 'Tablet',
    route: 'Oral',
    dosage: '1 tablet',
    frequency: 'BD (Twice daily)',
    duration: '5 days',
    instructions: 'After meals',
  });
  const [editingIdx, setEditingIdx] = useState<number | null>(null);

  // Voice Dictation / Free-Text Rx Parser state
  const [dictateOpen, setDictateOpen] = useState(false);
  const [dictateText, setDictateText] = useState('');
  const [isDictating, setIsDictating] = useState(false);
  const [parsingDraft, setParsingDraft] = useState(false);
  const [parseFeedback, setParseFeedback] = useState('');
  const recognitionRef = useRef<any>(null);

  // Lab test catalog search state
  const [labQuery, setLabQuery] = useState('');
  const [labCat, setLabCat] = useState('all');
  const [remoteLabs, setRemoteLabs] = useState<any[]>([]);
  const [searchingRemote, setSearchingRemote] = useState(false);

  // Notify parent when there's an un-added draft medicine typed
  useEffect(() => {
    if (!onDraftPendingChange) return;
    if (newMed.generic_name.trim()) {
      onDraftPendingChange({
        ...newMed,
        generic_name: newMed.generic_name.trim(),
        name: newMed.generic_name.trim(),
      });
    } else {
      onDraftPendingChange(null);
    }
  }, [newMed, onDraftPendingChange]);

  // Clear draft form when parent auto-commits on finalize/send
  useEffect(() => {
    if (!clearDraftSignal) return;
    setEditingIdx(null);
    setNewMed({
      generic_name: '',
      form: 'Tablet',
      route: 'Oral',
      dosage: '1 tablet',
      frequency: 'BD (Twice daily)',
      duration: '5 days',
      instructions: 'After meals',
    });
  }, [clearDraftSignal]);

  // Cleanup speech recognition on unmount
  useEffect(() => {
    return () => {
      if (recognitionRef.current) {
        try { recognitionRef.current.stop(); } catch {}
      }
    };
  }, []);

  // Debounced live search against /api/marketplace/tests/search
  useEffect(() => {
    const q = labQuery.trim();
    if (q.length < 2) {
      setRemoteLabs([]);
      setSearchingRemote(false);
      return;
    }
    let cancelled = false;
    setSearchingRemote(true);
    const timer = setTimeout(async () => {
      try {
        const res = await marketplaceAPI.searchTests(q, undefined, 250);
        if (!cancelled && Array.isArray(res?.tests)) {
          setRemoteLabs(res.tests);
        }
      } catch {
        // local catalog remains available
      } finally {
        if (!cancelled) setSearchingRemote(false);
      }
    }, 220);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [labQuery]);

  const totalCatalogCount = useMemo(() => getAllLocalDiagnosticTests().length, []);

  const displayedLabResults: DiagnosticCatalogTest[] = useMemo(() => {
    const local = searchLocalDiagnosticTests(labQuery, labCat);
    if (labQuery.trim().length >= 2 && remoteLabs.length > 0) {
      const merged = mergeRemoteDiagnosticTests(local, remoteLabs);
      if (labCat && labCat !== 'all') {
        return merged.filter((t) => t.categoryKey === labCat);
      }
      return merged;
    }
    return local;
  }, [labQuery, labCat, remoteLabs]);

  const scheduleXWarning = useMemo(() => {
    const hay = `${newMed.generic_name} ${medicines.map((m) => m.generic_name).join(' ')}`.toLowerCase();
    return SCHEDULE_X_TERMS.find((t) => hay.includes(t)) || null;
  }, [newMed.generic_name, medicines]);

  const allergyConflict = useMemo(() => {
    const cleanAllergy = (patientAllergies || '').trim().toLowerCase();
    if (!cleanAllergy || cleanAllergy === 'none' || cleanAllergy === 'not recorded' || cleanAllergy === 'nil' || cleanAllergy === 'no known allergies') {
      return null;
    }
    const allergyTokens = cleanAllergy.split(/[,;/\s]+/).map((t) => t.trim()).filter((t) => t.length >= 3);
    const medsText = `${newMed.generic_name} ${medicines.map((m) => m.generic_name || m.name || '').join(' ')}`.toLowerCase();
    if (!medsText.trim()) return null;

    for (const tok of allergyTokens) {
      if (medsText.includes(tok)) {
        return tok;
      }
    }
    for (const [allergyCls, drugs] of ALLERGY_CLASS_SYNONYMS) {
      if (cleanAllergy.includes(allergyCls) || drugs.some((d) => cleanAllergy.includes(d))) {
        const hit = drugs.find((d) => medsText.includes(d));
        if (hit) return `${hit} (patient allergic to ${patientAllergies})`;
      }
    }
    return null;
  }, [patientAllergies, newMed.generic_name, medicines]);

  const handleFormChange = (form: string) => {
    setNewMed((prev) => ({
      ...prev,
      form,
      route: ROUTE_BY_FORM[form] || prev.route || 'Oral',
      dosage: DOSE_BY_FORM[form] || prev.dosage,
      frequency:
        form === 'Injection'
          ? 'Stat (Single dose)'
          : prev.frequency === 'Stat (Single dose)'
          ? 'BD (Twice daily)'
          : prev.frequency,
      duration:
        form === 'Injection'
          ? '1 day'
          : prev.duration === '1 day'
          ? '5 days'
          : prev.duration,
    }));
  };

  const commitMedicine = () => {
    const name = newMed.generic_name.trim();
    if (!name) return;
    const item: ERxMedicine = {
      ...newMed,
      generic_name: name,
      name,
      form: newMed.form || 'Tablet',
      route: newMed.route || 'Oral',
      dose: newMed.dosage,
      freq: newMed.frequency,
      days: newMed.duration,
      notes: newMed.instructions,
    };
    if (editingIdx !== null) {
      const next = [...medicines];
      next[editingIdx] = item;
      onMedicinesChange(next);
      setEditingIdx(null);
    } else {
      onMedicinesChange([...medicines, item]);
    }
    setNewMed({
      generic_name: '',
      form: 'Tablet',
      route: 'Oral',
      dosage: '1 tablet',
      frequency: 'BD (Twice daily)',
      duration: '5 days',
      instructions: 'After meals',
    });
  };

  const startEditMedicine = (idx: number) => {
    const m = medicines[idx];
    setNewMed({
      generic_name: m.generic_name || m.name || '',
      form: m.form || 'Tablet',
      route: m.route || 'Oral',
      dosage: m.dosage || m.dose || '1 tablet',
      frequency: m.frequency || m.freq || 'BD (Twice daily)',
      duration: m.duration || m.days || '5 days',
      instructions: m.instructions || m.notes || 'After meals',
    });
    setEditingIdx(idx);
  };

  const addPreset = (preset: Partial<ERxMedicine>) => {
    const item: ERxMedicine = {
      generic_name: preset.generic_name || '',
      name: preset.generic_name || '',
      form: preset.form || 'Tablet',
      route: preset.route || 'Oral',
      dosage: preset.dosage || '1 tablet',
      dose: preset.dosage || '1 tablet',
      frequency: preset.frequency || 'BD (Twice daily)',
      freq: preset.frequency || 'BD (Twice daily)',
      duration: preset.duration || '5 days',
      days: preset.duration || '5 days',
      instructions: preset.instructions || 'After meals',
      notes: preset.instructions || 'After meals',
    };
    onMedicinesChange([...medicines, item]);
  };

  const toggleDictation = () => {
    if (typeof window === 'undefined') return;
    const SR = (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition;
    if (!SR) {
      setParseFeedback('Voice dictation is supported in Chrome/Edge. You can type or paste your Rx below.');
      return;
    }
    if (isDictating && recognitionRef.current) {
      try { recognitionRef.current.stop(); } catch {}
      setIsDictating(false);
      return;
    }
    const rec = new SR();
    rec.continuous = true;
    rec.interimResults = true;
    rec.lang = 'en-IN';
    rec.onresult = (event: any) => {
      let chunk = '';
      for (let i = event.resultIndex; i < event.results.length; i++) {
        if (event.results[i].isFinal) {
          chunk += event.results[i][0].transcript + ' ';
        }
      }
      if (chunk) {
        setDictateText((prev) => (prev ? `${prev.trimEnd()} ${chunk}` : chunk));
      }
    };
    rec.onerror = () => setIsDictating(false);
    rec.onend = () => setIsDictating(false);
    recognitionRef.current = rec;
    try {
      rec.start();
      setIsDictating(true);
      setParseFeedback('Listening... speak medicines, injections, diagnosis, or lab tests.');
    } catch {
      setParseFeedback('Allow microphone permission to dictate Rx.');
    }
  };

  const handleParseDraft = async () => {
    if (!dictateText.trim()) return;
    setParsingDraft(true);
    setParseFeedback('');
    try {
      const res = await telemedAPI.parseRxDraft(dictateText.trim());
      if (res?.diagnosis && !diagnosis.trim()) {
        onDiagnosisChange(res.diagnosis);
      }
      if (Array.isArray(res?.medicines) && res.medicines.length > 0) {
        onMedicinesChange([...medicines, ...res.medicines]);
      }
      if (Array.isArray(res?.lab_tests) && res.lab_tests.length > 0) {
        const merged = Array.from(new Set([...labTests, ...res.lab_tests]));
        onLabTestsChange(merged);
      }
      if (res?.clinical_notes && !clinicalNotes.trim()) {
        onClinicalNotesChange(res.clinical_notes);
      }
      if (Array.isArray(res?.advice) && res.advice.length > 0 && onAdviceChange) {
        onAdviceChange(Array.from(new Set([...advice, ...res.advice])));
      }
      if (res?.followup_in_days && onFollowupDaysChange) {
        onFollowupDaysChange(Number(res.followup_in_days));
      }
      const medCount = res?.medicines?.length || 0;
      const labCount = res?.lab_tests?.length || 0;
      setParseFeedback(`Added ${medCount} medication(s) and ${labCount} lab test(s) from your Rx note.`);
      if (medCount > 0 || labCount > 0) {
        setDictateText('');
      }
    } catch (err: any) {
      setParseFeedback(err?.message || 'Could not parse Rx draft.');
    } finally {
      setParsingDraft(false);
    }
  };

  const toggleLabTest = (testName: string) => {
    if (labTests.includes(testName)) {
      onLabTestsChange(labTests.filter((t) => t !== testName));
    } else {
      onLabTestsChange([...labTests, testName]);
    }
  };

  const toggleAdvice = (item: string) => {
    if (!onAdviceChange) return;
    if (advice.includes(item)) {
      onAdviceChange(advice.filter((a) => a !== item));
    } else {
      onAdviceChange([...advice, item]);
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      {/* 1. Voice Dictation / Free-Text Multi-Rx Bar */}
      <div
        style={{
          background: 'linear-gradient(135deg, #f0f9ff 0%, #f8fafc 100%)',
          border: '1px solid #bae6fd',
          borderRadius: 12,
          padding: 12,
        }}
      >
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 7, fontSize: '0.8rem', fontWeight: 700, color: '#0369a1' }}>
            <Sparkles size={15} />
            <span>Write or Dictate Full Rx (Multiple Medicines &amp; Injections)</span>
          </div>
          <div style={{ display: 'flex', gap: 6 }}>
            <button
              type="button"
              onClick={() => {
                setDictateOpen(true);
                toggleDictation();
              }}
              style={{
                padding: '6px 11px',
                borderRadius: 8,
                border: isDictating ? '1.5px solid #dc2626' : '1px solid #0284c7',
                background: isDictating ? '#fef2f2' : '#0284c7',
                color: isDictating ? '#dc2626' : '#ffffff',
                fontSize: '0.76rem',
                fontWeight: 700,
                cursor: 'pointer',
                display: 'inline-flex',
                alignItems: 'center',
                gap: 5,
                minHeight: 34,
              }}
            >
              {isDictating ? <MicOff size={13} /> : <Mic size={13} />}
              {isDictating ? 'Stop Mic' : 'Dictate Rx'}
            </button>
            <button
              type="button"
              onClick={() => setDictateOpen((v) => !v)}
              style={{
                padding: '6px 10px',
                borderRadius: 8,
                border: '1px solid #cbd5e1',
                background: '#ffffff',
                color: '#334155',
                fontSize: '0.76rem',
                fontWeight: 600,
                cursor: 'pointer',
                minHeight: 34,
              }}
            >
              {dictateOpen ? 'Hide' : 'Type / Paste Rx'}
            </button>
          </div>
        </div>

        {dictateOpen && (
          <div style={{ marginTop: 10, display: 'flex', flexDirection: 'column', gap: 8 }}>
            <textarea
              rows={3}
              value={dictateText}
              onChange={(e) => setDictateText(e.target.value)}
              placeholder={'Example:\nDiagnosis: Acute Pharyngitis (J02.9)\nTab. Amoxicillin Clavulanate 625mg BD for 5 days after meals\nInj. Ceftriaxone 1g IV Stat\nTab. Paracetamol 650mg TID 3 days\nLabs: CBC, CRP\nFollow up in 5 days'}
              style={{
                width: '100%',
                padding: '9px 11px',
                borderRadius: 8,
                border: '1px solid #93c5fd',
                background: '#ffffff',
                fontSize: '0.82rem',
                lineHeight: 1.5,
              }}
            />
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <span style={{ fontSize: '0.74rem', color: '#475569' }}>
                {parseFeedback || 'Supports Tablets, Capsules, Injections (IV/IM/SC), Syrups, Labs & Diagnosis.'}
              </span>
              <button
                type="button"
                disabled={parsingDraft || !dictateText.trim()}
                onClick={handleParseDraft}
                className="cm-btn cm-btn--primary cm-btn--sm"
                style={{ minHeight: 36, display: 'inline-flex', alignItems: 'center', gap: 6 }}
              >
                {parsingDraft ? <Loader2 size={14} className="animate-spin" /> : <Sparkles size={14} />}
                {parsingDraft ? 'Parsing...' : 'Parse & Add to Rx'}
              </button>
            </div>
          </div>
        )}
      </div>

      {/* 2. Primary Diagnosis (Free text + ICD-10 Quick Chips) */}
      <div>
        <label style={{ fontSize: 'var(--cm-text-xs, 0.76rem)', fontWeight: 700, color: 'var(--cm-ink, #0f172a)', display: 'block', marginBottom: 6, textTransform: 'uppercase' }}>
          Primary Clinical Diagnosis (ICD-10 Standard)
        </label>
        <input
          type="text"
          value={diagnosis}
          onChange={(e) => onDiagnosisChange(e.target.value)}
          placeholder="Type diagnosis (e.g. Acute Viral Pharyngitis J02.9) or pick below..."
          style={{
            width: '100%',
            padding: '9px 12px',
            borderRadius: 8,
            background: '#ffffff',
            border: '1px solid #cbd5e1',
            color: '#0f172a',
            fontSize: '0.86rem',
            marginBottom: 8,
          }}
        />
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 5 }}>
          {COMMON_DIAGNOSES.map((d) => (
            <button
              key={d}
              type="button"
              onClick={() => onDiagnosisChange(d)}
              style={{
                padding: '3px 9px',
                borderRadius: 999,
                fontSize: '0.72rem',
                fontWeight: 600,
                border: diagnosis === d ? '1px solid #0284c7' : '1px solid #e2e8f0',
                background: diagnosis === d ? '#e0f2fe' : '#f8fafc',
                color: diagnosis === d ? '#0369a1' : '#475569',
                cursor: 'pointer',
              }}
            >
              {diagnosis === d ? '✓ ' : '+ '}
              {d.split(' (')[0]}
            </button>
          ))}
        </div>
      </div>

      {/* 3. Doctor Recorded Vitals (Optional, Collapsible Grid) */}
      {showVitalsEditor && onVitalsRecordedChange && (
        <div style={{ background: '#f8fafc', border: '1px solid #e2e8f0', borderRadius: 10, padding: '10px 12px' }}>
          <div style={{ fontSize: '0.72rem', fontWeight: 700, color: '#475569', textTransform: 'uppercase', marginBottom: 6 }}>
            Clinical Vitals Noted During Call (Optional)
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(95px, 1fr))', gap: 6 }}>
            {[
              { key: 'bp', placeholder: 'BP (120/80)' },
              { key: 'pulse', placeholder: 'Pulse (bpm)' },
              { key: 'temp', placeholder: 'Temp (°F)' },
              { key: 'spo2', placeholder: 'SpO2 (%)' },
              { key: 'weight', placeholder: 'Weight (kg)' },
            ].map((v) => (
              <input
                key={v.key}
                type="text"
                value={vitalsRecorded[v.key] || ''}
                onChange={(e) => onVitalsRecordedChange({ ...vitalsRecorded, [v.key]: e.target.value })}
                placeholder={v.placeholder}
                style={{
                  padding: '6px 8px',
                  borderRadius: 6,
                  border: '1px solid #cbd5e1',
                  fontSize: '0.76rem',
                  background: '#ffffff',
                }}
              />
            ))}
          </div>
        </div>
      )}

      {/* 4. Schedule X & Allergy Guardrails */}
      {scheduleXWarning && (
        <div
          style={{
            padding: '10px 12px',
            borderRadius: 8,
            background: '#fef2f2',
            border: '1px solid #fecaca',
            color: '#991b1b',
            fontSize: '0.78rem',
            fontWeight: 600,
            display: 'flex',
            alignItems: 'center',
            gap: 8,
          }}
        >
          <AlertTriangle size={16} style={{ flexShrink: 0 }} />
          <span>
            NMC Telemedicine Guardrail: <strong>{scheduleXWarning}</strong> belongs to Schedule X / NDPS restricted drugs and cannot be prescribed over teleconsultation.
          </span>
        </div>
      )}

      {allergyConflict && (
        <div
          style={{
            padding: '10px 12px',
            borderRadius: 8,
            background: '#fff7ed',
            border: '1px solid #fdba74',
            color: '#9a3412',
            fontSize: '0.78rem',
            fontWeight: 600,
            display: 'flex',
            alignItems: 'center',
            gap: 8,
          }}
        >
          <AlertTriangle size={16} style={{ flexShrink: 0 }} />
          <span>
            Drug–Allergy Alert: Possible cross-reaction with <strong>{allergyConflict}</strong>. Review patient allergies ({patientAllergies}) before prescribing.
          </span>
        </div>
      )}

      {/* 5. Prescribed Medicines & Injections List */}
      <div>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
          <span style={{ fontSize: '0.76rem', fontWeight: 700, color: '#0f172a', textTransform: 'uppercase' }}>
            ℞ Prescribed Medicines &amp; Injections ({medicines.length})
          </span>
          <span style={{ fontSize: '0.72rem', color: '#64748b' }}>Add as many items as needed</span>
        </div>

        {medicines.length > 0 && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8, marginBottom: 12 }}>
            {medicines.map((med, idx) => {
              const isInj = (med.form || '').toLowerCase().includes('inj') || (med.route || '').toUpperCase() === 'IV' || (med.route || '').toUpperCase() === 'IM';
              return (
                <div
                  key={idx}
                  style={{
                    background: editingIdx === idx ? '#eff6ff' : '#f8fafc',
                    borderRadius: 10,
                    border: editingIdx === idx ? '1.5px solid #0284c7' : '1px solid #e2e8f0',
                    padding: '10px 12px',
                    display: 'flex',
                    justifyContent: 'space-between',
                    alignItems: 'center',
                    gap: 10,
                  }}
                >
                  <div style={{ minWidth: 0, flex: 1 }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                      <span
                        style={{
                          display: 'inline-flex',
                          alignItems: 'center',
                          gap: 4,
                          padding: '2px 7px',
                          borderRadius: 6,
                          fontSize: '0.68rem',
                          fontWeight: 700,
                          background: isInj ? '#fef3c7' : '#e0f2fe',
                          color: isInj ? '#92400e' : '#0369a1',
                        }}
                      >
                        {isInj ? <Syringe size={11} /> : <Pill size={11} />}
                        {med.form || 'Tablet'} · {med.route || 'Oral'}
                      </span>
                      <span style={{ fontWeight: 700, fontSize: '0.88rem', color: '#0f172a' }}>
                        {idx + 1}. {med.generic_name || med.name}
                      </span>
                    </div>
                    <div style={{ fontSize: '0.76rem', color: '#475569', marginTop: 4 }}>
                      {med.dosage || med.dose} · {med.frequency || med.freq} · {med.duration || med.days} ·{' '}
                      <em>{med.instructions || med.notes || 'After meals'}</em>
                    </div>
                  </div>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 4, flexShrink: 0 }}>
                    <button
                      type="button"
                      onClick={() => startEditMedicine(idx)}
                      title="Edit item"
                      style={{
                        background: '#ffffff',
                        border: '1px solid #cbd5e1',
                        borderRadius: 6,
                        color: '#0369a1',
                        cursor: 'pointer',
                        padding: 6,
                        minWidth: 32,
                        minHeight: 32,
                        display: 'grid',
                        placeItems: 'center',
                      }}
                    >
                      <Edit3 size={14} />
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        onMedicinesChange(medicines.filter((_, i) => i !== idx));
                        if (editingIdx === idx) setEditingIdx(null);
                      }}
                      title="Remove item"
                      style={{
                        background: '#ffffff',
                        border: '1px solid #fecaca',
                        borderRadius: 6,
                        color: '#dc2626',
                        cursor: 'pointer',
                        padding: 6,
                        minWidth: 32,
                        minHeight: 32,
                        display: 'grid',
                        placeItems: 'center',
                      }}
                    >
                      <Trash2 size={14} />
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        )}

        {/* Add / Edit Medicine or Injection Form */}
        <div
          style={{
            background: '#ffffff',
            borderRadius: 12,
            border: '1.5px dashed #94a3b8',
            padding: 12,
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
            <span style={{ fontSize: '0.74rem', fontWeight: 700, color: '#0369a1', textTransform: 'uppercase' }}>
              {editingIdx !== null ? `Editing Item #${editingIdx + 1}` : '+ Add Medicine or Injection'}
            </span>
            {editingIdx !== null && (
              <button
                type="button"
                onClick={() => {
                  setEditingIdx(null);
                  setNewMed({
                    generic_name: '',
                    form: 'Tablet',
                    route: 'Oral',
                    dosage: '1 tablet',
                    frequency: 'BD (Twice daily)',
                    duration: '5 days',
                    instructions: 'After meals',
                  });
                }}
                style={{ background: 'none', border: 'none', color: '#64748b', fontSize: '0.74rem', cursor: 'pointer' }}
              >
                Cancel edit
              </button>
            )}
          </div>

          {/* Form + Route + Medicine Name */}
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(120px, 1fr))', gap: 8, marginBottom: 8 }}>
            <select
              value={newMed.form || 'Tablet'}
              onChange={(e) => handleFormChange(e.target.value)}
              aria-label="Formulation type"
              style={{
                padding: '8px 10px',
                borderRadius: 8,
                border: '1px solid #cbd5e1',
                fontSize: '0.8rem',
                background: '#f8fafc',
                fontWeight: 600,
              }}
            >
              {MED_FORMS.map((f) => (
                <option key={f} value={f}>
                  {f}
                </option>
              ))}
            </select>

            <select
              value={newMed.route || 'Oral'}
              onChange={(e) => setNewMed({ ...newMed, route: e.target.value })}
              aria-label="Administration route"
              style={{
                padding: '8px 10px',
                borderRadius: 8,
                border: '1px solid #cbd5e1',
                fontSize: '0.8rem',
                background: '#f8fafc',
                fontWeight: 600,
              }}
            >
              {ROUTE_OPTIONS.map((r) => (
                <option key={r} value={r}>
                  Route: {r}
                </option>
              ))}
              {newMed.route && !ROUTE_OPTIONS.includes(newMed.route) && (
                <option value={newMed.route}>Route: {newMed.route}</option>
              )}
            </select>

            <input
              type="text"
              placeholder={
                newMed.form === 'Injection'
                  ? 'Injection & strength (e.g. Ceftriaxone 1g)'
                  : 'Generic name & strength (e.g. Azithromycin 500mg)'
              }
              value={newMed.generic_name}
              onChange={(e) => setNewMed({ ...newMed, generic_name: e.target.value })}
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  e.preventDefault();
                  commitMedicine();
                }
              }}
              style={{
                gridColumn: '1 / -1',
                padding: '9px 11px',
                borderRadius: 8,
                border: '1px solid #cbd5e1',
                fontSize: '0.84rem',
                background: '#ffffff',
              }}
            />
          </div>

          {/* Dosage, Frequency, Duration, Instructions */}
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(120px, 1fr))', gap: 8, marginBottom: 8 }}>
            <input
              type="text"
              placeholder="Dosage (e.g. 1 tab / 1 vial)"
              value={newMed.dosage}
              onChange={(e) => setNewMed({ ...newMed, dosage: e.target.value })}
              style={{ padding: '8px 10px', borderRadius: 8, border: '1px solid #cbd5e1', fontSize: '0.8rem' }}
            />
            <select
              value={newMed.frequency}
              onChange={(e) => setNewMed({ ...newMed, frequency: e.target.value })}
              style={{ padding: '8px 10px', borderRadius: 8, border: '1px solid #cbd5e1', fontSize: '0.8rem', background: '#fff' }}
            >
              {FREQ_OPTIONS.map((f) => (
                <option key={f} value={f}>{f}</option>
              ))}
              {newMed.frequency && !FREQ_OPTIONS.includes(newMed.frequency) && (
                <option value={newMed.frequency}>{newMed.frequency}</option>
              )}
            </select>
            <input
              type="text"
              placeholder="Duration (e.g. 5 days)"
              value={newMed.duration}
              onChange={(e) => setNewMed({ ...newMed, duration: e.target.value })}
              style={{ padding: '8px 10px', borderRadius: 8, border: '1px solid #cbd5e1', fontSize: '0.8rem' }}
            />
            <input
              type="text"
              placeholder="Timing / Instructions (e.g. After meals / Slow IV)"
              value={newMed.instructions}
              onChange={(e) => setNewMed({ ...newMed, instructions: e.target.value })}
              style={{ padding: '8px 10px', borderRadius: 8, border: '1px solid #cbd5e1', fontSize: '0.8rem' }}
            />
          </div>

          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <span style={{ fontSize: '0.72rem', color: '#64748b' }}>
              Press Enter or click Add to include multiple tablets, syrups &amp; injections.
            </span>
            <button
              type="button"
              onClick={commitMedicine}
              disabled={!newMed.generic_name.trim()}
              className="cm-btn cm-btn--primary cm-btn--sm"
              style={{ minHeight: 38, display: 'inline-flex', alignItems: 'center', gap: 5, fontWeight: 700 }}
            >
              <Plus size={15} />
              {editingIdx !== null ? 'Update Item' : 'Add to Rx'}
            </button>
          </div>

          {/* Quick-Add Common Medicines & Injections */}
          <div style={{ marginTop: 10, paddingTop: 8, borderTop: '1px solid #f1f5f9' }}>
            <div style={{ fontSize: '0.68rem', fontWeight: 700, color: '#64748b', textTransform: 'uppercase', marginBottom: 5 }}>
              1-Click Common Formulations &amp; Injections
            </div>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 5 }}>
              {QUICK_RX_PRESETS.map((p) => (
                <button
                  key={p.label}
                  type="button"
                  onClick={() => addPreset(p)}
                  style={{
                    padding: '4px 8px',
                    borderRadius: 6,
                    fontSize: '0.72rem',
                    fontWeight: 600,
                    border: p.form === 'Injection' ? '1px solid #fde68a' : '1px solid #e2e8f0',
                    background: p.form === 'Injection' ? '#fffbeb' : '#f8fafc',
                    color: p.form === 'Injection' ? '#92400e' : '#334155',
                    cursor: 'pointer',
                  }}
                >
                  + {p.label}
                </button>
              ))}
            </div>
          </div>
        </div>
      </div>

      {/* 6. Full Searchable CallMedex Lab Tests & Radiology Catalog */}
      <div style={{ background: '#f8fafc', border: '1px solid #e2e8f0', borderRadius: 12, padding: 12 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8, gap: 8, flexWrap: 'wrap' }}>
          <span style={{ fontSize: '0.76rem', fontWeight: 700, color: '#0f172a', textTransform: 'uppercase', display: 'inline-flex', alignItems: 'center', gap: 6 }}>
            <FlaskConical size={14} color="#0284c7" />
            CallMedex Lab Tests &amp; Scans ({labTests.length} selected · {totalCatalogCount}+ searchable)
          </span>
          {searchingRemote && (
            <span style={{ fontSize: '0.72rem', color: '#0284c7', display: 'inline-flex', alignItems: 'center', gap: 4 }}>
              <Loader2 size={12} className="animate-spin" /> Searching catalog...
            </span>
          )}
        </div>

        {/* Selected Lab Tests Pills */}
        {labTests.length > 0 && (
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginBottom: 10 }}>
            {labTests.map((test) => (
              <span
                key={test}
                style={{
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: 6,
                  padding: '5px 10px',
                  borderRadius: 999,
                  background: '#0284c7',
                  color: '#ffffff',
                  fontSize: '0.76rem',
                  fontWeight: 600,
                }}
              >
                <Check size={12} />
                {test}
                <button
                  type="button"
                  onClick={() => toggleLabTest(test)}
                  aria-label={`Remove ${test}`}
                  style={{ background: 'none', border: 'none', color: '#ffffff', cursor: 'pointer', padding: 0, display: 'grid', placeItems: 'center' }}
                >
                  <X size={13} />
                </button>
              </span>
            ))}
          </div>
        )}

        {/* Search Input + Add Custom */}
        <div style={{ display: 'flex', gap: 8, marginBottom: 8, flexWrap: 'wrap' }}>
          <div style={{ position: 'relative', flex: '1 1 220px' }}>
            <Search size={14} style={{ position: 'absolute', left: 10, top: '50%', transform: 'translateY(-50%)', color: '#64748b' }} />
            <input
              type="text"
              value={labQuery}
              onChange={(e) => setLabQuery(e.target.value)}
              placeholder="Search any CallMedex lab test or scan (CBC, HbA1c, Thyroid, MRI, X-Ray...)"
              style={{
                width: '100%',
                padding: '8px 10px 8px 32px',
                borderRadius: 8,
                border: '1px solid #cbd5e1',
                fontSize: '0.82rem',
                background: '#ffffff',
              }}
            />
          </div>
          {labQuery.trim() && !displayedLabResults.some((r) => r.name.toLowerCase() === labQuery.trim().toLowerCase()) && (
            <button
              type="button"
              onClick={() => {
                toggleLabTest(labQuery.trim());
                setLabQuery('');
              }}
              className="cm-btn cm-btn--secondary cm-btn--sm"
              style={{ fontSize: '0.76rem', minHeight: 36 }}
            >
              + Add &quot;{labQuery.trim()}&quot;
            </button>
          )}
        </div>

        {/* Category filter chips */}
        <div style={{ display: 'flex', gap: 6, overflowX: 'auto', paddingBottom: 6, marginBottom: 6, maxWidth: '100%' }}>
          {DIAGNOSTIC_CATEGORY_FILTERS.map((cat) => (
            <button
              key={cat.key}
              type="button"
              onClick={() => setLabCat(cat.key)}
              style={{
                flex: '0 0 auto',
                padding: '4px 10px',
                borderRadius: 999,
                fontSize: '0.72rem',
                fontWeight: 600,
                cursor: 'pointer',
                border: labCat === cat.key ? '1px solid #0284c7' : '1px solid #cbd5e1',
                background: labCat === cat.key ? '#e0f2fe' : '#ffffff',
                color: labCat === cat.key ? '#0369a1' : '#475569',
              }}
            >
              {cat.label}
            </button>
          ))}
        </div>

        {/* Matched result count */}
        <div
          data-testid="erx-lab-match-count"
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            flexWrap: 'wrap',
            gap: 6,
            marginBottom: 6,
            fontSize: '0.72rem',
            fontWeight: 600,
            color: '#475569',
          }}
        >
          <span>
            Showing {displayedLabResults.length} matching test{displayedLabResults.length === 1 ? '' : 's'}
            {labQuery.trim() ? ` for "${labQuery.trim()}"` : ''}
          </span>
          <span style={{ color: '#64748b' }}>
            {DIAGNOSTIC_CATEGORY_FILTERS.find((c) => c.key === labCat)?.label || 'All Services'}
          </span>
        </div>

        {/* Scrollable matching tests list */}
        <div
          style={{
            maxHeight: 190,
            overflowY: 'auto',
            border: '1px solid #e2e8f0',
            borderRadius: 8,
            background: '#ffffff',
          }}
        >
          {displayedLabResults.length === 0 ? (
            <div style={{ padding: 14, textAlign: 'center', fontSize: '0.78rem', color: '#64748b' }}>
              No matching catalog tests found. Click &quot;+ Add&quot; above to add it manually.
            </div>
          ) : (
            displayedLabResults.map((item) => {
              const selected = labTests.includes(item.name);
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => toggleLabTest(item.name)}
                  style={{
                    width: '100%',
                    textAlign: 'left',
                    padding: '8px 12px',
                    border: 'none',
                    borderBottom: '1px solid #f1f5f9',
                    background: selected ? '#f0f9ff' : '#ffffff',
                    cursor: 'pointer',
                    display: 'flex',
                    justifyContent: 'space-between',
                    alignItems: 'center',
                    gap: 8,
                  }}
                >
                  <div style={{ minWidth: 0 }}>
                    <div style={{ fontSize: '0.8rem', fontWeight: 600, color: selected ? '#0369a1' : '#0f172a' }}>
                      {item.name}
                    </div>
                    <div style={{ fontSize: '0.7rem', color: '#64748b' }}>
                      {item.category}
                      {typeof item.price === 'number' && item.price > 0 ? ` · ₹${Math.round(item.price)}` : ''}
                    </div>
                  </div>
                  <span
                    style={{
                      flexShrink: 0,
                      padding: '3px 8px',
                      borderRadius: 6,
                      fontSize: '0.72rem',
                      fontWeight: 700,
                      background: selected ? '#0284c7' : '#f1f5f9',
                      color: selected ? '#ffffff' : '#334155',
                    }}
                  >
                    {selected ? 'Selected ✓' : '+ Add'}
                  </span>
                </button>
              );
            })
          )}
        </div>
      </div>

      {/* 7. Clinical Advice & Follow-up */}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 12 }}>
        <div>
          <label style={{ fontSize: '0.76rem', fontWeight: 700, color: '#0f172a', display: 'block', marginBottom: 6, textTransform: 'uppercase' }}>
            Clinical Advice &amp; Precautions
          </label>
          <textarea
            rows={3}
            value={clinicalNotes}
            onChange={(e) => onClinicalNotesChange(e.target.value)}
            placeholder="Diet, hydration, warning signs, administration instructions..."
            style={{
              width: '100%',
              padding: '9px 11px',
              borderRadius: 8,
              border: '1px solid #cbd5e1',
              fontSize: '0.82rem',
              background: '#ffffff',
            }}
          />
          {onAdviceChange && (
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4, marginTop: 6 }}>
              {QUICK_ADVICE.map((adv) => (
                <button
                  key={adv}
                  type="button"
                  onClick={() => toggleAdvice(adv)}
                  style={{
                    padding: '3px 8px',
                    borderRadius: 999,
                    fontSize: '0.7rem',
                    fontWeight: 600,
                    cursor: 'pointer',
                    border: advice.includes(adv) ? '1px solid #16a34a' : '1px solid #e2e8f0',
                    background: advice.includes(adv) ? '#f0fdf4' : '#f8fafc',
                    color: advice.includes(adv) ? '#15803d' : '#475569',
                  }}
                >
                  {advice.includes(adv) ? '✓ ' : '+ '}
                  {adv}
                </button>
              ))}
            </div>
          )}
        </div>

        {onFollowupDaysChange && (
          <div>
            <label style={{ fontSize: '0.76rem', fontWeight: 700, color: '#0f172a', display: 'flex', alignItems: 'center', gap: 5, marginBottom: 6, textTransform: 'uppercase' }}>
              <Calendar size={13} /> Recommended Follow-Up
            </label>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
              {[
                { label: 'No follow-up', val: null },
                { label: '3 days', val: 3 },
                { label: '5 days', val: 5 },
                { label: '7 days', val: 7 },
                { label: '14 days', val: 14 },
                { label: '30 days', val: 30 },
              ].map((opt) => (
                <button
                  key={String(opt.val)}
                  type="button"
                  onClick={() => onFollowupDaysChange(opt.val)}
                  style={{
                    padding: '6px 10px',
                    borderRadius: 8,
                    fontSize: '0.76rem',
                    fontWeight: 600,
                    cursor: 'pointer',
                    border: followupDays === opt.val ? '1.5px solid #0284c7' : '1px solid #cbd5e1',
                    background: followupDays === opt.val ? '#e0f2fe' : '#ffffff',
                    color: followupDays === opt.val ? '#0369a1' : '#475569',
                  }}
                >
                  {opt.label}
                </button>
              ))}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
