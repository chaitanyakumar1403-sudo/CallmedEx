"use client";

import { useState, useEffect, useCallback, useMemo } from "react";
import { useRouter } from "next/navigation";
import {
  MapPin,
  Stethoscope,
  User,
  Activity,
  HeartPulse,
  Calendar,
  ShieldCheck,
  CheckCircle2,
  Send,
  Heart,
  Droplets,
  Wind,
  Eye,
  Search,
  Plus,
  X,
  Phone,
  Clock,
  Navigation,
  Thermometer,
  FileText,
  AlertTriangle,
  Award,
  Pencil,
  Trash2,
  Settings,
  ChevronRight,
  Wallet,
} from "@/components/ui/icons";
import { Banner, Modal } from "@/components/ui";
import { catalogToProcedures, mergeSavedScope, toScopePayload, splitFee } from "./nurseScope.mjs";

import ProviderDispatchTracker from "../components/ProviderDispatchTracker";
import ProviderWalletPanel from "../components/ProviderWalletPanel";
import DashboardProfile from "../components/DashboardProfile";
import SelfieVerificationCard from "../components/SelfieVerificationCard";
import NurseToolsModal from "../../../components/NurseToolsModal";
import NurseFieldOps3D from "../components/NurseFieldOps3D";
import DashboardShell, { SkeletonRows } from "../components/DashboardShell";

const apiBase = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
const getToken = () => (typeof window !== "undefined" ? localStorage.getItem("token") : null);

interface NursingProcedure {
  code: string;
  name: string;
  category: string;
  standard_fee: number;
  nurse_net: number;
  platform_fee: number;
  duration: string;
  supplies: string;
  enabled: boolean;
  is_custom?: boolean;
}

const DEFAULT_EXCEL_PROCEDURES: NursingProcedure[] = [
  {
    code: "nurse_vitals",
    name: "Vital Signs Monitoring (BP, PR, SpO2, Temp, RR) & Health Charting",
    category: "Basic Nursing Procedures",
    standard_fee: 300,
    nurse_net: 240,
    platform_fee: 60,
    duration: "Per Visit (30 min)",
    supplies: "BP cuff, pulse oximeter, thermometer, charting sheet",
    enabled: true,
  },
  {
    code: "nurse_injection",
    name: "Subcutaneous / Intramuscular (IM/SC) Injection Administration",
    category: "Basic Nursing Procedures",
    standard_fee: 250,
    nurse_net: 200,
    platform_fee: 50,
    duration: "Per Visit",
    supplies: "Syringe, spirit swab, disposal kit",
    enabled: true,
  },
  {
    code: "nurse_iv_cannulation",
    name: "Intravenous (IV) Cannulation & Saline Infusion Setup",
    category: "Basic Nursing Procedures",
    standard_fee: 450,
    nurse_net: 360,
    platform_fee: 90,
    duration: "Per Procedure",
    supplies: "IV cannula, infusion set, micro-pore tape",
    enabled: true,
  },
  {
    code: "nurse_rbs_monitoring",
    name: "Random Blood Glucose (RBS / GRBS) Monitoring with Glucometer",
    category: "Basic Nursing Procedures",
    standard_fee: 200,
    nurse_net: 160,
    platform_fee: 40,
    duration: "Per Visit",
    supplies: "Glucometer, test strips, lancet, spirit swab",
    enabled: true,
  },
  {
    code: "nurse_minor_dressing",
    name: "Simple Aseptic Wound Dressing (Minor cuts, clean stitches, abrasions)",
    category: "Wound & Surgical Care",
    standard_fee: 350,
    nurse_net: 280,
    platform_fee: 70,
    duration: "Per Dressing",
    supplies: "Sterile gauze, povidone-iodine, surgical tape",
    enabled: true,
  },
  {
    code: "nurse_complex_dressing",
    name: "Complex / Post-Surgical Incision & Bed Sore Care (Stages I & II)",
    category: "Wound & Surgical Care",
    standard_fee: 800,
    nurse_net: 640,
    platform_fee: 160,
    duration: "Per Dressing",
    supplies: "Specialized alginate/foam dressings, sterile kit",
    enabled: false,
  },
  {
    code: "nurse_suture_removal",
    name: "Suture / Surgical Staple Removal with Antiseptic Dressing",
    category: "Wound & Surgical Care",
    standard_fee: 400,
    nurse_net: 320,
    platform_fee: 80,
    duration: "Per Procedure",
    supplies: "Suture removal kit, antiseptic, protective pad",
    enabled: false,
  },
  {
    code: "nurse_catheter",
    name: "Urinary Catheterization (Foley's insertion / replacement / removal)",
    category: "Device & Tube Management",
    standard_fee: 600,
    nurse_net: 480,
    platform_fee: 120,
    duration: "Per Procedure",
    supplies: "Foley catheter, uro-bag, sterile lignocaine jelly",
    enabled: false,
  },
  {
    code: "nurse_ryles_tube",
    name: "Ryle's Tube (Nasogastric / NG Tube) Insertion & Aspiration Check",
    category: "Device & Tube Management",
    standard_fee: 700,
    nurse_net: 560,
    platform_fee: 140,
    duration: "Per Procedure",
    supplies: "Ryle's tube, lubricant, feeding syringe",
    enabled: false,
  },
  {
    code: "nurse_tracheostomy",
    name: "Tracheostomy Tube Suctioning, Cleaning & Cannula Hygiene",
    category: "Device & Tube Management",
    standard_fee: 850,
    nurse_net: 680,
    platform_fee: 170,
    duration: "Per Visit",
    supplies: "Suction catheter, sterile saline, tracheostomy bib",
    enabled: false,
  },
  {
    code: "nurse_shift_12hr",
    name: "Skilled General Nursing Duty (Continuous Bedside Monitoring - 12 Hours)",
    category: "Shift & Continuous Care",
    standard_fee: 1600,
    nurse_net: 1280,
    platform_fee: 320,
    duration: "12 Hours Shift",
    supplies: "Complete bedside monitoring & medication chart",
    enabled: false,
  },
  {
    code: "nurse_shift_24hr",
    name: "24-Hour Residential Skilled Nursing Care (Dual-Shift / Stay)",
    category: "Shift & Continuous Care",
    standard_fee: 3000,
    nurse_net: 2400,
    platform_fee: 600,
    duration: "24 Hours Shift",
    supplies: "Round-the-clock bedside monitoring chart",
    enabled: false,
  },
];

interface ProcedureDraft {
  code: string | null; // null = new custom procedure
  name: string;
  category: string;
  fee: string;
  duration: string;
  supplies: string;
  custom: boolean;
}

const CUSTOM_CATEGORIES = [
  "Basic Nursing", "Wound Care", "Critical Bedside", "Specialized Care", "Respiratory", "Continuous Attendant",
];

interface NurseJob {
  id: string;
  dispatch_id?: string;
  booking_id?: string;
  patient_id?: string;
  patient_name?: string;
  patient_age_gender?: string;
  patient_phone?: string;
  patient_address?: string;
  scheduled_time?: string;
  slot_time?: string;
  service_name?: string;
  procedure?: string;
  scheduled_date?: string;
  total_price?: number;
  status?: string;
  priority?: string;
  awaiting_confirmation?: boolean;
  offer_id?: string;
  assignment_mode?: string;
  series_id?: string;
  series_day?: number;
  series_total_days?: number;
}

interface RosterEntry {
  roster_date: string;
  status: string;
  shift_window?: string;
}

interface NurseProfile {
  id?: string;
  full_name?: string;
  role?: string;
  nurse_type?: string;
  is_online?: boolean;
  qualification?: string;
  nursing_license_number?: string;
  license_number?: string;
  registration_number?: string;
  service_radius_km?: number;
  city?: string;
  district?: string;
  verification_status?: string;
  [key: string]: unknown;
}

interface NurseCommissionReceivable {
  id: string;
  booking_id: string;
  gross_amount: number;
  commission_pct: number;
  commission_amount: number;
  status: string;
  notes?: string;
  created_at?: string;
  settled_at?: string | null;
}

function formatInr(amount: number | null | undefined): string {
  if (amount == null || !Number.isFinite(Number(amount))) return "—";
  return `₹${Number(amount).toLocaleString("en-IN", { maximumFractionDigits: 2 })}`;
}

function getISTDateString(offsetDays = 0): string {
  const now = new Date();
  const utc = now.getTime() + now.getTimezoneOffset() * 60000;
  const ist = new Date(utc + 5.5 * 3600000 + offsetDays * 86400000);
  const y = ist.getFullYear();
  const m = String(ist.getMonth() + 1).padStart(2, "0");
  const d = String(ist.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

export default function NurseDashboard() {
  const router = useRouter();
  const [activeTab, setActiveTab] = useState("dispatch");
  const [profile, setProfile] = useState<NurseProfile | null>(null);
  const [loading, setLoading] = useState(true);
  const [showToolsModal, setShowToolsModal] = useState(false);
  const [onDuty, setOnDuty] = useState(false);
  const [dutyUpdating, setDutyUpdating] = useState(false);
  const [rosterMap, setRosterMap] = useState<Record<string, RosterEntry>>({});
  const [rosterNotice, setRosterNotice] = useState<string | null>(null);
  const [rosterError, setRosterError] = useState<string>("");
  const [dutyError, setDutyError] = useState<string>("");
  const [scheduleError, setScheduleError] = useState<string>("");
  const [catalogError, setCatalogError] = useState<string>("");
  const [procSaveError, setProcSaveError] = useState<string>("");
  const [scheduleActionNotice, setScheduleActionNotice] = useState<string | null>(null);

  // Procedure Catalog State
  const [procedures, setProcedures] = useState<NursingProcedure[]>(DEFAULT_EXCEL_PROCEDURES);
  const [procSearch, setProcSearch] = useState("");
  const [procCategory, setProcCategory] = useState("All");
  // Service catalogue manager: one modal, list view or a single edit form.
  const [showCatalog, setShowCatalog] = useState(false);
  const [draft, setDraft] = useState<ProcedureDraft | null>(null);
  const [procSaveStatus, setProcSaveStatus] = useState<string | null>(null);

  // Schedule & Advance Slots State
  const [scheduleTimeframe, setScheduleTimeframe] = useState<"today" | "tomorrow" | "upcoming">("today");
  const [scheduledJobs, setScheduledJobs] = useState<NurseJob[]>([]);
  const [scheduleLoading, setScheduleLoading] = useState(false);
  const [todayCount, setTodayCount] = useState(0);
  const [tomorrowCount, setTomorrowCount] = useState(0);
  const [upcomingCount, setUpcomingCount] = useState(0);

  // Bedside Vitals Studio State (bound dynamically to real assigned visits)
  const [activeBookingId, setActiveBookingId] = useState("");
  const [vitalsPatient, setVitalsPatient] = useState("");
  const [bpSystolic, setBpSystolic] = useState("");
  const [bpDiastolic, setBpDiastolic] = useState("");
  const [pulse, setPulse] = useState("");
  const [spo2, setSpo2] = useState("");
  const [temp, setTemp] = useState("");
  const [glucose, setGlucose] = useState("");
  const [gcs, setGcs] = useState("");
  const [bedsideNotes, setBedsideNotes] = useState("");
  // Readings belong to one patient: never carry them over to the next visit.
  const clearVitals = () => {
    [setBpSystolic, setBpDiastolic, setPulse, setSpo2, setTemp, setGlucose, setGcs, setBedsideNotes].forEach((set) => set(""));
    setSyncStatus(null);
  };
  const [syncStatus, setSyncStatus] = useState<string | null>(null);
  const [isSyncing, setIsSyncing] = useState(false);

  // Cash-on-Visit Commission Receivables State (ProviderWalletPanel loads wallet summary)
  const [receivables, setReceivables] = useState<NurseCommissionReceivable[]>([]);
  const [receivablesPendingTotal, setReceivablesPendingTotal] = useState<number | null>(null);
  const [receivablesPendingCount, setReceivablesPendingCount] = useState(0);
  const [receivablesError, setReceivablesError] = useState("");

  // Load Nurse Profile and Saved Scope
  useEffect(() => {
    const fetchProfileAndScope = async () => {
      try {
        const token = getToken();
        let nurseData = null;
        if (token) {
          try {
            const res = await fetch(`${apiBase}/api/auth/me`, {
              headers: { Authorization: `Bearer ${token}` },
            });
            const data = await res.json();
            if (data.success && (data.data?.role === "nurse" || data.data?.role === "admin" || data.data?.is_owner || data.data?.master_owner)) {
              nurseData = {
                ...data.data,
                full_name: data.data.full_name || "Registered Nurse",
                role: "nurse",
              };
              setOnDuty(Boolean(data.data?.is_online));
            }
          } catch {}
        }

        if (!nurseData) {
          router.push("/auth/login");
          return;
        }
        setProfile(nurseData);


        // Defaults are the treatments patients can book, so what a nurse
        // switches on here is exactly what dispatch matches them for.
        try {
          const [catRes, scopeRes] = await Promise.all([
            fetch(`${apiBase}/api/providers/catalog/nurse`),
            fetch(`${apiBase}/api/providers/me/scope`, {
              headers: { Authorization: `Bearer ${token}` },
            }),
          ]);
          const catalog = catRes.ok ? catalogToProcedures((await catRes.json()).data?.catalog) : [];
          if (!catRes.ok || catalog.length === 0) {
            setCatalogError("Could not load the live CallMedex nursing catalog. Showing canonical defaults — retry before updating tariffs.");
          } else {
            setCatalogError("");
          }
          const defaults = catalog.length > 0 ? catalog : DEFAULT_EXCEL_PROCEDURES;
          let savedList: unknown[] = [];
          if (scopeRes.ok) {
            const scopeData = await scopeRes.json();
            if (Array.isArray(scopeData.data?.scope_of_services)) savedList = scopeData.data.scope_of_services;
          } else {
            setCatalogError("Could not load your saved service scope from the server. Please retry before saving changes.");
          }
          setProcedures(savedList.length > 0 ? mergeSavedScope(defaults, savedList) : defaults);
        } catch (err) {
          console.error("Could not fetch provider scope:", err);
          setCatalogError("Network error loading nursing catalog and saved scope. Please retry.");
        }
      } catch (e) {
        console.error(e);
      } finally {
        setLoading(false);
      }
    };
    fetchProfileAndScope();
  }, [router]);

  // Fetch Scheduled Jobs
  const fetchNurseJobs = useCallback(async () => {
    const token = getToken();
    if (!token) return;
    setScheduleLoading(true);
    setScheduleError("");
    try {
      const res = await fetch(`${apiBase}/api/nurse/jobs?timeframe=${scheduleTimeframe}`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      if (res.ok) {
        const data = await res.json();
        const jobs: NurseJob[] = data.jobs || [];
        setScheduledJobs(jobs);
        if (jobs.length > 0 && !activeBookingId) {
          const first = jobs[0];
          if (first.booking_id) setActiveBookingId(first.booking_id);
          setVitalsPatient(`${first.patient_name || "Patient"}${first.patient_age_gender ? ` (${first.patient_age_gender})` : ""}`);
        }
      } else {
        const d = await res.json().catch(() => ({}));
        setScheduleError(d?.detail || `Could not load scheduled visits (${res.status}).`);
      }
    } catch (e) {
      console.error("Failed to load nurse jobs:", e);
      setScheduleError("Network error loading scheduled visits. Please retry.");
    } finally {
      setScheduleLoading(false);
    }
  }, [scheduleTimeframe, activeBookingId]);

  const rosterDates = useMemo(
    () => Array.from({ length: 14 }, (_, idx) => getISTDateString(idx)),
    []
  );

  const fetchRoster = useCallback(async () => {
    const token = getToken();
    if (!token || rosterDates.length === 0) return;
    setRosterError("");
    try {
      const res = await fetch(
        `${apiBase}/api/nurse/roster?from_date=${rosterDates[0]}&to_date=${rosterDates[rosterDates.length - 1]}`,
        { headers: { Authorization: `Bearer ${token}` } }
      );
      if (res.ok) {
        const data = await res.json();
        const map: Record<string, RosterEntry> = {};
        for (const r of data.roster || []) {
          map[r.roster_date] = r;
        }
        setRosterMap(map);
      } else {
        const d = await res.json().catch(() => ({}));
        setRosterError(d?.detail || `Could not load 14-day roster (${res.status}).`);
      }
    } catch {
      setRosterError("Network error loading your 14-day roster. Please retry.");
    }
  }, [rosterDates]);

  const loadWallet = useCallback(async () => {
    const token = getToken();
    if (!token) return;
    setReceivablesError("");
    try {
      const r = await fetch(`${apiBase}/api/nurse/commission-receivables`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok || !d?.success) {
        throw new Error(d?.detail || `Could not load commission receivables (${r.status}).`);
      }
      setReceivables(Array.isArray(d.receivables) ? d.receivables : []);
      setReceivablesPendingTotal(Number(d.pending_total ?? 0));
      setReceivablesPendingCount(Number(d.pending_count ?? 0));
    } catch (err) {
      setReceivables([]);
      setReceivablesPendingTotal(null);
      setReceivablesError(
        err instanceof Error ? err.message : "Could not load cash-on-visit commission receivables."
      );
    }
  }, []);

  useEffect(() => {
    if (activeTab === "wallet") {
      loadWallet();
    }
  }, [activeTab, loadWallet]);

  const handleToggleDuty = async () => {
    const token = getToken();
    if (!token || dutyUpdating) return;
    const nextDuty = !onDuty;
    setDutyUpdating(true);
    setDutyError("");
    setOnDuty(nextDuty);
    try {
      const res = await fetch(`${apiBase}/api/dispatch/toggle-duty`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify({ is_online: nextDuty }),
      });
      if (!res.ok) {
        const d = await res.json().catch(() => ({}));
        setOnDuty(!nextDuty);
        setDutyError(d?.detail || "Could not update your on-duty status. Please retry.");
      }
    } catch {
      setOnDuty(!nextDuty);
      setDutyError("Network error updating on-duty status. Please retry.");
    } finally {
      setDutyUpdating(false);
    }
  };

  const handleRosterChange = async (dateStr: string, selection: string) => {
    const token = getToken();
    if (!token) return;
    setRosterNotice(null);
    setRosterError("");
    const status = selection.startsWith("half_day:") ? "half_day" : selection;
    const shift_window = selection === "half_day:morning"
      ? "morning"
      : selection === "half_day:evening"
      ? "evening"
      : "all_day";
    try {
      const res = await fetch(`${apiBase}/api/nurse/availability`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify({ date: dateStr, status, shift_window }),
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok && data.ok) {
        setRosterMap((prev) => ({
          ...prev,
          [dateStr]: { roster_date: dateStr, status, shift_window },
        }));
        if (data.warning) {
          setRosterNotice(data.warning);
          fetchNurseJobs();
        } else {
          setRosterNotice(`Updated availability for ${dateStr} to ${selection.replace(":", " ")}.`);
        }
      } else {
        setRosterError(data?.detail || `Could not save availability for ${dateStr}. Please retry.`);
      }
    } catch {
      setRosterError("Network error updating roster availability. Please retry.");
    }
  };

  const handleConfirmAdvanceJob = async (dispatchId: string) => {
    const token = getToken();
    if (!token) return;
    setScheduleActionNotice(null);
    try {
      const res = await fetch(`${apiBase}/api/nurse/jobs/${dispatchId}/confirm`, {
        method: "POST",
        headers: { Authorization: `Bearer ${token}` },
      });
      const data = await res.json();
      if (res.ok && data.confirmed) {
        setScheduleActionNotice("Visit confirmed and added to your active doorstep schedule.");
        fetchNurseJobs();
      } else {
        setScheduleActionNotice(data.detail || "Could not confirm visit.");
      }
    } catch {
      setScheduleActionNotice("Network error confirming visit.");
    }
  };

  const handleDeclineAdvanceJob = async (dispatchId: string) => {
    const token = getToken();
    if (!token) return;
    setScheduleActionNotice(null);
    try {
      const res = await fetch(`${apiBase}/api/nurse/jobs/${dispatchId}/decline`, {
        method: "POST",
        headers: { Authorization: `Bearer ${token}` },
      });
      const data = await res.json();
      if (res.ok && data.declined) {
        setScheduleActionNotice(
          data.reassigned
            ? "Visit declined and automatically reassigned to the next nearby nurse."
            : "Visit declined and sent to city nurse radar."
        );
        fetchNurseJobs();
      } else {
        setScheduleActionNotice(data.detail || "Could not decline visit.");
      }
    } catch {
      setScheduleActionNotice("Network error declining visit.");
    }
  };

  useEffect(() => {
    fetchNurseJobs();
    fetchRoster();
  }, [fetchNurseJobs, fetchRoster]);

  // Pre-fetch count badges for Today, Tomorrow, Upcoming
  useEffect(() => {
    const token = getToken();
    if (!token) return;

    fetch(`${apiBase}/api/nurse/jobs?timeframe=today`, {
      headers: { Authorization: `Bearer ${token}` },
    })
      .then((r) => r.json())
      .then((d) => setTodayCount((d.jobs || []).length))
      .catch(() => {});

    fetch(`${apiBase}/api/nurse/jobs?timeframe=tomorrow`, {
      headers: { Authorization: `Bearer ${token}` },
    })
      .then((r) => r.json())
      .then((d) => setTomorrowCount((d.jobs || []).length))
      .catch(() => {});

    fetch(`${apiBase}/api/nurse/jobs?timeframe=upcoming`, {
      headers: { Authorization: `Bearer ${token}` },
    })
      .then((r) => r.json())
      .then((d) => setUpcomingCount((d.jobs || []).length))
      .catch(() => {});
  }, []);

  // Save Procedures to Backend
  const saveProceduresToBackend = async (updatedList: NursingProcedure[]) => {
    const token = getToken();
    if (!token) return;
    setProcSaveError("");
    setProcSaveStatus("Syncing tariffs & scope with CallMedex...");
    try {
      const payload = { scope_of_services: toScopePayload(updatedList) };

      const res = await fetch(`${apiBase}/api/providers/me/scope`, {
        method: "PUT",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify(payload),
      });

      if (res.ok) {
        setProcSaveStatus("Nursing procedures & tariff schedule updated successfully.");
        setTimeout(() => setProcSaveStatus(null), 3000);
      } else {
        const d = await res.json().catch(() => ({}));
        setProcSaveStatus(null);
        setProcSaveError(d?.detail || `Could not save procedures to server (${res.status}). Changes are NOT persisted.`);
      }
    } catch {
      setProcSaveStatus(null);
      setProcSaveError("Network error saving procedures to server. Changes are NOT persisted.");
    }
  };

  const toggleProcedure = (code: string) => {
    commitProcedures(procedures.map((p) =>
      p.code === code ? { ...p, enabled: !p.enabled } : p
    ));
  };

  const commitProcedures = (updated: NursingProcedure[]) => {
    setProcedures(updated);
    saveProceduresToBackend(updated);
  };

  const openAddDraft = () => {
    setDraft({ code: null, name: "", category: "Basic Nursing", fee: "450", duration: "30 min",
      supplies: "Standard clinical nursing supplies", custom: true });
    setShowCatalog(true);
  };

  const openEditDraft = (p: NursingProcedure) => {
    setDraft({ code: p.code, name: p.name, category: p.category, fee: String(p.standard_fee),
      duration: p.duration, supplies: p.supplies, custom: !!p.is_custom });
  };

  const handleSaveDraft = (e: React.FormEvent) => {
    e.preventDefault();
    if (!draft || !draft.name.trim()) return;
    const fee = Math.max(100, Math.round(parseFloat(draft.fee) || 0));
    const fields = {
      ...splitFee(fee),
      duration: draft.duration.trim() || "30 min",
      supplies: draft.supplies.trim() || "Standard clinical kit",
    };

    if (draft.code === null) {
      const newProc: NursingProcedure = {
        code: `NUR-CUST-${Date.now().toString(36).toUpperCase()}`,
        name: draft.name.trim(),
        category: draft.category,
        ...fields,
        enabled: true,
        is_custom: true,
      };
      commitProcedures([newProc, ...procedures]);
    } else {
      commitProcedures(procedures.map((p) =>
        p.code !== draft.code ? p : {
          ...p,
          ...fields,
          // Catalogue names are canonical clinical names; only a nurse's own
          // custom procedure can be renamed or re-categorised.
          ...(p.is_custom ? { name: draft.name.trim(), category: draft.category } : {}),
        }
      ));
    }
    setDraft(null);
  };

  const deleteProcedure = (p: NursingProcedure) => {
    if (!p.is_custom) return;
    if (!confirm(`Remove "${p.name}" from your service catalogue?`)) return;
    commitProcedures(procedures.filter((x) => x.code !== p.code));
  };

  const closeCatalog = () => {
    setShowCatalog(false);
    setDraft(null);
  };

  // Vitals Triage Calculation
  const triageAssessment = useMemo(() => {
    const sys = parseInt(bpSystolic, 10);
    const dia = parseInt(bpDiastolic, 10);
    const ox = parseInt(spo2, 10);
    const pr = parseInt(pulse, 10);
    const tempF = parseFloat(temp);
    const gcsVal = parseInt(gcs, 10);

    if (ox < 90 || sys >= 180 || sys < 85 || gcsVal <= 8) {
      return {
        level: "urgent",
        label: "Emergency / Immediate Physician Alert",
        className: "cm-nurse-triage-pill cm-nurse-triage-pill--urgent",
      };
    }
    if (ox < 95 || sys >= 140 || sys < 95 || dia >= 90 || pr > 100 || pr < 55 || tempF > 100.4) {
      return {
        level: "alert",
        label: "Clinical Parameter Alert",
        className: "cm-nurse-triage-pill cm-nurse-triage-pill--alert",
      };
    }
    if ([sys, dia, ox, pr, tempF, gcsVal].some(Number.isNaN)) {
      return { level: "pending", label: "Enter readings to assess", className: "cm-nurse-badge-council" };
    }
    return {
      level: "normal",
      label: "Normal Clinical Stability",
      className: "cm-nurse-triage-pill cm-nurse-triage-pill--normal",
    };
  }, [bpSystolic, bpDiastolic, spo2, pulse, temp, gcs]);

  // Sync Vitals to EHR API
  const handleSyncVitals = async () => {
    if (!activeBookingId) {
      setSyncStatus("Please select an active or scheduled visit booking first.");
      return;
    }
    if (!bpSystolic !== !bpDiastolic) {
      setSyncStatus("Enter both blood pressure numbers, or leave both empty.");
      return;
    }
    // Only what the nurse entered is sent: an unmeasured vital is left out, never defaulted.
    const vitals: Record<string, number | string> = {};
    const entered: [string, string][] = [
      ["bp_systolic", bpSystolic], ["bp_diastolic", bpDiastolic], ["heart_rate", pulse], ["pulse", pulse],
      ["spo2", spo2], ["temperature_f", temp], ["blood_glucose", glucose], ["gcs", gcs],
    ];
    entered.forEach(([key, raw]) => {
      if (raw.trim() && Number.isFinite(Number(raw))) vitals[key] = Number(raw);
    });
    if (bpSystolic && bpDiastolic) vitals.blood_pressure = `${bpSystolic}/${bpDiastolic}`;
    if (Object.keys(vitals).length === 0 && !bedsideNotes.trim()) {
      setSyncStatus("Enter at least one reading or a note before saving.");
      return;
    }
    setIsSyncing(true);
    setSyncStatus("Encrypting and syncing vitals to patient EHR and supervising physician...");
    const token = getToken();

    try {
      const payload = {
        vitals,
        procedure_notes: bedsideNotes,
        wound_care_notes: bedsideNotes || null,
      };

      const res = await fetch(`${apiBase}/api/nurse/visits/${activeBookingId}/vitals`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (res.ok && data.success) {
        setSyncStatus(
          data.message || "Bedside Vitals and Clinical Documentation saved and shared with Patient EHR."
        );
      } else {
        setSyncStatus(data.detail || "Unable to save vitals. Verify you are assigned to this booking.");
      }
    } catch {
      setSyncStatus("Network error communicating with Clinical EHR server.");
    } finally {
      setIsSyncing(false);
    }
  };

  // Teleport from Schedule to Bedside Studio
  const handleStartBedsideVisit = (job: NurseJob) => {
    if (job.booking_id) setActiveBookingId(job.booking_id);
    if (job.booking_id !== activeBookingId) clearVitals();
    setVitalsPatient(`${job.patient_name || "Patient"}${job.patient_age_gender ? ` (${job.patient_age_gender})` : ""}`);
    setBedsideNotes(
      `Doorstep visit for ${job.service_name || job.procedure || "Clinical Nursing Care"} at ${job.patient_address || "patient residence"}.`
    );
    setSyncStatus(null);
    setActiveTab("vitals");
  };

  // Filtered Procedures
  const filteredProcedures = useMemo(() => {
    return procedures.filter((p) => {
      const matchesCategory =
        procCategory === "All" ||
        (procCategory === "Custom" ? p.is_custom : p.category === procCategory);
      const matchesSearch =
        p.name.toLowerCase().includes(procSearch.toLowerCase()) ||
        p.code.toLowerCase().includes(procSearch.toLowerCase()) ||
        p.supplies.toLowerCase().includes(procSearch.toLowerCase());
      return matchesCategory && matchesSearch;
    });
  }, [procedures, procSearch, procCategory]);

  const activeEnabledCount = useMemo(() => {
    return procedures.filter((p) => p.enabled).length;
  }, [procedures]);

  const categorySummary = useMemo(() => {
    const map = new Map<string, { name: string; active: number; total: number }>();
    for (const p of procedures) {
      const c = map.get(p.category) || { name: p.category, active: 0, total: 0 };
      c.total += 1;
      if (p.enabled) c.active += 1;
      map.set(p.category, c);
    }
    return Array.from(map.values());
  }, [procedures]);

  const feeRange = useMemo(() => {
    const fees = procedures.filter((p) => p.enabled).map((p) => p.standard_fee);
    if (fees.length === 0) return "—";
    const lo = Math.min(...fees), hi = Math.max(...fees);
    return lo === hi ? `₹${lo}` : `₹${lo}–${hi}`;
  }, [procedures]);

  const categories = useMemo(() => {
    const list = Array.from(new Set(procedures.map((p) => p.category)));
    return ["All", ...list, "Custom"];
  }, [procedures]);

  const nurseLicence: string =
    profile?.nursing_license_number || profile?.license_number || profile?.registration_number || "";

  const TABS = [
    { id: "dispatch", label: "Doorstep Dispatch", icon: MapPin },
    { id: "procedures", label: "Procedures & Tariffs", icon: Activity },
    { id: "vitals", label: "Bedside Vitals Studio", icon: HeartPulse },
    { id: "schedule", label: "Home Visit Schedule", icon: Calendar },
    { id: "wallet", label: "Wallet & Earnings", icon: Wallet },
    { id: "profile", label: "Nurse Profile", icon: User },
  ];

  if (loading) {
    return (
      <DashboardShell
        role="nurse"
        title="Nurse Care Station"
        subtitle="Loading clinical nursing console…"
        tabs={[]}
        activeTab=""
        onTabChange={() => {}}
      >
        <SkeletonRows rows={4} />
      </DashboardShell>
    );
  }

  return (
    <DashboardShell
      role="nurse"
      title="Nurse Care Station"
      subtitle={`${profile?.full_name || "Nurse"} • Licensed Home Healthcare Specialist`}
      tabs={TABS}
      activeTab={activeTab}
      onTabChange={setActiveTab}
      aside={
        <button
          type="button"
          onClick={() => setShowToolsModal(true)}
          className="cm-nurse-tools-btn"
        >
          <Stethoscope size={16} /> Clinical Guidelines
        </button>
      }
    >
      <NurseToolsModal isOpen={showToolsModal} onClose={() => setShowToolsModal(false)} />

      {/* ─── Ultra-Premium Clinical Station Header Card ─── */}
      <div className="cm-nurse-console-header cm-fld-nurse-chrome">
        <div className="cm-nurse-header-left">
          <div className="cm-nurse-badge-row">
            {profile?.qualification && (
              <span className="cm-nurse-badge-verified">
                <ShieldCheck size={14} /> {profile.qualification}
              </span>
            )}
            <span className="cm-nurse-badge-council">
              <Award size={13} />
              {nurseLicence ? `Nursing Reg. ${nurseLicence}` : "Registration number not on file"}
            </span>
          </div>
          <h1 className="cm-nurse-title">Clinical Doorstep Nursing Care Station</h1>
          <p className="cm-nurse-subtitle">
            {profile?.city || "Local"} Nursing Command Network · {profile?.nurse_type === "part_time" ? "Part-Time On-Demand Nurse" : "Full-Time Staff Nurse"}
          </p>
        </div>

        <div className="cm-nurse-header-actions">
          <button
            type="button"
            disabled={dutyUpdating}
            onClick={handleToggleDuty}
            className={
              onDuty
                ? "cm-nurse-duty-toggle cm-nurse-duty-toggle--on"
                : "cm-nurse-duty-toggle"
            }
          >
            <Clock size={14} />
            {onDuty ? "On-Duty • Receiving Doorstep Dispatches" : "Off-Duty • Radar Paused"}
          </button>
        </div>
      </div>

      {dutyError && (
        <Banner tone="urgent">
          {dutyError}
        </Banner>
      )}

      {/* ─── Nursing KPI Strip ─── */}
      <div className="cm-nurse-kpi-grid cm-fld-nurse-chrome">
        <div
          className="cm-nurse-kpi-card"
          onClick={() => setActiveTab("dispatch")}
        >
          <div className="cm-kpi-card__accent cm-kpi-card__accent--urgent" />
          <div>
            <div className="cm-kpi-card__label">On-Duty Radar</div>
            <div className="cm-kpi-card__value">{onDuty ? "Active" : "Paused"}</div>
            <div className="cm-kpi-card__subtitle">
              {profile?.service_radius_km || (profile?.nurse_type === "part_time" ? 15 : 20)} km doorstep radius
            </div>
          </div>
          <div className="cm-kpi-card__icon cm-nurse-kpi-icon-urgent">
            <MapPin size={22} />
          </div>
        </div>

        <div
          className="cm-nurse-kpi-card"
          onClick={() => setActiveTab("procedures")}
        >
          <div className="cm-kpi-card__accent cm-kpi-card__accent--active" />
          <div>
            <div className="cm-kpi-card__label">Active Procedures</div>
            <div className="cm-kpi-card__value">{activeEnabledCount} of {procedures.length}</div>
            <div className="cm-kpi-card__subtitle">80% Net Take-Home</div>
          </div>
          <div className="cm-kpi-card__icon cm-nurse-kpi-icon-active">
            <Activity size={22} />
          </div>
        </div>

        <div
          className="cm-nurse-kpi-card"
          onClick={() => setActiveTab("schedule")}
        >
          <div className="cm-kpi-card__accent cm-kpi-card__accent--done" />
          <div>
            <div className="cm-kpi-card__label">Today's Home Visits</div>
            <div className="cm-kpi-card__value">{todayCount} Confirmed</div>
            <div className="cm-kpi-card__subtitle">Wound Care &amp; Infusions</div>
          </div>
          <div className="cm-kpi-card__icon cm-nurse-kpi-icon-done">
            <Calendar size={22} />
          </div>
        </div>

        <div
          className="cm-nurse-kpi-card"
          onClick={() => setActiveTab("vitals")}
        >
          <div className="cm-kpi-card__accent cm-kpi-card__accent--waiting" />
          <div>
            <div className="cm-kpi-card__label">Bedside Studio</div>
            <div className="cm-kpi-card__value">Live EHR</div>
            <div className="cm-kpi-card__subtitle">Doctor &amp; Vitals Sync</div>
          </div>
          <div className="cm-kpi-card__icon cm-nurse-kpi-icon-waiting">
            <HeartPulse size={22} />
          </div>
        </div>
      </div>

      {/* ══════════════════════════════════════════════════════════════════════
          TAB 1: LIVE DOORSTEP DISPATCH
      ══════════════════════════════════════════════════════════════════════ */}
      <div className={activeTab === "dispatch" ? "cm-fld-dispatch" : "tab-panel-hidden"}>
        {/* Phones: CSS `order` puts the duty control + active task first and the 3D hub last. */}
        <div className="cm-fld-dispatch__hub">
          {activeTab === "dispatch" && <NurseFieldOps3D />}
        </div>
        <div className="cm-fld-dispatch__work">
          <ProviderDispatchTracker
            title="Nurse Doorstep Dispatch Center"
            providerType="nurse"
            embedded
          />
        </div>
      </div>

      {/* ══════════════════════════════════════════════════════════════════════
          TAB 2: PROCEDURES & EXTENSIBLE TARIFFS
      ══════════════════════════════════════════════════════════════════════ */}
      {activeTab === "procedures" && (
        <div className="cm-nurse-container">
          <section className="cm-nsvc" aria-labelledby="nsvc-title">
            <header className="cm-nsvc__head">
              <div className="cm-nsvc__intro">
                <p className="cm-nsvc__eyebrow">Procedures &amp; tariffs</p>
                <h2 className="cm-nsvc__title" id="nsvc-title">Your home-care service catalogue</h2>
                <p className="cm-nsvc__lede">
                  Patients can book only the services you mark active. You keep 80% of every fee you set.
                </p>
              </div>
              <button type="button" onClick={openAddDraft} className="cm-nsvc-btn cm-nsvc-btn--ghost">
                <Plus size={16} /> Add custom procedure
              </button>
            </header>

            <dl className="cm-nsvc__stats">
              <div className="cm-nsvc__stat">
                <dt>Active</dt>
                <dd>{activeEnabledCount}</dd>
              </div>
              <div className="cm-nsvc__stat">
                <dt>Paused</dt>
                <dd>{procedures.length - activeEnabledCount}</dd>
              </div>
              <div className="cm-nsvc__stat">
                <dt>Your own</dt>
                <dd>{procedures.filter((p) => p.is_custom).length}</dd>
              </div>
              <div className="cm-nsvc__stat">
                <dt>Fee range</dt>
                <dd>{feeRange}</dd>
              </div>
            </dl>

            <button
              type="button"
              onClick={() => { setProcCategory("All"); setShowCatalog(true); }}
              className="cm-nsvc__launcher"
            >
              <span className="cm-nsvc__launcher-icon"><Settings size={20} /></span>
              <span className="cm-nsvc__launcher-text">
                <strong>Manage services &amp; prices</strong>
                <span>Edit fees, pause, remove or add any of your {procedures.length} services</span>
              </span>
              <ChevronRight size={20} className="cm-nsvc__launcher-chev" />
            </button>

            <div className="cm-nsvc__cats">
              {categorySummary.map((c) => (
                <button
                  key={c.name}
                  type="button"
                  onClick={() => { setProcCategory(c.name); setShowCatalog(true); }}
                  className="cm-nsvc__cat"
                >
                  {c.name}
                  <span className="cm-nsvc__cat-count">{c.active}/{c.total}</span>
                </button>
              ))}
            </div>
          </section>

          {catalogError && (
            <Banner tone="urgent">
              {catalogError}
            </Banner>
          )}

          {procSaveError && (
            <Banner tone="urgent">
              {procSaveError}
            </Banner>
          )}

          {procSaveStatus && (
            <div className="cm-nurse-sync-box" role="status">
              <CheckCircle2 size={16} /> {procSaveStatus}
            </div>
          )}

          <Modal
            open={showCatalog}
            onClose={closeCatalog}
            wide
            title={draft ? (draft.code === null ? "Add custom procedure" : "Edit service") : "Service catalogue"}
            footer={
              draft ? (
                <>
                  <button type="button" onClick={() => setDraft(null)} className="cm-nsvc-btn cm-nsvc-btn--ghost">
                    Back to catalogue
                  </button>
                  <button type="submit" form="nsvc-form" className="cm-nsvc-btn cm-nsvc-btn--primary">
                    <CheckCircle2 size={16} /> {draft.code === null ? "Add to my catalogue" : "Save changes"}
                  </button>
                </>
              ) : undefined
            }
          >
            {draft ? (
              <form id="nsvc-form" onSubmit={handleSaveDraft} className="cm-nsvc-form">
                <label className="cm-nsvc-form__field cm-nsvc-form__field--full">
                  <span>Procedure name</span>
                  <input
                    type="text"
                    required
                    disabled={!draft.custom}
                    placeholder="e.g. Suture Removal & Antiseptic Care"
                    value={draft.name}
                    onChange={(e) => setDraft({ ...draft, name: e.target.value })}
                    className="cm-nsvc-input"
                  />
                </label>
                <label className="cm-nsvc-form__field">
                  <span>Clinical category</span>
                  <select
                    disabled={!draft.custom}
                    value={draft.category}
                    onChange={(e) => setDraft({ ...draft, category: e.target.value })}
                    className="cm-nsvc-input"
                  >
                    {(draft.custom && CUSTOM_CATEGORIES.includes(draft.category)
                      ? CUSTOM_CATEGORIES
                      : draft.custom ? [draft.category, ...CUSTOM_CATEGORIES] : [draft.category]
                    ).map((c) => (
                      <option key={c} value={c}>{c}</option>
                    ))}
                  </select>
                </label>
                <label className="cm-nsvc-form__field">
                  <span>Fee to patient (₹)</span>
                  <input
                    type="number"
                    min="100"
                    step="10"
                    required
                    value={draft.fee}
                    onChange={(e) => setDraft({ ...draft, fee: e.target.value })}
                    className="cm-nsvc-input"
                  />
                </label>
                <div className="cm-nsvc-split cm-nsvc-form__field--full">
                  <div>
                    <span>You receive (80%)</span>
                    <strong>₹{splitFee(Math.max(0, parseFloat(draft.fee) || 0)).nurse_net}</strong>
                  </div>
                  <div>
                    <span>CallMedex fee (20%)</span>
                    <strong>₹{splitFee(Math.max(0, parseFloat(draft.fee) || 0)).platform_fee}</strong>
                  </div>
                </div>
                <label className="cm-nsvc-form__field">
                  <span>Typical duration</span>
                  <input
                    type="text"
                    value={draft.duration}
                    onChange={(e) => setDraft({ ...draft, duration: e.target.value })}
                    placeholder="e.g. 30 min"
                    className="cm-nsvc-input"
                  />
                </label>
                <label className="cm-nsvc-form__field">
                  <span>Supplies you bring</span>
                  <input
                    type="text"
                    value={draft.supplies}
                    onChange={(e) => setDraft({ ...draft, supplies: e.target.value })}
                    placeholder="e.g. Suture cutter, sterile dressing pack"
                    className="cm-nsvc-input"
                  />
                </label>
                {!draft.custom && (
                  <p className="cm-nsvc-form__note cm-nsvc-form__field--full">
                    This is a standard CallMedex procedure, so its name and category are fixed. You can change the fee, duration and supplies.
                  </p>
                )}
              </form>
            ) : (
              <div className="cm-nsvc-manager">
                <div className="cm-nsvc-toolbar">
                  <label className="cm-nsvc-search">
                    <Search size={16} />
                    <input
                      type="search"
                      placeholder="Search by name, code or supplies"
                      value={procSearch}
                      onChange={(e) => setProcSearch(e.target.value)}
                      aria-label="Search services"
                    />
                  </label>
                  <select
                    value={procCategory}
                    onChange={(e) => setProcCategory(e.target.value)}
                    className="cm-nsvc-input cm-nsvc-toolbar__select"
                    aria-label="Filter by category"
                  >
                    {categories.map((cat) => (
                      <option key={cat} value={cat}>{cat === "Custom" ? "My custom procedures" : cat}</option>
                    ))}
                  </select>
                  <button type="button" onClick={openAddDraft} className="cm-nsvc-btn cm-nsvc-btn--primary">
                    <Plus size={16} /> Add
                  </button>
                </div>

                {filteredProcedures.length === 0 ? (
                  <p className="cm-nsvc-empty">No services match this search.</p>
                ) : (
                  <ul className="cm-nsvc-list">
                    {filteredProcedures.map((p) => (
                      <li key={p.code} className={p.enabled ? "cm-nsvc-row" : "cm-nsvc-row cm-nsvc-row--paused"}>
                        <div className="cm-nsvc-row__main">
                          <span className="cm-nsvc-row__name">{p.name}</span>
                          <span className="cm-nsvc-row__meta">
                            {p.category} · {p.duration}
                            {p.is_custom && <span className="cm-nsvc-row__tag">Custom</span>}
                          </span>
                        </div>
                        <div className="cm-nsvc-row__price">
                          <strong>₹{p.standard_fee}</strong>
                          <span>You get ₹{p.nurse_net}</span>
                        </div>
                        <div className="cm-nsvc-row__actions">
                          <button
                            type="button"
                            role="switch"
                            aria-checked={p.enabled}
                            aria-label={`${p.name} available for booking`}
                            onClick={() => toggleProcedure(p.code)}
                            className="cm-nsvc-switch"
                          >
                            <span className="cm-nsvc-switch__track"><span className="cm-nsvc-switch__thumb" /></span>
                            <span className="cm-nsvc-switch__label">{p.enabled ? "Active" : "Paused"}</span>
                          </button>
                          <button
                            type="button"
                            onClick={() => openEditDraft(p)}
                            className="cm-nsvc-icon-btn"
                            aria-label={`Edit ${p.name}`}
                          >
                            <Pencil size={16} />
                          </button>
                          {p.is_custom && (
                            <button
                              type="button"
                              onClick={() => deleteProcedure(p)}
                              className="cm-nsvc-icon-btn cm-nsvc-icon-btn--danger"
                              aria-label={`Remove ${p.name}`}
                            >
                              <Trash2 size={16} />
                            </button>
                          )}
                        </div>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )}
          </Modal>
        </div>
      )}

      {/* ══════════════════════════════════════════════════════════════════════
          TAB 3: BEDSIDE VITALS & CASE SHEET STUDIO
      ══════════════════════════════════════════════════════════════════════ */}
      {activeTab === "vitals" && (
        <div className="cm-nurse-container">
          <div className="cm-nurse-vitals-form">
            {/* Patient & Booking Selector with Dynamic Triage Assessment */}
            <div className="cm-nurse-patient-row">
              <div className="cm-nurse-vitals-selector-box">
                <label className="cm-nurse-patient-label">Select Assigned Visit Booking</label>
                {scheduledJobs.length > 0 ? (
                  <select
                    value={activeBookingId}
                    onChange={(e) => {
                      const bId = e.target.value;
                      setActiveBookingId(bId);
                      clearVitals();
                      const matched = scheduledJobs.find((j) => j.booking_id === bId);
                      if (matched) {
                        setVitalsPatient(`${matched.patient_name || "Patient"}${matched.patient_age_gender ? ` (${matched.patient_age_gender})` : ""}`);
                      }
                    }}
                    className="cm-nurse-patient-input"
                  >
                    <option value="">-- Choose a doorstep visit booking --</option>
                    {scheduledJobs.filter((j) => j.booking_id).map((j) => (
                      <option key={j.id} value={j.booking_id}>
                        {j.patient_name || "Patient"} · {j.service_name || j.procedure || "Nursing Visit"} ({j.scheduled_date || "Today"})
                      </option>
                    ))}
                  </select>
                ) : (
                  <input
                    type="text"
                    placeholder="No active assigned visit selected — accept a visit in Doorstep Dispatch or Schedule"
                    value={vitalsPatient}
                    onChange={(e) => setVitalsPatient(e.target.value)}
                    className="cm-nurse-patient-input"
                  />
                )}
              </div>

              <div className="cm-nurse-header-actions">
                <span className={triageAssessment.className}>
                  {triageAssessment.level === "normal" && <CheckCircle2 size={14} />}
                  {triageAssessment.level === "alert" && <AlertTriangle size={14} />}
                  {triageAssessment.level === "urgent" && <AlertTriangle size={14} />}
                  {triageAssessment.label}
                </span>
                <span className="cm-nurse-badge-council">
                  {activeBookingId ? `Booking #${activeBookingId.slice(0, 10)}` : "No Visit Selected"}
                </span>
              </div>
            </div>

            {/* Vitals Matrix Inputs */}
            <div className="cm-nurse-vitals-matrix">
              {/* BP */}
              <div className="cm-nurse-vital-card">
                <div className="cm-nurse-vital-label">
                  <Activity size={15} /> Blood Pressure (mmHg)
                </div>
                <div className="cm-nurse-bp-row">
                  <input
                    type="number"
                    aria-label="Systolic blood pressure"
                    value={bpSystolic}
                    onChange={(e) => setBpSystolic(e.target.value)}
                    className="cm-nurse-bp-input"
                  />
                  <span>/</span>
                  <input
                    type="number"
                    aria-label="Diastolic blood pressure"
                    value={bpDiastolic}
                    onChange={(e) => setBpDiastolic(e.target.value)}
                    className="cm-nurse-bp-input"
                  />
                </div>
                <div
                  className={
                    parseInt(bpSystolic, 10) >= 140 || parseInt(bpSystolic, 10) < 90
                      ? "cm-nurse-vital-status-tag cm-nurse-vital-status-tag--alert"
                      : "cm-nurse-vital-status-tag"
                  }
                >
                  {!bpSystolic ? "Not recorded" : parseInt(bpSystolic, 10) >= 140
                    ? "Stage 2 Hypertension"
                    : parseInt(bpSystolic, 10) < 90
                    ? "Hypotension"
                    : "Optimal (120/80)"}
                </div>
              </div>

              {/* Pulse */}
              <div className="cm-nurse-vital-card">
                <div className="cm-nurse-vital-label">
                  <Heart size={15} /> Pulse Rate (bpm)
                </div>
                <input
                  type="number"
                  aria-label="Pulse rate"
                  value={pulse}
                  onChange={(e) => setPulse(e.target.value)}
                  className="cm-nurse-vital-input"
                />
                <div
                  className={
                    parseInt(pulse, 10) > 100 || parseInt(pulse, 10) < 55
                      ? "cm-nurse-vital-status-tag cm-nurse-vital-status-tag--alert"
                      : "cm-nurse-vital-status-tag"
                  }
                >
                  {!pulse ? "Not recorded" : parseInt(pulse, 10) > 100
                    ? "Tachycardia (>100)"
                    : parseInt(pulse, 10) < 55
                    ? "Bradycardia (<55)"
                    : "Normal Resting Range"}
                </div>
              </div>

              {/* SpO2 */}
              <div className="cm-nurse-vital-card">
                <div className="cm-nurse-vital-label">
                  <Wind size={15} /> Oxygen Saturation (%)
                </div>
                <input
                  type="number"
                  aria-label="Oxygen saturation"
                  value={spo2}
                  onChange={(e) => setSpo2(e.target.value)}
                  className="cm-nurse-vital-input"
                />
                <div
                  className={
                    parseInt(spo2, 10) < 90
                      ? "cm-nurse-vital-status-tag cm-nurse-vital-status-tag--urgent"
                      : parseInt(spo2, 10) < 95
                      ? "cm-nurse-vital-status-tag cm-nurse-vital-status-tag--alert"
                      : "cm-nurse-vital-status-tag"
                  }
                >
                  {!spo2 ? "Not recorded" : parseInt(spo2, 10) < 90
                    ? "Critical Hypoxia (<90%)"
                    : parseInt(spo2, 10) < 95
                    ? "Borderline SpO2"
                    : "Healthy Aeration"}
                </div>
              </div>

              {/* Temp */}
              <div className="cm-nurse-vital-card">
                <div className="cm-nurse-vital-label">
                  <Thermometer size={15} /> Body Temp (°F)
                </div>
                <input
                  type="number"
                  step="0.1"
                  aria-label="Body temperature"
                  value={temp}
                  onChange={(e) => setTemp(e.target.value)}
                  className="cm-nurse-vital-input"
                />
                <div
                  className={
                    parseFloat(temp) >= 100.4
                      ? "cm-nurse-vital-status-tag cm-nurse-vital-status-tag--alert"
                      : "cm-nurse-vital-status-tag"
                  }
                >
                  {!temp ? "Not recorded" : parseFloat(temp) >= 100.4 ? "Pyrexia / Fever" : "Afebrile Norm"}
                </div>
              </div>

              {/* Blood Glucose */}
              <div className="cm-nurse-vital-card">
                <div className="cm-nurse-vital-label">
                  <Droplets size={15} /> Random Glucose (mg/dL)
                </div>
                <input
                  type="number"
                  aria-label="Random glucose"
                  value={glucose}
                  onChange={(e) => setGlucose(e.target.value)}
                  className="cm-nurse-vital-input"
                />
                <div
                  className={
                    parseInt(glucose, 10) > 180 || parseInt(glucose, 10) < 70
                      ? "cm-nurse-vital-status-tag cm-nurse-vital-status-tag--alert"
                      : "cm-nurse-vital-status-tag"
                  }
                >
                  {!glucose ? "Not recorded" : parseInt(glucose, 10) > 180
                    ? "Elevated Glycemia"
                    : parseInt(glucose, 10) < 70
                    ? "Hypoglycemia Alert"
                    : "Post-Prandial Safe Zone"}
                </div>
              </div>

              {/* GCS */}
              <div className="cm-nurse-vital-card">
                <div className="cm-nurse-vital-label">
                  <Eye size={15} /> GCS Consciousness (/15)
                </div>
                <input
                  type="number"
                  min="3"
                  max="15"
                  aria-label="GCS score"
                  value={gcs}
                  onChange={(e) => setGcs(e.target.value)}
                  className="cm-nurse-vital-input"
                />
                <div
                  className={
                    parseInt(gcs, 10) <= 8
                      ? "cm-nurse-vital-status-tag cm-nurse-vital-status-tag--urgent"
                      : "cm-nurse-vital-status-tag"
                  }
                >
                  {!gcs ? "Not recorded" : parseInt(gcs, 10) === 15 ? "Fully Alert & Oriented" : "Altered Sensorium"}
                </div>
              </div>
            </div>

            {/* Bedside Observation & Wound Dressing Notes */}
            <div className="cm-nurse-notes-container">
              <label className="cm-nurse-notes-label">
                <FileText size={15} /> Bedside Care Log, Dressing Margins &amp; Clinical Notes
              </label>
              <textarea
                rows={3}
                value={bedsideNotes}
                onChange={(e) => setBedsideNotes(e.target.value)}
                className="cm-nurse-textarea"
              />
            </div>

            {syncStatus && (
              <div className="cm-nurse-sync-box">
                <CheckCircle2 size={18} /> {syncStatus}
              </div>
            )}

            <button
              type="button"
              disabled={isSyncing || !activeBookingId}
              onClick={handleSyncVitals}
              className="cm-nurse-submit-btn"
            >
              <Send size={16} /> {isSyncing ? "Encrypting & Syncing..." : "Sync Vitals to Doctor & Patient EHR"}
            </button>
          </div>
        </div>
      )}

      {/* ══════════════════════════════════════════════════════════════════════
          TAB 4: ADVANCE HOME VISIT SLOTS, CONFIRMATIONS & 14-DAY ROSTER
      ══════════════════════════════════════════════════════════════════════ */}
      {activeTab === "schedule" && (
        <div className="cm-nurse-container">
          {/* 14-Day Nurse Shift & Leave Self-Service Roster */}
          <div className="cm-nurse-roster-card">
            <div className="cm-nurse-roster-head">
              <div>
                <h3 className="cm-nurse-roster-title">My 14-Day Shift &amp; Availability Roster</h3>
                <p className="cm-nurse-roster-sub">
                  Mark Morning Half-Day, Evening Half-Day, or Leave. Marking leave auto-reassigns near-term scheduled visits to nearby verified nurses.
                </p>
              </div>
              <span className="cm-nurse-badge-council">
                {profile?.nurse_type === "part_time" ? "Part-Time Shift Rules" : "Full-Time Priority Roster"}
              </span>
            </div>

            <div className="cm-nurse-roster-grid">
              {rosterDates.map((d) => {
                const entry = rosterMap[d];
                const currentVal = entry
                  ? entry.status === "half_day"
                    ? `half_day:${entry.shift_window === "evening" ? "evening" : "morning"}`
                    : entry.status
                  : "available";
                const cardClass =
                  currentVal === "leave" || currentVal === "unavailable"
                    ? "cm-nurse-roster-day cm-nurse-roster-day--leave"
                    : currentVal.startsWith("half_day")
                    ? "cm-nurse-roster-day cm-nurse-roster-day--half"
                    : "cm-nurse-roster-day";
                const dObj = new Date(`${d}T00:00:00`);
                const label = Number.isNaN(dObj.getTime())
                  ? d
                  : dObj.toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short" });
                return (
                  <div key={d} className={cardClass}>
                    <span className="cm-nurse-roster-day__label">{label}</span>
                    <select
                      aria-label={`Availability for ${d}`}
                      value={currentVal}
                      onChange={(e) => handleRosterChange(d, e.target.value)}
                      className="cm-nurse-roster-day__select"
                    >
                      <option value="available">Full Day</option>
                      <option value="half_day:morning">Morning Half</option>
                      <option value="half_day:evening">Evening Half</option>
                      <option value="leave">Leave / Off</option>
                    </select>
                  </div>
                );
              })}
            </div>

            {rosterError && (
              <Banner tone="urgent">
                {rosterError}{" "}
                <button type="button" onClick={fetchRoster} className="cm-nsvc-btn cm-nsvc-btn--ghost">
                  Retry
                </button>
              </Banner>
            )}

            {rosterNotice && (
              <div className="cm-nurse-roster-notice" role="status">
                {rosterNotice}
              </div>
            )}
          </div>

          {scheduleActionNotice && (
            <div className="cm-nurse-sync-box" role="status">
              <CheckCircle2 size={16} /> {scheduleActionNotice}
            </div>
          )}

          <div className="cm-nurse-schedule-bar">
            <div className="cm-nurse-timeframe-tabs">
              <button
                type="button"
                onClick={() => setScheduleTimeframe("today")}
                className={
                  scheduleTimeframe === "today"
                    ? "cm-nurse-timeframe-tab cm-nurse-timeframe-tab--active"
                    : "cm-nurse-timeframe-tab"
                }
              >
                <Calendar size={14} /> Today
                <span className="cm-nurse-count-chip">{todayCount}</span>
              </button>

              <button
                type="button"
                onClick={() => setScheduleTimeframe("tomorrow")}
                className={
                  scheduleTimeframe === "tomorrow"
                    ? "cm-nurse-timeframe-tab cm-nurse-timeframe-tab--active"
                    : "cm-nurse-timeframe-tab"
                }
              >
                <Calendar size={14} /> Tomorrow
                <span className="cm-nurse-count-chip">{tomorrowCount}</span>
              </button>

              <button
                type="button"
                onClick={() => setScheduleTimeframe("upcoming")}
                className={
                  scheduleTimeframe === "upcoming"
                    ? "cm-nurse-timeframe-tab cm-nurse-timeframe-tab--active"
                    : "cm-nurse-timeframe-tab"
                }
              >
                <Calendar size={14} /> Upcoming
                <span className="cm-nurse-count-chip">{upcomingCount}</span>
              </button>
            </div>

            <div className="cm-nurse-header-actions">
              <span className="cm-nurse-badge-council">
                Timeframe: {scheduleTimeframe.toUpperCase()}
              </span>
            </div>
          </div>

          {scheduleError && (
            <Banner tone="urgent">
              {scheduleError}{" "}
              <button type="button" onClick={fetchNurseJobs} className="cm-nsvc-btn cm-nsvc-btn--ghost">
                Retry
              </button>
            </Banner>
          )}

          {scheduleLoading ? (
            <SkeletonRows rows={3} />
          ) : (
            <div className="cm-nurse-slot-section">
              {scheduledJobs.length === 0 ? (
                <div className="cm-nurse-procedure-card">
                  <div className="cm-nurse-procedure-info">
                    <p className="cm-nurse-subtitle">
                      No home visit appointments assigned for this timeframe yet. Keep your On-Duty Radar active to receive incoming requests.
                    </p>
                  </div>
                </div>
              ) : (
                scheduledJobs.map((job) => (
                  <div key={job.id} className="cm-nurse-slot-card">
                    <div className="cm-nurse-slot-info">
                      <div className="cm-nurse-slot-top-row">
                        <span className="cm-nurse-slot-time-badge">
                          <Clock size={13} /> {job.slot_time || job.scheduled_time || "Morning Slot"}
                        </span>
                        <span
                          className={
                            job.priority === "high" || job.priority === "urgent"
                              ? "cm-nurse-priority-badge cm-nurse-priority-badge--high"
                              : "cm-nurse-priority-badge cm-nurse-priority-badge--normal"
                          }
                        >
                          {job.awaiting_confirmation ? "Awaiting Confirmation" : job.status || "Confirmed"}
                        </span>
                        {Number(job.series_total_days) > 1 && (
                          <span className="cm-nurse-series-tag">
                            Day {job.series_day || 1} of {job.series_total_days}
                          </span>
                        )}
                      </div>

                      <h3 className="cm-nurse-visit-name">
                        {job.patient_name || "Patient"}{" "}
                        {job.patient_age_gender ? `(${job.patient_age_gender})` : ""}
                      </h3>

                      <div className="cm-nurse-visit-meta">
                        <div>
                          <strong>Procedure:</strong> {job.service_name || job.procedure || "Clinical Nursing Care"}
                        </div>
                        <div>
                          <strong>Address:</strong> {job.patient_address || "Patient Address"}
                        </div>
                      </div>
                    </div>

                    <div className="cm-nurse-slot-actions">
                      {job.awaiting_confirmation ? (
                        <>
                          <button
                            type="button"
                            onClick={() => handleConfirmAdvanceJob(job.dispatch_id || job.id)}
                            className="cm-nurse-btn-action-start"
                          >
                            <CheckCircle2 size={14} /> Confirm Visit
                          </button>
                          <button
                            type="button"
                            onClick={() => handleDeclineAdvanceJob(job.dispatch_id || job.id)}
                            className="cm-nurse-btn-action-decline"
                          >
                            <X size={14} /> Decline &amp; Reassign
                          </button>
                        </>
                      ) : (
                        <>
                          <button
                            type="button"
                            onClick={() => {
                              const q = encodeURIComponent(job.patient_address || "India");
                              window.open(`https://maps.google.com/?q=${q}`, "_blank");
                            }}
                            className="cm-nurse-btn-action-map"
                          >
                            <Navigation size={13} /> Open Maps
                          </button>

                          {job.patient_phone && (
                            <a
                              href={`tel:${job.patient_phone}`}
                              className="cm-nurse-btn-action-call"
                            >
                              <Phone size={13} /> Call
                            </a>
                          )}

                          <button
                            type="button"
                            onClick={() => handleStartBedsideVisit(job)}
                            className="cm-nurse-btn-action-start"
                          >
                            <HeartPulse size={14} /> Start Bedside Visit
                          </button>
                        </>
                      )}
                    </div>
                  </div>
                ))
              )}
            </div>
          )}
        </div>
      )}

      {/* ══════════════════════════════════════════════════════════════════════
          TAB 5: WALLET, PAYOUTS & COMMISSION RECEIVABLES
      ══════════════════════════════════════════════════════════════════════ */}
      {activeTab === "wallet" && (
        <div className="cm-nurse-container">
          <section className="cm-nsvc" aria-labelledby="nurse-wallet-title">
            <ProviderWalletPanel
              roleLabel="nurse"
              title="Payout ledger & cash-on-visit dues"
              subtitle="Verified prepaid nursing visits credit your wallet automatically. Direct cash collections log platform commission below."
              extraSection={
                <>
                  {receivablesError && (
                    <Banner tone="urgent">
                      {receivablesError}{" "}
                      <button type="button" onClick={loadWallet} className="cm-nsvc-btn cm-nsvc-btn--ghost">
                        Retry
                      </button>
                    </Banner>
                  )}

                  <h3 className="cm-nurse-roster-title">
                    Cash-on-Visit Commission Receivables
                    {!receivablesError && receivablesPendingTotal !== null
                      ? ` (${receivablesPendingCount} pending · ${formatInr(receivablesPendingTotal)})`
                      : ""}
                  </h3>
                  {receivablesError ? (
                    <p className="cm-nsvc-empty">Receivables unavailable right now. Please retry.</p>
                  ) : receivables.length === 0 ? (
                    <p className="cm-nsvc-empty">No cash-on-visit commission receivables recorded yet.</p>
                  ) : (
                    <div className="cm-table-responsive">
                      <table className="cm-physio-table">
                        <thead>
                          <tr>
                            <th>Date</th>
                            <th>Booking</th>
                            <th>Gross Cash</th>
                            <th>Commission</th>
                            <th>Status</th>
                          </tr>
                        </thead>
                        <tbody>
                          {receivables.map((r) => (
                            <tr key={r.id}>
                              <td>{r.created_at ? new Date(r.created_at).toLocaleString("en-IN") : "—"}</td>
                              <td>{r.booking_id ? r.booking_id.slice(0, 8).toUpperCase() : "—"}</td>
                              <td>{formatInr(r.gross_amount)}</td>
                              <td>{formatInr(r.commission_amount)} ({r.commission_pct}%)</td>
                              <td>{r.status}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </>
              }
            />
          </section>
        </div>
      )}

      {/* ══════════════════════════════════════════════════════════════════════
          TAB 6: NURSE PROFILE & CREDENTIALS
      ══════════════════════════════════════════════════════════════════════ */}
      {activeTab === "profile" && (
        <div className="cm-nurse-container">
          <SelfieVerificationCard />
          <DashboardProfile profile={profile} role="nurse" onProfileUpdated={setProfile} />
        </div>
      )}
    </DashboardShell>
  );
}
