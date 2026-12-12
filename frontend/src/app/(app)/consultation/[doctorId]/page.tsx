/**
 * Video Call Room Page — /consultation/[doctorId]
 * Full slot-verified video consultation flow:
 * 1. Booking Verification: Requires a booked video slot (?booking_id=...) and loads IST timing
 * 2. Pre-call: NMC 2026 Consent + waiting countdown / lobby + mic & cam check
 * 3. In-call: Role-scoped Daily.co (or Jitsi dev fallback) embed with controls
 * 4. Post-call: Consultation completion summary & dashboard/report access
 */
'use client';

import { useState, useEffect, use, useCallback, Suspense } from 'react';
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
} from 'lucide-react';
import { useAuth } from '@/lib/useAuth';
import { telemedAPI } from '@/lib/api';
import ConsentModal from '../components/ConsentModal';
import VideoRoom from '../components/VideoRoom';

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

  const [error, setError] = useState('');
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

  const loadBookingContext = useCallback(async () => {
    if (!bookingId) {
      setPhase('needs_booking');
      return;
    }
    setError('');
    try {
      const ctx = await telemedAPI.getBookingContext(bookingId);
      if (ctx?.doctor?.name) setDoctorName(ctx.doctor.name);
      if (ctx?.doctor?.specialization) setSpecialization(ctx.doctor.specialization);
      if (ctx?.booking?.total_price) setFee(String(ctx.booking.total_price));
      const t: BookingTiming = ctx?.timing || {};
      setTiming(t);
      setCountdownSec(t.seconds_until_open || 0);

      if (ctx?.active_room) {
        setConsultationId(ctx.active_room.consultation_id || '');
        setRoomUrl(ctx.active_room.video_url || '');
        setRoomName(ctx.active_room.room_name || '');
        setMeetingToken(ctx.active_room.meeting_token || null);
        setVideoProvider(ctx.active_room.provider || 'daily');
      }

      if (t.can_join_now === false && t.window_status === 'too_early') {
        setPhase('waiting_window');
      } else {
        setPhase('consent');
      }
    } catch (err: any) {
      setError(err?.message || 'Unable to verify your video consultation booking.');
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

  const handleConsent = async () => {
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

      {/* ── Phase 0b: Scheduled Slot Not Open Yet (Countdown Lobby) ─────── */}
      {phase === 'waiting_window' && (
        <div className="section" style={{ padding: '72px 16px' }}>
          <div className="container" style={{ maxWidth: 600 }}>
            <div className="card" style={{ padding: 36, textAlign: 'center' }}>
              <div
                style={{
                  width: 58,
                  height: 58,
                  borderRadius: '50%',
                  background: '#fffbeb',
                  color: '#d97706',
                  display: 'grid',
                  placeItems: 'center',
                  margin: '0 auto 16px',
                }}
              >
                <Clock size={28} />
              </div>
              <h2 style={{ marginBottom: 6 }}>Scheduled Consultation Lobby</h2>
              <p style={{ color: 'var(--color-gray-500)', marginBottom: 20 }}>
                Your video consultation with <strong>{doctorName}</strong> is booked for{' '}
                <strong>{timing?.slot_display_ist || 'your upcoming slot'}</strong>.
              </p>

              <div
                style={{
                  background: '#f8fafc',
                  border: '1px solid #e2e8f0',
                  borderRadius: 12,
                  padding: '18px 20px',
                  marginBottom: 22,
                }}
              >
                <div style={{ fontSize: '0.8rem', color: '#64748b', textTransform: 'uppercase', fontWeight: 700 }}>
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
                  <Bell size={15} /> {pingSent ? 'Doctor Notified' : 'Notify Doctor I Am Ready'}
                </button>
                <button type="button" className="btn btn-secondary" onClick={() => router.push('/dashboard/patient')}>
                  Back to Dashboard
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* ── Phase 1: Consent + Hardware & Slot Check ──────────────────── */}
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
                    <Stethoscope size={20} />
                  </div>
                  <div>
                    <h3 style={{ fontFamily: 'var(--font-body)', fontSize: '1.1rem', margin: 0 }}>
                      {doctorName}
                    </h3>
                    <p style={{ fontSize: '0.85rem', color: 'var(--color-gray-500)', margin: 0 }}>
                      {specialization || 'Teleconsultation'}{Number(fee) > 0 ? ` · ₹${fee}` : ''}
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

          <ConsentModal
            doctorName={doctorName}
            onConsent={handleConsent}
            onCancel={() => router.push('/dashboard/patient')}
            isLoading={isLoading}
            error={error}
          />

          {error && (
            <div className="container" style={{ marginTop: 16 }}>
              <div className="card" style={{ padding: 16, background: '#fef2f2', border: '1px solid var(--color-red-light)', textAlign: 'center' }}>
                <p style={{ color: 'var(--color-red)', display: 'inline-flex', alignItems: 'center', gap: 6, margin: 0 }}>
                  <AlertCircle size={16} /> {error}
                </p>
                <div>
                  <button type="button" className="btn btn-sm btn-primary" onClick={() => setError('')} style={{ marginTop: 10 }}>
                    Try Again
                  </button>
                </div>
              </div>
            </div>
          )}
        </>
      )}

      {/* ── Phase 2: Connecting ───────────────────────────────────────── */}
      {phase === 'connecting' && (
        <div className="section" style={{ textAlign: 'center', padding: '120px 0' }}>
          <div className="spinner-lg" style={{ margin: '0 auto 24px' }} />
          <h2 style={{ marginBottom: 8 }}>Connecting to Encrypted Video Room</h2>
          <p style={{ color: 'var(--color-gray-500)' }}>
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
          slotLabel={timing?.slot_display_ist}
          onCallEnd={handleCallEnd}
          onError={(err) => setError(err)}
        />
      )}

      {/* ── Phase 4: Call Ended ───────────────────────────────────────── */}
      {phase === 'ended' && (
        <div className="section">
          <div className="container" style={{ maxWidth: 600 }}>
            <div className="card" style={{ textAlign: 'center', padding: 40 }}>
              <div style={{ color: '#059669', marginBottom: 14, display: 'flex', justifyContent: 'center' }}>
                <CheckCircle2 size={46} />
              </div>
              <h2 style={{ marginBottom: 8 }}>You left the consultation</h2>
              <p style={{ color: 'var(--color-gray-500)', marginBottom: 24, lineHeight: 1.6 }}>
                If you left by mistake, tap Rejoin Call while your doctor is still in the room. Once your doctor finalizes and signs your digital e-Prescription, it will appear under your Health Records and arrive via email.
              </p>

              <div style={{ display: 'flex', gap: 12, justifyContent: 'center', flexWrap: 'wrap' }}>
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
                  className="btn btn-primary"
                  onClick={() => router.push('/dashboard/patient')}
                >
                  <Video size={16} /> Back to Patient Dashboard
                </button>
                <button
                  type="button"
                  className="btn btn-secondary"
                  onClick={() => router.push('/consultation')}
                >
                  Book Another Consultation
                </button>
              </div>
            </div>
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
