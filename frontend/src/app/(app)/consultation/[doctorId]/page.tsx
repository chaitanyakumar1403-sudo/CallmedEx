/**
 * Video Call Room Page — /consultation/[doctorId]
 * Full slot-verified video consultation flow:
 * 1. Booking Verification: Requires a booked video slot (?booking_id=...) and loads IST timing
 * 2. Pre-call Lobby (waiting_window & pre_join): Upload prior prescriptions/reports, share concerns/vitals,
 *    test camera & mic, and capture NMC 2026 Digital Consent
 * 3. In-call: Role-scoped Daily.co (or Jitsi dev fallback) embed with live Reports/Concerns drawer
 * 4. Post-call: Live e-Prescription check & PrescriptionView with Print/PDF + 1-Click Care Fulfillment
 */
'use client';

import { useState, useEffect, use, useCallback, useRef, Suspense } from 'react';
import { useRouter, useSearchParams } from 'next/navigation';
import {
  Calendar,
  Clock,
  CheckCircle2,
  AlertCircle,
  Lock,
  Bell,
  Video,
  Stethoscope,
  ArrowLeft,
  Mic,
  FileText,
  ShieldCheck,
  RefreshCw,
} from 'lucide-react';
import { useAuth } from '@/lib/useAuth';
import {
  physioAPI,
  telemedAPI,
  type PhysioAssessmentRecord,
  type PhysioExercisePlanRecord,
} from '@/lib/api';
import ConsentModal from '../components/ConsentModal';
import VideoRoom from '../components/VideoRoom';
import ConsultationIntakePanel, {
  ConsultationAttachment,
  ConsultationIntakeData,
} from '../components/ConsultationIntakePanel';
import PrescriptionView, { PrescriptionData } from '../components/PrescriptionView';
import RehabProtocolView from '../components/RehabProtocolView';

type CallPhase = 'loading' | 'needs_booking' | 'waiting_window' | 'consent' | 'connecting' | 'in_call' | 'ended';

interface BookingTiming {
  has_schedule?: boolean;
  slot_start?: string;
  slot_end?: string;
  opens_at?: string;
  slot_display_ist?: string;
  window_status?: 'open' | 'too_early' | 'expired';
  can_join_now?: boolean;
  early_testing_override?: boolean;
  seconds_until_open?: number;
  seconds_until_slot?: number;
}

function formatCountdown(totalSec: number): string {
  const s = Math.max(0, totalSec);
  const hrs = Math.floor(s / 3600);
  const mins = Math.floor((s % 3600) / 60);
  const secs = s % 60;
  if (hrs > 0) return `${hrs}h ${mins}m ${secs}s`;
  if (mins > 0) return `${mins}m ${secs}s`;
  return `${secs}s`;
}

function VideoCallPageContent({ params }: { params: Promise<{ doctorId: string }> }) {
  const { doctorId } = use(params);
  const searchParams = useSearchParams();
  const router = useRouter();
  const { user, isAuthenticated, isLoading: authLoading } = useAuth();

  const paramDocName = searchParams.get('name') || 'Doctor';
  const paramSpec = searchParams.get('spec') || '';
  const paramFee = searchParams.get('fee') || '';
  const bookingId = searchParams.get('booking_id') || searchParams.get('bookingId') || undefined;

  const [doctorName, setDoctorName] = useState(paramDocName);
  const [specialization, setSpecialization] = useState(paramSpec);
  const [fee, setFee] = useState(paramFee);
  const [providerRole, setProviderRole] = useState<'doctor' | 'physiotherapist' | 'dietitian'>('doctor');
  const [providerQualification, setProviderQualification] = useState('');
  const [providerRegNumber, setProviderRegNumber] = useState('');
  const [clinicCenterName, setClinicCenterName] = useState('');
  const [physioAssessment, setPhysioAssessment] = useState<PhysioAssessmentRecord | null>(null);
  const [physioExercisePlan, setPhysioExercisePlan] = useState<PhysioExercisePlanRecord | null>(null);

  const [phase, setPhase] = useState<CallPhase>(bookingId ? 'loading' : 'needs_booking');
  const [consultationId, setConsultationId] = useState('');
  const [roomUrl, setRoomUrl] = useState('');
  const [roomName, setRoomName] = useState('');
  const [meetingToken, setMeetingToken] = useState<string | null>(null);
  const [videoProvider, setVideoProvider] = useState<string>('daily');
  const [timing, setTiming] = useState<BookingTiming | null>(null);
  const [countdownSec, setCountdownSec] = useState(0);
  const [mediaStatus, setMediaStatus] = useState<'checking' | 'ok' | 'warn'>('checking');
  const [pingSent, setPingSent] = useState(false);

  // Pre-call & in-call intake + uploaded attachments
  const [intakeData, setIntakeData] = useState<ConsultationIntakeData | null>(null);
  const [attachments, setAttachments] = useState<ConsultationAttachment[]>([]);

  // Consent modal trigger (kept closed by default so patient can upload reports & concerns first)
  const [showConsentModal, setShowConsentModal] = useState(false);

  // Camera preview state
  const [testingCam, setTestingCam] = useState(false);
  const previewVideoRef = useRef<HTMLVideoElement>(null);
  const previewStreamRef = useRef<MediaStream | null>(null);

  // Post-call e-Prescription state
  const [finalPrescription, setFinalPrescription] = useState<PrescriptionData | null>(null);
  const [checkingRx, setCheckingRx] = useState(false);

  const [error, setError] = useState('');
  const [bookingBlocked, setBookingBlocked] = useState(false);
  const [isLoading, setIsLoading] = useState(false);

  // Auth gate
  useEffect(() => {
    if (!authLoading && !isAuthenticated) {
      const currentTarget = bookingId
        ? `/consultation/${doctorId}?booking_id=${encodeURIComponent(bookingId)}&name=${encodeURIComponent(paramDocName)}`
        : `/consultation/${doctorId}`;
      router.push(`/auth/login?redirect=${encodeURIComponent(currentTarget)}`);
    }
  }, [authLoading, isAuthenticated, router, doctorId, bookingId, paramDocName]);

  const stopCameraPreview = useCallback(() => {
    if (previewStreamRef.current) {
      previewStreamRef.current.getTracks().forEach((t) => t.stop());
      previewStreamRef.current = null;
    }
    setTestingCam(false);
  }, []);

  useEffect(() => {
    return () => stopCameraPreview();
  }, [stopCameraPreview]);

  const startCameraPreview = async () => {
    if (testingCam) {
      stopCameraPreview();
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ video: true, audio: true });
      previewStreamRef.current = stream;
      setTestingCam(true);
      setMediaStatus('ok');
      setTimeout(() => {
        if (previewVideoRef.current) {
          previewVideoRef.current.srcObject = stream;
        }
      }, 50);
    } catch {
      setMediaStatus('warn');
      setError('Camera or microphone permission was denied. Allow access in browser settings.');
    }
  };

  const loadBookingContext = useCallback(async () => {
    if (!bookingId) {
      setPhase('needs_booking');
      return;
    }
    setError('');
    try {
      const ctx = await telemedAPI.getBookingContext(bookingId);
      const roleVal = String(ctx?.provider_role || ctx?.doctor?.provider_role || 'doctor').toLowerCase();
      if (roleVal === 'physiotherapist' || roleVal === 'dietitian') {
        setProviderRole(roleVal);
      } else {
        setProviderRole('doctor');
      }
      if (ctx?.doctor?.name) setDoctorName(ctx.doctor.name);
      else if (roleVal === 'physiotherapist') setDoctorName('Physiotherapist');
      if (ctx?.doctor?.specialization) setSpecialization(ctx.doctor.specialization);
      if (ctx?.qualification || ctx?.doctor?.qualification) {
        setProviderQualification(String(ctx.qualification || ctx.doctor.qualification));
      }
      if (ctx?.physio_license_number || ctx?.doctor?.physio_license_number || ctx?.doctor?.reg_number) {
        setProviderRegNumber(String(ctx.physio_license_number || ctx.doctor.physio_license_number || ctx.doctor.reg_number));
      }
      if (ctx?.clinic_center_name || ctx?.doctor?.clinic_center_name) {
        setClinicCenterName(String(ctx.clinic_center_name || ctx.doctor.clinic_center_name));
      }
      if (ctx?.physio_assessment) setPhysioAssessment(ctx.physio_assessment);
      if (ctx?.physio_exercise_plan) setPhysioExercisePlan(ctx.physio_exercise_plan);
      if (ctx?.booking?.total_price) setFee(String(ctx.booking.total_price));
      if (ctx?.intake) setIntakeData(ctx.intake);
      if (Array.isArray(ctx?.attachments)) setAttachments(ctx.attachments);

      const t: BookingTiming = ctx?.timing || {};
      setTiming(t);
      setCountdownSec(t.seconds_until_open || 0);

      if (ctx?.active_room) {
        setConsultationId(ctx.active_room.consultation_id || '');
        setRoomUrl(ctx.active_room.video_url || '');
        setRoomName(ctx.active_room.room_name || '');
        setMeetingToken(ctx.active_room.meeting_token || null);
        setVideoProvider(ctx.active_room.provider || 'daily');
      } else {
        setRoomUrl('');
        setMeetingToken(null);
      }

      if (ctx?.payment_blocked) {
        setBookingBlocked(true);
        setError(ctx.payment_block_reason || 'Payment must be confirmed before joining this video consultation.');
        setPhase('consent');
      } else if (t.can_join_now === false && t.window_status === 'too_early') {
        setBookingBlocked(false);
        setPhase('waiting_window');
      } else {
        setBookingBlocked(false);
        setPhase('consent');
      }
    } catch (err: any) {
      setError(err?.message || 'Unable to verify your video consultation booking.');
      setBookingBlocked(true);
      setPhase('consent');
    }
  }, [bookingId]);

  useEffect(() => {
    if (isAuthenticated && bookingId) {
      loadBookingContext();
    }
  }, [isAuthenticated, bookingId, loadBookingContext]);

  // Live 1-second countdown while waiting for the consultation window to open
  useEffect(() => {
    if (phase !== 'waiting_window' || countdownSec <= 0) return;
    const t = setInterval(() => {
      setCountdownSec((prev) => {
        if (prev <= 1) {
          loadBookingContext();
          return 0;
        }
        return prev - 1;
      });
    }, 1000);
    return () => clearInterval(t);
  }, [phase, countdownSec, loadBookingContext]);

  // Quick camera & mic hardware presence check
  useEffect(() => {
    if (typeof navigator === 'undefined' || !navigator.mediaDevices?.enumerateDevices) {
      setMediaStatus('warn');
      return;
    }
    navigator.mediaDevices
      .enumerateDevices()
      .then((devs) => {
        const hasAudio = devs.some((d) => d.kind === 'audioinput');
        const hasVideo = devs.some((d) => d.kind === 'videoinput');
        setMediaStatus(hasAudio && hasVideo ? 'ok' : 'warn');
      })
      .catch(() => setMediaStatus('warn'));
  }, []);

  const isPhysio = providerRole === 'physiotherapist';

  const checkFinalPrescription = useCallback(async () => {
    if (!consultationId) return;
    setCheckingRx(true);
    try {
      if (isPhysio) {
        const [aRes, pRes, roomRes] = await Promise.all([
          physioAPI.listAssessments(bookingId ? { booking_id: bookingId } : { consultation_id: consultationId }).catch(() => null),
          physioAPI.listExercisePlans(bookingId ? { booking_id: bookingId } : { consultation_id: consultationId }).catch(() => null),
          telemedAPI.getRoomDetails(consultationId).catch(() => null),
        ]);
        const nextAssess = aRes?.assessments?.[0] || roomRes?.physio_assessment || null;
        const nextPlan = pRes?.exercise_plans?.[0] || roomRes?.physio_exercise_plan || null;
        if (nextAssess) setPhysioAssessment(nextAssess);
        if (nextPlan) setPhysioExercisePlan(nextPlan);
        return;
      }
      const res = await telemedAPI.getPrescription(consultationId).catch(() => null);
      if (res?.prescription) {
        setFinalPrescription(res.prescription);
        return;
      }
      const roomRes = await telemedAPI.getRoomDetails(consultationId).catch(() => null);
      if (roomRes?.prescription) {
        setFinalPrescription(roomRes.prescription);
      }
    } finally {
      setCheckingRx(false);
    }
  }, [consultationId, isPhysio, bookingId]);

  useEffect(() => {
    if (phase !== 'ended' || !consultationId) return;
    if (isPhysio ? physioExercisePlan : finalPrescription) return;
    checkFinalPrescription();
    let attempts = 0;
    const pollRx = setInterval(() => {
      attempts += 1;
      if (attempts >= 15) {
        clearInterval(pollRx);
        return;
      }
      checkFinalPrescription();
    }, 6000);
    return () => clearInterval(pollRx);
  }, [phase, consultationId, isPhysio, physioExercisePlan, finalPrescription, checkFinalPrescription]);

  const handleConsent = async () => {
    stopCameraPreview();
    setIsLoading(true);
    setError('');

    try {
      const result = await telemedAPI.startConsultation(doctorId, true, bookingId);
      if (!result?.video_url) {
        throw new Error(result?.message || 'Video room URL could not be generated.');
      }
      setConsultationId(result.consultation_id);
      setRoomUrl(result.video_url);
      setRoomName(result.room_name);
      setMeetingToken(result.meeting_token || null);
      setVideoProvider(result.provider || (result.video_url?.includes('daily.co') ? 'daily' : 'jitsi'));
      if (result.provider_role === 'physiotherapist' || result.provider_role === 'dietitian') {
        setProviderRole(result.provider_role);
      }
      setShowConsentModal(false);
      setPhase('connecting');

      // Best-effort join marker: never trap user on connecting if join update lags
      await telemedAPI.joinRoom(result.consultation_id).catch(() => null);
      setPhase('in_call');
    } catch (err: any) {
      setError(err?.message || 'Failed to start consultation. Please try again.');
      setPhase('consent');
    } finally {
      setIsLoading(false);
    }
  };

  const handleCallEnd = async () => {
    setPhase('ended');
    if (!consultationId) return;
    try {
      await telemedAPI.endConsultation(consultationId);
    } catch (err) {
      console.error('Failed to end consultation:', err);
    }
  };

  const handlePingDoctor = async () => {
    if (!bookingId) return;
    try {
      await telemedAPI.notifyReady(bookingId);
      setPingSent(true);
    } catch {
      // non-fatal
    }
  };

  if (authLoading || phase === 'loading') {
    return (
      <div className="section" style={{ textAlign: 'center', padding: '100px 0' }}>
        <div className="spinner-lg" style={{ margin: '0 auto 16px' }} />
        <p style={{ color: 'var(--color-gray-500)' }}>Verifying your scheduled consultation room...</p>
      </div>
    );
  }

  return (
    <div className="consultation-room">
      {/* ── Phase 0: Must Book a Slot First ───────────────────────────── */}
      {phase === 'needs_booking' && (
        <div className="section" style={{ padding: '72px 16px' }}>
          <div className="container" style={{ maxWidth: 560 }}>
            <div className="card" style={{ padding: 36, textAlign: 'center' }}>
              <div
                style={{
                  width: 56,
                  height: 56,
                  borderRadius: 16,
                  background: '#eff6ff',
                  color: '#0284c7',
                  display: 'grid',
                  placeItems: 'center',
                  margin: '0 auto 16px',
                }}
              >
                <Calendar size={28} />
              </div>
              <h2 style={{ marginBottom: 8 }}>Select a Video Consultation Slot First</h2>
              <p style={{ color: 'var(--color-gray-500)', marginBottom: 24, lineHeight: 1.6 }}>
                Video consultations with <strong>{doctorName}</strong> are scheduled by time slot so the doctor receives advance alerts and joins you on time.
              </p>
              <div style={{ display: 'flex', gap: 12, justifyContent: 'center', flexWrap: 'wrap' }}>
                <button
                  type="button"
                  className="btn btn-primary"
                  onClick={() =>
                    router.push(
                      `/booking?type=video_consult&doctor=${encodeURIComponent(doctorId)}&name=${encodeURIComponent(doctorName)}&spec=${encodeURIComponent(specialization)}&fee=${encodeURIComponent(fee)}`
                    )
                  }
                >
                  <Calendar size={16} /> Choose Date &amp; Time Slot
                </button>
                <button
                  type="button"
                  className="btn btn-secondary"
                  onClick={() => router.push('/consultation')}
                >
                  Back to Doctors
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* ── Phase 0b: Scheduled Slot Not Open Yet + Pre-Call Preparation ─ */}
      {phase === 'waiting_window' && (
        <div className="section" style={{ padding: '40px 16px' }}>
          <div className="container" style={{ maxWidth: 760, display: 'flex', flexDirection: 'column', gap: 20 }}>
            <div className="card" style={{ padding: 28, textAlign: 'center' }}>
              <div
                style={{
                  width: 54,
                  height: 54,
                  borderRadius: '50%',
                  background: '#fffbeb',
                  color: '#d97706',
                  display: 'grid',
                  placeItems: 'center',
                  margin: '0 auto 14px',
                }}
              >
                <Clock size={26} />
              </div>
              <h2 style={{ marginBottom: 6 }}>Scheduled Consultation Lobby</h2>
              <p style={{ color: 'var(--color-gray-500)', marginBottom: 18 }}>
                Your video consultation with <strong>{doctorName}</strong> is booked for{' '}
                <strong>{timing?.slot_display_ist || 'your upcoming slot'}</strong>.
              </p>

              <div
                style={{
                  background: '#f8fafc',
                  border: '1px solid #e2e8f0',
                  borderRadius: 12,
                  padding: '16px 20px',
                  marginBottom: 20,
                }}
              >
                <div style={{ fontSize: '0.78rem', color: '#64748b', textTransform: 'uppercase', fontWeight: 700 }}>
                  Room Opens 15 Minutes Before Slot
                </div>
                <div style={{ fontSize: '1.75rem', fontWeight: 800, color: '#0f172a', marginTop: 4, fontVariantNumeric: 'tabular-nums' }}>
                  {formatCountdown(countdownSec)}
                </div>
              </div>

              <div style={{ display: 'flex', gap: 10, justifyContent: 'center', flexWrap: 'wrap' }}>
                <button type="button" className="btn btn-primary" onClick={loadBookingContext}>
                  Check Room Status
                </button>
                <button type="button" className="btn btn-secondary" onClick={handlePingDoctor} disabled={pingSent}>
                  <Bell size={15} />{' '}
                  {pingSent
                    ? `${isPhysio ? 'Physiotherapist' : 'Doctor'} Notified`
                    : `Notify ${isPhysio ? 'Physiotherapist' : 'Doctor'} I Am Ready`}
                </button>
                <button type="button" className="btn btn-secondary" onClick={() => router.push('/dashboard/patient')}>
                  Back to Dashboard
                </button>
              </div>
            </div>

            {/* Pre-call Upload & Concerns while waiting */}
            <div>
              <h3 style={{ color: '#ffffff', fontSize: '1.05rem', marginBottom: 10 }}>
                Prepare Before You Join — Share Prescriptions, Reports &amp; Concerns
              </h3>
              <ConsultationIntakePanel
                bookingId={bookingId}
                consultationId={consultationId || undefined}
                doctorName={doctorName}
                initialIntake={intakeData}
                initialAttachments={attachments}
                onIntakeSaved={setIntakeData}
                onAttachmentsChange={setAttachments}
              />
            </div>
          </div>
        </div>
      )}

      {/* ── Phase 1: Pre-Join Lobby (Reports/Concerns + Camera Check + Join) ── */}
      {phase === 'consent' && (
        <>
          <div className="precall-header">
            <div className="container">
              <div className="precall-header__content">
                <button type="button" className="btn btn-secondary btn-sm" onClick={() => router.push('/dashboard/patient')}>
                  <ArrowLeft size={14} /> Dashboard
                </button>
                <div className="precall-header__doctor">
                  <div className="precall-header__avatar">
                    <Stethoscope size={20} color="#ffffff" />
                  </div>
                  <div>
                    <h3 style={{ fontFamily: 'var(--font-body)', fontSize: '1.1rem', margin: 0 }}>
                      {doctorName}
                    </h3>
                    <p style={{ fontSize: '0.85rem', color: 'var(--color-gray-500)', margin: 0 }}>
                      {specialization || (isPhysio ? 'Tele-Rehab Session' : 'Teleconsultation')}{Number(fee) > 0 ? ` · ₹${fee}` : ''}
                      {timing?.slot_display_ist ? ` · ${timing.slot_display_ist}` : ''}
                    </p>
                  </div>
                </div>
                <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                  <span className="badge badge-info" style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                    <Mic size={12} /> {mediaStatus === 'ok' ? 'Mic & Cam Detected' : 'Allow Mic/Cam in Browser'}
                  </span>
                  <span className="badge badge-success">
                    {timing?.early_testing_override ? 'Testing Lobby Open' : 'Slot Ready'}
                  </span>
                </div>
              </div>
            </div>
          </div>

          <div style={{ padding: '28px 16px 48px' }}>
            <div
              className="container"
              style={{
                maxWidth: 1060,
                display: 'grid',
                gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 360px), 1fr))',
                gap: 20,
                alignItems: 'start',
              }}
            >
              {/* Left: Ready to Join Card + Optional Camera Test */}
              <div className="card" style={{ padding: 24, display: 'flex', flexDirection: 'column', gap: 16 }}>
                <div>
                  <span className="badge badge-info" style={{ display: 'inline-flex', alignItems: 'center', gap: 5, marginBottom: 8 }}>
                    <ShieldCheck size={13} /> {isPhysio ? 'Encrypted Tele-Rehab Session' : 'Encrypted Telehealth Room'}
                  </span>
                  <h2 style={{ margin: '0 0 6px', fontSize: '1.3rem', color: '#0f172a' }}>
                    Ready to Meet {doctorName}
                  </h2>
                  <p style={{ margin: 0, fontSize: '0.88rem', color: '#475569', lineHeight: 1.55 }}>
                    Upload any previous prescriptions, lab reports, or describe your symptoms on the right before joining — or upload them anytime inside the call.
                  </p>
                </div>

                {/* Camera Preview Box */}
                {testingCam && (
                  <div style={{ borderRadius: 12, overflow: 'hidden', background: '#0f172a', aspectRatio: '16 / 9' }}>
                    <video
                      ref={previewVideoRef}
                      autoPlay
                      muted
                      playsInline
                      style={{ width: '100%', height: '100%', objectFit: 'cover', transform: 'scaleX(-1)' }}
                    />
                  </div>
                )}

                <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
                  <button
                    type="button"
                    onClick={startCameraPreview}
                    className="btn btn-secondary"
                    style={{ flex: '1 1 150px', minHeight: 46, justifyContent: 'center' }}
                  >
                    <Video size={16} /> {testingCam ? 'Stop Cam Test' : 'Test Camera & Mic'}
                  </button>
                  <button
                    type="button"
                    disabled={bookingBlocked}
                    onClick={() => setShowConsentModal(true)}
                    className="btn btn-primary"
                    style={{ flex: '2 1 200px', minHeight: 46, justifyContent: 'center', fontWeight: 700, opacity: bookingBlocked ? 0.55 : 1 }}
                  >
                    <Video size={16} /> {isPhysio ? 'Join Tele-Rehab Session' : 'Join Video Consultation'}
                  </button>
                </div>

                {bookingId && (
                  <button
                    type="button"
                    onClick={handlePingDoctor}
                    disabled={pingSent}
                    className="btn btn-secondary btn-sm"
                    style={{ justifyContent: 'center', minHeight: 40 }}
                  >
                    <Bell size={14} />{' '}
                    {pingSent
                      ? `${isPhysio ? 'Physiotherapist' : 'Doctor'} Notified You Are Ready`
                      : `Notify ${isPhysio ? 'Physiotherapist' : 'Doctor'} I Am Waiting`}
                  </button>
                )}

                {error && (
                  <div style={{ padding: 12, borderRadius: 10, background: '#fef2f2', border: '1px solid #fecaca', color: '#991b1b', fontSize: '0.84rem', display: 'flex', alignItems: 'center', gap: 8 }}>
                    <AlertCircle size={16} />
                    <span>{error}</span>
                  </div>
                )}
              </div>

              {/* Right: Upload Prescriptions/Reports & Patient Concerns */}
              <div>
                <ConsultationIntakePanel
                  bookingId={bookingId}
                  consultationId={consultationId || undefined}
                  doctorName={doctorName}
                  initialIntake={intakeData}
                  initialAttachments={attachments}
                  onIntakeSaved={setIntakeData}
                  onAttachmentsChange={setAttachments}
                />
              </div>
            </div>
          </div>

          {showConsentModal && (
            <ConsentModal
              doctorName={doctorName}
              onConsent={handleConsent}
              onCancel={() => setShowConsentModal(false)}
              isLoading={isLoading}
              error={error}
            />
          )}
        </>
      )}

      {/* ── Phase 2: Connecting ───────────────────────────────────────── */}
      {phase === 'connecting' && (
        <div className="section" style={{ textAlign: 'center', padding: '120px 16px' }}>
          <div className="spinner-lg" style={{ margin: '0 auto 24px' }} />
          <h2 style={{ marginBottom: 8, color: '#ffffff' }}>Connecting to Encrypted Video Room</h2>
          <p style={{ color: 'var(--color-gray-400)' }}>
            Securing Daily.co session for your consultation with {doctorName}...
          </p>
          <p style={{ color: 'var(--color-gray-400)', fontSize: '0.85rem', marginTop: 8, display: 'inline-flex', alignItems: 'center', gap: 6 }}>
            <Lock size={14} /> End-to-end encrypted · NMC Telemedicine compliant
          </p>
        </div>
      )}

      {/* ── Phase 3: In Call ──────────────────────────────────────────── */}
      {phase === 'in_call' && roomUrl && (
        <VideoRoom
          roomName={roomName}
          roomUrl={roomUrl}
          meetingToken={meetingToken}
          provider={videoProvider}
          userName={user?.full_name || 'Patient'}
          userEmail={user?.email}
          consultationId={consultationId}
          bookingId={bookingId}
          doctorName={doctorName}
          slotLabel={timing?.slot_display_ist}
          initialIntake={intakeData}
          initialAttachments={attachments}
          onIntakeSaved={setIntakeData}
          onAttachmentsChange={setAttachments}
          onCallEnd={handleCallEnd}
          onError={(err) => setError(err)}
        />
      )}

      {/* ── Phase 4: Call Ended + Live e-Prescription View ────────────── */}
      {phase === 'ended' && (
        <div className="section" style={{ padding: '36px 16px' }}>
          <div className="container" style={{ maxWidth: 780, display: 'flex', flexDirection: 'column', gap: 20 }}>
            <div className="card" style={{ textAlign: 'center', padding: 32 }}>
              <div style={{ color: '#059669', marginBottom: 12, display: 'flex', justifyContent: 'center' }}>
                <CheckCircle2 size={44} />
              </div>
              <h2 style={{ marginBottom: 8 }}>You left the {isPhysio ? 'tele-rehab session' : 'consultation'}</h2>
              <p style={{ color: 'var(--color-gray-500)', marginBottom: 20, lineHeight: 1.6 }}>
                {isPhysio
                  ? `If you left by mistake, tap Rejoin Call while ${doctorName} is still in the room. Once ${doctorName} issues your Rehabilitation & Exercise Protocol, it will appear below, on your Patient Dashboard, and in your email.`
                  : `If you left by mistake, tap Rejoin Call while your doctor is still in the room. Once ${doctorName} finalizes your digital e-Prescription, it will appear below, on your Patient Dashboard, and in your email.`}
              </p>

              <div style={{ display: 'flex', gap: 10, justifyContent: 'center', flexWrap: 'wrap' }}>
                {roomUrl && (
                  <button
                    type="button"
                    className="btn btn-secondary"
                    onClick={() => setPhase('in_call')}
                  >
                    <Video size={16} /> Rejoin Call
                  </button>
                )}
                <button
                  type="button"
                  className="btn btn-secondary"
                  onClick={checkFinalPrescription}
                  disabled={checkingRx}
                >
                  <RefreshCw size={15} />{' '}
                  {checkingRx
                    ? isPhysio
                      ? 'Checking Rehab Protocol...'
                      : 'Checking e-Rx...'
                    : isPhysio
                    ? 'Check Rehab Protocol'
                    : 'Check e-Prescription Status'}
                </button>
                <button
                  type="button"
                  className="btn btn-primary"
                  onClick={() => router.push('/dashboard/patient')}
                >
                  <FileText size={16} /> Back to Patient Dashboard
                </button>
              </div>
            </div>

            {isPhysio && (physioAssessment || physioExercisePlan) && (
              <RehabProtocolView
                assessment={physioAssessment}
                exercisePlan={physioExercisePlan}
                providerName={doctorName}
                providerQualification={providerQualification}
                providerRegNumber={providerRegNumber}
                clinicName={clinicCenterName}
              />
            )}

            {!isPhysio && finalPrescription && (
              <PrescriptionView
                prescription={finalPrescription}
                doctorName={finalPrescription.doctor_name || doctorName}
                consultationId={consultationId}
                consultationDate={finalPrescription.created_at || new Date().toISOString()}
              />
            )}
          </div>
        </div>
      )}
    </div>
  );
}

export default function VideoCallPage({ params }: { params: Promise<{ doctorId: string }> }) {
  return (
    <Suspense fallback={<div style={{ textAlign: 'center', padding: '50px' }}>Loading video room...</div>}>
      <VideoCallPageContent params={params} />
    </Suspense>
  );
}
