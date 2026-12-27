'use client';

/**
 * Dedicated Physiotherapy Tele-Rehab Consultation Room
 * Route: /dashboard/physiotherapist/consult/[id]
 *
 * Strictly scoped to `physiotherapist` (or `admin`). Does NOT share NMC drug
 * prescribing with Doctor consultations. All assessments, exercise protocols,
 * email dispatches, and session completions persist via Phase 4 /api/physio/* APIs.
 * Zero pre-filled clinical diagnoses or exercises are ever saved without clinician action.
 */

import { use, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useRouter } from 'next/navigation';
import {
  Activity,
  AlertTriangle,
  ArrowLeft,
  CheckCircle2,
  ClipboardList,
  ExternalLink,
  FileText,
  Mail,
  Mic,
  Paperclip,
  PhoneOff,
  Plus,
  Printer,
  RefreshCw,
  ShieldCheck,
  Trash2,
  Video,
  Wifi,
  X,
} from 'lucide-react';
import { toast } from 'sonner';
import {
  physioAPI,
  telemedAPI,
  type PhysioAssessmentRecord,
  type PhysioAssessmentType,
  type PhysioExerciseItem,
  type PhysioExercisePlanRecord,
  type PhysioPatientProgressResponse,
  type PhysioRecoveryPoint,
  type PhysioSide,
} from '@/lib/api';
import RehabProtocolView from '@/app/(app)/consultation/components/RehabProtocolView';

const API_BASE = process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8000';

interface ReadinessCheck {
  level: 'pending' | 'ok' | 'warn' | 'fail';
  detail: string;
}

interface PatientSummary {
  id: string;
  name: string;
  email: string;
  mobile: string;
  age: number | null;
  gender: string;
}

interface ProviderMeta {
  name: string;
  qualification: string;
  physio_license_number: string;
  specializations: string[];
  clinic_center_name: string;
}

interface IntakeAttachment {
  id: string;
  category?: string;
  title?: string;
  notes?: string;
  mime_type?: string;
  signed_url?: string;
}

interface IntakeInfo {
  symptoms?: string;
  duration?: string;
  pain_score?: number;
  active_medications?: string;
  allergies?: string;
  vitals?: Record<string, string>;
}

const MODALITIES = [
  'TENS',
  'IFT',
  'Ultrasound',
  'Manual Therapy',
  'Dry Needling',
  'Kinesio Taping',
  'Cryotherapy',
  'Heat Therapy',
  'Traction',
  'Myofascial Release',
  'NMES',
  'Therapeutic Exercise',
] as const;

const MMT_GRADES = ['', '0/5', '1/5', '2/5', '3/5', '4-/5', '4/5', '4+/5', '5/5'] as const;

const JOINT_PRESETS: Record<string, Array<Omit<PhysioExerciseItem, 'instructions' | 'precaution'> & { instructions: string }>> = {
  Knee: [
    { name: 'Isometric Quad Sets', sets: 3, reps: 10, hold_seconds: 5, frequency_per_day: 2, duration_weeks: 2, instructions: 'Tighten thigh with knee flat against rolled towel.' },
    { name: 'Straight Leg Raise', sets: 3, reps: 10, hold_seconds: 2, frequency_per_day: 2, duration_weeks: 2, instructions: 'Lift locked knee to height of bent opposite knee.' },
    { name: 'Heel Slides', sets: 3, reps: 12, hold_seconds: 3, frequency_per_day: 2, duration_weeks: 2, instructions: 'Slide heel slowly toward glutes within pain-free range.' },
  ],
  Shoulder: [
    { name: 'Codman Pendulum Swings', sets: 2, reps: 15, hold_seconds: 0, frequency_per_day: 2, duration_weeks: 2, instructions: 'Lean forward and let arm swing gently in small circles.' },
    { name: 'Wall Finger Ladder Crawl', sets: 3, reps: 8, hold_seconds: 5, frequency_per_day: 2, duration_weeks: 3, instructions: 'Walk fingers up wall to comfortable stretch height.' },
    { name: 'Scapular Retractions', sets: 3, reps: 12, hold_seconds: 5, frequency_per_day: 2, duration_weeks: 2, instructions: 'Squeeze shoulder blades gently back and down.' },
  ],
  'Lumbar Spine': [
    { name: 'Pelvic Tilts (Supine)', sets: 3, reps: 10, hold_seconds: 5, frequency_per_day: 2, duration_weeks: 2, instructions: 'Flatten lower back gently toward mat without holding breath.' },
    { name: 'Cat-Camel Mobility', sets: 2, reps: 10, hold_seconds: 2, frequency_per_day: 2, duration_weeks: 2, instructions: 'Slow alternating flexion and extension in quadruped.' },
    { name: 'Glute Bridges', sets: 3, reps: 10, hold_seconds: 3, frequency_per_day: 1, duration_weeks: 3, instructions: 'Lift hips keeping neutral spine and engaging glutes.' },
  ],
  'Cervical Spine': [
    { name: 'Suboccipital Chin Tucks', sets: 3, reps: 10, hold_seconds: 5, frequency_per_day: 3, duration_weeks: 2, instructions: 'Draw chin straight back gently while looking forward.' },
    { name: 'Upper Trapezius Stretch', sets: 3, reps: 3, hold_seconds: 20, frequency_per_day: 2, duration_weeks: 2, instructions: 'Gentle ear-to-shoulder tilt without shrugging.' },
  ],
  Hip: [
    { name: 'Side-Lying Clamshells', sets: 3, reps: 12, hold_seconds: 2, frequency_per_day: 1, duration_weeks: 3, instructions: 'Keep pelvis stacked and lift top knee smoothly.' },
    { name: 'Figure-4 Piriformis Stretch', sets: 3, reps: 3, hold_seconds: 25, frequency_per_day: 2, duration_weeks: 2, instructions: 'Pull opposite thigh gently toward chest in supine.' },
  ],
  Ankle: [
    { name: 'Ankle Alphabet Mobility', sets: 2, reps: 1, hold_seconds: 0, frequency_per_day: 3, duration_weeks: 2, instructions: 'Trace A–Z slowly in the air with big toe.' },
    { name: 'Towel Calf Stretch', sets: 3, reps: 3, hold_seconds: 25, frequency_per_day: 2, duration_weeks: 2, instructions: 'Keep knee straight and draw forefoot gently toward shin.' },
  ],
};

function RecoveryTrendChart({ points }: { points: PhysioRecoveryPoint[] }) {
  const vasPoints = points.filter((p) => p.vas_pain_score != null);
  const romPoints = points.filter((p) => p.rom_measured_deg != null);

  if (vasPoints.length === 0 && romPoints.length === 0) {
    return (
      <div className="cm-tr-trend-row">
        <span>No prior ROM or VAS recovery measurements recorded for this patient yet.</span>
      </div>
    );
  }

  const width = 320;
  const height = 96;
  const padX = 16;
  const padY = 12;

  const buildPolyline = (values: number[], maxVal: number): string => {
    if (values.length === 1) {
      const y = height - padY - (values[0] / maxVal) * (height - padY * 2);
      return `${padX},${y} ${width - padX},${y}`;
    }
    return values
      .map((val, idx) => {
        const x = padX + (idx / Math.max(1, values.length - 1)) * (width - padX * 2);
        const clamped = Math.max(0, Math.min(maxVal, val));
        const y = height - padY - (clamped / maxVal) * (height - padY * 2);
        return `${x.toFixed(1)},${y.toFixed(1)}`;
      })
      .join(' ');
  };

  const maxRom = Math.max(180, ...romPoints.map((p) => Number(p.rom_measured_deg) || 0));

  return (
    <div className="cm-pt-grid-2">
      {vasPoints.length > 0 && (
        <div className="cm-tr-trend-row">
          <strong>VAS Pain Score Trend (0–10)</strong>
          <svg
            className="cm-tr-svg"
            viewBox={`0 0 ${width} ${height}`}
            role="img"
            aria-label="VAS pain score recovery trend"
          >
            <line x1={padX} y1={height - padY} x2={width - padX} y2={height - padY} stroke="var(--cm-line-strong)" strokeWidth="1" />
            <polyline
              fill="none"
              stroke="var(--cm-urgent)"
              strokeWidth="2.5"
              points={buildPolyline(vasPoints.map((p) => Number(p.vas_pain_score)), 10)}
            />
          </svg>
          <span>
            Latest: {vasPoints[vasPoints.length - 1].vas_pain_score}/10 ({vasPoints.length} reading{vasPoints.length > 1 ? 's' : ''})
          </span>
        </div>
      )}
      {romPoints.length > 0 && (
        <div className="cm-tr-trend-row">
          <strong>Range of Motion (ROM°) Trend</strong>
          <svg
            className="cm-tr-svg"
            viewBox={`0 0 ${width} ${height}`}
            role="img"
            aria-label="Range of motion recovery trend"
          >
            <line x1={padX} y1={height - padY} x2={width - padX} y2={height - padY} stroke="var(--cm-line-strong)" strokeWidth="1" />
            <polyline
              fill="none"
              stroke="var(--cm-active)"
              strokeWidth="2.5"
              points={buildPolyline(romPoints.map((p) => Number(p.rom_measured_deg)), maxRom)}
            />
          </svg>
          <span>
            Latest: {romPoints[romPoints.length - 1].rom_measured_deg}° ({romPoints.length} reading{romPoints.length > 1 ? 's' : ''})
          </span>
        </div>
      )}
    </div>
  );
}

export default function PhysiotherapistConsultRoom({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = use(params);
  const router = useRouter();

  // Auth & Role Guard
  const [authorized, setAuthorized] = useState<boolean | null>(null);
  const [callerUid, setCallerUid] = useState<string>('');
  const [providerMeta, setProviderMeta] = useState<ProviderMeta>({
    name: 'Physiotherapist',
    qualification: '',
    physio_license_number: '',
    specializations: [],
    clinic_center_name: '',
  });

  // Room & Context State
  const [loadingCtx, setLoadingCtx] = useState(true);
  const [ctxError, setCtxError] = useState('');
  const [bookingId, setBookingId] = useState<string | null>(null);
  const [consultationId, setConsultationId] = useState<string>('');
  const [videoUrl, setVideoUrl] = useState<string>('');
  const [meetingToken, setMeetingToken] = useState<string | null>(null);
  const [slotDisplayIst, setSlotDisplayIst] = useState<string>('');
  const [callActive, setCallActive] = useState(false);
  const [roomError, setRoomError] = useState('');
  const [startingCall, setStartingCall] = useState(false);

  // Patient Context & Progress
  const [patient, setPatient] = useState<PatientSummary>({
    id: '',
    name: 'Patient',
    email: '',
    mobile: '',
    age: null,
    gender: '',
  });
  const [intake, setIntake] = useState<IntakeInfo | null>(null);
  const [attachments, setAttachments] = useState<IntakeAttachment[]>([]);
  const [previewDoc, setPreviewDoc] = useState<IntakeAttachment | null>(null);
  const [progress, setProgress] = useState<PhysioPatientProgressResponse | null>(null);
  const [progressLoading, setProgressLoading] = useState(false);

  // Readiness Checks
  const [mediaCheck, setMediaCheck] = useState<ReadinessCheck>({ level: 'pending', detail: 'Checking camera and microphone…' });
  const [networkCheck, setNetworkCheck] = useState<ReadinessCheck>({ level: 'pending', detail: 'Checking server connectivity…' });

  // Active Right-Hand Tab
  const [activeTab, setActiveTab] = useState<'intake' | 'assessment' | 'protocol'>('intake');

  // Assessment Form State (intentionally BLANK — zero fake pre-filled diagnoses!)
  const [savedAssessment, setSavedAssessment] = useState<PhysioAssessmentRecord | null>(null);
  const [chiefComplaint, setChiefComplaint] = useState('');
  const [affectedRegion, setAffectedRegion] = useState('');
  const [side, setSide] = useState<PhysioSide>('unspecified');
  const [assessmentType, setAssessmentType] = useState<PhysioAssessmentType>('tele_rehab');
  const [romMotion, setRomMotion] = useState('');
  const [romMeasured, setRomMeasured] = useState<string>('');
  const [romNormal, setRomNormal] = useState<string>('');
  const [vasScore, setVasScore] = useState<string>('');
  const [mmtGrade, setMmtGrade] = useState<string>('');
  const [redFlagsScreened, setRedFlagsScreened] = useState(false);
  const [redFlagsNotes, setRedFlagsNotes] = useState('');
  const [modalitiesUsed, setModalitiesUsed] = useState<string[]>([]);
  const [functionalNotes, setFunctionalNotes] = useState('');
  const [precautions, setPrecautions] = useState('');
  const [savingAssessment, setSavingAssessment] = useState(false);

  // Exercise Protocol Builder State (intentionally EMPTY — clinician explicitly adds items!)
  const [savedPlan, setSavedPlan] = useState<PhysioExercisePlanRecord | null>(null);
  const [planTitle, setPlanTitle] = useState('');
  const [exercises, setExercises] = useState<PhysioExerciseItem[]>([]);
  const [homeCareText, setHomeCareText] = useState('');
  const [followupDays, setFollowupDays] = useState<string>('');
  const [nextGoal, setNextGoal] = useState('');
  const [savingPlan, setSavingPlan] = useState(false);
  const [emailingPlan, setEmailingPlan] = useState(false);
  const [showPrintModal, setShowPrintModal] = useState(false);

  // Completion State
  const [preVasComplete, setPreVasComplete] = useState('');
  const [postVasComplete, setPostVasComplete] = useState('');
  const [romDegComplete, setRomDegComplete] = useState('');
  const [sessionNotesComplete, setSessionNotesComplete] = useState('');
  const [adherenceNote, setAdherenceNote] = useState('');
  const [completing, setCompleting] = useState(false);
  const [completedSummary, setCompletedSummary] = useState<string>('');

  const seenAttachmentIdsRef = useRef<Set<string>>(new Set());

  // ── 1. Auth & Role Guard ─────────────────────────────────────────────────
  useEffect(() => {
    const token = typeof window !== 'undefined' ? localStorage.getItem('token') : null;
    if (!token) {
      router.replace(`/auth/login?redirect=${encodeURIComponent(`/dashboard/physiotherapist/consult/${id}`)}`);
      return;
    }

    fetch(`${API_BASE}/api/auth/me`, {
      headers: { Authorization: `Bearer ${token}` },
    })
      .then((r) => r.json())
      .then((d: { success?: boolean; data?: Record<string, unknown> }) => {
        if (!d?.success || !d.data) {
          setAuthorized(false);
          router.replace('/');
          return;
        }
        const role = String(d.data.role || '').toLowerCase();
        if (role !== 'physiotherapist' && role !== 'admin') {
          setAuthorized(false);
          toast.error('Access restricted to physiotherapists.');
          router.replace('/');
          return;
        }
        setAuthorized(true);
        setCallerUid(String(d.data.id || ''));
        setProviderMeta({
          name: String(d.data.full_name || 'Physiotherapist'),
          qualification: String(d.data.qualification || ''),
          physio_license_number: String(d.data.physio_license_number || ''),
          specializations: Array.isArray(d.data.specializations)
            ? d.data.specializations.map(String)
            : [],
          clinic_center_name: String(d.data.clinic_center_name || ''),
        });
      })
      .catch(() => {
        setAuthorized(false);
        router.replace('/auth/login');
      });
  }, [id, router]);

  // ── 2. Readiness Checks ──────────────────────────────────────────────────
  const checkMedia = useCallback(async () => {
    if (typeof navigator === 'undefined' || !navigator.mediaDevices?.enumerateDevices) {
      setMediaCheck({ level: 'fail', detail: 'Browser does not expose camera/microphone devices here.' });
      return;
    }
    try {
      const devices = await navigator.mediaDevices.enumerateDevices();
      const hasCam = devices.some((d) => d.kind === 'videoinput');
      const hasMic = devices.some((d) => d.kind === 'audioinput');
      if (!hasCam || !hasMic) {
        setMediaCheck({ level: 'warn', detail: 'Missing camera or microphone hardware.' });
        return;
      }
      setMediaCheck({ level: 'ok', detail: 'Camera and microphone detected.' });
    } catch {
      setMediaCheck({ level: 'warn', detail: 'Could not read media devices.' });
    }
  }, []);

  const testMediaPermission = useCallback(async () => {
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ video: true, audio: true });
      stream.getTracks().forEach((t) => t.stop());
      setMediaCheck({ level: 'ok', detail: 'Camera and microphone permission granted.' });
    } catch {
      setMediaCheck({ level: 'fail', detail: 'Permission denied. Allow camera & mic in browser settings.' });
    }
  }, []);

  const checkNetwork = useCallback(async () => {
    if (typeof navigator !== 'undefined' && !navigator.onLine) {
      setNetworkCheck({ level: 'fail', detail: 'Offline.' });
      return;
    }
    try {
      const t0 = performance.now();
      const res = await fetch(`${API_BASE}/api/health`, { cache: 'no-store' });
      const ms = Math.round(performance.now() - t0);
      if (!res.ok) setNetworkCheck({ level: 'warn', detail: `Server returned HTTP ${res.status}.` });
      else if (ms < 500) setNetworkCheck({ level: 'ok', detail: `${ms} ms round-trip.` });
      else setNetworkCheck({ level: 'warn', detail: `${ms} ms latency — video may lag.` });
    } catch {
      setNetworkCheck({ level: 'fail', detail: 'Cannot reach CallMedex backend.' });
    }
  }, []);

  useEffect(() => {
    checkMedia();
    checkNetwork();
  }, [checkMedia, checkNetwork]);

  // Hydrate assessment & exercise plan forms ONLY when real persisted records already exist
  const hydrateExistingAssessment = useCallback((a: PhysioAssessmentRecord) => {
    setSavedAssessment(a);
    setChiefComplaint(a.chief_complaint || '');
    setAffectedRegion(a.affected_region || '');
    setSide(a.side || 'unspecified');
    setAssessmentType(a.assessment_type || 'tele_rehab');
    setRomMotion(a.rom_motion || '');
    setRomMeasured(a.rom_measured_deg != null ? String(a.rom_measured_deg) : '');
    setRomNormal(a.rom_normal_deg != null ? String(a.rom_normal_deg) : '');
    setVasScore(a.vas_pain_score != null ? String(a.vas_pain_score) : '');
    setMmtGrade(a.mmt_grade || '');
    setRedFlagsScreened(Boolean(a.red_flags_screened));
    setRedFlagsNotes(a.red_flags_notes || '');
    setModalitiesUsed(Array.isArray(a.modalities_used) ? a.modalities_used : []);
    setFunctionalNotes(a.functional_notes || '');
    setPrecautions(a.precautions || '');
  }, []);

  const hydrateExistingPlan = useCallback((p: PhysioExercisePlanRecord) => {
    setSavedPlan(p);
    setPlanTitle(p.title || '');
    setExercises(Array.isArray(p.exercises) ? p.exercises : []);
    setHomeCareText(Array.isArray(p.home_care_advice) ? p.home_care_advice.join('\n') : '');
    setFollowupDays(p.followup_in_days != null ? String(p.followup_in_days) : '');
    setNextGoal(p.next_session_goal || '');
  }, []);

  const loadPatientProgress = useCallback(async (patientId: string) => {
    if (!patientId) return;
    setProgressLoading(true);
    try {
      const res = await physioAPI.getPatientProgress(patientId);
      if (res.success) setProgress(res);
    } catch {
      setProgress(null);
    } finally {
      setProgressLoading(false);
    }
  }, []);

  // ── 3. Load Booking Context → Room Fallback → Patient Context Fallback ───
  const loadContext = useCallback(async () => {
    if (!authorized) return;
    setLoadingCtx(true);
    setCtxError('');
    try {
      // Primary: booking context
      const ctx = await telemedAPI.getBookingContext(id).catch(() => null);
      if (ctx?.success && ctx.booking) {
        setBookingId(String(ctx.booking.id || id));
        const p = ctx.patient || {};
        const pid = String(p.id || '');
        setPatient({
          id: pid,
          name: String(p.name || 'Patient'),
          email: String(p.email || ''),
          mobile: String(p.mobile || ''),
          age: typeof p.age === 'number' ? p.age : null,
          gender: String(p.gender || ''),
        });
        if (ctx.doctor) {
          setProviderMeta((prev) => ({
            name: String(ctx.doctor.name || prev.name),
            qualification: String(ctx.doctor.qualification || prev.qualification),
            physio_license_number: String(ctx.doctor.physio_license_number || ctx.physio_license_number || prev.physio_license_number),
            specializations: Array.isArray(ctx.doctor.specializations)
              ? ctx.doctor.specializations.map(String)
              : prev.specializations,
            clinic_center_name: String(ctx.doctor.clinic_center_name || prev.clinic_center_name),
          }));
        }
        if (ctx.timing?.slot_display_ist) setSlotDisplayIst(String(ctx.timing.slot_display_ist));
        if (ctx.intake) setIntake(ctx.intake);
        if (Array.isArray(ctx.attachments)) {
          setAttachments(ctx.attachments);
          ctx.attachments.forEach((a: IntakeAttachment) => {
            if (a.id) seenAttachmentIdsRef.current.add(a.id);
          });
        }
        if (ctx.payment_blocked) {
          setVideoUrl('');
          setMeetingToken(null);
          setCtxError(String(ctx.payment_block_reason || 'Payment must be verified before starting this video session.'));
        } else if (ctx.active_room) {
          setConsultationId(String(ctx.active_room.consultation_id || ''));
          setVideoUrl(String(ctx.active_room.video_url || ''));
          setMeetingToken(ctx.active_room.meeting_token || null);
        }
        if (ctx.physio_assessment) hydrateExistingAssessment(ctx.physio_assessment);
        if (ctx.physio_exercise_plan) hydrateExistingPlan(ctx.physio_exercise_plan);
        if (pid) await loadPatientProgress(pid);
        setLoadingCtx(false);
        return;
      }

      // Fallback 1: room details (consultation id)
      const room = await telemedAPI.getRoomDetails(id).catch(() => null);
      if (room?.success) {
        if (room.booking_id) setBookingId(String(room.booking_id));
        setConsultationId(String(room.consultation_id || id));
        setVideoUrl(String(room.video_url || ''));
        setMeetingToken(room.meeting_token || null);
        if (room.timing?.slot_display_ist) setSlotDisplayIst(String(room.timing.slot_display_ist));
        const pid = String(room.patient_id || '');
        setPatient({
          id: pid,
          name: String(room.patient_name || 'Patient'),
          email: String(room.patient_email || ''),
          mobile: String(room.patient_mobile || ''),
          age: typeof room.patient_age === 'number' ? room.patient_age : null,
          gender: String(room.patient_gender || ''),
        });
        if (room.intake) setIntake(room.intake);
        if (Array.isArray(room.attachments)) setAttachments(room.attachments);
        if (room.physio_assessment) hydrateExistingAssessment(room.physio_assessment);
        if (room.physio_exercise_plan) hydrateExistingPlan(room.physio_exercise_plan);
        if (pid) await loadPatientProgress(pid);
        setLoadingCtx(false);
        return;
      }

      // Fallback 2: direct patient context
      const pCtx = await telemedAPI.getPatientContext(id).catch(() => null);
      if (pCtx?.success && pCtx.patient) {
        const pid = String(pCtx.patient.id || id);
        setPatient({
          id: pid,
          name: String(pCtx.patient.name || 'Patient'),
          email: String(pCtx.patient.email || ''),
          mobile: String(pCtx.patient.mobile || ''),
          age: typeof pCtx.patient.age === 'number' ? pCtx.patient.age : null,
          gender: String(pCtx.patient.gender || ''),
        });
        if (Array.isArray(pCtx.attachments)) setAttachments(pCtx.attachments);
        if (pid) await loadPatientProgress(pid);
        setLoadingCtx(false);
        return;
      }

      setCtxError('Could not load consultation booking, room, or patient context.');
    } catch (err) {
      setCtxError(err instanceof Error ? err.message : 'Unable to load tele-rehab session.');
    } finally {
      setLoadingCtx(false);
    }
  }, [authorized, id, hydrateExistingAssessment, hydrateExistingPlan, loadPatientProgress]);

  useEffect(() => {
    loadContext();
  }, [loadContext]);

  // Poll live patient uploads while session is open
  useEffect(() => {
    if (!authorized || (!bookingId && !consultationId)) return;
    const timer = setInterval(() => {
      if (document.visibilityState === 'hidden') return;
      telemedAPI
        .getIntake(consultationId ? { consultationId } : { bookingId: bookingId || undefined })
        .then((res) => {
          if (res?.intake) setIntake(res.intake);
          if (Array.isArray(res?.attachments)) {
            const added = res.attachments.filter(
              (a: IntakeAttachment) => a.id && !seenAttachmentIdsRef.current.has(a.id)
            );
            if (added.length > 0) {
              added.forEach((a: IntakeAttachment) => {
                if (a.id) seenAttachmentIdsRef.current.add(a.id);
              });
              toast.info(`Patient uploaded ${added.length} new file(s).`);
            }
            setAttachments(res.attachments);
          }
        })
        .catch(() => {});
    }, 10000);
    return () => clearInterval(timer);
  }, [authorized, bookingId, consultationId]);

  // Memoized iframe URL so state edits NEVER reload the live Daily.co / Jitsi call
  const iframeSrc = useMemo(() => {
    if (!videoUrl) return '';
    if (videoUrl.includes('daily.co')) {
      return meetingToken ? `${videoUrl}?t=${encodeURIComponent(meetingToken)}` : '';
    }
    const cfg = [
      'config.prejoinConfig.enabled=false',
      'config.disableDeepLinking=true',
      `userInfo.displayName=${encodeURIComponent(providerMeta.name)}`,
    ].join('&');
    return `${videoUrl}#${cfg}`;
  }, [videoUrl, meetingToken, providerMeta.name]);

  const handleStartCall = async () => {
    setStartingCall(true);
    setRoomError('');
    try {
      let cId = consultationId;
      if (!cId || !videoUrl) {
        const res = await telemedAPI.startConsultation(
          callerUid || 'physio',
          true,
          bookingId || undefined,
          !bookingId ? patient.id || id : undefined
        );
        if (!res?.video_url) {
          throw new Error(res?.message || 'Video room could not be opened.');
        }
        cId = String(res.consultation_id || '');
        setConsultationId(cId);
        setVideoUrl(String(res.video_url));
        setMeetingToken(res.meeting_token || null);
      }
      if (cId) {
        await telemedAPI.joinRoom(cId).catch(() => null);
      }
      setCallActive(true);
    } catch (err) {
      setRoomError(err instanceof Error ? err.message : 'Unable to start video room.');
    } finally {
      setStartingCall(false);
    }
  };

  const handleLeaveRoom = async () => {
    setCallActive(false);
    if (consultationId) {
      await telemedAPI.endConsultation(consultationId).catch(() => null);
    }
  };

  // ── Assessment Save / Update ─────────────────────────────────────────────
  const handleToggleModality = (mod: string) => {
    setModalitiesUsed((prev) =>
      prev.includes(mod) ? prev.filter((m) => m !== mod) : [...prev, mod]
    );
  };

  const handleSaveAssessment = async () => {
    if (!patient.id) {
      toast.error('Patient ID is missing; cannot save assessment.');
      return;
    }
    if (!affectedRegion.trim()) {
      toast.error('Please enter the affected anatomical region before saving.');
      return;
    }
    setSavingAssessment(true);
    try {
      const payload = {
        chief_complaint: chiefComplaint.trim(),
        affected_region: affectedRegion.trim(),
        side,
        assessment_type: assessmentType,
        rom_motion: romMotion.trim(),
        rom_measured_deg: romMeasured !== '' ? Number(romMeasured) : null,
        rom_normal_deg: romNormal !== '' ? Number(romNormal) : null,
        vas_pain_score: vasScore !== '' ? Number(vasScore) : null,
        mmt_grade: mmtGrade,
        red_flags_screened: redFlagsScreened,
        red_flags_notes: redFlagsNotes.trim(),
        modalities_used: modalitiesUsed,
        functional_notes: functionalNotes.trim(),
        precautions: precautions.trim(),
      };

      if (savedAssessment?.id) {
        const res = await physioAPI.updateAssessment(savedAssessment.id, payload);
        setSavedAssessment(res.assessment);
        toast.success('Assessment updated.');
      } else {
        const res = await physioAPI.createAssessment({
          ...payload,
          patient_id: patient.id,
          booking_id: bookingId,
          consultation_id: consultationId || null,
        });
        setSavedAssessment(res.assessment);
        toast.success('Physiotherapy assessment saved.');
      }
      await loadPatientProgress(patient.id);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Failed to save assessment.');
    } finally {
      setSavingAssessment(false);
    }
  };

  // ── Exercise Protocol Builder ────────────────────────────────────────────
  const addPresetExercises = (joint: string) => {
    const items = JOINT_PRESETS[joint] || [];
    setExercises((prev) => [
      ...prev,
      ...items.filter((it) => !prev.some((p) => p.name.toLowerCase() === it.name.toLowerCase())),
    ]);
    if (!planTitle.trim()) {
      setPlanTitle(`${joint} Home Rehabilitation Protocol`);
    }
  };

  const addBlankExercise = () => {
    setExercises((prev) => [
      ...prev,
      { name: '', sets: null, reps: null, hold_seconds: null, frequency_per_day: null, duration_weeks: null, instructions: '', precaution: '' },
    ]);
  };

  const updateExercise = (idx: number, patch: Partial<PhysioExerciseItem>) => {
    setExercises((prev) => prev.map((ex, i) => (i === idx ? { ...ex, ...patch } : ex)));
  };

  const removeExercise = (idx: number) => {
    setExercises((prev) => prev.filter((_, i) => i !== idx));
  };

  const handleSaveAndEmailProtocol = async (sendEmail: boolean) => {
    if (!patient.id) {
      toast.error('Patient ID is missing; cannot save protocol.');
      return;
    }
    const cleanExercises = exercises.filter((ex) => ex.name.trim().length > 0);
    if (!planTitle.trim()) {
      toast.error('Please enter a protocol title.');
      return;
    }
    if (cleanExercises.length === 0) {
      toast.error('Add at least one exercise before saving the protocol.');
      return;
    }

    if (sendEmail) setEmailingPlan(true);
    else setSavingPlan(true);
    try {
      const homeCareAdvice = homeCareText
        .split('\n')
        .map((line) => line.trim())
        .filter(Boolean);

      if (savedPlan?.id && sendEmail) {
        const res = await physioAPI.sendExercisePlanEmail(savedPlan.id);
        if (res.email_sent) {
          setSavedPlan({ ...savedPlan, emailed_at: res.emailed_at, emailed_to: res.emailed_to });
          toast.success(`Rehab protocol emailed to ${res.emailed_to}.`);
        } else {
          toast.error('Protocol is saved, but email delivery could not be confirmed.');
        }
      } else {
        const res = await physioAPI.createExercisePlan({
          assessment_id: savedAssessment?.id || null,
          booking_id: bookingId,
          consultation_id: consultationId || null,
          patient_id: patient.id,
          title: planTitle.trim(),
          exercises: cleanExercises,
          home_care_advice: homeCareAdvice,
          followup_in_days: followupDays !== '' ? Number(followupDays) : null,
          next_session_goal: nextGoal.trim(),
          is_active: true,
          send_email: sendEmail,
        });
        setSavedPlan(res.exercise_plan);
        if (sendEmail) {
          if (res.email_result?.email_sent) {
            toast.success(`Protocol saved and emailed to ${res.email_result.emailed_to}.`);
          } else {
            toast.warning('Protocol saved to Patient Dashboard, but email delivery could not be confirmed.');
          }
        } else {
          toast.success('Exercise protocol saved.');
        }
      }
      await loadPatientProgress(patient.id);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Could not save exercise protocol.');
    } finally {
      setSavingPlan(false);
      setEmailingPlan(false);
    }
  };

  // ── Complete Session ─────────────────────────────────────────────────────
  const handleCompleteSession = async () => {
    if (!bookingId) {
      toast.error('No linked booking ID found for session completion.');
      return;
    }
    setCompleting(true);
    try {
      const res = await physioAPI.completeSession(bookingId, {
        pre_vas: preVasComplete !== '' ? Number(preVasComplete) : null,
        post_vas: postVasComplete !== '' ? Number(postVasComplete) : null,
        rom_deg: romDegComplete !== '' ? Number(romDegComplete) : null,
        session_notes: sessionNotesComplete.trim(),
        patient_adherence_note: adherenceNote.trim(),
        assessment_id: savedAssessment?.id || null,
      });
      if (res.payout.wallet_credited && res.payout.provider_share_amount != null) {
        setCompletedSummary(
          `Session marked completed. ₹${res.payout.provider_share_amount} credited to your wallet.`
        );
      } else {
        setCompletedSummary(
          `Session marked completed (payout mode: ${res.payout.mode.replace(/_/g, ' ')}).`
        );
      }
      toast.success('Tele-rehab session completed.');
      if (patient.id) await loadPatientProgress(patient.id);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Could not complete session.');
    } finally {
      setCompleting(false);
    }
  };

  if (authorized === null || loadingCtx) {
    return (
      <div className="cm-tr-page">
        <div className="cm-tr-layout">
          <div className="cm-tr-panel">Loading tele-rehabilitation studio…</div>
        </div>
      </div>
    );
  }

  return (
    <div className="cm-tr-page">
      {/* Header */}
      <header className="cm-tr-header">
        <div className="cm-tr-header__left">
          <button
            type="button"
            className="cm-btn cm-btn--secondary cm-btn--sm"
            onClick={() => router.push('/dashboard/physiotherapist')}
          >
            <ArrowLeft size={15} /> Exit to Dashboard
          </button>
          <div>
            <strong>{providerMeta.name}</strong>
            <div className="cm-pt-option__sub">
              {providerMeta.qualification || 'BPT / MPT'}
              {providerMeta.physio_license_number ? ` · Reg: ${providerMeta.physio_license_number}` : ''}
              {providerMeta.specializations.length > 0 ? ` · ${providerMeta.specializations.join(', ')}` : ''}
            </div>
          </div>
        </div>

        <div className="cm-pt-meta-row">
          <span className="cm-pill cm-pill--active">Tele-Rehab Workstation</span>
          {slotDisplayIst && <span className="cm-pill cm-pill--neutral">{slotDisplayIst}</span>}
          <span className="cm-pill cm-pill--done">
            <ShieldCheck size={12} /> Rehab Protocols Only (No Drug Rx)
          </span>
        </div>
      </header>

      {ctxError && (
        <div className="cm-tr-layout">
          <div className="cm-pt-banner cm-pt-banner--error" role="alert">
            <AlertTriangle size={18} />
            <span>{ctxError}</span>
          </div>
        </div>
      )}

      <div className="cm-tr-layout">
        {/* Left: Video Call & Readiness */}
        <section className="cm-tr-panel">
          <div className="cm-pt-actions-row">
            <div>
              <h1 className="cm-nb-card__title">{patient.name}</h1>
              <div className="cm-pt-option__sub">
                {[
                  patient.age != null ? `${patient.age} yrs` : '',
                  patient.gender,
                  patient.email,
                ]
                  .filter(Boolean)
                  .join(' · ') || 'Patient details'}
              </div>
            </div>
            {callActive && (
              <button
                type="button"
                className="cm-btn cm-btn--danger cm-btn--sm"
                onClick={handleLeaveRoom}
              >
                <PhoneOff size={15} /> Leave Room
              </button>
            )}
          </div>

          {!callActive ? (
            <>
              <div className="cm-tr-trend-row">
                <div className="cm-pt-meta-row">
                  <Mic size={14} /> <strong>Camera &amp; Mic:</strong> {mediaCheck.detail}
                </div>
                <div className="cm-pt-meta-row">
                  <Wifi size={14} /> <strong>Connection:</strong> {networkCheck.detail}
                </div>
              </div>

              <div className="cm-pt-actions-row">
                <button
                  type="button"
                  className="cm-btn cm-btn--secondary cm-btn--sm"
                  onClick={testMediaPermission}
                >
                  <Video size={14} /> Test Camera &amp; Mic
                </button>
                <button
                  type="button"
                  className="cm-btn cm-btn--secondary cm-btn--sm"
                  onClick={() => {
                    checkMedia();
                    checkNetwork();
                  }}
                >
                  <RefreshCw size={14} /> Re-check
                </button>
                <button
                  type="button"
                  className="cm-btn cm-btn--primary"
                  disabled={startingCall}
                  onClick={handleStartCall}
                >
                  <Video size={16} />{' '}
                  {startingCall ? 'Connecting…' : videoUrl ? 'Join Video Room' : 'Start Tele-Rehab Call'}
                </button>
              </div>
            </>
          ) : iframeSrc ? (
            <>
              <div className="cm-tr-video-frame">
                <iframe
                  src={iframeSrc}
                  allow="camera; microphone; display-capture; autoplay; clipboard-write; fullscreen"
                  allowFullScreen
                  title="Physiotherapy Tele-Rehab Video Room"
                />
              </div>
              <div className="cm-pt-actions-row">
                <span className="cm-pt-option__sub">
                  {videoUrl.includes('daily.co') ? 'Daily.co encrypted session' : 'WebRTC session'}
                </span>
                <a
                  href={iframeSrc}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="cm-btn cm-btn--secondary cm-btn--sm"
                >
                  <ExternalLink size={14} /> Open in New Tab
                </a>
              </div>
            </>
          ) : (
            <div className="cm-pt-banner cm-pt-banner--error">
              <AlertTriangle size={16} />
              <span>Private video room token could not be issued.</span>
              <button
                type="button"
                className="cm-btn cm-btn--secondary cm-btn--sm"
                disabled={startingCall}
                onClick={handleStartCall}
              >
                <RefreshCw size={14} /> {startingCall ? 'Retrying…' : 'Retry Video Token'}
              </button>
            </div>
          )}

          <div className="cm-pt-banner cm-pt-banner--warn" role="note">
            <AlertTriangle size={16} />
            <span>
              <strong>Red Flag / Emergency Escalation:</strong> Stop tele-rehab immediately if the patient reports
              chest pain, sudden severe weakness/numbness, saddle anesthesia, bowel/bladder loss, or acute fracture signs.
              Advise ER evaluation or call <strong>108</strong>.
            </span>
            <a href="tel:108" className="cm-btn cm-btn--danger cm-btn--sm">
              Call 108
            </a>
          </div>

          {roomError && (
            <div className="cm-pt-banner cm-pt-banner--error" role="alert">
              <AlertTriangle size={16} />
              <span>{roomError}</span>
            </div>
          )}

          {completedSummary && (
            <div className="cm-pt-banner cm-pt-banner--ok" role="status">
              <CheckCircle2 size={16} />
              <span>{completedSummary}</span>
            </div>
          )}
        </section>

        {/* Right: Rehab Studio Panel */}
        <section className="cm-tr-panel">
          <nav className="cm-tr-tabs" aria-label="Rehab studio sections">
            <button
              type="button"
              className={activeTab === 'intake' ? 'cm-tr-tab cm-tr-tab--active' : 'cm-tr-tab'}
              onClick={() => setActiveTab('intake')}
            >
              <Paperclip size={14} /> Intake &amp; History ({attachments.length})
            </button>
            <button
              type="button"
              className={activeTab === 'assessment' ? 'cm-tr-tab cm-tr-tab--active' : 'cm-tr-tab'}
              onClick={() => setActiveTab('assessment')}
            >
              <Activity size={14} /> Assessment
            </button>
            <button
              type="button"
              className={activeTab === 'protocol' ? 'cm-tr-tab cm-tr-tab--active' : 'cm-tr-tab'}
              onClick={() => setActiveTab('protocol')}
            >
              <ClipboardList size={14} /> Exercise Protocol ({exercises.length})
            </button>
          </nav>

          {/* TAB 1: INTAKE, REPORTS & PRIOR REHAB HISTORY */}
          {activeTab === 'intake' && (
            <>
              <div className="cm-rehab-section">
                <h2 className="cm-rehab-section__title">Pre-Call Patient Intake</h2>
                {intake && (intake.symptoms || intake.pain_score != null || intake.active_medications || intake.allergies) ? (
                  <div className="cm-tr-trend-row">
                    {intake.symptoms && (
                      <div>
                        <strong>Symptoms:</strong> {intake.symptoms}
                      </div>
                    )}
                    <div className="cm-pt-meta-row">
                      {intake.pain_score != null && <span>Pain Score: {intake.pain_score}/10</span>}
                      {intake.duration && <span>Duration: {intake.duration}</span>}
                    </div>
                    {intake.active_medications && (
                      <div>
                        <strong>Medications:</strong> {intake.active_medications}
                      </div>
                    )}
                    {intake.allergies && (
                      <div>
                        <strong>Allergies:</strong> {intake.allergies}
                      </div>
                    )}
                  </div>
                ) : (
                  <p className="cm-pt-option__sub">No pre-call intake submitted by the patient yet.</p>
                )}
              </div>

              <div className="cm-rehab-section">
                <h2 className="cm-rehab-section__title">Uploaded Scans, X-Rays &amp; Referrals</h2>
                {attachments.length === 0 ? (
                  <p className="cm-pt-option__sub">No reports or imaging uploaded yet.</p>
                ) : (
                  attachments.map((att) => {
                    const isImg = (att.mime_type || '').startsWith('image/');
                    return (
                      <div key={att.id} className="cm-tr-attach-row">
                        <div className="cm-pt-provider-main">
                          {isImg && att.signed_url ? (
                            <img
                              src={att.signed_url}
                              alt={att.title || 'Attachment'}
                              className="cm-tr-attach-thumb"
                            />
                          ) : (
                            <FileText size={20} />
                          )}
                          <div className="cm-pt-provider-info">
                            <strong>{att.title || 'Uploaded Document'}</strong>
                            <span className="cm-pt-option__sub">
                              {att.category || 'document'}
                              {att.notes ? ` · ${att.notes}` : ''}
                            </span>
                          </div>
                        </div>
                        {att.signed_url && (
                          <button
                            type="button"
                            className="cm-btn cm-btn--secondary cm-btn--sm"
                            onClick={() =>
                              isImg
                                ? setPreviewDoc(att)
                                : window.open(att.signed_url, '_blank', 'noopener,noreferrer')
                            }
                          >
                            View
                          </button>
                        )}
                      </div>
                    );
                  })
                )}
              </div>

              <div className="cm-rehab-section">
                <h2 className="cm-rehab-section__title">ROM &amp; VAS Recovery Trend</h2>
                {progressLoading ? (
                  <p className="cm-pt-option__sub">Loading prior assessments…</p>
                ) : (
                  <>
                    <RecoveryTrendChart points={progress?.recovery_curve || []} />
                    {(progress?.assessments || []).length > 0 && (
                      <div className="cm-pt-series-list">
                        {(progress?.assessments || []).slice(-6).reverse().map((a) => (
                          <div key={a.id} className="cm-pt-series-item">
                            <strong>
                              {a.affected_region} ({a.side})
                            </strong>
                            <div>
                              {a.vas_pain_score != null ? `VAS ${a.vas_pain_score}/10` : 'VAS —'}
                              {a.rom_measured_deg != null ? ` · ROM ${a.rom_measured_deg}°` : ''}
                            </div>
                            <div className="cm-pt-option__sub">{String(a.created_at || '').slice(0, 10)}</div>
                          </div>
                        ))}
                      </div>
                    )}
                  </>
                )}
              </div>
            </>
          )}

          {/* TAB 2: CLINICAL ASSESSMENT */}
          {activeTab === 'assessment' && (
            <>
              <div className="cm-pt-grid-2">
                <div>
                  <label className="cm-pt-field-label" htmlFor="as-region">
                    Affected Region *
                  </label>
                  <input
                    id="as-region"
                    className="cm-pt-input"
                    value={affectedRegion}
                    onChange={(e) => setAffectedRegion(e.target.value)}
                    placeholder="e.g. Right Knee, Lumbar Spine"
                  />
                </div>
                <div>
                  <label className="cm-pt-field-label" htmlFor="as-side">
                    Side
                  </label>
                  <select
                    id="as-side"
                    className="cm-pt-select"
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
              </div>

              <div className="cm-pt-grid-2">
                <div>
                  <label className="cm-pt-field-label" htmlFor="as-type">
                    Assessment Type
                  </label>
                  <select
                    id="as-type"
                    className="cm-pt-select"
                    value={assessmentType}
                    onChange={(e) => setAssessmentType(e.target.value as PhysioAssessmentType)}
                  >
                    <option value="tele_rehab">Tele-Rehab</option>
                    <option value="initial">Initial Evaluation</option>
                    <option value="progress">Progress Review</option>
                    <option value="discharge">Discharge</option>
                  </select>
                </div>
                <div>
                  <label className="cm-pt-field-label" htmlFor="as-mmt">
                    MMT Strength Grade
                  </label>
                  <select
                    id="as-mmt"
                    className="cm-pt-select"
                    value={mmtGrade}
                    onChange={(e) => setMmtGrade(e.target.value)}
                  >
                    {MMT_GRADES.map((g) => (
                      <option key={g || 'none'} value={g}>
                        {g || 'Not tested'}
                      </option>
                    ))}
                  </select>
                </div>
              </div>

              <div>
                <label className="cm-pt-field-label" htmlFor="as-cc">
                  Chief Complaint
                </label>
                <input
                  id="as-cc"
                  className="cm-pt-input"
                  value={chiefComplaint}
                  onChange={(e) => setChiefComplaint(e.target.value)}
                  placeholder="Patient's reported functional limitation or pain"
                />
              </div>

              <div className="cm-pt-grid-3">
                <div>
                  <label className="cm-pt-field-label" htmlFor="as-motion">
                    ROM Motion
                  </label>
                  <input
                    id="as-motion"
                    className="cm-pt-input"
                    value={romMotion}
                    onChange={(e) => setRomMotion(e.target.value)}
                    placeholder="e.g. Active flexion"
                  />
                </div>
                <div>
                  <label className="cm-pt-field-label" htmlFor="as-rom-m">
                    Measured ROM (°)
                  </label>
                  <input
                    id="as-rom-m"
                    type="number"
                    className="cm-pt-input"
                    value={romMeasured}
                    onChange={(e) => setRomMeasured(e.target.value)}
                    placeholder="°"
                  />
                </div>
                <div>
                  <label className="cm-pt-field-label" htmlFor="as-rom-n">
                    Normal ROM (°)
                  </label>
                  <input
                    id="as-rom-n"
                    type="number"
                    className="cm-pt-input"
                    value={romNormal}
                    onChange={(e) => setRomNormal(e.target.value)}
                    placeholder="°"
                  />
                </div>
              </div>

              <div>
                <label className="cm-pt-field-label" htmlFor="as-vas">
                  VAS Pain Score (0–10)
                </label>
                <input
                  id="as-vas"
                  type="number"
                  min={0}
                  max={10}
                  className="cm-pt-input"
                  value={vasScore}
                  onChange={(e) => setVasScore(e.target.value)}
                  placeholder="Leave blank if not scored"
                />
              </div>

              <div className="cm-rehab-section">
                <label className="cm-pt-meta-row">
                  <input
                    type="checkbox"
                    checked={redFlagsScreened}
                    onChange={(e) => setRedFlagsScreened(e.target.checked)}
                  />
                  <strong>Red-flag screening completed</strong>
                </label>
                <textarea
                  className="cm-pt-textarea"
                  value={redFlagsNotes}
                  onChange={(e) => setRedFlagsNotes(e.target.value)}
                  placeholder="Document cauda equina, fracture, DVT, infection, or neuro deficit screening findings…"
                />
              </div>

              <div>
                <div className="cm-pt-field-label">Modalities Used / Advised</div>
                <div className="cm-tr-chip-row">
                  {MODALITIES.map((mod) => {
                    const active = modalitiesUsed.includes(mod);
                    return (
                      <button
                        key={mod}
                        type="button"
                        className={active ? 'cm-tr-chip cm-tr-chip--active' : 'cm-tr-chip'}
                        onClick={() => handleToggleModality(mod)}
                      >
                        {mod}
                      </button>
                    );
                  })}
                </div>
              </div>

              <div>
                <label className="cm-pt-field-label" htmlFor="as-func">
                  Functional Notes
                </label>
                <textarea
                  id="as-func"
                  className="cm-pt-textarea"
                  value={functionalNotes}
                  onChange={(e) => setFunctionalNotes(e.target.value)}
                  placeholder="Gait, posture, transfers, ADL observations…"
                />
              </div>

              <div>
                <label className="cm-pt-field-label" htmlFor="as-prec">
                  Precautions &amp; Contraindications
                </label>
                <textarea
                  id="as-prec"
                  className="cm-pt-textarea"
                  value={precautions}
                  onChange={(e) => setPrecautions(e.target.value)}
                  placeholder="Weight-bearing limits, post-op precautions, stop criteria…"
                />
              </div>

              <div className="cm-pt-actions-row">
                <span className="cm-pt-option__sub">
                  {savedAssessment ? `Saved (${savedAssessment.id.slice(0, 8).toUpperCase()})` : 'Not saved yet'}
                </span>
                <button
                  type="button"
                  className="cm-btn cm-btn--primary"
                  disabled={savingAssessment}
                  onClick={handleSaveAssessment}
                >
                  {savingAssessment
                    ? 'Saving…'
                    : savedAssessment
                    ? 'Update Assessment'
                    : 'Save Assessment'}
                </button>
              </div>
            </>
          )}

          {/* TAB 3: EXERCISE PROTOCOL BUILDER & COMPLETE SESSION */}
          {activeTab === 'protocol' && (
            <>
              <div>
                <label className="cm-pt-field-label" htmlFor="ep-title">
                  Protocol Title *
                </label>
                <input
                  id="ep-title"
                  className="cm-pt-input"
                  value={planTitle}
                  onChange={(e) => setPlanTitle(e.target.value)}
                  placeholder="e.g. Right Knee Mobility Phase 1"
                />
              </div>

              <div>
                <div className="cm-pt-field-label">Quick-Add Joint Presets (explicit click only)</div>
                <div className="cm-tr-chip-row">
                  {Object.keys(JOINT_PRESETS).map((joint) => (
                    <button
                      key={joint}
                      type="button"
                      className="cm-tr-chip"
                      onClick={() => addPresetExercises(joint)}
                    >
                      + {joint}
                    </button>
                  ))}
                  <button type="button" className="cm-tr-chip cm-tr-chip--active" onClick={addBlankExercise}>
                    <Plus size={12} /> Custom Exercise
                  </button>
                </div>
              </div>

              {exercises.length === 0 ? (
                <div className="cm-pt-banner">
                  <ClipboardList size={16} />
                  <span>No exercises added yet. Click a joint preset or add a custom exercise above.</span>
                </div>
              ) : (
                exercises.map((ex, idx) => (
                  <div key={idx} className="cm-tr-ex-item">
                    <div className="cm-pt-actions-row">
                      <input
                        className="cm-pt-input"
                        value={ex.name}
                        onChange={(e) => updateExercise(idx, { name: e.target.value })}
                        placeholder="Exercise name"
                      />
                      <button
                        type="button"
                        className="cm-btn cm-btn--secondary cm-btn--sm"
                        aria-label="Remove exercise"
                        onClick={() => removeExercise(idx)}
                      >
                        <Trash2 size={14} />
                      </button>
                    </div>
                    <div className="cm-tr-ex-grid">
                      <input
                        type="number"
                        min={1}
                        className="cm-pt-input"
                        value={ex.sets ?? ''}
                        onChange={(e) => updateExercise(idx, { sets: e.target.value ? Number(e.target.value) : null })}
                        placeholder="Sets"
                      />
                      <input
                        type="number"
                        min={1}
                        className="cm-pt-input"
                        value={ex.reps ?? ''}
                        onChange={(e) => updateExercise(idx, { reps: e.target.value ? Number(e.target.value) : null })}
                        placeholder="Reps"
                      />
                      <input
                        type="number"
                        min={0}
                        className="cm-pt-input"
                        value={ex.hold_seconds ?? ''}
                        onChange={(e) => updateExercise(idx, { hold_seconds: e.target.value ? Number(e.target.value) : null })}
                        placeholder="Hold (s)"
                      />
                      <input
                        type="number"
                        min={1}
                        className="cm-pt-input"
                        value={ex.frequency_per_day ?? ''}
                        onChange={(e) => updateExercise(idx, { frequency_per_day: e.target.value ? Number(e.target.value) : null })}
                        placeholder="Per day"
                      />
                      <input
                        type="number"
                        min={1}
                        className="cm-pt-input"
                        value={ex.duration_weeks ?? ''}
                        onChange={(e) => updateExercise(idx, { duration_weeks: e.target.value ? Number(e.target.value) : null })}
                        placeholder="Weeks"
                      />
                    </div>
                    <input
                      className="cm-pt-input"
                      value={ex.instructions || ''}
                      onChange={(e) => updateExercise(idx, { instructions: e.target.value })}
                      placeholder="Patient cue / instructions"
                    />
                    <input
                      className="cm-pt-input"
                      value={ex.precaution || ''}
                      onChange={(e) => updateExercise(idx, { precaution: e.target.value })}
                      placeholder="Exercise-specific precaution (optional)"
                    />
                  </div>
                ))
              )}

              <div>
                <label className="cm-pt-field-label" htmlFor="ep-advice">
                  Home-Care Advice (one line per point)
                </label>
                <textarea
                  id="ep-advice"
                  className="cm-pt-textarea"
                  value={homeCareText}
                  onChange={(e) => setHomeCareText(e.target.value)}
                  placeholder="Ice 15 min after exercises&#10;Avoid deep squatting for 2 weeks"
                />
              </div>

              <div className="cm-pt-grid-2">
                <div>
                  <label className="cm-pt-field-label" htmlFor="ep-followup">
                    Follow-up (days)
                  </label>
                  <input
                    id="ep-followup"
                    type="number"
                    min={1}
                    className="cm-pt-input"
                    value={followupDays}
                    onChange={(e) => setFollowupDays(e.target.value)}
                    placeholder="e.g. 7"
                  />
                </div>
                <div>
                  <label className="cm-pt-field-label" htmlFor="ep-goal">
                    Next Session Goal
                  </label>
                  <input
                    id="ep-goal"
                    className="cm-pt-input"
                    value={nextGoal}
                    onChange={(e) => setNextGoal(e.target.value)}
                    placeholder="e.g. Achieve 115° active flexion"
                  />
                </div>
              </div>

              <div className="cm-pt-actions-row">
                <button
                  type="button"
                  className="cm-btn cm-btn--secondary cm-btn--sm"
                  disabled={savingPlan}
                  onClick={() => handleSaveAndEmailProtocol(false)}
                >
                  {savingPlan ? 'Saving…' : 'Save Protocol'}
                </button>
                <button
                  type="button"
                  className="cm-btn cm-btn--primary cm-btn--sm"
                  disabled={emailingPlan}
                  onClick={() => handleSaveAndEmailProtocol(true)}
                >
                  <Mail size={14} /> {emailingPlan ? 'Sending…' : 'Save & Email Rehab Protocol'}
                </button>
                <button
                  type="button"
                  className="cm-btn cm-btn--secondary cm-btn--sm"
                  onClick={() => setShowPrintModal(true)}
                >
                  <Printer size={14} /> Print / PDF
                </button>
              </div>

              <div className="cm-rehab-section">
                <h2 className="cm-rehab-section__title">Complete Tele-Rehab Session</h2>
                <div className="cm-pt-grid-3">
                  <input
                    type="number"
                    min={0}
                    max={10}
                    className="cm-pt-input"
                    value={preVasComplete}
                    onChange={(e) => setPreVasComplete(e.target.value)}
                    placeholder="Pre VAS (0-10)"
                  />
                  <input
                    type="number"
                    min={0}
                    max={10}
                    className="cm-pt-input"
                    value={postVasComplete}
                    onChange={(e) => setPostVasComplete(e.target.value)}
                    placeholder="Post VAS (0-10)"
                  />
                  <input
                    type="number"
                    className="cm-pt-input"
                    value={romDegComplete}
                    onChange={(e) => setRomDegComplete(e.target.value)}
                    placeholder="ROM (°)"
                  />
                </div>
                <textarea
                  className="cm-pt-textarea"
                  value={sessionNotesComplete}
                  onChange={(e) => setSessionNotesComplete(e.target.value)}
                  placeholder="Session summary notes"
                />
                <input
                  className="cm-pt-input"
                  value={adherenceNote}
                  onChange={(e) => setAdherenceNote(e.target.value)}
                  placeholder="Patient adherence note (optional)"
                />
                <button
                  type="button"
                  className="cm-btn cm-btn--primary"
                  disabled={completing || !bookingId}
                  onClick={handleCompleteSession}
                >
                  <CheckCircle2 size={16} /> {completing ? 'Completing…' : 'Complete Session'}
                </button>
              </div>
            </>
          )}
        </section>
      </div>

      {/* Attachment Preview Modal */}
      {previewDoc && previewDoc.signed_url && (
        <div className="cm-pt-modal-backdrop" onClick={() => setPreviewDoc(null)}>
          <div className="cm-pt-modal-panel" onClick={(e) => e.stopPropagation()}>
            <div className="cm-tr-header">
              <strong>{previewDoc.title || 'Attachment Preview'}</strong>
              <button
                type="button"
                className="cm-btn cm-btn--secondary cm-btn--sm"
                onClick={() => setPreviewDoc(null)}
              >
                <X size={15} /> Close
              </button>
            </div>
            <img src={previewDoc.signed_url} alt={previewDoc.title || 'Attachment'} className="cm-pt-input" />
          </div>
        </div>
      )}

      {/* Printable Rehab Protocol Modal */}
      {showPrintModal && (
        <div className="cm-pt-modal-backdrop" onClick={() => setShowPrintModal(false)}>
          <div className="cm-pt-modal-panel" onClick={(e) => e.stopPropagation()}>
            <RehabProtocolView
              assessment={savedAssessment}
              exercisePlan={
                savedPlan ||
                (planTitle.trim() && exercises.length > 0
                  ? {
                      id: 'draft',
                      patient_id: patient.id,
                      physio_user_id: callerUid,
                      title: planTitle.trim(),
                      exercises: exercises.filter((e) => e.name.trim()),
                      home_care_advice: homeCareText.split('\n').map((s) => s.trim()).filter(Boolean),
                      followup_in_days: followupDays ? Number(followupDays) : null,
                      next_session_goal: nextGoal.trim(),
                      is_active: true,
                    }
                  : null)
              }
              providerName={providerMeta.name}
              providerQualification={providerMeta.qualification}
              providerRegNumber={providerMeta.physio_license_number}
              clinicName={providerMeta.clinic_center_name}
              onClose={() => setShowPrintModal(false)}
            />
          </div>
        </div>
      )}
    </div>
  );
}
