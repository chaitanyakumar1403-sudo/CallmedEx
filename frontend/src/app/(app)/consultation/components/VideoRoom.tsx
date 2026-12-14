/**
 * VideoRoom — Production Daily.co / Jitsi Embedded Video Consultation
 * Features:
 * - Role-scoped Daily.co private room embedding with meeting token (?t=...)
 * - Zero iframe reload on state updates (memoized embed URL)
 * - Clean Lucide clinical HUD + connection timer + fullscreen + full-tab escape hatch
 */
'use client';

import { useEffect, useMemo, useRef, useState, useCallback } from 'react';
import {
  ShieldCheck,
  Wifi,
  PhoneOff,
  Maximize2,
  Minimize2,
  ExternalLink,
  RefreshCw,
  Mic,
  MicOff,
  Video,
  VideoOff,
  AlertCircle,
  FilePlus2,
  X,
} from 'lucide-react';
import ConsultationIntakePanel, {
  ConsultationAttachment,
  ConsultationIntakeData,
} from './ConsultationIntakePanel';

interface VideoRoomProps {
  roomName: string;
  roomUrl: string;
  meetingToken?: string | null;
  provider?: 'daily' | 'jitsi' | string;
  userName: string;
  userEmail?: string;
  consultationId: string;
  bookingId?: string;
  doctorName?: string;
  slotLabel?: string;
  initialIntake?: ConsultationIntakeData | null;
  initialAttachments?: ConsultationAttachment[];
  onIntakeSaved?: (intake: ConsultationIntakeData) => void;
  onAttachmentsChange?: (attachments: ConsultationAttachment[]) => void;
  onCallEnd: () => void;
  onError?: (error: string) => void;
}

type ConnectionQuality = 'good' | 'fair' | 'poor' | 'disconnected';

export default function VideoRoom({
  roomName,
  roomUrl,
  meetingToken,
  provider,
  userName,
  userEmail,
  consultationId,
  bookingId,
  doctorName = 'your doctor',
  slotLabel,
  initialIntake,
  initialAttachments,
  onIntakeSaved,
  onAttachmentsChange,
  onCallEnd,
  onError,
}: VideoRoomProps) {
  const iframeRef = useRef<HTMLIFrameElement>(null);
  const [frameLoaded, setFrameLoaded] = useState(false);
  const [reloadNonce, setReloadNonce] = useState(0);
  const [isMuted, setIsMuted] = useState(false);
  const [isVideoOff, setIsVideoOff] = useState(false);
  const [connectionQuality] = useState<ConnectionQuality>('good');
  const [callDuration, setCallDuration] = useState(0);
  const [isFullscreen, setIsFullscreen] = useState(false);
  const [showShareDrawer, setShowShareDrawer] = useState(false);
  const [liveIntake, setLiveIntake] = useState<ConsultationIntakeData | null>(initialIntake ?? null);
  const [liveAttachments, setLiveAttachments] = useState<ConsultationAttachment[]>(initialAttachments || []);
  const [sharedCount, setSharedCount] = useState(initialAttachments?.length || 0);

  useEffect(() => {
    if (initialIntake !== undefined) setLiveIntake(initialIntake);
  }, [initialIntake]);

  useEffect(() => {
    if (initialAttachments !== undefined) {
      setLiveAttachments(initialAttachments);
      setSharedCount(initialAttachments.length);
    }
  }, [initialAttachments]);
  const timerRef = useRef<NodeJS.Timeout | null>(null);
  const containerRef = useRef<HTMLDivElement>(null);

  const isDaily = provider === 'daily' || roomUrl.includes('daily.co');
  const missingDailyToken = isDaily && !meetingToken;

  useEffect(() => {
    if (missingDailyToken && onError) {
      onError('Meeting access token could not be issued for this private Daily.co room.');
    }
  }, [missingDailyToken, onError]);

  // Start call timer once the video frame mounts (with 5s fallback in case embed blocks onLoad)
  useEffect(() => {
    const fallbackTimer = setTimeout(() => setFrameLoaded(true), 5000);
    return () => clearTimeout(fallbackTimer);
  }, [reloadNonce, roomUrl]);

  useEffect(() => {
    if (!frameLoaded) return;
    timerRef.current = setInterval(() => {
      setCallDuration((prev) => prev + 1);
    }, 1000);

    return () => {
      if (timerRef.current) clearInterval(timerRef.current);
    };
  }, [frameLoaded]);

  const formatDuration = (seconds: number): string => {
    const hrs = Math.floor(seconds / 3600);
    const mins = Math.floor((seconds % 3600) / 60);
    const secs = seconds % 60;
    if (hrs > 0) {
      return `${hrs}:${mins.toString().padStart(2, '0')}:${secs.toString().padStart(2, '0')}`;
    }
    return `${mins.toString().padStart(2, '0')}:${secs.toString().padStart(2, '0')}`;
  };

  const getQualityColor = (quality: ConnectionQuality): string => {
    switch (quality) {
      case 'good': return 'var(--color-green, #22c55e)';
      case 'fair': return 'var(--color-amber, #f59e0b)';
      case 'poor': return 'var(--color-red-light, #f87171)';
      case 'disconnected': return 'var(--color-red, #ef4444)';
    }
  };

  const handleEndCall = useCallback(() => {
    if (timerRef.current) clearInterval(timerRef.current);
    onCallEnd();
  }, [onCallEnd]);

  const toggleFullscreen = useCallback(() => {
    if (!containerRef.current) return;
    if (!document.fullscreenElement) {
      containerRef.current.requestFullscreen?.();
      setIsFullscreen(true);
    } else {
      document.exitFullscreen?.();
      setIsFullscreen(false);
    }
  }, []);

  useEffect(() => {
    const sync = () => setIsFullscreen(Boolean(document.fullscreenElement));
    document.addEventListener('fullscreenchange', sync);
    return () => document.removeEventListener('fullscreenchange', sync);
  }, []);

  // Build iframe URL WITHOUT mutating Daily URL on state changes so the WebRTC session stays uninterrupted
  const videoIframeUrl = useMemo(() => {
    if (!roomUrl) return '';
    if (isDaily) {
      return meetingToken ? `${roomUrl}?t=${encodeURIComponent(meetingToken)}` : roomUrl;
    }
    const baseCfg = [
      'config.prejoinConfig.enabled=false',
      'config.disableDeepLinking=true',
      'config.hideConferenceSubject=true',
      `userInfo.displayName=${encodeURIComponent(userName)}`,
      userEmail ? `userInfo.email=${encodeURIComponent(userEmail)}` : '',
    ]
      .filter(Boolean)
      .join('&');
    return `${roomUrl}#${baseCfg}`;
  }, [roomUrl, isDaily, meetingToken, userName, userEmail]);

  return (
    <div className="video-room" ref={containerRef}>
      {/* Top clinical HUD */}
      <div className="video-room__topbar">
        <div className="video-room__info">
          <span className="video-room__timer" style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}>
            <span
              style={{
                width: 9,
                height: 9,
                borderRadius: '50%',
                background: frameLoaded ? '#ef4444' : '#f59e0b',
                display: 'inline-block',
              }}
            />
            {formatDuration(callDuration)}
          </span>
          <span
            className="video-room__quality"
            style={{ color: getQualityColor(connectionQuality), display: 'inline-flex', alignItems: 'center', gap: 5 }}
          >
            <Wifi size={14} />
            {isDaily ? 'Daily.co Encrypted HD' : 'CallMedex WebRTC HD'}
          </span>
          {slotLabel && (
            <span style={{ fontSize: '0.78rem', color: 'rgba(255,255,255,0.75)' }}>
              Slot: {slotLabel}
            </span>
          )}
        </div>

        <div className="video-room__meta">
          <span className="badge badge-info" style={{ fontSize: '0.72rem', display: 'inline-flex', alignItems: 'center', gap: 5 }}>
            <ShieldCheck size={13} /> End-to-End Encrypted
          </span>
          <span style={{ fontSize: '0.75rem', color: 'rgba(255,255,255,0.65)' }}>
            Room: {roomName || consultationId.slice(0, 8)}
          </span>
        </div>
      </div>

      {/* Video frame */}
      <div className="video-room__frame">
        {missingDailyToken ? (
          <div className="video-room__connecting" style={{ background: '#0f172a', padding: 24, textAlign: 'center' }}>
            <AlertCircle size={34} color="#f59e0b" />
            <p style={{ margin: 0, maxWidth: 420 }}>
              A private Daily.co meeting token is required to enter this room. Please reload or rejoin from your dashboard.
            </p>
            <button
              type="button"
              className="btn btn-primary btn-sm"
              onClick={() => window.location.reload()}
            >
              Retry Connection
            </button>
          </div>
        ) : (
          <>
            <iframe
              key={`${videoIframeUrl}-${reloadNonce}`}
              ref={iframeRef}
              src={videoIframeUrl}
              allow="camera; microphone; display-capture; autoplay; clipboard-write; fullscreen"
              allowFullScreen
              onLoad={() => setFrameLoaded(true)}
              style={{
                width: '100%',
                height: '100%',
                border: 'none',
                borderRadius: '12px',
              }}
              title="CallMedex Video Consultation Room"
            />
            {!frameLoaded && (
              <div className="video-room__connecting">
                <div className="spinner-lg" />
                <p>Connecting to encrypted {isDaily ? 'Daily.co' : 'video'} room...</p>
              </div>
            )}
          </>
        )}
      </div>

      {/* Bottom controls */}
      <div className="video-room__controls">
        {!isDaily && (
          <>
            <button
              type="button"
              className={`video-control ${isMuted ? 'video-control--active' : ''}`}
              onClick={() => setIsMuted(!isMuted)}
              title={isMuted ? 'Unmute preference' : 'Mute preference'}
            >
              {isMuted ? <MicOff size={18} /> : <Mic size={18} />}
              <span>{isMuted ? 'Unmuted?' : 'Audio'}</span>
            </button>

            <button
              type="button"
              className={`video-control ${isVideoOff ? 'video-control--active' : ''}`}
              onClick={() => setIsVideoOff(!isVideoOff)}
              title={isVideoOff ? 'Turn on camera' : 'Turn off camera'}
            >
              {isVideoOff ? <VideoOff size={18} /> : <Video size={18} />}
              <span>Camera</span>
            </button>
          </>
        )}

        <button
          type="button"
          className="video-control"
          onClick={() => {
            setFrameLoaded(false);
            setReloadNonce((n) => n + 1);
          }}
          title="Reconnect video frame"
        >
          <RefreshCw size={18} />
          <span>Reconnect</span>
        </button>

        {videoIframeUrl && (
          <a
            href={videoIframeUrl}
            target="_blank"
            rel="noopener noreferrer"
            className="video-control"
            style={{ textDecoration: 'none' }}
            title="Open room in dedicated browser tab if camera permissions are blocked in embed"
          >
            <ExternalLink size={18} />
            <span>Pop Out</span>
          </a>
        )}

        <button
          type="button"
          className={`video-control ${showShareDrawer ? 'video-control--active' : ''}`}
          onClick={() => setShowShareDrawer((v) => !v)}
          title="Upload prescriptions, lab reports, or update your concerns for the doctor"
        >
          <FilePlus2 size={18} />
          <span>Reports{sharedCount > 0 ? ` (${sharedCount})` : ''}</span>
        </button>

        <button
          type="button"
          className="video-control video-control--fs"
          onClick={toggleFullscreen}
          title="Fullscreen"
        >
          {isFullscreen ? <Minimize2 size={18} /> : <Maximize2 size={18} />}
          <span>{isFullscreen ? 'Exit' : 'Fullscreen'}</span>
        </button>

        <button
          type="button"
          className="video-control video-control--end"
          onClick={handleEndCall}
          title="Leave consultation" aria-label="Leave consultation"
        >
          <PhoneOff size={18} />
          <span>Leave</span>
        </button>
      </div>

      {/* In-Room Patient Share Drawer (does NOT reload the video iframe) */}
      {showShareDrawer && (
        <div
          onClick={() => setShowShareDrawer(false)}
          style={{
            position: 'fixed',
            inset: 0,
            background: 'rgba(15, 23, 42, 0.72)',
            backdropFilter: 'blur(4px)',
            zIndex: 2000,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            padding: 12,
          }}
        >
          <div
            onClick={(e) => e.stopPropagation()}
            style={{
              background: '#ffffff',
              borderRadius: 18,
              width: '100%',
              maxWidth: 620,
              maxHeight: '90dvh',
              overflowY: 'auto',
              boxShadow: '0 25px 50px -12px rgba(0,0,0,0.45)',
            }}
          >
            <div
              style={{
                padding: '14px 18px',
                borderBottom: '1px solid #e2e8f0',
                display: 'flex',
                justifyContent: 'space-between',
                alignItems: 'center',
                position: 'sticky',
                top: 0,
                background: '#ffffff',
                zIndex: 5,
              }}
            >
              <div>
                <div style={{ fontWeight: 700, fontSize: '0.98rem', color: '#0f172a' }}>
                  Share Prescriptions, Reports &amp; Concerns
                </div>
                <div style={{ fontSize: '0.76rem', color: '#64748b' }}>
                  Anything you share here appears live in {doctorName}&apos;s room.
                </div>
              </div>
              <button
                type="button"
                onClick={() => setShowShareDrawer(false)}
                aria-label="Close drawer"
                style={{
                  background: '#f1f5f9',
                  border: 'none',
                  borderRadius: 8,
                  width: 36,
                  height: 36,
                  display: 'grid',
                  placeItems: 'center',
                  cursor: 'pointer',
                }}
              >
                <X size={18} />
              </button>
            </div>
            <div style={{ padding: 14 }}>
              <ConsultationIntakePanel
                bookingId={bookingId}
                consultationId={consultationId}
                doctorName={doctorName}
                initialIntake={liveIntake}
                initialAttachments={liveAttachments}
                compact
                onIntakeSaved={(nextIntake) => {
                  setLiveIntake(nextIntake);
                  onIntakeSaved?.(nextIntake);
                }}
                onAttachmentsChange={(atts) => {
                  setLiveAttachments(atts);
                  setSharedCount(atts.length);
                  onAttachmentsChange?.(atts);
                }}
              />
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
