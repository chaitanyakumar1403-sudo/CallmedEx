"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import DashboardShell, { SkeletonRows } from "../components/DashboardShell";
import ProviderSchedulePanel from "../components/ProviderSchedulePanel";
import ProviderDispatchTracker from "../components/ProviderDispatchTracker";
import DashboardProfile from "../components/DashboardProfile";
import PhysioVerificationCards from "../components/PhysioVerificationCards";
import RehabProtocolView from "@/app/(app)/consultation/components/RehabProtocolView";
import { Banner, Button, Field, Icon, Modal, Panel, Pill, TextArea, TextInput } from "@/components/ui";
import {
  Activity,
  AlertTriangle,
  Award,
  Calendar,
  CheckCircle2,
  Clock,
  Download,
  FileText,
  IndianRupee,
  Mail,
  MapPin,
  Navigation,
  Plus,
  RefreshCw,
  Search,
  Settings2,
  ShieldCheck,
  Trash2,
  User,
  Video,
  Wallet,
  XCircle,
} from "@/components/ui/icons";
import {
  physioAPI,
  providerScopeAPI,
  walletAPI,
  type PhysioAssessmentRecord,
  type PhysioAssessmentType,
  type PhysioCommercialSplit,
  type PhysioExerciseItem,
  type PhysioExercisePlanRecord,
  type PhysioMode,
  type PhysioPatientProgressResponse,
  type PhysioQueueBooking,
  type PhysioRosterEntry,
  type PhysioSide,
  type ProviderScopeItem,
  type WalletSummaryResponse,
} from "@/lib/api";
import { formatProviderDisplayName, missingRegistrationMessage } from "@/lib/prescriber";

const apiBase = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
const getToken = () => (typeof window !== "undefined" ? localStorage.getItem("token") : null);

interface PhysioProfile {
  id: string;
  user_id?: string;
  role: string;
  full_name?: string;
  email?: string;
  mobile?: string;
  city?: string;
  district?: string;
  state?: string;
  is_online?: boolean;
  verification_status?: string;
  physio_license_number?: string;
  license_number?: string;
  registration_number?: string;
  specializations?: string[];
  specialization?: string;
  qualification?: string;
  years_of_experience?: number;
  clinic_center_name?: string;
  hospital_clinic_name?: string;
  bio?: string;
  fee_justification?: string;
  profile_photo_url?: string;
  is_owner?: boolean;
  master_owner?: string;
}

type QueueTimeframe = "today" | "tomorrow" | "upcoming" | "completed" | "cancelled" | "all";
type QueueModeFilter = "all" | PhysioMode;

const TIMEFRAME_CHIPS: ReadonlyArray<{ id: QueueTimeframe; label: string }> = [
  { id: "today", label: "Today" },
  { id: "tomorrow", label: "Tomorrow" },
  { id: "upcoming", label: "Upcoming (14d)" },
  { id: "completed", label: "Completed" },
  { id: "cancelled", label: "Cancelled / Expired" },
  { id: "all", label: "All" },
];

const MODE_CHIPS: ReadonlyArray<{ id: QueueModeFilter; label: string }> = [
  { id: "all", label: "All Modes" },
  { id: "online", label: "Tele-Rehab Video" },
  { id: "home_visit", label: "Doorstep Home Visit" },
  { id: "in_person", label: "Walk-In Clinic" },
];

const MODALITIES = [
  "TENS",
  "IFT",
  "Ultrasound",
  "Manual Therapy",
  "Dry Needling",
  "Kinesio Taping",
  "Cryotherapy",
  "Heat Therapy",
  "Traction",
  "Myofascial Release",
  "NMES",
  "Therapeutic Exercise",
] as const;

const MMT_GRADES = ["", "0/5", "1/5", "2/5", "3/5", "4-/5", "4/5", "4+/5", "5/5"] as const;

const JOINT_REFERENCE_DATA: Record<
  string,
  { normalRange: number; motion: string; presets: PhysioExerciseItem[] }
> = {
  Knee: {
    normalRange: 135,
    motion: "Active Knee Flexion",
    presets: [
      {
        name: "Isometric Quad Sets",
        sets: 3,
        reps: 10,
        hold_seconds: 5,
        frequency_per_day: 2,
        duration_weeks: 2,
        instructions: "Tighten thigh with knee flat against towel roll.",
        precaution: "",
      },
      {
        name: "Straight Leg Raise",
        sets: 3,
        reps: 10,
        hold_seconds: 2,
        frequency_per_day: 2,
        duration_weeks: 2,
        instructions: "Lift locked knee slowly to height of bent opposite knee.",
        precaution: "",
      },
      {
        name: "Heel Slides",
        sets: 3,
        reps: 12,
        hold_seconds: 3,
        frequency_per_day: 2,
        duration_weeks: 2,
        instructions: "Slide heel within pain-free range.",
        precaution: "",
      },
    ],
  },
  Shoulder: {
    normalRange: 180,
    motion: "Glenohumeral Flexion / Abduction",
    presets: [
      {
        name: "Codman Pendulum Swings",
        sets: 2,
        reps: 15,
        hold_seconds: 0,
        frequency_per_day: 2,
        duration_weeks: 2,
        instructions: "Lean forward and swing relaxed arm in small circles.",
        precaution: "",
      },
      {
        name: "Wall Finger Ladder Crawl",
        sets: 3,
        reps: 8,
        hold_seconds: 5,
        frequency_per_day: 2,
        duration_weeks: 3,
        instructions: "Walk fingers up wall to comfortable stretch height.",
        precaution: "",
      },
      {
        name: "Scapular Retractions",
        sets: 3,
        reps: 12,
        hold_seconds: 5,
        frequency_per_day: 2,
        duration_weeks: 2,
        instructions: "Squeeze shoulder blades gently back and down.",
        precaution: "",
      },
    ],
  },
  "Lumbar Spine": {
    normalRange: 60,
    motion: "Trunk Forward Flexion",
    presets: [
      {
        name: "Pelvic Tilts (Supine)",
        sets: 3,
        reps: 10,
        hold_seconds: 5,
        frequency_per_day: 2,
        duration_weeks: 2,
        instructions: "Flatten lower back gently toward mat with controlled breath.",
        precaution: "",
      },
      {
        name: "Cat-Camel Mobility",
        sets: 2,
        reps: 10,
        hold_seconds: 2,
        frequency_per_day: 2,
        duration_weeks: 2,
        instructions: "Move slowly through pain-free spinal flexion and extension.",
        precaution: "",
      },
      {
        name: "Glute Bridges",
        sets: 3,
        reps: 10,
        hold_seconds: 3,
        frequency_per_day: 1,
        duration_weeks: 3,
        instructions: "Maintain neutral pelvis without lumbar arching.",
        precaution: "",
      },
    ],
  },
  "Cervical Spine": {
    normalRange: 45,
    motion: "Active Cervical Rotation",
    presets: [
      {
        name: "Suboccipital Chin Tucks",
        sets: 3,
        reps: 10,
        hold_seconds: 5,
        frequency_per_day: 3,
        duration_weeks: 2,
        instructions: "Draw chin straight back without looking down.",
        precaution: "",
      },
      {
        name: "Upper Trapezius Stretch",
        sets: 3,
        reps: 3,
        hold_seconds: 20,
        frequency_per_day: 2,
        duration_weeks: 2,
        instructions: "Gentle side bend each side to mild tension only.",
        precaution: "",
      },
    ],
  },
  Hip: {
    normalRange: 120,
    motion: "Acetabulofemoral Flexion",
    presets: [
      {
        name: "Side-Lying Clamshells",
        sets: 3,
        reps: 12,
        hold_seconds: 2,
        frequency_per_day: 1,
        duration_weeks: 3,
        instructions: "Keep hips stacked without rolling pelvis back.",
        precaution: "",
      },
      {
        name: "Figure-4 Piriformis Stretch",
        sets: 3,
        reps: 3,
        hold_seconds: 25,
        frequency_per_day: 2,
        duration_weeks: 2,
        instructions: "Stop if sharp groin pinching occurs.",
        precaution: "",
      },
    ],
  },
  Ankle: {
    normalRange: 50,
    motion: "Talocrural Mobility",
    presets: [
      {
        name: "Ankle Alphabet",
        sets: 2,
        reps: 1,
        hold_seconds: 0,
        frequency_per_day: 2,
        duration_weeks: 2,
        instructions: "Trace A–Z smoothly with big toe.",
        precaution: "",
      },
      {
        name: "Towel Calf Stretch",
        sets: 3,
        reps: 3,
        hold_seconds: 30,
        frequency_per_day: 2,
        duration_weeks: 2,
        instructions: "Keep knee straight and heel grounded.",
        precaution: "",
      },
    ],
  },
};

function istDateOffset(days: number): string {
  const istNow = new Date(Date.now() + 5.5 * 3600 * 1000);
  istNow.setUTCDate(istNow.getUTCDate() + days);
  return istNow.toISOString().slice(0, 10);
}

function computeAgeFromDob(dob?: string | null): number | null {
  if (!dob) return null;
  const parsed = new Date(dob);
  if (Number.isNaN(parsed.getTime())) return null;
  const now = new Date();
  let age = now.getFullYear() - parsed.getFullYear();
  const m = now.getMonth() - parsed.getMonth();
  if (m < 0 || (m === 0 && now.getDate() < parsed.getDate())) age -= 1;
  return age >= 0 && age <= 130 ? age : null;
}

function formatSlotDisplay(booking: PhysioQueueBooking): string {
  if (!booking.slot_start) {
    return booking.slot_time ? booking.slot_time : "Urgent / On-Demand";
  }
  const d = new Date(booking.slot_start);
  if (Number.isNaN(d.getTime())) {
    return booking.slot_time || booking.slot_date || "Scheduled";
  }
  const datePart = d.toLocaleDateString("en-IN", { day: "numeric", month: "short" });
  const timePart = d.toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" });
  return `${datePart} · ${timePart}`;
}

function modeBadge(mode: PhysioMode): { label: string; tone: "active" | "waiting" | "done" } {
  if (mode === "online") return { label: "Tele-Rehab Video", tone: "active" };
  if (mode === "home_visit") return { label: "Doorstep Home Visit", tone: "waiting" };
  return { label: "Walk-In Clinic", tone: "done" };
}

function statusPill(status: string): { label: string; tone: "done" | "active" | "waiting" | "urgent" | "halted" } {
  const s = (status || "").toLowerCase();
  if (s === "completed") return { label: "Completed", tone: "done" };
  if (s === "confirmed") return { label: "Confirmed", tone: "done" };
  if (s === "provider_accepted") return { label: "Accepted", tone: "active" };
  if (s === "checked_in") return { label: "Checked In", tone: "active" };
  if (s === "in_progress") return { label: "In Progress", tone: "active" };
  if (s === "pending_payment") return { label: "Pending Payment", tone: "waiting" };
  if (s === "searching" || s === "provider_notified") return { label: "Assigning", tone: "waiting" };
  if (s === "cancelled") return { label: "Cancelled", tone: "urgent" };
  if (s === "expired") return { label: "Expired", tone: "halted" };
  if (s === "no_show") return { label: "No-Show", tone: "urgent" };
  return { label: status ? status.replace(/_/g, " ") : "Unknown", tone: "halted" };
}

function extractErrorMessage(err: unknown, fallback: string): string {
  if (err instanceof Error && err.message) return err.message;
  return fallback;
}

function csvCell(value: unknown): string {
  const s = String(value ?? "");
  if (s.includes(",") || s.includes('"') || s.includes("\n")) {
    return `"${s.replace(/"/g, '""')}"`;
  }
  return s;
}

function scopePriceOf(item: ProviderScopeItem): number {
  const raw = item.custom_price ?? item.price ?? item.benchmark_price ?? 0;
  return Number.isFinite(Number(raw)) ? Number(raw) : 0;
}

function scopeEnabledOf(item: ProviderScopeItem): boolean {
  if (typeof item.is_active === "boolean") return item.is_active;
  if (typeof item.enabled === "boolean") return item.enabled;
  return true;
}

function computeSplit(price: number, split: PhysioCommercialSplit): { fee: number; net: number } {
  const safe = Math.max(0, Number.isFinite(price) ? price : 0);
  const fee = Math.round(safe * (split.platform_fee_pct / 100) * 100) / 100;
  const net = Math.round((safe - fee) * 100) / 100;
  return { fee, net };
}

function formatInr(amount?: number | null): string {
  const n = Number(amount ?? 0);
  if (!Number.isFinite(n)) return "₹0";
  return `₹${n.toLocaleString("en-IN", { maximumFractionDigits: 2 })}`;
}

export default function PhysiotherapistDashboard() {
  const router = useRouter();
  const [activeTab, setActiveTab] = useState("sessions");
  const [profile, setProfile] = useState<PhysioProfile | null>(null);
  const [loading, setLoading] = useState(true);
  const [initError, setInitError] = useState("");
  const [onDuty, setOnDuty] = useState(false);
  const [dutyBusy, setDutyBusy] = useState(false);
  const [dutyMessage, setDutyMessage] = useState<{ text: string; tone: "done" | "urgent" | "active" } | null>(null);

  // KPI / Queue State
  const [todayBookings, setTodayBookings] = useState<PhysioQueueBooking[]>([]);
  const [allKnownBookings, setAllKnownBookings] = useState<PhysioQueueBooking[]>([]);
  const [queueBookings, setQueueBookings] = useState<PhysioQueueBooking[]>([]);
  const [queueLoading, setQueueLoading] = useState(false);
  const [queueError, setQueueError] = useState("");
  const queueBootstrappedRef = useRef(false);
  const [timeframe, setTimeframe] = useState<QueueTimeframe>("today");
  const [modeFilter, setModeFilter] = useState<QueueModeFilter>("all");
  const [searchTerm, setSearchTerm] = useState("");
  const [actionBusyId, setActionBusyId] = useState("");
  const [queueNotice, setQueueNotice] = useState<{ text: string; tone: "done" | "urgent" } | null>(null);

  // Reschedule / Cancel Modals
  const [rescheduleTarget, setRescheduleTarget] = useState<PhysioQueueBooking | null>(null);
  const [rescheduleDate, setRescheduleDate] = useState(istDateOffset(1));
  const [rescheduleTime, setRescheduleTime] = useState("10:00");
  const [rescheduleReason, setRescheduleReason] = useState("");
  const [rescheduleBusy, setRescheduleBusy] = useState(false);

  const [cancelTarget, setCancelTarget] = useState<PhysioQueueBooking | null>(null);
  const [cancelReason, setCancelReason] = useState("");
  const [cancelSeries, setCancelSeries] = useState(false);
  const [cancelBusy, setCancelBusy] = useState(false);

  // 14-Day Roster State
  const rosterDates = useMemo(() => Array.from({ length: 14 }, (_, i) => istDateOffset(i)), []);
  const [rosterMap, setRosterMap] = useState<Record<string, PhysioRosterEntry>>({});
  const [rosterLoading, setRosterLoading] = useState(false);
  const [rosterError, setRosterError] = useState("");
  const [rosterNotice, setRosterNotice] = useState<{ text: string; tone: "done" | "urgent" | "waiting" } | null>(null);
  const [rosterSavingDate, setRosterSavingDate] = useState("");

  // Rehab Assessment & Progress Studio State
  const [assessments, setAssessments] = useState<PhysioAssessmentRecord[]>([]);
  const [assessmentsCount, setAssessmentsCount] = useState(0);
  const [assessmentsError, setAssessmentsError] = useState("");
  const [selectedPatientId, setSelectedPatientId] = useState("");
  const [linkedBookingId, setLinkedBookingId] = useState("");
  const [chiefComplaint, setChiefComplaint] = useState("");
  const [affectedRegion, setAffectedRegion] = useState("Knee");
  const [side, setSide] = useState<PhysioSide>("unspecified");
  const [assessmentType, setAssessmentType] = useState<PhysioAssessmentType>("progress");
  const [romMeasuredDeg, setRomMeasuredDeg] = useState("110");
  const [romNormalDeg, setRomNormalDeg] = useState("135");
  const [romMotion, setRomMotion] = useState("Active Knee Flexion");
  const [preVas, setPreVas] = useState("6");
  const [postVas, setPostVas] = useState("4");
  const [mmtGrade, setMmtGrade] = useState("");
  const [redFlagsScreened, setRedFlagsScreened] = useState(false);
  const [redFlagsNotes, setRedFlagsNotes] = useState("");
  const [modalitiesUsed, setModalitiesUsed] = useState<string[]>([]);
  const [functionalNotes, setFunctionalNotes] = useState("");
  const [precautions, setPrecautions] = useState("");
  const [planTitle, setPlanTitle] = useState("");
  const [exercises, setExercises] = useState<PhysioExerciseItem[]>([]);
  const [homeCareAdviceText, setHomeCareAdviceText] = useState("");
  const [followupInDays, setFollowupInDays] = useState("7");
  const [nextSessionGoal, setNextSessionGoal] = useState("");
  const [sendPlanEmailNow, setSendPlanEmailNow] = useState(false);
  const [savingAssessment, setSavingAssessment] = useState(false);
  const [studioNotice, setStudioNotice] = useState<{ text: string; tone: "done" | "urgent" } | null>(null);
  const [latestAssessment, setLatestAssessment] = useState<PhysioAssessmentRecord | null>(null);
  const [latestPlan, setLatestPlan] = useState<PhysioExercisePlanRecord | null>(null);
  const [sendingEmailPlanId, setSendingEmailPlanId] = useState("");
  const [patientProgress, setPatientProgress] = useState<PhysioPatientProgressResponse | null>(null);
  const [progressLoading, setProgressLoading] = useState(false);
  const [progressError, setProgressError] = useState("");

  // Scope & Tariffs State
  const [scopeList, setScopeList] = useState<ProviderScopeItem[]>([]);
  const [consultFee, setConsultFee] = useState(0);
  const [walkinFee, setWalkinFee] = useState(0);
  const [homeVisitFee, setHomeVisitFee] = useState(0);
  const [availableOnline, setAvailableOnline] = useState(true);
  const [availableHomeVisit, setAvailableHomeVisit] = useState(true);
  const [consultationMode, setConsultationMode] = useState<"online" | "clinic" | "both" | "home_visit">("both");
  const [serviceRadiusKm, setServiceRadiusKm] = useState("10");
  const [clinicCenterName, setClinicCenterName] = useState("");
  const [commercialSplit, setCommercialSplit] = useState<PhysioCommercialSplit>({
    platform_fee_pct: 20,
    provider_share_pct: 80,
  });
  const [scopeLoading, setScopeLoading] = useState(false);
  const [scopeError, setScopeError] = useState("");
  const [savingScope, setSavingScope] = useState(false);
  const [scopeNotice, setScopeNotice] = useState<{ text: string; tone: "done" | "urgent" } | null>(null);
  const [showAddCustomModal, setShowAddCustomModal] = useState(false);
  const [customServiceName, setCustomServiceName] = useState("");
  const [customCategory, setCustomCategory] = useState("Musculoskeletal");
  const [customModality, setCustomModality] = useState("home_visit");
  const [customFee, setCustomFee] = useState("600");

  // Wallet & Cash-on-Visit Receivables State
  const [wallet, setWallet] = useState<WalletSummaryResponse | null>(null);
  const [walletLoading, setWalletLoading] = useState(false);
  const [walletError, setWalletError] = useState("");
  const [receivablesPendingTotal, setReceivablesPendingTotal] = useState<number | null>(null);
  const [receivablesPendingCount, setReceivablesPendingCount] = useState<number>(0);
  const [receivablesError, setReceivablesError] = useState("");
  const [noShowTarget, setNoShowTarget] = useState<PhysioQueueBooking | null>(null);
  const [noShowBusy, setNoShowBusy] = useState(false);

  const loadQueue = useCallback(async (tf: QueueTimeframe, m: QueueModeFilter) => {
    setQueueLoading(true);
    setQueueError("");
    try {
      const res = await physioAPI.listProviderBookings({ timeframe: tf, mode: m });
      setQueueBookings(Array.isArray(res.bookings) ? res.bookings : []);
    } catch (err) {
      setQueueError(extractErrorMessage(err, "Could not load therapy queue."));
    } finally {
      setQueueLoading(false);
    }
  }, []);

  const loadKpiBookings = useCallback(async (seedQueue = false) => {
    try {
      const [todayRes, allRes] = await Promise.all([
        physioAPI.listProviderBookings({ timeframe: "today", mode: "all" }),
        physioAPI.listProviderBookings({ timeframe: "all", mode: "all" }),
      ]);
      const todayRows = Array.isArray(todayRes.bookings) ? todayRes.bookings : [];
      setTodayBookings(todayRows);
      if (seedQueue) {
        setQueueBookings(todayRows);
        setQueueLoading(false);
        setQueueError("");
      }
      setAllKnownBookings(Array.isArray(allRes.bookings) ? allRes.bookings : []);
    } catch (err) {
      if (seedQueue) {
        setQueueError(extractErrorMessage(err, "Could not load therapy queue."));
        setQueueLoading(false);
      }
    }
  }, []);

  const loadAssessments = useCallback(async () => {
    setAssessmentsError("");
    try {
      const res = await physioAPI.listAssessments({ limit: 200 });
      const rows = Array.isArray(res.assessments) ? res.assessments : [];
      setAssessments(rows);
      setAssessmentsCount(typeof res.count === "number" ? res.count : rows.length);
    } catch (err) {
      setAssessmentsError(extractErrorMessage(err, "Could not load saved assessments."));
    }
  }, []);

  const loadWallet = useCallback(async () => {
    setWalletLoading(true);
    setWalletError("");
    setReceivablesError("");
    try {
      const [walletRes, recvRes] = await Promise.allSettled([
        walletAPI.getSummary(),
        physioAPI.getCommissionReceivables(),
      ]);
      if (walletRes.status === "fulfilled") {
        setWallet(walletRes.value);
      } else {
        setWalletError(extractErrorMessage(walletRes.reason, "Could not load wallet summary."));
      }
      if (recvRes.status === "fulfilled" && recvRes.value?.success) {
        setReceivablesPendingTotal(Number(recvRes.value.pending_total ?? 0));
        setReceivablesPendingCount(Number(recvRes.value.pending_count ?? 0));
      } else {
        setReceivablesPendingTotal(null);
        setReceivablesError(
          recvRes.status === "rejected"
            ? extractErrorMessage(recvRes.reason, "Could not load cash-on-visit commission payables.")
            : "Could not load cash-on-visit commission payables."
        );
      }
    } finally {
      setWalletLoading(false);
    }
  }, []);

  const loadScope = useCallback(async () => {
    const token = getToken();
    if (!token) return;
    setScopeLoading(true);
    setScopeError("");
    try {
      const [scopeRes, feesRes] = await Promise.all([
        providerScopeAPI.getMyScope(),
        fetch(`${apiBase}/api/providers/my-fees`, {
          headers: { Authorization: `Bearer ${token}` },
        }).then(async (r) => (r.ok ? r.json() : null)).catch(() => null),
      ]);
      const data = scopeRes.data;
      if (!data) {
        setScopeError("Scope response was empty. Please retry.");
        return;
      }
      setScopeList(Array.isArray(data.scope_of_services) ? data.scope_of_services : []);
      setConsultFee(Number(data.consultation_fee ?? 0));
      setHomeVisitFee(Number(data.home_visit_fee ?? 0));
      setAvailableOnline(Boolean(data.available_for_online));
      setAvailableHomeVisit(Boolean(data.available_for_home_visit));
      const cm = String(data.consultation_mode || "both").toLowerCase();
      if (cm === "online" || cm === "clinic" || cm === "both" || cm === "home_visit") {
        setConsultationMode(cm);
      }
      setServiceRadiusKm(data.service_radius_km != null ? String(data.service_radius_km) : "10");
      setClinicCenterName(data.clinic_center_name || "");
      if (data.commercial_split) {
        setCommercialSplit({
          platform_fee_pct: Number(data.commercial_split.platform_fee_pct ?? 20),
          provider_share_pct: Number(data.commercial_split.provider_share_pct ?? 80),
        });
      }
      const inPersonFeeRow = Array.isArray(feesRes?.fees)
        ? feesRes.fees.find((f: { fee_type?: string; amount?: number }) => f.fee_type === "in_person")
        : null;
      setWalkinFee(
        data.walkin_fee != null && Number.isFinite(Number(data.walkin_fee))
          ? Number(data.walkin_fee)
          : inPersonFeeRow && Number.isFinite(Number(inPersonFeeRow.amount))
          ? Number(inPersonFeeRow.amount)
          : Number(data.consultation_fee ?? 0)
      );
    } catch (err) {
      setScopeError(extractErrorMessage(err, "Could not load your services and tariffs."));
    } finally {
      setScopeLoading(false);
    }
  }, []);

  const loadRoster = useCallback(async () => {
    setRosterLoading(true);
    setRosterError("");
    try {
      const res = await physioAPI.getRoster(rosterDates[0], rosterDates[rosterDates.length - 1]);
      const next: Record<string, PhysioRosterEntry> = {};
      for (const entry of res.roster || []) {
        const key = entry.roster_date || entry.date;
        if (key) next[key] = entry;
      }
      setRosterMap(next);
    } catch (err) {
      setRosterError(extractErrorMessage(err, "Could not load 14-day shift roster."));
    } finally {
      setRosterLoading(false);
    }
  }, [rosterDates]);

  const loadPatientProgress = useCallback(async (patientId: string) => {
    if (!patientId) {
      setPatientProgress(null);
      return;
    }
    setProgressLoading(true);
    setProgressError("");
    try {
      const res = await physioAPI.getPatientProgress(patientId);
      setPatientProgress(res);
      if (res.assessments?.length) setLatestAssessment(res.assessments[0]);
      else setLatestAssessment(null);
      if (res.exercise_plans?.length) setLatestPlan(res.exercise_plans[0]);
      else setLatestPlan(null);
    } catch (err) {
      setProgressError(extractErrorMessage(err, "Could not load patient recovery history."));
    } finally {
      setProgressLoading(false);
    }
  }, []);

  const initDashboard = useCallback(async () => {
    const token = getToken();
    if (!token) {
      router.push("/auth/login");
      return;
    }
    setLoading(true);
    setInitError("");
    try {
      const meRes = await fetch(`${apiBase}/api/auth/me`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      const meData = await meRes.json().catch(() => ({}));
      if (!meRes.ok || !meData.success || !meData.data) {
        if (meRes.status === 401) {
          router.push("/auth/login");
          return;
        }
        setInitError(meData.detail || meData.message || "Could not verify your session.");
        return;
      }
      const userData = meData.data as PhysioProfile;
      const roleNorm = String(userData.role || "").toLowerCase();
      if (roleNorm !== "physiotherapist" && roleNorm !== "admin" && !userData.is_owner && !userData.master_owner) {
        router.push("/");
        return;
      }
      setProfile(userData);
      setOnDuty(Boolean(userData.is_online));

      await Promise.all([
        loadKpiBookings(true),
        loadAssessments(),
        loadWallet(),
        loadScope(),
        loadRoster(),
      ]);
      queueBootstrappedRef.current = true;
    } catch (err) {
      setInitError(extractErrorMessage(err, "Could not connect to CallMedex backend."));
    } finally {
      setLoading(false);
    }
  }, [router, loadKpiBookings, loadAssessments, loadWallet, loadScope, loadRoster]);

  useEffect(() => {
    initDashboard();
  }, [initDashboard]);

  useEffect(() => {
    if (!profile || !queueBootstrappedRef.current) return;
    loadQueue(timeframe, modeFilter);
  }, [profile, timeframe, modeFilter, loadQueue]);

  useEffect(() => {
    if (selectedPatientId) {
      loadPatientProgress(selectedPatientId);
    }
  }, [selectedPatientId, loadPatientProgress]);

  // Single Source-of-Truth Duty Toggle synced via /api/dispatch/toggle-online
  const handleToggleDuty = async () => {
    const token = getToken();
    if (!token) return;
    const nextOnline = !onDuty;
    setDutyBusy(true);
    setDutyMessage(null);
    try {
      const res = await fetch(`${apiBase}/api/dispatch/toggle-online`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify({
          provider_type: "physiotherapist",
          is_online: nextOnline,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || data.success === false) {
        setDutyMessage({
          text: data.detail || data.message || "Could not update duty status. Please retry.",
          tone: "urgent",
        });
        return;
      }
      setOnDuty(nextOnline);
      setDutyMessage({
        text: nextOnline
          ? "You are On-Duty and receiving appointments & doorstep dispatches."
          : "You are Off-Duty. New doorstep dispatch offers are paused.",
        tone: nextOnline ? "done" : "active",
      });
    } catch {
      setDutyMessage({ text: "Network error while updating duty status.", tone: "urgent" });
    } finally {
      setDutyBusy(false);
    }
  };

  // Queue Booking Actions
  const handleCheckIn = async (booking: PhysioQueueBooking) => {
    const token = getToken();
    if (!token) return;
    setActionBusyId(`${booking.id}:checkin`);
    setQueueNotice(null);
    try {
      const res = await fetch(
        `${apiBase}/api/bookings/${encodeURIComponent(booking.id)}/status?status=checked_in`,
        {
          method: "PATCH",
          headers: { Authorization: `Bearer ${token}` },
        }
      );
      const data = await res.json().catch(() => ({}));
      if (!res.ok || data.success === false) {
        setQueueNotice({ text: data.detail || data.message || "Could not check in patient.", tone: "urgent" });
        return;
      }
      setQueueNotice({ text: `${booking.patient_name || "Patient"} checked in.`, tone: "done" });
      await Promise.all([loadQueue(timeframe, modeFilter), loadKpiBookings()]);
    } catch {
      setQueueNotice({ text: "Network error checking in patient.", tone: "urgent" });
    } finally {
      setActionBusyId("");
    }
  };

  const handleMarkNoShow = (booking: PhysioQueueBooking) => {
    setNoShowTarget(booking);
  };

  const confirmMarkNoShow = async () => {
    if (!noShowTarget) return;
    const token = getToken();
    if (!token) return;
    setNoShowBusy(true);
    setActionBusyId(`${noShowTarget.id}:noshow`);
    setQueueNotice(null);
    try {
      const res = await fetch(
        `${apiBase}/api/bookings/${encodeURIComponent(noShowTarget.id)}/status?status=no_show`,
        {
          method: "PATCH",
          headers: { Authorization: `Bearer ${token}` },
        }
      );
      const data = await res.json().catch(() => ({}));
      if (!res.ok || data.success === false) {
        setQueueNotice({ text: data.detail || data.message || "Could not mark booking as no-show.", tone: "urgent" });
        return;
      }
      setQueueNotice({ text: "Session marked as No-Show.", tone: "done" });
      setNoShowTarget(null);
      await Promise.all([loadQueue(timeframe, modeFilter), loadKpiBookings()]);
    } catch {
      setQueueNotice({ text: "Network error marking no-show.", tone: "urgent" });
    } finally {
      setNoShowBusy(false);
      setActionBusyId("");
    }
  };

  const handleCompleteBooking = async (booking: PhysioQueueBooking) => {
    setActionBusyId(`${booking.id}:complete`);
    setQueueNotice(null);
    try {
      const res = await physioAPI.completeSession(booking.id, {
        session_notes: "Session completed via Physiotherapist Station.",
        session_index: booking.series_day ?? undefined,
      });
      if (!res.success) {
        setQueueNotice({ text: "Could not complete session.", tone: "urgent" });
        return;
      }
      setQueueNotice({
        text: res.already_completed
          ? "Session was already completed."
          : `Session completed. ${res.payout?.wallet_credited ? `Wallet credited ${formatInr(res.payout.provider_share_amount)}.` : ""}`,
        tone: "done",
      });
      await Promise.all([loadQueue(timeframe, modeFilter), loadKpiBookings(), loadWallet()]);
    } catch (err) {
      setQueueNotice({ text: extractErrorMessage(err, "Could not complete session."), tone: "urgent" });
    } finally {
      setActionBusyId("");
    }
  };

  const handleOpenNavigation = async (booking: PhysioQueueBooking) => {
    const addr = booking.home_visit_address || booking.collection_address || "";
    if (addr) {
      window.open(
        `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(addr)}`,
        "_blank",
        "noopener,noreferrer"
      );
      return;
    }
    try {
      const tr = await physioAPI.getTracking(booking.id);
      if (tr.dispatch?.provider_lat != null && tr.dispatch?.provider_lng != null) {
        window.open(
          `https://www.google.com/maps/search/?api=1&query=${tr.dispatch.provider_lat},${tr.dispatch.provider_lng}`,
          "_blank",
          "noopener,noreferrer"
        );
      } else {
        setQueueNotice({ text: "Patient address is not available yet for navigation.", tone: "urgent" });
      }
    } catch (err) {
      setQueueNotice({ text: extractErrorMessage(err, "Could not fetch navigation details."), tone: "urgent" });
    }
  };

  const submitReschedule = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!rescheduleTarget) return;
    setRescheduleBusy(true);
    setQueueNotice(null);
    try {
      const res = await physioAPI.rescheduleBooking(rescheduleTarget.id, {
        new_date: rescheduleDate,
        new_slot_time: rescheduleTime,
        reason: rescheduleReason.trim(),
      });
      setQueueNotice({ text: res.message || "Session rescheduled.", tone: "done" });
      setRescheduleTarget(null);
      setRescheduleReason("");
      await Promise.all([loadQueue(timeframe, modeFilter), loadKpiBookings()]);
    } catch (err) {
      setQueueNotice({ text: extractErrorMessage(err, "Could not reschedule session."), tone: "urgent" });
    } finally {
      setRescheduleBusy(false);
    }
  };

  const submitCancel = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!cancelTarget) return;
    setCancelBusy(true);
    setQueueNotice(null);
    try {
      const res = await physioAPI.cancelBooking(cancelTarget.id, {
        cancel_series: cancelSeries,
        reason: cancelReason.trim(),
      });
      setQueueNotice({
        text: `${res.message || "Booking cancelled."}${res.fee_applied ? ` Cancellation fee: ${formatInr(res.fee_amount)}.` : ""}`,
        tone: "done",
      });
      setCancelTarget(null);
      setCancelReason("");
      setCancelSeries(false);
      await Promise.all([loadQueue(timeframe, modeFilter), loadKpiBookings()]);
    } catch (err) {
      setQueueNotice({ text: extractErrorMessage(err, "Could not cancel booking."), tone: "urgent" });
    } finally {
      setCancelBusy(false);
    }
  };

  // 14-Day Roster Update
  const handleRosterChange = async (dateStr: string, selection: string) => {
    const status: PhysioRosterEntry["status"] = selection.startsWith("half_day:")
      ? "half_day"
      : (selection as PhysioRosterEntry["status"]);
    const shiftWindow: PhysioRosterEntry["shift_window"] =
      selection === "half_day:morning"
        ? "morning"
        : selection === "half_day:evening"
        ? "evening"
        : "all_day";
    setRosterSavingDate(dateStr);
    setRosterNotice(null);
    try {
      const res = await physioAPI.setAvailability({
        date: dateStr,
        status,
        shift_window: shiftWindow,
        max_jobs: status === "half_day" ? 3 : status === "available" ? 6 : 0,
      });
      setRosterMap((prev) => ({
        ...prev,
        [dateStr]: {
          roster_date: dateStr,
          date: dateStr,
          status,
          shift_window: shiftWindow,
        },
      }));
      if (res.warning) {
        setRosterNotice({ text: res.warning, tone: "waiting" });
      } else if (res.reassigned?.length || res.named_bookings_cancelled?.length) {
        setRosterNotice({
          text: `Updated ${dateStr}: ${res.reassigned?.length || 0} reassigned, ${res.named_bookings_cancelled?.length || 0} patient(s) notified.`,
          tone: "waiting",
        });
      } else {
        setRosterNotice({
          text: `Roster saved for ${dateStr} (${selection.replace("half_day:", "Half-day ").replace("_", " ")}).`,
          tone: "done",
        });
      }
      await loadQueue(timeframe, modeFilter);
    } catch (err) {
      setRosterNotice({
        text: extractErrorMessage(err, "Could not update roster availability."),
        tone: "urgent",
      });
    } finally {
      setRosterSavingDate("");
    }
  };

  // Rehab Assessment & Exercise Plan Studio handlers
  const handleSelectRegion = (region: string) => {
    setAffectedRegion(region);
    const ref = JOINT_REFERENCE_DATA[region];
    if (ref) {
      setRomNormalDeg(String(ref.normalRange));
      setRomMotion(ref.motion);
    }
  };

  const toggleModality = (mod: string) => {
    setModalitiesUsed((prev) =>
      prev.includes(mod) ? prev.filter((m) => m !== mod) : [...prev, mod]
    );
  };

  const addPresetExercise = (preset: PhysioExerciseItem) => {
    setExercises((prev) =>
      prev.some((e) => e.name.toLowerCase() === preset.name.toLowerCase())
        ? prev
        : [...prev, { ...preset }]
    );
  };

  const addEmptyExercise = () => {
    setExercises((prev) => [
      ...prev,
      {
        name: "",
        sets: 3,
        reps: 10,
        hold_seconds: 0,
        frequency_per_day: 2,
        duration_weeks: 2,
        instructions: "",
        precaution: "",
      },
    ]);
  };

  const updateExercise = (idx: number, patch: Partial<PhysioExerciseItem>) => {
    setExercises((prev) => prev.map((row, i) => (i === idx ? { ...row, ...patch } : row)));
  };

  const removeExercise = (idx: number) => {
    setExercises((prev) => prev.filter((_, i) => i !== idx));
  };

  const handleSaveAssessment = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedPatientId) {
      setStudioNotice({ text: "Select a real patient from your queue or history first.", tone: "urgent" });
      return;
    }
    if (!affectedRegion.trim()) {
      setStudioNotice({ text: "Affected region is required.", tone: "urgent" });
      return;
    }
    const romVal = romMeasuredDeg.trim() === "" ? null : Number(romMeasuredDeg);
    const normVal = romNormalDeg.trim() === "" ? null : Number(romNormalDeg);
    const preVasVal = preVas.trim() === "" ? null : Number(preVas);
    const postVasVal = postVas.trim() === "" ? null : Number(postVas);
    const validExercises = exercises.filter((ex) => ex.name.trim().length > 0);
    const adviceList = homeCareAdviceText
      .split("\n")
      .map((line) => line.trim())
      .filter(Boolean);

    setSavingAssessment(true);
    setStudioNotice(null);
    try {
      const payload = {
        patient_id: selectedPatientId,
        booking_id: linkedBookingId || null,
        chief_complaint: chiefComplaint.trim(),
        affected_region: affectedRegion.trim(),
        side,
        rom_measured_deg: romVal,
        rom_normal_deg: normVal,
        rom_motion: romMotion.trim(),
        vas_pain_score: postVasVal ?? preVasVal,
        mmt_grade: mmtGrade,
        red_flags_screened: redFlagsScreened,
        red_flags_notes: redFlagsNotes.trim(),
        modalities_used: modalitiesUsed,
        functional_notes: functionalNotes.trim(),
        precautions: precautions.trim(),
        assessment_type: assessmentType,
        ...(validExercises.length > 0 || planTitle.trim()
          ? {
              exercise_plan: {
                title: planTitle.trim() || `${affectedRegion.trim()} Rehabilitation Protocol`,
                exercises: validExercises,
                home_care_advice: adviceList,
                followup_in_days: followupInDays.trim() ? Number(followupInDays) : null,
                next_session_goal: nextSessionGoal.trim(),
                send_email: sendPlanEmailNow,
              },
            }
          : {}),
        session_log: {
          pre_vas: preVasVal,
          post_vas: postVasVal,
          rom_deg: romVal,
          session_notes: functionalNotes.trim(),
        },
      };

      const res = await physioAPI.createAssessment(payload);
      setLatestAssessment(res.assessment);
      if (res.exercise_plan) setLatestPlan(res.exercise_plan);

      let extra = "";
      if (res.email_result) {
        extra = res.email_result.email_sent
          ? ` Protocol emailed to ${res.email_result.emailed_to}.`
          : " Saved, but email dispatch could not be completed.";
      }
      setStudioNotice({ text: `Assessment persisted to patient record.${extra}`, tone: "done" });
      await Promise.all([loadAssessments(), loadPatientProgress(selectedPatientId)]);
    } catch (err) {
      setStudioNotice({ text: extractErrorMessage(err, "Could not save assessment."), tone: "urgent" });
    } finally {
      setSavingAssessment(false);
    }
  };

  const handleSaveStandalonePlan = async () => {
    if (!selectedPatientId) {
      setStudioNotice({ text: "Select a patient first.", tone: "urgent" });
      return;
    }
    const validExercises = exercises.filter((ex) => ex.name.trim().length > 0);
    if (validExercises.length === 0) {
      setStudioNotice({ text: "Add at least one exercise to create a protocol.", tone: "urgent" });
      return;
    }
    setSavingAssessment(true);
    setStudioNotice(null);
    try {
      const res = await physioAPI.createExercisePlan({
        patient_id: selectedPatientId,
        booking_id: linkedBookingId || null,
        assessment_id: latestAssessment?.id || null,
        title: planTitle.trim() || `${affectedRegion.trim()} Home Exercise Protocol`,
        exercises: validExercises,
        home_care_advice: homeCareAdviceText
          .split("\n")
          .map((s) => s.trim())
          .filter(Boolean),
        followup_in_days: followupInDays.trim() ? Number(followupInDays) : null,
        next_session_goal: nextSessionGoal.trim(),
        send_email: sendPlanEmailNow,
      });
      setLatestPlan(res.exercise_plan);
      setStudioNotice({
        text: res.email_result?.email_sent
          ? `Exercise plan saved & emailed to ${res.email_result.emailed_to}.`
          : "Exercise plan saved to patient record.",
        tone: "done",
      });
      await loadPatientProgress(selectedPatientId);
    } catch (err) {
      setStudioNotice({ text: extractErrorMessage(err, "Could not save exercise plan."), tone: "urgent" });
    } finally {
      setSavingAssessment(false);
    }
  };

  const handleEmailPlan = async (planId: string) => {
    setSendingEmailPlanId(planId);
    setStudioNotice(null);
    try {
      const res = await physioAPI.sendExercisePlanEmail(planId);
      setStudioNotice({
        text: res.email_sent
          ? `Protocol emailed to ${res.emailed_to}.`
          : "Email gateway did not confirm delivery.",
        tone: res.email_sent ? "done" : "urgent",
      });
      if (selectedPatientId) await loadPatientProgress(selectedPatientId);
    } catch (err) {
      setStudioNotice({ text: extractErrorMessage(err, "Could not email exercise protocol."), tone: "urgent" });
    } finally {
      setSendingEmailPlanId("");
    }
  };

  // Scope & Tariffs Handlers
  const handleToggleScopeItem = (index: number) => {
    setScopeList((prev) =>
      prev.map((item, i) => {
        if (i !== index) return item;
        const nextEnabled = !scopeEnabledOf(item);
        return { ...item, is_active: nextEnabled, enabled: nextEnabled };
      })
    );
  };

  const handleScopePriceChange = (index: number, rawPrice: number) => {
    const safePrice = Math.max(0, Number.isFinite(rawPrice) ? rawPrice : 0);
    const { fee, net } = computeSplit(safePrice, commercialSplit);
    setScopeList((prev) =>
      prev.map((item, i) =>
        i === index
          ? {
              ...item,
              custom_price: safePrice,
              price: safePrice,
              platform_fee_pct: commercialSplit.platform_fee_pct,
              platform_fee_amount: fee,
              provider_share_amount: net,
            }
          : item
      )
    );
  };

  const handleRemoveScopeItem = (index: number) => {
    setScopeList((prev) => prev.filter((_, i) => i !== index));
  };

  const handleAddCustomService = (e: React.FormEvent) => {
    e.preventDefault();
    if (!customServiceName.trim()) return;
    const numeric = Math.max(0, Number(customFee) || 0);
    const { fee, net } = computeSplit(numeric, commercialSplit);
    const newItem: ProviderScopeItem = {
      id: `custom-${Date.now()}`,
      service_name: customServiceName.trim(),
      category: customCategory,
      modality: customModality,
      benchmark_price: numeric,
      custom_price: numeric,
      price: numeric,
      platform_fee_pct: commercialSplit.platform_fee_pct,
      platform_fee_amount: fee,
      provider_share_amount: net,
      is_active: true,
      enabled: true,
    };
    setScopeList((prev) => [...prev, newItem]);
    setCustomServiceName("");
    setShowAddCustomModal(false);
    setScopeNotice({ text: "Custom procedure added. Click 'Save All Tariffs' to persist.", tone: "done" });
  };

  const saveScopeChanges = async () => {
    const radiusNum = Number(serviceRadiusKm);
    if (!Number.isFinite(radiusNum) || radiusNum < 1 || radiusNum > 50) {
      setScopeNotice({ text: "Service radius must be between 1 and 50 km.", tone: "urgent" });
      return;
    }
    setSavingScope(true);
    setScopeNotice(null);
    try {
      const res = await providerScopeAPI.updateMyScope({
        scope_of_services: scopeList,
        consultation_fee: consultFee,
        walkin_fee: walkinFee,
        home_visit_fee: homeVisitFee,
        available_for_online: availableOnline,
        available_for_home_visit: availableHomeVisit,
        consultation_mode: consultationMode,
        service_radius_km: radiusNum,
        clinic_center_name: clinicCenterName.trim(),
      });
      if (!res.success) {
        setScopeNotice({ text: res.message || "Could not save scope updates.", tone: "urgent" });
        return;
      }

      const token = getToken();
      if (token && walkinFee > 0) {
        const feeRes = await fetch(`${apiBase}/api/providers/fees`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Authorization: `Bearer ${token}`,
          },
          body: JSON.stringify({ fee_type: "in_person", amount: walkinFee }),
        });
        if (!feeRes.ok) {
          const feeData = await feeRes.json().catch(() => ({}));
          setScopeNotice({
            text: `Scope saved, but walk-in fee failed: ${feeData.detail || feeRes.status}`,
            tone: "urgent",
          });
          await loadScope();
          return;
        }
      }

      setScopeNotice({ text: "Services, modes, radius & tariffs saved to CallMedex.", tone: "done" });
      await loadScope();
    } catch (err) {
      setScopeNotice({
        text: extractErrorMessage(err, "Could not save scope & tariffs. Please retry."),
        tone: "urgent",
      });
    } finally {
      setSavingScope(false);
    }
  };

  // Export Wallet Ledger CSV
  const handleExportWalletCsv = () => {
    const txns = wallet?.transactions || [];
    const header = ["Date", "Direction", "Reason", "Amount (INR)", "Booking ID", "Notes"];
    const rows = txns.map((t) => [
      t.created_at || "",
      t.direction || "",
      t.reason || "",
      t.amount ?? 0,
      t.booking_id || "",
      t.notes || "",
    ]);
    const csv = [header, ...rows].map((r) => r.map(csvCell).join(",")).join("\n");
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `callmedex-physio-wallet-${istDateOffset(0)}.csv`;
    link.click();
    URL.revokeObjectURL(url);
  };

  // Derived Real Metrics & Patient Picker Options
  const todaySplit = useMemo(() => {
    let online = 0;
    let home = 0;
    let walkin = 0;
    for (const b of todayBookings) {
      if (b.consultation_mode === "online") online += 1;
      else if (b.consultation_mode === "home_visit") home += 1;
      else walkin += 1;
    }
    return { total: todayBookings.length, online, home, walkin };
  }, [todayBookings]);

  const nextSession = useMemo(() => {
    const nowMs = Date.now();
    const active = allKnownBookings
      .filter((b) => !["completed", "cancelled", "expired", "no_show"].includes((b.status || "").toLowerCase()))
      .sort((a, b) => {
        const am = a.slot_start ? Date.parse(a.slot_start) : nowMs;
        const bm = b.slot_start ? Date.parse(b.slot_start) : nowMs;
        return am - bm;
      });
    return active[0] || null;
  }, [allKnownBookings]);

  const filteredQueue = useMemo(() => {
    const q = searchTerm.trim().toLowerCase();
    if (!q) return queueBookings;
    return queueBookings.filter((b) => {
      const hay = [
        b.patient_name || "",
        b.service_subtype || "",
        b.notes || "",
        b.collection_address || "",
        b.home_visit_address || "",
        b.clinic_address || "",
        b.status || "",
      ]
        .join(" ")
        .toLowerCase();
      return hay.includes(q);
    });
  }, [queueBookings, searchTerm]);

  const patientOptions = useMemo(() => {
    const map = new Map<string, { patientId: string; name: string; latestBookingId: string }>();
    for (const b of allKnownBookings) {
      if (b.patient_id && !map.has(b.patient_id)) {
        map.set(b.patient_id, {
          patientId: b.patient_id,
          name: b.patient_name || "Patient",
          latestBookingId: b.id,
        });
      }
    }
    for (const a of assessments) {
      if (a.patient_id && !map.has(a.patient_id)) {
        map.set(a.patient_id, {
          patientId: a.patient_id,
          name: `Patient ${a.patient_id.slice(0, 8)}`,
          latestBookingId: a.booking_id || "",
        });
      }
    }
    return Array.from(map.values());
  }, [allKnownBookings, assessments]);

  const cashOnVisitSummary = useMemo(() => {
    const cod = allKnownBookings.filter((b) => (b.payment_method || "").toLowerCase() === "cash_on_visit");
    const completedCod = cod.filter((b) => (b.status || "").toLowerCase() === "completed");
    const gross = completedCod.reduce((acc, b) => acc + Number(b.final_amount ?? b.total_price ?? 0), 0);
    const commission = Math.round(gross * (commercialSplit.platform_fee_pct / 100) * 100) / 100;
    return { count: completedCod.length, totalPendingCount: cod.length, gross, commission };
  }, [allKnownBookings, commercialSplit.platform_fee_pct]);

  const romPct = useMemo(() => {
    const m = Number(romMeasuredDeg);
    const n = Number(romNormalDeg);
    if (!Number.isFinite(m) || !Number.isFinite(n) || n <= 0) return 0;
    return Math.max(0, Math.min(100, Math.round((m / n) * 100)));
  }, [romMeasuredDeg, romNormalDeg]);

  const TABS = [
    { id: "sessions", label: "Therapy Queue", icon: Calendar },
    { id: "schedule", label: "Slots & 14-Day Roster", icon: Clock },
    { id: "dispatch", label: "Doorstep Visits", icon: MapPin },
    { id: "clinical_eval", label: "Rehab & Progress Studio", icon: Activity },
    { id: "scope_tariffs", label: "Services & Tariffs", icon: Settings2 },
    { id: "wallet", label: "Earnings & Wallet", icon: Wallet },
    { id: "profile", label: "Profile & Verification", icon: User },
  ];

  if (loading) {
    return (
      <DashboardShell
        role="physiotherapist"
        title="Physiotherapy Station"
        subtitle="Loading clinical workspace…"
        tabs={[]}
        activeTab=""
        onTabChange={() => {}}
      >
        <SkeletonRows rows={4} />
      </DashboardShell>
    );
  }

  if (initError) {
    return (
      <DashboardShell
        role="physiotherapist"
        title="Physiotherapy Station"
        subtitle="Unable to load workspace"
        tabs={[]}
        activeTab=""
        onTabChange={() => {}}
      >
        <Banner tone="urgent">
          {initError}{" "}
          <button type="button" className="cm-physio-inline-btn" onClick={initDashboard}>
            Retry
          </button>
        </Banner>
      </DashboardShell>
    );
  }

  const displayName = formatProviderDisplayName(profile?.full_name, "physiotherapist");
  const licenseNumber = (
    profile?.physio_license_number ||
    profile?.license_number ||
    profile?.registration_number ||
    ""
  ).trim();
  const verificationStatus = String(profile?.verification_status || "pending").toLowerCase();
  const locationParts = [profile?.city, profile?.district].filter(Boolean);
  const specializations = Array.isArray(profile?.specializations)
    ? profile.specializations.filter(Boolean)
    : profile?.specialization
    ? [profile.specialization]
    : [];
  const onlineSplit = computeSplit(consultFee, commercialSplit);
  const walkinSplit = computeSplit(walkinFee, commercialSplit);
  const homeSplit = computeSplit(homeVisitFee, commercialSplit);
  const recoveryPoints = patientProgress?.recovery_curve || [];
  const walletBalance = Number(wallet?.balance ?? 0);
  const walletPending = Number(wallet?.pending_settlement ?? walletBalance);
  const walletEarned = Number(wallet?.lifetime_earned ?? wallet?.total_earned ?? 0);
  const walletPaid = Number(wallet?.lifetime_paid ?? wallet?.settled_amount ?? wallet?.total_paid ?? 0);
  const walletOnHold = Boolean(wallet?.on_hold ?? wallet?.payout_hold);
  const txns = wallet?.transactions || [];
  const servicePayoutTxns = txns.filter((t) => (t.reason || "").toLowerCase() === "service_payout");
  const walletBadge = wallet ? formatInr(walletBalance) : "—";

  return (
    <DashboardShell
      role="physiotherapist"
      title="Physiotherapy & Rehabilitation Station"
      subtitle={`${displayName}${locationParts.length ? ` · ${locationParts.join(", ")}` : ""}`}
      tabs={TABS}
      activeTab={activeTab}
      onTabChange={setActiveTab}
    >
      <div className="cm-physio-console-stack">
        {/* ─── Header & Single Source-of-Truth Duty Control ─── */}
        <header className="cm-physio-console-header">
          <div className="cm-physio-header-left">
            <div className="cm-physio-badge-row">
              {licenseNumber ? (
                <span className="cm-physio-badge-council">
                  <Icon as={Award} size={14} /> License: {licenseNumber}
                </span>
              ) : (
                <button
                  type="button"
                  className="cm-physio-badge-warn"
                  onClick={() => setActiveTab("profile")}
                  title={missingRegistrationMessage("physiotherapist")}
                >
                  <Icon as={AlertTriangle} size={14} /> Add License Number
                </button>
              )}

              {verificationStatus === "verified" ? (
                <span className="cm-physio-badge-credential">
                  <Icon as={ShieldCheck} size={14} /> Verified Physiotherapist
                </span>
              ) : verificationStatus === "rejected" ? (
                <span className="cm-physio-badge-danger">
                  <Icon as={XCircle} size={14} /> Verification Rejected
                </span>
              ) : (
                <button
                  type="button"
                  className="cm-physio-badge-warn"
                  onClick={() => setActiveTab("profile")}
                >
                  <Icon as={Clock} size={14} /> Verification Pending
                </button>
              )}
            </div>

            <h1 className="cm-physio-title">{displayName}</h1>
            <p className="cm-physio-subtitle">
              {profile?.qualification ? `${profile.qualification} · ` : ""}
              {locationParts.length ? locationParts.join(", ") : "Location not configured"}
              {profile?.clinic_center_name ? ` · ${profile.clinic_center_name}` : ""}
            </p>
            {specializations.length > 0 && (
              <div className="cm-physio-spec-row">
                {specializations.map((spec) => (
                  <span key={spec} className="cm-physio-spec-chip">
                    {spec}
                  </span>
                ))}
              </div>
            )}
          </div>

          <div className="cm-physio-header-actions">
            <button
              type="button"
              onClick={handleToggleDuty}
              disabled={dutyBusy}
              aria-pressed={onDuty}
              className={
                onDuty
                  ? "cm-physio-duty-toggle cm-physio-duty-toggle--on"
                  : "cm-physio-duty-toggle"
              }
            >
              <Icon as={Clock} size={14} />
              {dutyBusy
                ? "Updating…"
                : onDuty
                ? "On-Duty · Receiving Bookings & Dispatches"
                : "Off-Duty · Paused"}
            </button>
          </div>
        </header>

        {dutyMessage && (
          <Banner tone={dutyMessage.tone} onDismiss={() => setDutyMessage(null)}>
            {dutyMessage.text}
          </Banner>
        )}

        {/* ─── Live 4-Card KPI Strip ─── */}
        <section className="cm-physio-kpi-grid" aria-label="Practice KPIs">
          <button
            type="button"
            className="cm-physio-kpi-card cm-physio-kpi-card--btn"
            onClick={() => {
              setTimeframe("today");
              setActiveTab("sessions");
            }}
          >
            <span className="cm-physio-kpi-card__accent cm-physio-kpi-card__accent--active" />
            <div className="cm-physio-kpi-body">
              <div className="cm-kpi-card__label">Today&apos;s Queue</div>
              <div className="cm-kpi-card__value">{todaySplit.total} Scheduled</div>
              <div className="cm-kpi-card__subtitle">
                Video {todaySplit.online} · Home {todaySplit.home} · Walk-In {todaySplit.walkin}
              </div>
            </div>
            <span className="cm-physio-kpi-icon cm-physio-kpi-icon--active">
              <Icon as={Calendar} size={20} />
            </span>
          </button>

          <button
            type="button"
            className="cm-physio-kpi-card cm-physio-kpi-card--btn"
            onClick={() => setActiveTab("sessions")}
          >
            <span className="cm-physio-kpi-card__accent cm-physio-kpi-card__accent--royal" />
            <div className="cm-physio-kpi-body">
              <div className="cm-kpi-card__label">Next Session</div>
              <div className="cm-kpi-card__value">
                {nextSession ? nextSession.patient_name || "Patient" : "No upcoming"}
              </div>
              <div className="cm-kpi-card__subtitle">
                {nextSession
                  ? `${modeBadge(nextSession.consultation_mode).label} · ${formatSlotDisplay(nextSession)}`
                  : "Open slots visible to patients"}
              </div>
            </div>
            <span className="cm-physio-kpi-icon cm-physio-kpi-icon--royal">
              <Icon as={Video} size={20} />
            </span>
          </button>

          <button
            type="button"
            className="cm-physio-kpi-card cm-physio-kpi-card--btn"
            onClick={() => setActiveTab("clinical_eval")}
          >
            <span className="cm-physio-kpi-card__accent cm-physio-kpi-card__accent--amber" />
            <div className="cm-physio-kpi-body">
              <div className="cm-kpi-card__label">Assessments Logged</div>
              <div className="cm-kpi-card__value">{assessmentsCount}</div>
              <div className="cm-kpi-card__subtitle">
                {assessmentsError ? "Retry in Rehab Studio" : "Persisted ROM & VAS records"}
              </div>
            </div>
            <span className="cm-physio-kpi-icon cm-physio-kpi-icon--amber">
              <Icon as={Activity} size={20} />
            </span>
          </button>

          <button
            type="button"
            className="cm-physio-kpi-card cm-physio-kpi-card--btn"
            onClick={() => setActiveTab("wallet")}
          >
            <span className="cm-physio-kpi-card__accent cm-physio-kpi-card__accent--done" />
            <div className="cm-physio-kpi-body">
              <div className="cm-kpi-card__label">Wallet Balance</div>
              <div className="cm-kpi-card__value">{walletBadge}</div>
              <div className="cm-kpi-card__subtitle">
                {walletError
                  ? "Error loading wallet"
                  : `Pending settlement: ${formatInr(walletPending)}`}
              </div>
            </div>
            <span className="cm-physio-kpi-icon cm-physio-kpi-icon--done">
              <Icon as={Wallet} size={20} />
            </span>
          </button>
        </section>

        {/* ─── TAB 1: THERAPY QUEUE ─── */}
        <section className={activeTab === "sessions" ? "" : "tab-panel-hidden"} aria-label="Therapy Queue">
          <div className="cm-clinical-section cm-physio-panel-pad">
            <div className="cm-physio-filter-bar">
              <div className="cm-physio-filter-chips" role="group" aria-label="Filter by timeframe">
                {TIMEFRAME_CHIPS.map((chip) => (
                  <button
                    key={chip.id}
                    type="button"
                    aria-pressed={timeframe === chip.id}
                    onClick={() => setTimeframe(chip.id)}
                    className={`cm-physio-filter-chip ${
                      timeframe === chip.id ? "cm-physio-filter-chip--active" : ""
                    }`}
                  >
                    {chip.label}
                  </button>
                ))}
              </div>

              <div className="cm-physio-search-wrap">
                <Icon as={Search} size={14} />
                <input
                  type="text"
                  aria-label="Search therapy queue"
                  value={searchTerm}
                  onChange={(e) => setSearchTerm(e.target.value)}
                  placeholder="Search patient, service, address…"
                  className="cm-physio-search-box"
                />
              </div>
            </div>

            <div className="cm-physio-filter-bar">
              <div className="cm-physio-filter-chips" role="group" aria-label="Filter by consultation mode">
                {MODE_CHIPS.map((chip) => (
                  <button
                    key={chip.id}
                    type="button"
                    aria-pressed={modeFilter === chip.id}
                    onClick={() => setModeFilter(chip.id)}
                    className={`cm-physio-filter-chip ${
                      modeFilter === chip.id ? "cm-physio-filter-chip--active" : ""
                    }`}
                  >
                    {chip.label}
                  </button>
                ))}
              </div>

              <Button
                variant="ghost"
                size="sm"
                onClick={() => {
                  loadQueue(timeframe, modeFilter);
                  loadKpiBookings();
                }}
              >
                <Icon as={RefreshCw} size={14} /> Refresh
              </Button>
            </div>

            {queueNotice && (
              <Banner tone={queueNotice.tone} onDismiss={() => setQueueNotice(null)}>
                {queueNotice.text}
              </Banner>
            )}

            {queueError && (
              <Banner tone="urgent">
                {queueError}{" "}
                <button
                  type="button"
                  className="cm-physio-inline-btn"
                  onClick={() => loadQueue(timeframe, modeFilter)}
                >
                  Retry
                </button>
              </Banner>
            )}

            {queueLoading ? (
              <SkeletonRows rows={3} />
            ) : filteredQueue.length === 0 ? (
              <div className="cm-physio-empty">
                <Icon as={Calendar} size={24} className="cm-physio-empty__icon" />
                <p className="cm-physio-empty__title">No therapy sessions match this view</p>
                <p className="cm-physio-empty__body">
                  {searchTerm
                    ? "Try clearing your search or selecting another timeframe."
                    : "Real patient bookings for this timeframe and mode will appear here automatically."}
                </p>
              </div>
            ) : (
              <div className="cm-physio-queue-list">
                {filteredQueue.map((b) => {
                  const age = computeAgeFromDob(b.patient_date_of_birth);
                  const gender = b.patient_gender ? String(b.patient_gender) : "";
                  const demoParts = [age !== null ? `${age}y` : "", gender].filter(Boolean);
                  const mb = modeBadge(b.consultation_mode);
                  const sp = statusPill(b.status);
                  const isTerminal = ["completed", "cancelled", "expired", "no_show"].includes(
                    (b.status || "").toLowerCase()
                  );
                  const isCheckedIn = (b.status || "").toLowerCase() === "checked_in";
                  const address =
                    b.consultation_mode === "home_visit"
                      ? b.home_visit_address || b.collection_address || ""
                      : b.consultation_mode === "in_person"
                      ? b.clinic_address || profile?.clinic_center_name || ""
                      : "";

                  return (
                    <article key={b.id} className="cm-physio-session-card">
                      <div className="cm-physio-session-main">
                        <div className="cm-physio-session-top">
                          <span className="cm-physio-patient-name">
                            {b.patient_name || "Patient"}
                          </span>
                          {demoParts.length > 0 && (
                            <span className="cm-physio-patient-meta">({demoParts.join(" · ")})</span>
                          )}
                          <Pill tone={mb.tone}>{mb.label}</Pill>
                          <Pill tone={sp.tone}>{sp.label}</Pill>
                          {b.series_total_days && b.series_total_days > 1 && (
                            <Pill tone="active">
                              Session {b.series_day ?? 1} of {b.series_total_days}
                            </Pill>
                          )}
                        </div>

                        <p className="cm-physio-session-cond">
                          <strong>{b.service_subtype || b.service_type.replace(/_/g, " ")}</strong>
                          {b.notes ? ` — ${b.notes}` : ""}
                        </p>

                        <div className="cm-physio-session-meta">
                          <span className="cm-physio-meta-item">
                            <Icon as={Clock} size={14} /> {formatSlotDisplay(b)}
                          </span>
                          {address && (
                            <span className="cm-physio-meta-item">
                              <Icon as={MapPin} size={14} /> {address}
                            </span>
                          )}
                          {(b.final_amount != null || b.total_price != null) && (
                            <span className="cm-physio-meta-item">
                              <Icon as={IndianRupee} size={14} />{" "}
                              {formatInr(b.final_amount ?? b.total_price)}
                              {b.payment_method ? ` (${b.payment_method.replace(/_/g, " ")})` : ""}
                            </span>
                          )}
                        </div>
                      </div>

                      <div className="cm-physio-session-actions">
                        {b.consultation_mode === "online" && !isTerminal && (
                          <a
                            href={`/dashboard/physiotherapist/consult/${encodeURIComponent(b.id)}`}
                            className="cm-btn cm-btn--primary cm-btn--sm cm-physio-link-btn"
                          >
                            <Icon as={Video} size={14} /> Join Video Session
                          </a>
                        )}

                        {b.consultation_mode === "home_visit" && !isTerminal && (
                          <>
                            <Button
                              variant="primary"
                              size="sm"
                              onClick={() => setActiveTab("dispatch")}
                            >
                              <Icon as={MapPin} size={14} /> Go to Doorstep Tracker
                            </Button>
                            <Button
                              variant="secondary"
                              size="sm"
                              onClick={() => handleOpenNavigation(b)}
                            >
                              <Icon as={Navigation} size={14} /> Open Navigation
                            </Button>
                          </>
                        )}

                        {b.consultation_mode === "in_person" && !isTerminal && !isCheckedIn && (
                          <Button
                            variant="primary"
                            size="sm"
                            loading={actionBusyId === `${b.id}:checkin`}
                            onClick={() => handleCheckIn(b)}
                          >
                            <Icon as={CheckCircle2} size={14} /> Check In
                          </Button>
                        )}

                        <Button
                          variant="secondary"
                          size="sm"
                          onClick={() => {
                            setSelectedPatientId(b.patient_id);
                            setLinkedBookingId(b.id);
                            setActiveTab("clinical_eval");
                          }}
                        >
                          <Icon as={Activity} size={14} />{" "}
                          {b.consultation_mode === "home_visit" ? "Log Session / ROM" : "Assess / Rehab Plan"}
                        </Button>

                        {!isTerminal && b.consultation_mode !== "home_visit" && (
                          <Button
                            variant="secondary"
                            size="sm"
                            loading={actionBusyId === `${b.id}:complete`}
                            onClick={() => handleCompleteBooking(b)}
                          >
                            <Icon as={CheckCircle2} size={14} />{" "}
                            {b.consultation_mode === "in_person" ? "Mark Complete" : "Complete"}
                          </Button>
                        )}

                        {!isTerminal && b.consultation_mode === "in_person" && (
                          <Button
                            variant="ghost"
                            size="sm"
                            loading={actionBusyId === `${b.id}:noshow`}
                            onClick={() => handleMarkNoShow(b)}
                          >
                            Mark No-Show
                          </Button>
                        )}

                        {!isTerminal && (
                          <>
                            <Button
                              variant="ghost"
                              size="sm"
                              onClick={() => {
                                setRescheduleTarget(b);
                                setRescheduleDate(istDateOffset(1));
                                setRescheduleTime("10:00");
                                setRescheduleReason("");
                              }}
                            >
                              Reschedule
                            </Button>
                            <Button
                              variant="ghost"
                              size="sm"
                              onClick={() => {
                                setCancelTarget(b);
                                setCancelReason("");
                                setCancelSeries(false);
                              }}
                            >
                              Cancel
                            </Button>
                          </>
                        )}
                      </div>
                    </article>
                  );
                })}
              </div>
            )}
          </div>
        </section>

        {/* ─── TAB 2: SLOTS, MODES & 14-DAY ROSTER ─── */}
        <section className={activeTab === "schedule" ? "" : "tab-panel-hidden"} aria-label="Slots and Roster">
          <ProviderSchedulePanel roleLabel="physiotherapy practice" defaultSlotDuration={45} />

          <div className="cm-nurse-roster-card cm-physio-roster-card">
            <div className="cm-nurse-roster-head">
              <div>
                <h3 className="cm-nurse-roster-title">My 14-Day Shift &amp; Leave Roster (IST)</h3>
                <p className="cm-nurse-roster-sub">
                  Mark Morning Half-Day, Evening Half-Day, Leave, or Unavailable. Marking leave notifies patients and
                  may trigger automatic reassignment of pool visits.
                </p>
              </div>
              <Button variant="ghost" size="sm" onClick={loadRoster} loading={rosterLoading}>
                <Icon as={RefreshCw} size={14} /> Refresh
              </Button>
            </div>

            {rosterError && (
              <Banner tone="urgent">
                {rosterError}{" "}
                <button type="button" className="cm-physio-inline-btn" onClick={loadRoster}>
                  Retry
                </button>
              </Banner>
            )}

            <div className="cm-nurse-roster-grid">
              {rosterDates.map((d) => {
                const entry = rosterMap[d];
                const currentVal = entry
                  ? entry.status === "half_day"
                    ? `half_day:${entry.shift_window === "evening" ? "evening" : "morning"}`
                    : entry.status
                  : "available";
                const cardCls =
                  currentVal === "leave" || currentVal === "unavailable"
                    ? "cm-nurse-roster-day cm-nurse-roster-day--leave"
                    : currentVal.startsWith("half_day")
                    ? "cm-nurse-roster-day cm-nurse-roster-day--half"
                    : "cm-nurse-roster-day";
                const parsed = new Date(`${d}T00:00:00`);
                const label = Number.isNaN(parsed.getTime())
                  ? d
                  : parsed.toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short" });

                return (
                  <div key={d} className={cardCls}>
                    <span className="cm-nurse-roster-day__label">{label}</span>
                    <select
                      aria-label={`Availability for ${label}`}
                      className="cm-nurse-roster-day__select"
                      value={currentVal}
                      disabled={rosterSavingDate === d}
                      onChange={(e) => handleRosterChange(d, e.target.value)}
                    >
                      <option value="available">Available</option>
                      <option value="half_day:morning">Morning Half-Day</option>
                      <option value="half_day:evening">Evening Half-Day</option>
                      <option value="leave">Leave / Off</option>
                      <option value="unavailable">Unavailable</option>
                    </select>
                  </div>
                );
              })}
            </div>

            {rosterNotice && (
              <div className="cm-nurse-roster-notice" role="status">
                <Banner tone={rosterNotice.tone} onDismiss={() => setRosterNotice(null)}>
                  {rosterNotice.text}
                </Banner>
              </div>
            )}
          </div>
        </section>

        {/* ─── TAB 3: DOORSTEP VISITS ─── */}
        <section className={activeTab === "dispatch" ? "" : "tab-panel-hidden"} aria-label="Doorstep Visits">
          <ProviderDispatchTracker
            title="Doorstep Physiotherapy Visits"
            providerType="physiotherapist"
            embedded={true}
            onDuty={onDuty}
            onDutyChange={setOnDuty}
          />
        </section>

        {/* ─── TAB 4: REHAB ASSESSMENT & PROGRESS STUDIO ─── */}
        <section
          className={activeTab === "clinical_eval" ? "" : "tab-panel-hidden"}
          aria-label="Rehab Assessment and Progress Studio"
        >
          {assessmentsError && (
            <Banner tone="urgent">
              {assessmentsError}{" "}
              <button type="button" className="cm-physio-inline-btn" onClick={loadAssessments}>
                Retry
              </button>
            </Banner>
          )}
          {studioNotice && (
            <Banner tone={studioNotice.tone} onDismiss={() => setStudioNotice(null)}>
              {studioNotice.text}
            </Banner>
          )}

          <div className="cm-physio-studio-grid">
            {/* Assessment & Exercise Plan Form */}
            <div className="cm-rom-studio-card">
              <div className="cm-physio-panel-head">
                <div>
                  <h3 className="cm-physio-panel-title">
                    <Icon as={Activity} size={20} /> Rehab Assessment &amp; Exercise Builder
                  </h3>
                  <p className="cm-physio-panel-sub">
                    Persisted directly to the patient&apos;s medical record via CallMedex APIs.
                  </p>
                </div>
                <Pill tone="active">Live DB</Pill>
              </div>

              <form onSubmit={handleSaveAssessment} className="cm-physio-form-stack">
                <div className="cm-physio-form-grid-2">
                  <div>
                    <label htmlFor="eval-patient-select" className="cm-physio-label">
                      Patient (from real bookings / records)
                    </label>
                    <select
                      id="eval-patient-select"
                      className="cm-input cm-input--select"
                      value={selectedPatientId}
                      onChange={(e) => {
                        const pid = e.target.value;
                        setSelectedPatientId(pid);
                        const match = patientOptions.find((p) => p.patientId === pid);
                        setLinkedBookingId(match?.latestBookingId || "");
                      }}
                      required
                    >
                      <option value="">Select patient…</option>
                      {patientOptions.map((p) => (
                        <option key={p.patientId} value={p.patientId}>
                          {p.name}
                        </option>
                      ))}
                    </select>
                  </div>

                  <div>
                    <label htmlFor="eval-type-select" className="cm-physio-label">
                      Assessment Type
                    </label>
                    <select
                      id="eval-type-select"
                      className="cm-input cm-input--select"
                      value={assessmentType}
                      onChange={(e) => setAssessmentType(e.target.value as PhysioAssessmentType)}
                    >
                      <option value="initial">Initial Evaluation</option>
                      <option value="progress">Progress Review</option>
                      <option value="home_session">Home Visit Session</option>
                      <option value="tele_rehab">Tele-Rehab Session</option>
                      <option value="discharge">Discharge Summary</option>
                    </select>
                  </div>
                </div>

                <div>
                  <label htmlFor="eval-chief" className="cm-physio-label">
                    Chief Complaint
                  </label>
                  <input
                    id="eval-chief"
                    className="cm-input"
                    value={chiefComplaint}
                    onChange={(e) => setChiefComplaint(e.target.value)}
                    placeholder="e.g. Post-operative knee stiffness and pain on stairs"
                  />
                </div>

                <div className="cm-physio-form-grid-3">
                  <div>
                    <label htmlFor="eval-region" className="cm-physio-label">
                      Affected Region
                    </label>
                    <select
                      id="eval-region"
                      className="cm-input cm-input--select"
                      value={affectedRegion}
                      onChange={(e) => handleSelectRegion(e.target.value)}
                    >
                      {Object.keys(JOINT_REFERENCE_DATA).map((region) => (
                        <option key={region} value={region}>
                          {region}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <label htmlFor="eval-side" className="cm-physio-label">
                      Side
                    </label>
                    <select
                      id="eval-side"
                      className="cm-input cm-input--select"
                      value={side}
                      onChange={(e) => setSide(e.target.value as PhysioSide)}
                    >
                      <option value="unspecified">Unspecified</option>
                      <option value="left">Left</option>
                      <option value="right">Right</option>
                      <option value="bilateral">Bilateral</option>
                      <option value="central">Central</option>
                    </select>
                  </div>
                  <div>
                    <label htmlFor="eval-mmt" className="cm-physio-label">
                      MMT Grade
                    </label>
                    <select
                      id="eval-mmt"
                      className="cm-input cm-input--select"
                      value={mmtGrade}
                      onChange={(e) => setMmtGrade(e.target.value)}
                    >
                      {MMT_GRADES.map((g) => (
                        <option key={g || "none"} value={g}>
                          {g || "Not graded"}
                        </option>
                      ))}
                    </select>
                  </div>
                </div>

                <div className="cm-physio-form-grid-3">
                  <div>
                    <label htmlFor="eval-rom" className="cm-physio-label">
                      Active ROM (°)
                    </label>
                    <input
                      id="eval-rom"
                      type="number"
                      min={0}
                      max={250}
                      className="cm-input"
                      value={romMeasuredDeg}
                      onChange={(e) => setRomMeasuredDeg(e.target.value)}
                    />
                  </div>
                  <div>
                    <label htmlFor="eval-rom-norm" className="cm-physio-label">
                      Normal Ref (°)
                    </label>
                    <input
                      id="eval-rom-norm"
                      type="number"
                      min={0}
                      max={250}
                      className="cm-input"
                      value={romNormalDeg}
                      onChange={(e) => setRomNormalDeg(e.target.value)}
                    />
                  </div>
                  <div>
                    <label htmlFor="eval-motion" className="cm-physio-label">
                      Motion
                    </label>
                    <input
                      id="eval-motion"
                      className="cm-input"
                      value={romMotion}
                      onChange={(e) => setRomMotion(e.target.value)}
                    />
                  </div>
                </div>

                <div>
                  <div className="cm-physio-rom-head">
                    <span>{romMotion || "Active Range of Motion"}</span>
                    <span className={`cm-physio-rom-pct ${romPct >= 80 ? "cm-physio-rom-pct--high" : ""}`}>
                      {romPct}% of reference
                    </span>
                  </div>
                  <progress
                    className="cm-physio-rom-meter"
                    value={romPct}
                    max={100}
                    aria-label="Range of motion progress percentage"
                  />
                </div>

                <div className="cm-physio-form-grid-2">
                  <div>
                    <label htmlFor="eval-pre-vas" className="cm-physio-label">
                      Pre-Session VAS Pain (0–10)
                    </label>
                    <input
                      id="eval-pre-vas"
                      type="number"
                      min={0}
                      max={10}
                      className="cm-input"
                      value={preVas}
                      onChange={(e) => setPreVas(e.target.value)}
                    />
                  </div>
                  <div>
                    <label htmlFor="eval-post-vas" className="cm-physio-label">
                      Post-Session VAS Pain (0–10)
                    </label>
                    <input
                      id="eval-post-vas"
                      type="number"
                      min={0}
                      max={10}
                      className="cm-input"
                      value={postVas}
                      onChange={(e) => setPostVas(e.target.value)}
                    />
                  </div>
                </div>

                <div>
                  <label className="cm-physio-check-row">
                    <input
                      type="checkbox"
                      checked={redFlagsScreened}
                      onChange={(e) => setRedFlagsScreened(e.target.checked)}
                    />
                    Red flags screened (cauda equina, fracture, DVT, infection)
                  </label>
                  <input
                    className="cm-input"
                    aria-label="Red flags screening notes"
                    value={redFlagsNotes}
                    onChange={(e) => setRedFlagsNotes(e.target.value)}
                    placeholder="Red flag findings or 'None detected'"
                  />
                </div>

                <fieldset className="cm-sched-fieldset">
                  <legend className="cm-sched-fieldset__legend">Modalities Applied</legend>
                  <div className="cm-sched-chips" role="group" aria-label="Modalities applied">
                    {MODALITIES.map((mod) => (
                      <button
                        key={mod}
                        type="button"
                        className="cm-sched-chip"
                        aria-pressed={modalitiesUsed.includes(mod)}
                        onClick={() => toggleModality(mod)}
                      >
                        {mod}
                      </button>
                    ))}
                  </div>
                </fieldset>

                <div>
                  <label htmlFor="eval-func-notes" className="cm-physio-label">
                    Functional &amp; Session Notes
                  </label>
                  <textarea
                    id="eval-func-notes"
                    rows={3}
                    className="cm-input cm-input--area"
                    value={functionalNotes}
                    onChange={(e) => setFunctionalNotes(e.target.value)}
                    placeholder="Objective findings, gait tolerance, load progression…"
                  />
                </div>

                <div>
                  <label htmlFor="eval-precautions" className="cm-physio-label">
                    Clinical Precautions
                  </label>
                  <input
                    id="eval-precautions"
                    className="cm-input"
                    value={precautions}
                    onChange={(e) => setPrecautions(e.target.value)}
                    placeholder="e.g. Avoid deep flexion beyond 90° for 2 weeks"
                  />
                </div>

                {/* Structured Exercise Regimen */}
                <fieldset className="cm-sched-fieldset">
                  <legend className="cm-sched-fieldset__legend">Structured Home Exercise Protocol</legend>
                  <div className="cm-physio-form-grid-2">
                    <input
                      className="cm-input"
                      aria-label="Exercise protocol title"
                      value={planTitle}
                      onChange={(e) => setPlanTitle(e.target.value)}
                      placeholder={`${affectedRegion} Home Rehab Protocol`}
                    />
                    <Button variant="secondary" size="sm" type="button" onClick={addEmptyExercise}>
                      <Icon as={Plus} size={14} /> Add Exercise Row
                    </Button>
                  </div>

                  {JOINT_REFERENCE_DATA[affectedRegion] && (
                    <div className="cm-exercise-preset-grid">
                      {JOINT_REFERENCE_DATA[affectedRegion].presets.map((preset) => (
                        <button
                          key={preset.name}
                          type="button"
                          onClick={() => addPresetExercise(preset)}
                          className="cm-exercise-preset-chip"
                        >
                          <Icon as={Plus} size={14} /> {preset.name}
                        </button>
                      ))}
                    </div>
                  )}

                  {exercises.length > 0 && (
                    <div className="cm-physio-ex-list">
                      {exercises.map((ex, idx) => (
                        <div key={idx} className="cm-physio-ex-row">
                          <div className="cm-physio-ex-row__head">
                            <input
                              className="cm-input"
                              placeholder="Exercise name"
                              value={ex.name}
                              onChange={(e) => updateExercise(idx, { name: e.target.value })}
                            />
                            <Button
                              type="button"
                              variant="ghost"
                              size="sm"
                              aria-label="Remove exercise"
                              onClick={() => removeExercise(idx)}
                            >
                              <Icon as={Trash2} size={14} />
                            </Button>
                          </div>
                          <div className="cm-physio-ex-nums">
                            <input
                              type="number"
                              min={1}
                              className="cm-input"
                              aria-label="Sets"
                              placeholder="Sets"
                              value={ex.sets ?? ""}
                              onChange={(e) =>
                                updateExercise(idx, {
                                  sets: e.target.value === "" ? null : Number(e.target.value),
                                })
                              }
                            />
                            <input
                              type="number"
                              min={1}
                              className="cm-input"
                              aria-label="Reps"
                              placeholder="Reps"
                              value={ex.reps ?? ""}
                              onChange={(e) =>
                                updateExercise(idx, {
                                  reps: e.target.value === "" ? null : Number(e.target.value),
                                })
                              }
                            />
                            <input
                              type="number"
                              min={0}
                              className="cm-input"
                              aria-label="Hold seconds"
                              placeholder="Hold (s)"
                              value={ex.hold_seconds ?? ""}
                              onChange={(e) =>
                                updateExercise(idx, {
                                  hold_seconds: e.target.value === "" ? null : Number(e.target.value),
                                })
                              }
                            />
                            <input
                              type="number"
                              min={1}
                              className="cm-input"
                              aria-label="Frequency per day"
                              placeholder="x/day"
                              value={ex.frequency_per_day ?? ""}
                              onChange={(e) =>
                                updateExercise(idx, {
                                  frequency_per_day: e.target.value === "" ? null : Number(e.target.value),
                                })
                              }
                            />
                            <input
                              type="number"
                              min={1}
                              className="cm-input"
                              aria-label="Duration weeks"
                              placeholder="Weeks"
                              value={ex.duration_weeks ?? ""}
                              onChange={(e) =>
                                updateExercise(idx, {
                                  duration_weeks: e.target.value === "" ? null : Number(e.target.value),
                                })
                              }
                            />
                          </div>
                          <input
                            className="cm-input"
                            placeholder="Instructions"
                            value={ex.instructions || ""}
                            onChange={(e) => updateExercise(idx, { instructions: e.target.value })}
                          />
                          <input
                            className="cm-input"
                            placeholder="Precaution (optional)"
                            value={ex.precaution || ""}
                            onChange={(e) => updateExercise(idx, { precaution: e.target.value })}
                          />
                        </div>
                      ))}
                    </div>
                  )}

                  <textarea
                    rows={2}
                    className="cm-input cm-input--area"
                    aria-label="Home care advice"
                    value={homeCareAdviceText}
                    onChange={(e) => setHomeCareAdviceText(e.target.value)}
                    placeholder="Home care advice (one line per item)"
                  />

                  <div className="cm-physio-form-grid-2">
                    <input
                      type="number"
                      min={1}
                      max={365}
                      className="cm-input"
                      aria-label="Follow-up in days"
                      placeholder="Follow-up (days)"
                      value={followupInDays}
                      onChange={(e) => setFollowupInDays(e.target.value)}
                    />
                    <input
                      className="cm-input"
                      aria-label="Next session goal"
                      placeholder="Next session goal"
                      value={nextSessionGoal}
                      onChange={(e) => setNextSessionGoal(e.target.value)}
                    />
                  </div>

                  <label className="cm-physio-check-row">
                    <input
                      type="checkbox"
                      checked={sendPlanEmailNow}
                      onChange={(e) => setSendPlanEmailNow(e.target.checked)}
                    />
                    Email protocol to patient immediately upon saving
                  </label>
                </fieldset>

                <div className="cm-physio-actions-bar">
                  <Button type="submit" variant="primary" loading={savingAssessment}>
                    <Icon as={CheckCircle2} size={16} /> Save Assessment &amp; Protocol
                  </Button>
                  <Button
                    type="button"
                    variant="secondary"
                    loading={savingAssessment}
                    onClick={handleSaveStandalonePlan}
                  >
                    Save Exercise Plan Only
                  </Button>
                </div>
              </form>
            </div>

            {/* Right Column: Live Case Sheet & Multi-Session Recovery Curve */}
            <div className="cm-physio-tab-spacer">
              <div className="cm-case-sheet-card">
                <div className="cm-physio-panel-head">
                  <h3 className="cm-physio-panel-title">
                    <Icon as={FileText} size={20} /> Persisted Case Sheet &amp; Protocol
                  </h3>
                  {latestPlan && (
                    <Button
                      variant="secondary"
                      size="sm"
                      loading={sendingEmailPlanId === latestPlan.id}
                      onClick={() => handleEmailPlan(latestPlan.id)}
                    >
                      <Icon as={Mail} size={14} /> Email to Patient
                    </Button>
                  )}
                </div>

                {latestAssessment || latestPlan ? (
                  <RehabProtocolView
                    assessment={latestAssessment}
                    exercisePlan={latestPlan}
                    providerName={displayName}
                    providerQualification={profile?.qualification}
                    providerRegNumber={licenseNumber}
                    clinicName={profile?.clinic_center_name}
                  />
                ) : (
                  <div className="cm-physio-empty">
                    <Icon as={Activity} size={24} className="cm-physio-empty__icon" />
                    <p className="cm-physio-empty__title">No persisted protocol selected</p>
                    <p className="cm-physio-empty__body">
                      Select a patient with prior records or save an assessment on the left to preview, print, or email
                      their protocol.
                    </p>
                  </div>
                )}
              </div>

              <div className="cm-clinical-section cm-physio-panel-pad">
                <div className="cm-physio-panel-head">
                  <div>
                    <h3 className="cm-physio-panel-title">Multi-Session ROM / VAS Recovery History</h3>
                    <p className="cm-physio-panel-sub">
                      Real longitudinal outcomes across clinic, tele-rehab &amp; doorstep sessions.
                    </p>
                  </div>
                  {selectedPatientId && (
                    <Button
                      variant="ghost"
                      size="sm"
                      loading={progressLoading}
                      onClick={() => loadPatientProgress(selectedPatientId)}
                    >
                      <Icon as={RefreshCw} size={14} /> Refresh
                    </Button>
                  )}
                </div>

                {progressError && (
                  <Banner tone="urgent">
                    {progressError}{" "}
                    <button
                      type="button"
                      className="cm-physio-inline-btn"
                      onClick={() => loadPatientProgress(selectedPatientId)}
                    >
                      Retry
                    </button>
                  </Banner>
                )}

                {!selectedPatientId ? (
                  <p className="cm-physio-empty__body">Choose a patient above to inspect recovery trends.</p>
                ) : progressLoading ? (
                  <SkeletonRows rows={2} />
                ) : patientProgress ? (
                  <>
                    <div className="cm-physio-progress-stats">
                      <div className="cm-physio-stat-mini">
                        <div className="cm-physio-stat-mini__label">Assessments</div>
                        <div className="cm-physio-stat-mini__val">
                          {patientProgress.summary.total_assessments}
                        </div>
                      </div>
                      <div className="cm-physio-stat-mini">
                        <div className="cm-physio-stat-mini__label">VAS Change</div>
                        <div className="cm-physio-stat-mini__val">
                          {patientProgress.summary.baseline_vas ?? "—"} →{" "}
                          {patientProgress.summary.latest_vas ?? "—"}
                        </div>
                      </div>
                      <div className="cm-physio-stat-mini">
                        <div className="cm-physio-stat-mini__label">ROM Change</div>
                        <div className="cm-physio-stat-mini__val">
                          {patientProgress.summary.baseline_rom_deg != null
                            ? `${patientProgress.summary.baseline_rom_deg}°`
                            : "—"}{" "}
                          →{" "}
                          {patientProgress.summary.latest_rom_deg != null
                            ? `${patientProgress.summary.latest_rom_deg}°`
                            : "—"}
                        </div>
                      </div>
                      <div className="cm-physio-stat-mini">
                        <div className="cm-physio-stat-mini__label">Active Plans</div>
                        <div className="cm-physio-stat-mini__val">
                          {patientProgress.summary.active_plans_count}
                        </div>
                      </div>
                    </div>

                    {recoveryPoints.length === 0 ? (
                      <p className="cm-physio-empty__body">No recovery data logged for this patient yet.</p>
                    ) : (
                      <div className="cm-table-responsive">
                        <table className="cm-physio-table">
                          <thead>
                            <tr>
                              <th>Date</th>
                              <th>Source</th>
                              <th>Region</th>
                              <th>ROM</th>
                              <th>VAS</th>
                              <th>MMT</th>
                            </tr>
                          </thead>
                          <tbody>
                            {recoveryPoints.map((pt) => (
                              <tr key={`${pt.source}-${pt.id}`}>
                                <td>{pt.date ? new Date(pt.date).toLocaleDateString("en-IN") : "—"}</td>
                                <td>{pt.source.replace(/_/g, " ")}</td>
                                <td>{pt.affected_region || "—"}</td>
                                <td>
                                  {pt.rom_measured_deg != null
                                    ? `${pt.rom_measured_deg}°${pt.rom_normal_deg ? ` / ${pt.rom_normal_deg}°` : ""}`
                                    : "—"}
                                </td>
                                <td>
                                  {pt.pre_vas != null || pt.post_vas != null
                                    ? `${pt.pre_vas ?? "—"} → ${pt.post_vas ?? "—"}`
                                    : pt.vas_pain_score != null
                                    ? `${pt.vas_pain_score}/10`
                                    : "—"}
                                </td>
                                <td>{pt.mmt_grade || "—"}</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    )}
                  </>
                ) : null}
              </div>
            </div>
          </div>
        </section>

        {/* ─── TAB 5: SERVICES, MODALITIES & TARIFFS ─── */}
        <section
          className={activeTab === "scope_tariffs" ? "" : "tab-panel-hidden"}
          aria-label="Services, Modalities and Tariffs"
        >
          <div className="cm-clinical-section cm-physio-panel-pad">
            <div className="cm-physio-panel-head">
              <div>
                <h3 className="cm-physio-panel-title">
                  <Icon as={Settings2} size={20} /> Scope of Services, Modes &amp; Tariffs
                </h3>
                <p className="cm-physio-panel-sub">
                  Synced with CallMedex backend ({commercialSplit.provider_share_pct}% provider net /{" "}
                  {commercialSplit.platform_fee_pct}% platform fee).
                </p>
              </div>
              <div className="cm-physio-actions-bar">
                <Button variant="secondary" size="sm" onClick={() => setShowAddCustomModal(true)}>
                  <Icon as={Plus} size={14} /> Add Custom Procedure
                </Button>
                <Button variant="primary" size="sm" loading={savingScope} onClick={saveScopeChanges}>
                  <Icon as={CheckCircle2} size={14} /> Save All Tariffs
                </Button>
              </div>
            </div>

            {scopeError && (
              <Banner tone="urgent">
                {scopeError}{" "}
                <button type="button" className="cm-physio-inline-btn" onClick={loadScope}>
                  Retry
                </button>
              </Banner>
            )}
            {scopeNotice && (
              <Banner tone={scopeNotice.tone} onDismiss={() => setScopeNotice(null)}>
                {scopeNotice.text}
              </Banner>
            )}

            {scopeLoading ? (
              <SkeletonRows rows={3} />
            ) : (
              <>
                {/* Practice Modes, Radius & Clinic Name */}
                <div className="cm-physio-scope-grid">
                  <div className="cm-physio-scope-card">
                    <label className="cm-physio-check-row">
                      <input
                        type="checkbox"
                        checked={availableOnline}
                        onChange={(e) => setAvailableOnline(e.target.checked)}
                      />
                      Accept Tele-Rehab Video Bookings
                    </label>
                    <label className="cm-physio-check-row">
                      <input
                        type="checkbox"
                        checked={availableHomeVisit}
                        onChange={(e) => setAvailableHomeVisit(e.target.checked)}
                      />
                      Accept Doorstep Home Visits
                    </label>
                  </div>

                  <div className="cm-physio-scope-card">
                    <label htmlFor="scope-mode-select" className="cm-physio-label">
                      Consultation Mode
                    </label>
                    <select
                      id="scope-mode-select"
                      className="cm-input cm-input--select"
                      value={consultationMode}
                      onChange={(e) =>
                        setConsultationMode(
                          e.target.value as "online" | "clinic" | "both" | "home_visit"
                        )
                      }
                    >
                      <option value="both">Both (Clinic &amp; Online)</option>
                      <option value="online">Online Only</option>
                      <option value="clinic">Walk-In Clinic Only</option>
                      <option value="home_visit">Home Visit Only</option>
                    </select>
                  </div>

                  <div className="cm-physio-scope-card">
                    <label htmlFor="scope-radius" className="cm-physio-label">
                      Home Visit Radius (1–50 km)
                    </label>
                    <input
                      id="scope-radius"
                      type="number"
                      min={1}
                      max={50}
                      step={0.5}
                      className="cm-input"
                      value={serviceRadiusKm}
                      onChange={(e) => setServiceRadiusKm(e.target.value)}
                    />
                  </div>

                  <div className="cm-physio-scope-card">
                    <label htmlFor="scope-clinic-name" className="cm-physio-label">
                      Clinic / Rehab Center Name
                    </label>
                    <input
                      id="scope-clinic-name"
                      className="cm-input"
                      value={clinicCenterName}
                      onChange={(e) => setClinicCenterName(e.target.value)}
                      placeholder="Your clinic or studio name"
                    />
                  </div>
                </div>

                {/* Distinct Mode Fees with Live Split */}
                <div className="cm-physio-scope-grid">
                  <div className="cm-physio-scope-card">
                    <label htmlFor="fee-online" className="cm-physio-label">
                      Tele-Rehab Video Fee (₹)
                    </label>
                    <input
                      id="fee-online"
                      type="number"
                      min={0}
                      className="cm-input"
                      value={consultFee}
                      onChange={(e) => setConsultFee(Math.max(0, Number(e.target.value) || 0))}
                    />
                    <span className="cm-physio-scope-split">
                      Net ({commercialSplit.provider_share_pct}%): {formatInr(onlineSplit.net)} · Fee (
                      {commercialSplit.platform_fee_pct}%): {formatInr(onlineSplit.fee)}
                    </span>
                  </div>

                  <div className="cm-physio-scope-card">
                    <label htmlFor="fee-walkin" className="cm-physio-label">
                      Walk-In Clinic Fee (₹)
                    </label>
                    <input
                      id="fee-walkin"
                      type="number"
                      min={0}
                      className="cm-input"
                      value={walkinFee}
                      onChange={(e) => setWalkinFee(Math.max(0, Number(e.target.value) || 0))}
                    />
                    <span className="cm-physio-scope-split">
                      Net ({commercialSplit.provider_share_pct}%): {formatInr(walkinSplit.net)} · Fee (
                      {commercialSplit.platform_fee_pct}%): {formatInr(walkinSplit.fee)}
                    </span>
                  </div>

                  <div className="cm-physio-scope-card">
                    <label htmlFor="fee-home" className="cm-physio-label">
                      Doorstep Home Visit Fee (₹)
                    </label>
                    <input
                      id="fee-home"
                      type="number"
                      min={0}
                      className="cm-input"
                      value={homeVisitFee}
                      onChange={(e) => setHomeVisitFee(Math.max(0, Number(e.target.value) || 0))}
                    />
                    <span className="cm-physio-scope-split">
                      Net ({commercialSplit.provider_share_pct}%): {formatInr(homeSplit.net)} · Fee (
                      {commercialSplit.platform_fee_pct}%): {formatInr(homeSplit.fee)}
                    </span>
                  </div>
                </div>

                {/* Scope Catalog Rows */}
                {scopeList.length === 0 ? (
                  <div className="cm-physio-empty">
                    <p className="cm-physio-empty__title">No services configured</p>
                    <p className="cm-physio-empty__body">
                      Add a custom procedure or retry loading your server catalog above.
                    </p>
                  </div>
                ) : (
                  <div className="cm-physio-queue-list">
                    {scopeList.map((item, idx) => {
                      const active = scopeEnabledOf(item);
                      const price = scopePriceOf(item);
                      const split = computeSplit(price, commercialSplit);
                      return (
                        <div
                          key={item.id}
                          className={`cm-physio-scope-row ${active ? "cm-physio-scope-row--active" : ""}`}
                        >
                          <div className="cm-physio-scope-row__info">
                            <input
                              type="checkbox"
                              aria-label={`Toggle ${item.service_name}`}
                              checked={active}
                              onChange={() => handleToggleScopeItem(idx)}
                            />
                            <div>
                              <div className="cm-physio-scope-row__name">{item.service_name}</div>
                              <div className="cm-physio-scope-row__meta">
                                {item.category && <Pill tone="active">{item.category}</Pill>}
                                {item.modality && (
                                  <span>{item.modality.replace(/_/g, " ").toUpperCase()}</span>
                                )}
                                {item.benchmark_price != null && (
                                  <span>Benchmark: {formatInr(item.benchmark_price)}</span>
                                )}
                              </div>
                            </div>
                          </div>

                          <div className="cm-physio-scope-row__price">
                            <input
                              type="number"
                              min={0}
                              aria-label={`Price for ${item.service_name}`}
                              disabled={!active}
                              className="cm-input cm-physio-price-input"
                              value={price}
                              onChange={(e) => handleScopePriceChange(idx, Number(e.target.value) || 0)}
                            />
                            <div className="cm-physio-split-col">
                              <div>
                                {commercialSplit.platform_fee_pct}% Fee: {formatInr(split.fee)}
                              </div>
                              <div className="cm-physio-split-net">
                                {commercialSplit.provider_share_pct}% Net: {formatInr(split.net)}
                              </div>
                            </div>
                            <Button
                              variant="ghost"
                              size="sm"
                              aria-label={`Remove ${item.service_name}`}
                              onClick={() => handleRemoveScopeItem(idx)}
                            >
                              <Icon as={Trash2} size={14} />
                            </Button>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}
              </>
            )}
          </div>
        </section>

        {/* ─── TAB 6: EARNINGS & WALLET ─── */}
        <section className={activeTab === "wallet" ? "" : "tab-panel-hidden"} aria-label="Earnings and Wallet">
          <div className="cm-clinical-section cm-physio-panel-pad">
            <div className="cm-physio-panel-head">
              <div>
                <h3 className="cm-physio-panel-title">
                  <Icon as={Wallet} size={20} /> Earnings Ledger &amp; Wallet
                </h3>
                <p className="cm-physio-panel-sub">
                  Real-time ledger settlements ({commercialSplit.provider_share_pct}% provider share /{" "}
                  {commercialSplit.platform_fee_pct}% platform fee).
                </p>
              </div>
              <div className="cm-physio-actions-bar">
                <Button variant="ghost" size="sm" onClick={loadWallet} loading={walletLoading}>
                  <Icon as={RefreshCw} size={14} /> Refresh
                </Button>
                <Button
                  variant="secondary"
                  size="sm"
                  disabled={txns.length === 0}
                  onClick={handleExportWalletCsv}
                >
                  <Icon as={Download} size={14} /> Export CSV
                </Button>
              </div>
            </div>

            {walletError && (
              <Banner tone="urgent">
                {walletError}{" "}
                <button type="button" className="cm-physio-inline-btn" onClick={loadWallet}>
                  Retry
                </button>
              </Banner>
            )}

            {walletOnHold && (
              <Banner tone="urgent">
                Payouts are currently on hold{wallet?.hold_reason ? `: ${wallet.hold_reason}` : "."} Earnings continue
                to accrue on the ledger.
              </Banner>
            )}

            {walletLoading ? (
              <SkeletonRows rows={3} />
            ) : (
              <>
                <div className="cm-physio-wallet-kpi">
                  <div className="cm-physio-stat-mini">
                    <div className="cm-physio-stat-mini__label">Current Balance</div>
                    <div className="cm-physio-stat-mini__val">{formatInr(walletBalance)}</div>
                  </div>
                  <div className="cm-physio-stat-mini">
                    <div className="cm-physio-stat-mini__label">Lifetime Earned</div>
                    <div className="cm-physio-stat-mini__val">{formatInr(walletEarned)}</div>
                  </div>
                  <div className="cm-physio-stat-mini">
                    <div className="cm-physio-stat-mini__label">Lifetime Paid</div>
                    <div className="cm-physio-stat-mini__val">{formatInr(walletPaid)}</div>
                  </div>
                  <div className="cm-physio-stat-mini">
                    <div className="cm-physio-stat-mini__label">Pending Settlement</div>
                    <div className="cm-physio-stat-mini__val">{formatInr(walletPending)}</div>
                  </div>
                  <div className="cm-physio-stat-mini">
                    <div className="cm-physio-stat-mini__label">Cash-on-Visit Commission</div>
                    {receivablesError ? (
                      <>
                        <div className="cm-physio-stat-mini__val">Unavailable</div>
                        <div className="cm-physio-patient-meta">{receivablesError}</div>
                      </>
                    ) : receivablesPendingTotal !== null ? (
                      <>
                        <div className="cm-physio-stat-mini__val">{formatInr(receivablesPendingTotal)}</div>
                        <div className="cm-physio-patient-meta">
                          {receivablesPendingCount} pending receivable(s) · {cashOnVisitSummary.count} completed cash session(s)
                        </div>
                      </>
                    ) : (
                      <>
                        <div className="cm-physio-stat-mini__val">{formatInr(cashOnVisitSummary.commission)}</div>
                        <div className="cm-physio-patient-meta">
                          {cashOnVisitSummary.count} completed cash session(s) ({formatInr(cashOnVisitSummary.gross)} gross)
                        </div>
                      </>
                    )}
                  </div>
                </div>

                <h4 className="cm-physio-panel-title">
                  Service Payout Ledger ({servicePayoutTxns.length} payout entries · {txns.length} total)
                </h4>
                {txns.length === 0 ? (
                  <div className="cm-physio-empty">
                    <p className="cm-physio-empty__title">No wallet transactions yet</p>
                    <p className="cm-physio-empty__body">
                      Completed online, walk-in &amp; doorstep sessions automatically record ledger entries here.
                    </p>
                  </div>
                ) : (
                  <div className="cm-table-responsive">
                    <table className="cm-physio-table">
                      <thead>
                        <tr>
                          <th>Date</th>
                          <th>Type</th>
                          <th>Reason</th>
                          <th>Amount</th>
                          <th>Booking</th>
                          <th>Notes</th>
                        </tr>
                      </thead>
                      <tbody>
                        {txns.map((t) => {
                          const isCredit = String(t.direction || "").toLowerCase() === "credit";
                          return (
                            <tr key={t.id}>
                              <td>{t.created_at ? new Date(t.created_at).toLocaleString("en-IN") : "—"}</td>
                              <td>{isCredit ? "Credit" : "Debit"}</td>
                              <td>{(t.reason || "—").replace(/_/g, " ")}</td>
                              <td
                                className={
                                  isCredit ? "cm-physio-wallet-tx-credit" : "cm-physio-wallet-tx-debit"
                                }
                              >
                                {isCredit ? "+" : "-"}
                                {formatInr(Math.abs(Number(t.amount || 0)))}
                              </td>
                              <td>{t.booking_id ? t.booking_id.slice(0, 8) : "—"}</td>
                              <td>{t.notes || "—"}</td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                )}
              </>
            )}
          </div>
        </section>

        {/* ─── TAB 7: PRACTITIONER PROFILE & VERIFICATION ─── */}
        <section
          className={activeTab === "profile" ? "" : "tab-panel-hidden"}
          aria-label="Practitioner Profile and Verification"
        >
          <PhysioVerificationCards
            onStatusChanged={(nextStatus) =>
              setProfile((prev) => (prev ? { ...prev, verification_status: nextStatus } : prev))
            }
          />
          <div className="cm-physio-card-gap">
            <DashboardProfile
              profile={profile}
              role="physiotherapist"
              onProfileUpdated={(updated) => setProfile((prev) => ({ ...(prev || {}), ...updated }))}
            />
          </div>
        </section>
      </div>

      {/* ─── Add Custom Procedure Modal ─── */}
      <Modal
        open={showAddCustomModal}
        onClose={() => setShowAddCustomModal(false)}
        title="Add Custom Rehabilitation Procedure"
        footer={
          <>
            <Button variant="ghost" onClick={() => setShowAddCustomModal(false)}>
              Cancel
            </Button>
            <Button type="submit" form="add-custom-physio-form" variant="primary">
              Add Procedure
            </Button>
          </>
        }
      >
        <form id="add-custom-physio-form" onSubmit={handleAddCustomService} className="cm-physio-form-stack">
          <Field label="Procedure / Service Name" id="custom-svc-name">
            <TextInput
              value={customServiceName}
              onChange={(e) => setCustomServiceName(e.target.value)}
              placeholder="e.g. Dry Needling & Myofascial Release"
              required
            />
          </Field>
          <div className="cm-physio-form-grid-2">
            <Field label="Clinical Category" id="custom-svc-cat">
              <select
                id="custom-svc-cat"
                className="cm-input cm-input--select"
                value={customCategory}
                onChange={(e) => setCustomCategory(e.target.value)}
              >
                <option value="Musculoskeletal">Musculoskeletal</option>
                <option value="Orthopedic">Orthopedic</option>
                <option value="Neurological">Neurological</option>
                <option value="Cardiopulmonary">Cardiopulmonary</option>
                <option value="Geriatric">Geriatric Care</option>
                <option value="Sports">Sports Rehab</option>
              </select>
            </Field>
            <Field label="Modality" id="custom-svc-mod">
              <select
                id="custom-svc-mod"
                className="cm-input cm-input--select"
                value={customModality}
                onChange={(e) => setCustomModality(e.target.value)}
              >
                <option value="home_visit">Doorstep Home Visit</option>
                <option value="online">Tele-Rehab Video</option>
                <option value="in_person">Walk-In Clinic</option>
              </select>
            </Field>
          </div>
          <Field
            label="Tariff (INR)"
            id="custom-svc-fee"
            hint={`Provider net (${commercialSplit.provider_share_pct}%): ${formatInr(computeSplit(Number(customFee) || 0, commercialSplit).net)}`}
          >
            <TextInput
              type="number"
              min={0}
              value={customFee}
              onChange={(e) => setCustomFee(e.target.value)}
              required
            />
          </Field>
        </form>
      </Modal>

      {/* ─── Reschedule Modal ─── */}
      <Modal
        open={Boolean(rescheduleTarget)}
        onClose={() => setRescheduleTarget(null)}
        title={`Reschedule ${rescheduleTarget?.patient_name || "Session"}`}
        footer={
          <>
            <Button variant="ghost" onClick={() => setRescheduleTarget(null)}>
              Cancel
            </Button>
            <Button type="submit" form="reschedule-physio-form" variant="primary" loading={rescheduleBusy}>
              Confirm Reschedule
            </Button>
          </>
        }
      >
        <form id="reschedule-physio-form" onSubmit={submitReschedule} className="cm-physio-form-stack">
          <div className="cm-physio-form-grid-2">
            <Field label="New Date (IST)" id="resched-date">
              <TextInput
                type="date"
                min={istDateOffset(0)}
                value={rescheduleDate}
                onChange={(e) => setRescheduleDate(e.target.value)}
                required
              />
            </Field>
            <Field label="New Time (HH:MM)" id="resched-time">
              <TextInput
                type="time"
                value={rescheduleTime}
                onChange={(e) => setRescheduleTime(e.target.value)}
                required
              />
            </Field>
          </div>
          <Field label="Reason (optional)" id="resched-reason">
            <TextArea
              rows={2}
              value={rescheduleReason}
              onChange={(e) => setRescheduleReason(e.target.value)}
              placeholder="Reason communicated to the patient…"
            />
          </Field>
        </form>
      </Modal>

      {/* ─── Cancel Modal ─── */}
      <Modal
        open={Boolean(cancelTarget)}
        onClose={() => setCancelTarget(null)}
        title={`Cancel ${cancelTarget?.patient_name || "Session"}`}
        footer={
          <>
            <Button variant="ghost" onClick={() => setCancelTarget(null)}>
              Keep Session
            </Button>
            <Button type="submit" form="cancel-physio-form" variant="danger" loading={cancelBusy}>
              Confirm Cancel
            </Button>
          </>
        }
      >
        <form id="cancel-physio-form" onSubmit={submitCancel} className="cm-physio-form-stack">
          <Field label="Cancellation reason" id="cancel-reason">
            <TextArea
              rows={2}
              value={cancelReason}
              onChange={(e) => setCancelReason(e.target.value)}
              placeholder="Provide a brief reason for the patient…"
            />
          </Field>
          {cancelTarget?.series_id && (
            <label className="cm-physio-check-row">
              <input
                type="checkbox"
                checked={cancelSeries}
                onChange={(e) => setCancelSeries(e.target.checked)}
              />
              Cancel all remaining sessions in this package series
            </label>
          )}
        </form>
      </Modal>

      {/* ─── Confirm No-Show Modal ─── */}
      <Modal
        open={Boolean(noShowTarget)}
        onClose={() => setNoShowTarget(null)}
        title={`Mark ${noShowTarget?.patient_name || "Patient"} as No-Show`}
        footer={
          <>
            <Button variant="ghost" onClick={() => setNoShowTarget(null)}>
              Keep Active
            </Button>
            <Button variant="danger" loading={noShowBusy} onClick={confirmMarkNoShow}>
              Confirm No-Show
            </Button>
          </>
        }
      >
        <p className="cm-physio-empty__body">
          This marks the session for <strong>{noShowTarget?.patient_name || "this patient"}</strong> as a No-Show
          and frees the appointment status. Continue?
        </p>
      </Modal>
    </DashboardShell>
  );
}
