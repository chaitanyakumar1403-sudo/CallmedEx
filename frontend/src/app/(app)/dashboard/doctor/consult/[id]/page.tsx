"use client";

import { useState, useEffect, use, useRef, useCallback } from "react";
import { useRouter } from "next/navigation";
import {
  Video,
  PhoneOff,
  Mic,
  MicOff,
  FileText,
  Stethoscope,
  ShieldCheck,
  CheckCircle2,
  Clock,
  Printer,
  Send,
  Activity,
  User,
  Heart,
  Thermometer,
  ChevronRight,
  ArrowLeft,
  Mail,
  Phone,
  AlertCircle,
  Pill,
  RefreshCw,
  Paperclip,
  ExternalLink,
  X,
  Syringe,
} from "lucide-react";
import { toast } from "sonner";
import { formatDoctorName, prescriberRegNumber, REG_MISSING_MESSAGE } from "@/lib/prescriber";
import ERxPad, { ERxMedicine } from "@/components/clinical/ERxPad";
import { telemedAPI } from "@/lib/api";

type CheckLevel = "ok" | "warn" | "fail" | "pending";
interface ReadinessCheck { level: CheckLevel; detail: string }

type PrescribedMedicine = ERxMedicine;

export default function DoctorConsultationRoom({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const resolvedParams = use(params);
  const router = useRouter();

  // Doctor & Session State
  const [doctorUser, setDoctorUser] = useState<any>(null);
  const [started, setStarted] = useState(false);
  const [videoUrl, setVideoUrl] = useState("");
  const [meetingToken, setMeetingToken] = useState<string | null>(null);
  const [slotDisplayIst, setSlotDisplayIst] = useState<string>("");
  const [roomError, setRoomError] = useState<string>("");
  const [isBookingContext, setIsBookingContext] = useState<boolean>(false);
  const [consultId, setConsultId] = useState("");
  const [status, setStatus] = useState("");
  const [aiAnalysis, setAiAnalysis] = useState<any>(null);
  const [activeRightTab, setActiveRightTab] = useState<"scribe" | "erx" | "history">("scribe");

  // Live Scribe & Speech Recognition
  const [transcript, setTranscript] = useState("");
  const [isRecording, setIsRecording] = useState(false);
  const recognitionRef = useRef<any>(null);
  const isRecordingRef = useRef(false);
  useEffect(() => {
    isRecordingRef.current = isRecording;
  }, [isRecording]);

  // e-Prescription Form State
  // Start empty: a pre-filled diagnosis/drug would be issued to every patient
  // whose doctor concludes without editing the pad.
  const [diagnosis, setDiagnosis] = useState("");
  const [clinicalNotes, setClinicalNotes] = useState("");
  const [medicines, setMedicines] = useState<PrescribedMedicine[]>([]);
  const [pendingDraftMed, setPendingDraftMed] = useState<PrescribedMedicine | null>(null);
  const [clearDraftSignal, setClearDraftSignal] = useState(0);
  const [orderedLabTests, setOrderedLabTests] = useState<string[]>([]);
  const [advice, setAdvice] = useState<string[]>([]);
  const [followupDays, setFollowupDays] = useState<number | null>(null);
  const [vitalsRecorded, setVitalsRecorded] = useState<Record<string, string>>({});

  // Patient Pre-Intake, Uploaded Prescriptions/Reports & Real EHR
  const [patientIntake, setPatientIntake] = useState<any>(null);
  const [patientAttachments, setPatientAttachments] = useState<any[]>([]);
  const [patientEhr, setPatientEhr] = useState<{ past_consultations: any[]; lab_reports: any[]; ai_analyses: any[] }>({
    past_consultations: [],
    lab_reports: [],
    ai_analyses: [],
  });
  const [previewAttachment, setPreviewAttachment] = useState<any>(null);

  // Consulting Patient Demographics & Email
  const [patientData, setPatientData] = useState<{
    name: string;
    email: string;
    phone: string;
    age: string;
    gender: string;
    uhid: string;
    symptoms: string;
    allergies: string;
    medications: string;
  }>({
    name: "Consulting Patient",
    email: "",
    phone: "",
    age: "Adult",
    gender: "Not specified",
    uhid: `CM-2026-${resolvedParams.id.slice(0, 5).toUpperCase()}`,
    symptoms: "Virtual consultation requested",
    allergies: "Not recorded",
    medications: "Not recorded",
  });
  const [patientEmailInput, setPatientEmailInput] = useState("");
  const [isSendingRxEmail, setIsSendingRxEmail] = useState(false);
  const [rxEmailSent, setRxEmailSent] = useState(false);
  const [rxEmailError, setRxEmailError] = useState("");

  // Read authenticated Doctor details on mount
  useEffect(() => {
    try {
      const stored = localStorage.getItem("user");
      if (stored) {
        const u = JSON.parse(stored);
        setDoctorUser(u);
      }
    } catch {
      // ignore
    }
  }, []);

  // The signed-in provider's real profile — name, qualification, registration
  // number and verification status. localStorage "user" carries none of these.
  const [doctorProfile, setDoctorProfile] = useState<any>(null);
  const [profileError, setProfileError] = useState(false);
  useEffect(() => {
    const token = localStorage.getItem("token");
    if (!token) return;
    const apiBase = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
    fetch(`${apiBase}/api/auth/me`, { headers: { Authorization: `Bearer ${token}` } })
      .then((r) => r.json())
      .then((d) => {
        if (d?.success && d.data) setDoctorProfile(d.data);
        else setProfileError(true);
      })
      .catch(() => setProfileError(true));
  }, []);

  // Readiness checks — each reflects something actually measured in this browser.
  const [mediaCheck, setMediaCheck] = useState<ReadinessCheck>({ level: "pending", detail: "Checking camera and microphone…" });
  const [networkCheck, setNetworkCheck] = useState<ReadinessCheck>({ level: "pending", detail: "Measuring connection…" });
  const [scribeSupported, setScribeSupported] = useState<boolean | null>(null);

  const checkMedia = useCallback(async () => {
    if (typeof navigator === "undefined" || !navigator.mediaDevices?.enumerateDevices) {
      setMediaCheck({ level: "fail", detail: "This browser can't access a camera here. Use a current Chrome, Edge or Safari over HTTPS." });
      return;
    }
    try {
      const devices = await navigator.mediaDevices.enumerateDevices();
      const hasCam = devices.some((d) => d.kind === "videoinput");
      const hasMic = devices.some((d) => d.kind === "audioinput");
      if (!hasCam || !hasMic) {
        const missing = !hasCam && !hasMic ? "camera or microphone" : !hasCam ? "camera" : "microphone";
        setMediaCheck({ level: "fail", detail: `No ${missing} detected. Connect one and run the checks again.` });
        return;
      }
      const permission = async (name: string) => {
        try {
          return (await navigator.permissions.query({ name } as PermissionDescriptor)).state;
        } catch {
          return "unknown";
        }
      };
      const [cam, mic] = await Promise.all([permission("camera"), permission("microphone")]);
      // Device labels are only exposed once access has been granted.
      const labelled = devices.some((d) => d.kind === "videoinput" && d.label);
      if (cam === "denied" || mic === "denied") {
        setMediaCheck({ level: "fail", detail: "Camera or microphone access is blocked. Allow it in this site's browser settings." });
      } else if (labelled || (cam === "granted" && mic === "granted")) {
        setMediaCheck({ level: "ok", detail: "Camera and microphone detected, access allowed." });
      } else {
        setMediaCheck({ level: "warn", detail: "Camera and microphone detected. Test them now or allow access when the browser asks." });
      }
    } catch {
      setMediaCheck({ level: "fail", detail: "Couldn't read your media devices." });
    }
  }, []);

  const testMedia = useCallback(async () => {
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ video: true, audio: true });
      stream.getTracks().forEach((t) => t.stop());
    } catch {
      // checkMedia reports the resulting state (denied / missing)
    }
    checkMedia();
  }, [checkMedia]);

  const checkNetwork = useCallback(async () => {
    if (typeof navigator !== "undefined" && navigator.onLine === false) {
      setNetworkCheck({ level: "fail", detail: "You're offline." });
      return;
    }
    setNetworkCheck({ level: "pending", detail: "Measuring connection…" });
    const apiBase = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
    const ping = async () => {
      const t0 = performance.now();
      const res = await fetch(`${apiBase}/api/health`, { cache: "no-store" });
      return { ok: res.ok, status: res.status, ms: Math.round(performance.now() - t0) };
    };
    try {
      // The first request pays for connection setup; the second is the real round-trip.
      await ping();
      const r = await ping();
      if (!r.ok) setNetworkCheck({ level: "warn", detail: `CallMedex servers returned an error (${r.status}).` });
      else if (r.ms < 400) setNetworkCheck({ level: "ok", detail: `${r.ms} ms round-trip to CallMedex servers.` });
      else setNetworkCheck({ level: "warn", detail: `${r.ms} ms round-trip — video may lag or freeze.` });
    } catch {
      setNetworkCheck({ level: "fail", detail: "Can't reach CallMedex servers." });
    }
  }, []);

  useEffect(() => {
    checkMedia();
    checkNetwork();
    setScribeSupported(
      typeof window !== "undefined" &&
        Boolean((window as any).SpeechRecognition || (window as any).webkitSpeechRecognition)
    );
  }, [checkMedia, checkNetwork]);

  // Fetch Consulting Patient Details
  useEffect(() => {
    const fetchPatientDetails = async () => {
      if (!resolvedParams.id || resolvedParams.id === "instant") return;
      try {
        const token = localStorage.getItem("token");
        const apiBase = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

        // 1. Try unified telemed booking context first (resolves patient, slot timing, and shared Daily room)
        const ctxRes = await fetch(`${apiBase}/api/telemed/booking/${resolvedParams.id}/context`, {
          headers: token ? { Authorization: `Bearer ${token}` } : {},
        });
        if (ctxRes.ok) {
          const ctxData = await ctxRes.json();
          if (ctxData?.success && ctxData.booking) {
            setIsBookingContext(true);
            const p = ctxData.patient || {};
            const b = ctxData.booking || {};
            const t = ctxData.timing || {};
            setPatientData((prev) => ({
              ...prev,
              name: p.name || prev.name,
              email: p.email || prev.email,
              phone: p.mobile || prev.phone,
              age: p.age ? `${p.age} Yrs` : prev.age,
              gender: p.gender ? p.gender.charAt(0).toUpperCase() + p.gender.slice(1) : prev.gender,
              uhid: `CM-2026-${b.id.slice(0, 5).toUpperCase()}`,
              symptoms: ctxData.intake?.symptoms || b.notes || prev.symptoms,
              allergies: ctxData.intake?.allergies || prev.allergies,
              medications: ctxData.intake?.active_medications || prev.medications,
            }));
            if (ctxData.intake) setPatientIntake(ctxData.intake);
            if (Array.isArray(ctxData.attachments)) setPatientAttachments(ctxData.attachments);
            if (ctxData.ehr) setPatientEhr(ctxData.ehr);
            if (p.email) setPatientEmailInput(p.email);
            if (t.slot_display_ist) setSlotDisplayIst(t.slot_display_ist);
            if (ctxData.active_room?.consultation_id) {
              setConsultId(ctxData.active_room.consultation_id);
              const rawUrl = ctxData.active_room.video_url || "";
              const tok = ctxData.active_room.meeting_token || null;
              setMeetingToken(tok);
              setVideoUrl(rawUrl && tok && rawUrl.includes("daily.co") ? `${rawUrl}?t=${encodeURIComponent(tok)}` : rawUrl);
              setStatus("Patient already opened room — click Launch to join the exact same room.");
            }
            return;
          }
        }

        // 2. Fallback to generic booking endpoint
        const bRes = await fetch(`${apiBase}/api/bookings/${resolvedParams.id}`, {
          headers: token ? { Authorization: `Bearer ${token}` } : {},
        });
        if (bRes.ok) {
          const bData = await bRes.json();
          if (bData.success && bData.data) {
            setIsBookingContext(true);
            const b = bData.data;
            const pName = b.patient_name || b.patient?.full_name || "Patient";
            const pEmail = b.patient_email || b.patient?.email || "";
            const pPhone = b.patient_mobile || b.patient?.mobile || b.patient?.phone || "";
            const pAge = b.patient_age ? `${b.patient_age} Yrs` : "Adult";
            const pGender = b.patient_gender
              ? b.patient_gender.charAt(0).toUpperCase() + b.patient_gender.slice(1)
              : "Not specified";
            const pSymptoms = b.symptoms || b.notes || "Virtual consultation requested";

            setPatientData((prev) => ({
              ...prev,
              name: pName,
              email: pEmail,
              phone: pPhone,
              age: pAge,
              gender: pGender,
              uhid: `CM-2026-${b.id.slice(0, 5).toUpperCase()}`,
              symptoms: pSymptoms,
            }));

            if (pEmail) {
              setPatientEmailInput(pEmail);
            }
            return;
          }
        }

        // 3. Fallback to room details endpoint (when opened via Waiting Queue consultation ID)
        const rRes = await fetch(`${apiBase}/api/telemed/room/${resolvedParams.id}`, {
          headers: token ? { Authorization: `Bearer ${token}` } : {},
        });
        if (rRes.ok) {
          const rData = await rRes.json();
          if (rData.success) {
            const rEmail = rData.patient_email || "";
            setConsultId(rData.consultation_id || resolvedParams.id);
            const rawUrl = rData.video_url || "";
            const tok = rData.meeting_token || null;
            setMeetingToken(tok);
            setVideoUrl(rawUrl && tok && rawUrl.includes("daily.co") ? `${rawUrl}?t=${encodeURIComponent(tok)}` : rawUrl);
            if (rData.timing?.slot_display_ist) setSlotDisplayIst(rData.timing.slot_display_ist);
            setPatientData((prev) => ({
              ...prev,
              name: rData.patient_name || prev.name,
              email: rEmail || prev.email,
              phone: rData.patient_mobile || prev.phone,
              age: rData.patient_age ? `${rData.patient_age} Yrs` : prev.age,
              gender: rData.patient_gender ? rData.patient_gender.charAt(0).toUpperCase() + rData.patient_gender.slice(1) : prev.gender,
              symptoms: rData.intake?.symptoms || prev.symptoms,
              allergies: rData.intake?.allergies || prev.allergies,
              medications: rData.intake?.active_medications || prev.medications,
            }));
            if (rData.intake) setPatientIntake(rData.intake);
            if (Array.isArray(rData.attachments)) setPatientAttachments(rData.attachments);
            if (rData.ehr) setPatientEhr(rData.ehr);
            if (rEmail) {
              setPatientEmailInput(rEmail);
            }
            return;
          }
        }

        // 4. Fallback to direct patient context (when opened from Doctor Patients list by patient_id)
        const pCtx = await telemedAPI.getPatientContext(resolvedParams.id).catch(() => null);
        if (pCtx?.success && pCtx.patient) {
          const p = pCtx.patient;
          setPatientData((prev) => ({
            ...prev,
            name: p.name || prev.name,
            email: p.email || prev.email,
            phone: p.mobile || prev.phone,
            age: p.age ? `${p.age} Yrs` : prev.age,
            gender: p.gender ? p.gender.charAt(0).toUpperCase() + p.gender.slice(1) : prev.gender,
          }));
          if (p.email) setPatientEmailInput(p.email);
          if (Array.isArray(pCtx.attachments)) setPatientAttachments(pCtx.attachments);
          if (pCtx.ehr) setPatientEhr(pCtx.ehr);
        }
      } catch {
        // keep fallback state
      }
    };

    fetchPatientDetails();
  }, [resolvedParams.id]);

  // Web Speech API Initialization
  useEffect(() => {
    if (typeof window !== "undefined") {
      const SpeechRecognition =
        (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition;
      if (SpeechRecognition) {
        recognitionRef.current = new SpeechRecognition();
        recognitionRef.current.continuous = true;
        recognitionRef.current.interimResults = true;
        recognitionRef.current.lang = "en-IN";

        recognitionRef.current.onresult = (event: any) => {
          let currentTranscript = "";
          for (let i = event.resultIndex; i < event.results.length; ++i) {
            if (event.results[i].isFinal) {
              currentTranscript += event.results[i][0].transcript + " ";
            }
          }
          if (currentTranscript) {
            setTranscript((prev) => prev + currentTranscript);
          }
        };

        recognitionRef.current.onerror = (event: any) => {
          console.warn("Speech recognition warning/error:", event.error);
        };
      }
    }

    return () => {
      if (recognitionRef.current && isRecordingRef.current) {
        try {
          recognitionRef.current.stop();
        } catch {
          // ignore
        }
      }
    };
  }, []);

  const doctorName = formatDoctorName(doctorProfile?.full_name || doctorUser?.full_name, "Doctor");
  const doctorDegree = [doctorProfile?.qualification, doctorProfile?.specialization].filter(Boolean).join(" · ");
  const regNumber = prescriberRegNumber(doctorProfile);
  const isVerified = String(doctorProfile?.verification_status || "").toLowerCase() === "verified";
  const regCheck: ReadinessCheck = profileError
    ? { level: "fail", detail: "Couldn't load your profile. Refresh the page." }
    : !doctorProfile
    ? { level: "pending", detail: "Loading your profile…" }
    : !regNumber
    ? { level: "fail", detail: "Not on file — add it in Doctor Profile before issuing e-prescriptions." }
    : isVerified
    ? { level: "ok", detail: `${regNumber} · verified by CallMedex` }
    : { level: "warn", detail: `${regNumber} · verification pending` };
  const scribeCheck: ReadinessCheck =
    scribeSupported === null
      ? { level: "pending", detail: "Checking browser support…" }
      : scribeSupported
      ? { level: "ok", detail: "Browser speech recognition is available for live notes." }
      : { level: "warn", detail: "Not supported in this browser — use Chrome or Edge, or type notes manually." };
  const doctorId = doctorUser?.id || "doc-callmedex-active";

  const prevAttachIdsRef = useRef<Set<string>>(new Set());
  useEffect(() => {
    for (const a of patientAttachments) {
      if (a?.id) prevAttachIdsRef.current.add(a.id);
    }
  }, [patientAttachments]);

  // Live poll patient-uploaded prescriptions/reports & concerns every 8s during staging/call
  useEffect(() => {
    if (aiAnalysis || (!consultId && !isBookingContext)) return;
    const poll = () => {
      telemedAPI
        .getIntake(consultId ? { consultationId: consultId } : { bookingId: resolvedParams.id })
        .then((res) => {
          if (res?.intake) {
            setPatientIntake(res.intake);
            setPatientData((prev) => ({
              ...prev,
              symptoms: res.intake.symptoms || prev.symptoms,
              allergies: res.intake.allergies || prev.allergies,
              medications: res.intake.active_medications || prev.medications,
            }));
          }
          if (Array.isArray(res?.attachments)) {
            const newlyArrived = res.attachments.filter((a: any) => a?.id && !prevAttachIdsRef.current.has(a.id));
            if (newlyArrived.length > 0 && started) {
              toast.info(`Patient uploaded ${newlyArrived.length} new document(s) — open "Files & EHR" tab to review.`);
            }
            setPatientAttachments(res.attachments);
          }
          if (res?.ehr) setPatientEhr(res.ehr);
        })
        .catch(() => {});
    };
    const t = setInterval(poll, 8000);
    return () => clearInterval(t);
  }, [aiAnalysis, consultId, isBookingContext, resolvedParams.id, started]);

  const handleSendRxEmail = async () => {
    const targetEmail = (patientEmailInput || patientData.email || "").trim();
    if (!targetEmail || !targetEmail.includes("@")) {
      setRxEmailError("A valid patient email is mandatory to transmit the digital e-Prescription.");
      return;
    }

    if (!regNumber) {
      setRxEmailError(REG_MISSING_MESSAGE);
      return;
    }

    setIsSendingRxEmail(true);
    setRxEmailError("");
    try {
      const token = localStorage.getItem("token");
      const apiBase = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
      const medsToSend = aiAnalysis?.medicines?.length ? aiAnalysis.medicines : medicines;
      const labsToSend = aiAnalysis?.lab_tests?.length ? aiAnalysis.lab_tests : orderedLabTests;
      const res = await fetch(`${apiBase}/api/telemed/send-rx-email`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify({
          patient_email: targetEmail,
          patient_name: patientData.name || "Patient",
          doctor_name: doctorName,
          doctor_qualification: doctorDegree,
          diagnosis: aiAnalysis?.diagnosis || diagnosis,
          medicines: medsToSend.map((m: any) => ({
            name: m.generic_name || m.name,
            generic_name: m.generic_name || m.name,
            form: m.form || "Tablet",
            route: m.route || "Oral",
            dose: m.dosage || m.dose,
            freq: m.frequency || m.freq,
            days: m.duration || m.days,
            notes: m.instructions || m.notes || "",
          })),
          lab_tests: labsToSend,
          clinical_notes: aiAnalysis?.clinical_notes || aiAnalysis?.summary || clinicalNotes,
          advice: aiAnalysis?.advice || advice,
          requires_followup: followupDays !== null ? true : aiAnalysis?.requires_followup,
          followup_in_days: followupDays ?? aiAnalysis?.followup_in_days ?? null,
          vitals_recorded: vitalsRecorded,
          consultation_id: consultId || (resolvedParams.id !== "instant" ? resolvedParams.id : undefined),
          booking_id: isBookingContext ? resolvedParams.id : undefined,
        }),
      });

      const data = await res.json();
      if (res.ok && data.success) {
        if (data.email_sent === false) {
          setRxEmailSent(false);
          setRxEmailError(data.message || "Saved to Patient Dashboard, but email delivery could not be confirmed.");
          setStatus(`e-Prescription saved to Patient Dashboard (email delivery unconfirmed).`);
        } else {
          setRxEmailSent(true);
          setStatus(`e-Prescription successfully delivered to ${targetEmail} & saved to Patient Dashboard`);
        }
      } else {
        setRxEmailError(data.detail || "Failed to dispatch e-prescription email.");
      }
    } catch (err: any) {
      setRxEmailError(err.message || "Network error dispatching e-prescription email.");
    } finally {
      setIsSendingRxEmail(false);
    }
  };

  const startConsultation = async () => {
    setRoomError("");
    setStatus("Connecting to encrypted Daily.co clinical video room...");
    try {
      const token = localStorage.getItem("token");
      const apiBase = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
      const isInstant = resolvedParams.id === "instant";

      let activeConsultId = consultId;
      let embedUrl = videoUrl;

      if (!activeConsultId || !embedUrl) {
        const res = await fetch(`${apiBase}/api/telemed/start`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Authorization: `Bearer ${token}`,
          },
          body: JSON.stringify({
            doctor_id: doctorId || undefined,
            consent_given: true,
            booking_id: !isInstant && isBookingContext ? resolvedParams.id : undefined,
            patient_id: !isInstant && !isBookingContext ? resolvedParams.id : undefined,
          }),
        });

        const data = await res.json();
        if (!res.ok || !data.success || !data.video_url) {
          const msg = data?.detail || data?.message || "Unable to open Daily.co video room.";
          setRoomError(msg);
          setStatus(msg);
          return;
        }
        activeConsultId = data.consultation_id;
        setConsultId(activeConsultId);
        const tok = data.meeting_token || null;
        setMeetingToken(tok);
        embedUrl = data.video_url.includes("daily.co") && tok
          ? `${data.video_url}?t=${encodeURIComponent(tok)}`
          : data.video_url;
      }

      await fetch(`${apiBase}/api/telemed/join/${activeConsultId}`, {
        method: "POST",
        headers: { Authorization: `Bearer ${token}` },
      }).catch(() => {});

      if (!patientData.email && activeConsultId) {
        telemedAPI.getRoomDetails(activeConsultId).then((rData) => {
          if (rData?.success) {
            setPatientData((prev) => ({
              ...prev,
              name: rData.patient_name || prev.name,
              email: rData.patient_email || prev.email,
              phone: rData.patient_mobile || prev.phone,
              age: rData.patient_age ? `${rData.patient_age} Yrs` : prev.age,
              gender: rData.patient_gender ? rData.patient_gender.charAt(0).toUpperCase() + rData.patient_gender.slice(1) : prev.gender,
            }));
            if (rData.patient_email) setPatientEmailInput(rData.patient_email);
            if (rData.intake) setPatientIntake(rData.intake);
            if (Array.isArray(rData.attachments)) setPatientAttachments(rData.attachments);
            if (rData.ehr) setPatientEhr(rData.ehr);
          }
        }).catch(() => {});
      }

      setVideoUrl(embedUrl);
      setStarted(true);
      setStatus("Live Consultation Active");

      // Auto-start speech-to-text scribe if supported
      if (recognitionRef.current) {
        try {
          recognitionRef.current.start();
          setIsRecording(true);
        } catch {
          // mic permission denied or already active
        }
      }
    } catch (err: any) {
      const msg = err?.message || "Network error starting video consultation.";
      setRoomError(msg);
      setStatus(msg);
    }
  };

  const finalizeConsultation = async () => {
    if (recognitionRef.current && isRecording) {
      try {
        recognitionRef.current.stop();
        setIsRecording(false);
      } catch {
        // ignore
      }
    }

    // Auto-include any pending typed medicine so doctor never loses an unclicked draft
    const finalMeds: PrescribedMedicine[] = pendingDraftMed?.generic_name?.trim()
      ? [...medicines, pendingDraftMed]
      : [...medicines];
    if (pendingDraftMed?.generic_name?.trim()) {
      setMedicines(finalMeds);
      setPendingDraftMed(null);
      setClearDraftSignal((n) => n + 1);
    }

    setStatus("Finalizing consultation & preparing signed e-Prescription...");
    try {
      const token = localStorage.getItem("token");
      const apiBase = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

      if (consultId) {
        await fetch(`${apiBase}/api/telemed/end`, {
          method: "POST",
          headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
          body: JSON.stringify({ consultation_id: consultId }),
        }).catch(() => {});
      }

      const rawSummary = [
        transcript.trim(),
        diagnosis ? `Diagnosis: ${diagnosis}` : "",
        clinicalNotes ? `Notes: ${clinicalNotes}` : "",
        finalMeds.length > 0
          ? `Medicines: ${finalMeds.map((m) => `${m.form || "Tab"} ${m.generic_name} ${m.dosage} ${m.frequency}`).join("; ")}`
          : "",
      ].filter(Boolean).join("\n");

      const targetEmail = (patientEmailInput || patientData.email || "").trim();
      const res = consultId ? await fetch(`${apiBase}/api/telemed/finalize`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify({
          consultation_id: consultId,
          raw_transcript: rawSummary || "Video consultation completed and reviewed by doctor.",
          diagnosis: diagnosis || undefined,
          medicines: finalMeds,
          lab_tests: orderedLabTests,
          clinical_notes: clinicalNotes || undefined,
          advice,
          requires_followup: followupDays !== null,
          followup_in_days: followupDays,
          vitals_recorded: vitalsRecorded,
          send_email: Boolean(targetEmail && targetEmail.includes("@") && regNumber),
          patient_email: targetEmail || undefined,
          patient_name: patientData.name || undefined,
        }),
      }) : null;

      const data = res ? await res.json().catch(() => ({})) : {};
      if (res && res.ok && data.success) {
        setAiAnalysis(data.ai_analysis || {
          summary: clinicalNotes || "Patient consulted via video. Plan recorded by attending clinician.",
          diagnosis: diagnosis,
          medicines: finalMeds,
          lab_tests: orderedLabTests,
          advice,
          requires_followup: followupDays !== null,
          followup_in_days: followupDays,
          generated_at: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
        });
        if (data.email_dispatched) {
          setRxEmailSent(true);
          setStatus(`Consultation concluded, saved to EHR, and e-Rx emailed to ${targetEmail}.`);
        } else {
          setStatus("Consultation concluded and e-Prescription saved to Patient Dashboard.");
        }
        return;
      }

      // If AI scribe service is unconfigured in dev (no GROQ_API_KEY), allow doctor's manually authored clinical chart + Rx dispatch cleanly
      setAiAnalysis({
        summary: clinicalNotes || "Clinical video consultation completed.",
        diagnosis: diagnosis,
        medicines: finalMeds,
        lab_tests: orderedLabTests,
        advice,
        requires_followup: followupDays !== null,
        followup_in_days: followupDays,
        generated_at: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
      });
      setStatus(data?.detail || "Call concluded — doctor clinical notes ready to send via email.");
    } catch {
      setAiAnalysis({
        summary: clinicalNotes || "Clinical video consultation completed.",
        diagnosis: diagnosis,
        medicines: finalMeds,
        lab_tests: orderedLabTests,
        advice,
        requires_followup: followupDays !== null,
        followup_in_days: followupDays,
        generated_at: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
        unsaved: true,
      });
      setStatus("Consultation completed.");
    }
  };

  return (
    <div
      style={{
        background: "var(--cm-surface-2)",
        minHeight: "100vh",
        color: "var(--cm-ink)",
        fontFamily: "var(--cm-font-ui)",
        paddingBottom: "48px",
      }}
    >
      {/* ── Top Telemedicine Status Bar (High-Precision Medical Workstation Header) ── */}
      <header
        className="cm-mc-chead"
        style={{
          borderBottom: "1px solid rgba(226, 232, 240, 0.8)",
          background: "rgba(255, 255, 255, 0.95)",
          backdropFilter: "blur(20px)",
          WebkitBackdropFilter: "blur(20px)",
          padding: "14px 32px",
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          position: "sticky",
          top: 0,
          zIndex: 40,
          boxShadow: "0 4px 20px -2px rgba(15, 23, 42, 0.04)",
        }}
      >
        <div className="cm-mc-cleft" style={{ display: "flex", alignItems: "center", gap: 18 }}>
          <button
            type="button"
            onClick={() => router.push("/dashboard/doctor")}
            style={{
              display: "flex",
              alignItems: "center",
              gap: 8,
              fontWeight: 600,
              fontSize: "0.84rem",
              borderRadius: 12,
              padding: "9px 16px",
              background: "#ffffff",
              border: "1.5px solid #e2e8f0",
              color: "#334155",
              cursor: "pointer",
              boxShadow: "0 2px 6px rgba(0,0,0,0.03)",
              transition: "all 0.15s ease",
            }}
          >
            <ArrowLeft size={16} style={{ color: "#64748b" }} /> Exit Room
          </button>

          <div>
            <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
              <h1 className="cm-mc-ctitle" style={{ margin: 0, fontSize: "1.22rem", fontWeight: 700, letterSpacing: "-0.03em", color: "#0f172a", display: "flex", alignItems: "center", gap: 10 }}>
                <span>CallMedex Telemedicine Cockpit</span>
                <span
                  style={{
                    display: "inline-flex",
                    alignItems: "center",
                    gap: 6,
                    background: "var(--cm-active-bg)",
                    color: "var(--cm-active)",
                    border: "1px solid rgba(255, 255, 255, 0.28)",
                    borderRadius: 8,
                    padding: "2px 9px",
                    fontFamily: "ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace",
                    fontWeight: 600,
                    fontSize: "0.82rem",
                    letterSpacing: "0.02em",
                  }}
                >
                  <span style={{ width: 6, height: 6, borderRadius: "50%", background: "var(--cm-navy)", boxShadow: "0 0 6px rgba(15, 29, 51, 0.12)" }} />
                  #{resolvedParams.id}
                </span>
              </h1>
              <span
                style={{
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 5,
                  fontSize: "0.72rem",
                  fontWeight: 600,
                  letterSpacing: "0.05em",
                  textTransform: "uppercase",
                  background: "var(--cm-done-bg)",
                  color: "#065f46",
                  border: "1px solid rgba(16, 185, 129, 0.35)",
                  padding: "4px 10px",
                  borderRadius: 999,
                }}
              >
                <ShieldCheck size={14} style={{ color: "#059669" }} /> NMC telemedicine guidelines
              </span>
            </div>
            <div style={{ fontSize: "0.82rem", color: "#64748b", display: "flex", alignItems: "center", gap: 8, marginTop: 4, letterSpacing: "-0.01em", flexWrap: "wrap", minWidth: 0 }}>
              <span style={{ color: "var(--cm-active)", fontWeight: 600 }}>{doctorName}</span>
              {doctorDegree && (
                <>
                  <span style={{ color: "#cbd5e1" }}>·</span>
                  <span style={{ fontWeight: 600, color: "#475569" }}>{doctorDegree}</span>
                </>
              )}
              <span style={{ color: "#cbd5e1" }}>·</span>
              <span
                style={{
                  color: started ? "#059669" : "#d97706",
                  fontWeight: 600,
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 6,
                  minWidth: 0,
                  overflowWrap: "anywhere",
                }}
              >
                <span style={{ width: 7, height: 7, borderRadius: "50%", background: started ? "#10b981" : "#f59e0b", boxShadow: started ? "0 0 8px #10b981" : "0 0 6px #f59e0b", flexShrink: 0 }} />
                {status || "Virtual Exam Staging"}
              </span>
            </div>
          </div>
        </div>

        {/* Action Controls */}
        <div className="cm-mc-cactions" style={{ display: "flex", alignItems: "center", gap: 12 }}>
          {!started && !aiAnalysis && (
            <button
              type="button"
              onClick={startConsultation}
              style={{
                display: "flex",
                alignItems: "center",
                gap: 9,
                fontWeight: 600,
                fontSize: "0.92rem",
                letterSpacing: "-0.01em",
                padding: "11px 24px",
                borderRadius: 14,
                border: "none",
                cursor: "pointer",
                background: "var(--cm-navy)",
                color: "#ffffff",
                boxShadow: "0 6px 20px -2px rgba(15, 29, 51, 0.12)",
                transition: "all 0.2s ease",
              }}
            >
              <Video size={18} /> Launch Secure Consultation
            </button>
          )}

          {started && !aiAnalysis && (
            <button
              type="button"
              onClick={finalizeConsultation}
              style={{
                display: "flex",
                alignItems: "center",
                gap: 8,
                fontWeight: 600,
                fontSize: "0.9rem",
                borderRadius: 14,
                padding: "11px 22px",
                background: "var(--cm-urgent)",
                color: "#ffffff",
                border: "none",
                cursor: "pointer",
                boxShadow: "0 6px 20px -2px rgba(225, 29, 72, 0.4)",
              }}
            >
              <PhoneOff size={17} /> Conclude Call &amp; Issue e-Rx
            </button>
          )}
        </div>
      </header>

      <main className="cm-mc-cmain" style={{ maxWidth: "1520px", margin: "0 auto", padding: "28px 24px" }}>
        {roomError && (
          <div
            style={{
              marginBottom: 18,
              padding: "12px 16px",
              borderRadius: 12,
              background: "#fef2f2",
              border: "1px solid #fecaca",
              color: "#991b1b",
              fontSize: "0.86rem",
              fontWeight: 600,
            }}
          >
            {roomError}
          </div>
        )}
        {slotDisplayIst && !started && !aiAnalysis && (
          <div
            style={{
              marginBottom: 16,
              padding: "10px 16px",
              borderRadius: 12,
              background: "#eff6ff",
              border: "1px solid #bfdbfe",
              color: "#1e40af",
              fontSize: "0.84rem",
              fontWeight: 600,
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
              flexWrap: "wrap",
              gap: 8,
            }}
          >
            <span>Scheduled Video Slot: {slotDisplayIst}</span>
            {consultId && <span>Shared Daily.co Session Ready</span>}
          </div>
        )}
        {/* VIEW 1: PRE-CALL DOCTOR COMMAND CONSOLE (STAGING) */}
        {!started && !aiAnalysis && (
          <div className="cm-mc-stage" style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 440px), 1fr))", gap: 26 }}>
            {/* Patient Clinical Intake Card (High-Precision Medical Monitor) */}
            <div
              style={{
                background: "var(--cm-surface)",
                backdropFilter: "blur(24px)",
                WebkitBackdropFilter: "blur(24px)",
                borderRadius: 24,
                border: "1px solid rgba(226, 232, 240, 0.95)",
                padding: "32px 30px",
                boxShadow: "0 20px 45px -10px rgba(15, 23, 42, 0.08), 0 4px 12px rgba(15, 23, 42, 0.04)",
                display: "flex",
                flexDirection: "column",
                justifyContent: "space-between",
                gap: 24,
              }}
            >
              <div>
                {/* Header: Patient Monogram + Details */}
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", flexWrap: "wrap", gap: 12, marginBottom: 24 }}>
                  <div style={{ display: "flex", alignItems: "flex-start", gap: 18, minWidth: 0, flex: "1 1 240px" }}>
                    {/* Patient Monogram Avatar */}
                    <div style={{ position: "relative", flexShrink: 0 }}>
                      <div
                        style={{
                          width: 58,
                          height: 58,
                          borderRadius: 18,
                          background: "var(--cm-navy)",
                          color: "#ffffff",
                          display: "flex",
                          alignItems: "center",
                          justifyContent: "center",
                          fontWeight: 700,
                          fontSize: "1.28rem",
                          letterSpacing: "-0.02em",
                          boxShadow: "0 6px 18px rgba(15, 29, 51, 0.12)",
                          border: "2px solid #ffffff",
                        }}
                      >
                        {patientData.name
                          .split(" ")
                          .map((n: string) => n[0])
                          .slice(0, 2)
                          .join("")
                          .toUpperCase() || "CP"}
                      </div>
                      <span
                        style={{
                          position: "absolute",
                          bottom: -2,
                          right: -2,
                          width: 16,
                          height: 16,
                          borderRadius: "50%",
                          background: "#10b981",
                          border: "3px solid #ffffff",
                          boxShadow: "0 0 6px rgba(16, 185, 129, 0.6)",
                        }}
                        title="Patient Active in Lobby"
                      />
                    </div>

                    <div style={{ minWidth: 0, flex: 1 }}>
                      <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 5 }}>
                        <span
                          style={{
                            padding: "4px 11px",
                            borderRadius: 999,
                            background: "var(--cm-active-bg)",
                            color: "var(--cm-active)",
                            fontSize: "10.5px",
                            fontWeight: 600,
                            letterSpacing: "0.08em",
                            textTransform: "uppercase",
                            border: "1px solid rgba(255, 255, 255, 0.28)",
                            display: "inline-flex",
                            alignItems: "center",
                            gap: 6,
                          }}
                        >
                          <span style={{ width: 6, height: 6, borderRadius: "50%", background: "var(--cm-navy)" }} />
                          Patient Waiting in Virtual Lobby
                        </span>
                      </div>

                      <h2 style={{ margin: "2px 0 0 0", fontSize: "1.65rem", fontWeight: 700, letterSpacing: "-0.035em", color: "#0f172a" }}>
                        {patientData.name}
                      </h2>

                      <div style={{ fontSize: "0.84rem", color: "#64748b", marginTop: 7, display: "flex", flexWrap: "wrap", gap: "8px", alignItems: "center" }}>
                        <span style={{ fontWeight: 600, color: "#334155", background: "#f1f5f9", padding: "2px 9px", borderRadius: 6, border: "1px solid #e2e8f0" }}>
                          {patientData.age}
                        </span>
                        <span style={{ fontWeight: 600, color: "#334155", background: "#f1f5f9", padding: "2px 9px", borderRadius: 6, border: "1px solid #e2e8f0" }}>
                          {patientData.gender}
                        </span>
                        <span
                          style={{
                            background: "#ffffff",
                            padding: "2px 9px",
                            borderRadius: 6,
                            border: "1px solid #cbd5e1",
                            fontWeight: 600,
                            color: "#1e293b",
                            fontFamily: "ui-monospace, monospace",
                            fontSize: "0.78rem",
                            letterSpacing: "0.02em",
                          }}
                        >
                          UHID: {patientData.uhid}
                        </span>
                      </div>

                      {(patientData.email || patientData.phone) && (
                        <div style={{ fontSize: "0.8rem", color: "#475569", marginTop: 9, display: "flex", flexWrap: "wrap", gap: "8px" }}>
                          {patientData.email && (
                            <span style={{ display: "inline-flex", alignItems: "center", gap: 5, background: "var(--cm-surface-2)", color: "var(--cm-active)", padding: "4px 10px", borderRadius: 8, border: "1px solid var(--cm-line)", fontWeight: 600, maxWidth: "100%", wordBreak: "break-word" }}>
                              <Mail size={12} style={{ flexShrink: 0 }} /> {patientData.email}
                            </span>
                          )}
                          {patientData.phone && (
                            <span style={{ display: "inline-flex", alignItems: "center", gap: 5, background: "rgba(248, 250, 252, 0.9)", color: "#475569", padding: "4px 10px", borderRadius: 8, border: "1px solid #e2e8f0", fontWeight: 600 }}>
                              <Phone size={12} /> {patientData.phone}
                            </span>
                          )}
                        </div>
                      )}
                    </div>
                  </div>

                  <span
                    style={{
                      background: "var(--cm-navy-deep)",
                      color: "#ffffff",
                      border: "1px solid rgba(255, 255, 255, 0.28)",
                      borderRadius: 12,
                      padding: "8px 16px",
                      fontWeight: 600,
                      fontSize: "12px",
                      letterSpacing: "0.03em",
                      boxShadow: "0 4px 14px rgba(15, 23, 42, 0.15)",
                      display: "inline-flex",
                      alignItems: "center",
                      gap: 6,
                      whiteSpace: "nowrap",
                      flexShrink: 0,
                    }}
                  >
                    <span style={{ width: 6, height: 6, borderRadius: "50%", background: "#4ade80" }} />
                    {resolvedParams.id === "instant" ? "Direct Tele-Call" : `Booking #${resolvedParams.id.slice(0, 6)}`}
                  </span>
                </div>

                {/* Vitals — displays patient self-reported home vitals when submitted, else reference prompts */}
                <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(120px, 1fr))", gap: 10, marginBottom: 20 }}>
                  {[
                    { label: "BP", val: patientIntake?.vitals?.bp, icon: Activity, unit: "mmHg", ref: "Norm <120/80" },
                    { label: "Pulse", val: patientIntake?.vitals?.pulse, icon: Heart, unit: "bpm", ref: "60–100" },
                    { label: "Temp", val: patientIntake?.vitals?.temp, icon: Thermometer, unit: "°F", ref: "98.6° norm" },
                    { label: "SpO2", val: patientIntake?.vitals?.spo2, icon: Activity, unit: "%", ref: ">95% sat" },
                    ...(patientIntake?.vitals?.sugar ? [{ label: "Sugar", val: patientIntake.vitals.sugar, icon: Activity, unit: "mg/dL", ref: "70–140" }] : []),
                  ].map((v) => (
                    <div
                      key={v.label}
                      style={{
                        padding: "12px 14px",
                        borderRadius: 14,
                        background: v.val ? "#f0f9ff" : "var(--cm-surface)",
                        border: v.val ? "1px solid #bae6fd" : "1px solid var(--cm-line)",
                        display: "flex",
                        flexDirection: "column",
                        gap: 4,
                      }}
                    >
                      <span style={{ fontSize: "11px", color: "var(--cm-ink-3)", fontWeight: 600, letterSpacing: "0.06em", textTransform: "uppercase", display: "flex", alignItems: "center", gap: 5 }}>
                        <v.icon size={13} /> {v.label}
                      </span>
                      <div style={{ display: "flex", alignItems: "baseline", gap: 4 }}>
                        <span style={{ fontWeight: 700, fontSize: "1.15rem", color: v.val ? "#0369a1" : "var(--cm-ink-faint)", fontVariantNumeric: "tabular-nums" }}>
                          {v.val || "—"}
                        </span>
                        <span style={{ fontSize: "11px", color: "var(--cm-ink-faint)" }}>{v.unit}</span>
                      </div>
                      <span style={{ fontSize: "11px", color: v.val ? "#0369a1" : "var(--cm-ink-3)" }}>
                        {v.val ? "Patient reported" : "Not recorded"}
                      </span>
                      <span style={{ fontSize: "11px", color: "var(--cm-ink-faint)", whiteSpace: "nowrap" }}>Ref {v.ref}</span>
                    </div>
                  ))}
                </div>

                {/* Chief Complaints & History */}
                <div style={{ marginBottom: 18 }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 7 }}>
                    <div style={{ fontSize: "0.74rem", fontWeight: 600, color: "var(--cm-active)", textTransform: "uppercase", letterSpacing: "0.08em" }}>
                      Chief Complaint &amp; Patient Concerns
                    </div>
                    <div style={{ fontSize: "11px", color: "#64748b", fontWeight: 600 }}>
                      {patientIntake?.duration ? `Duration: ${patientIntake.duration}` : "Reported via Patient Portal"}
                    </div>
                  </div>
                  <div
                    style={{
                      padding: "14px 18px",
                      borderRadius: "0 14px 14px 0",
                      background: "var(--cm-surface)",
                      border: "1px solid var(--cm-line)",
                      borderLeft: "4px solid var(--cm-active)",
                      fontSize: "0.92rem",
                      color: "#0f172a",
                      fontWeight: 600,
                      lineHeight: 1.6,
                      boxShadow: "0 2px 8px rgba(15, 23, 42, 0.04)",
                    }}
                  >
                    {patientData.symptoms}
                    {patientIntake?.pain_score !== undefined && (
                      <div style={{ fontSize: "0.78rem", color: "#475569", marginTop: 6 }}>
                        Pain / Discomfort Score: <strong>{patientIntake.pain_score}/10</strong>
                      </div>
                    )}
                  </div>
                </div>

                {/* Patient-Uploaded Prescriptions & Reports in Staging */}
                {patientAttachments.length > 0 && (
                  <div style={{ marginBottom: 18, background: "#f0f9ff", border: "1px solid #bae6fd", borderRadius: 14, padding: "12px 14px" }}>
                    <div style={{ fontSize: "0.74rem", fontWeight: 700, color: "#0369a1", textTransform: "uppercase", marginBottom: 8, display: "flex", alignItems: "center", gap: 6 }}>
                      <Paperclip size={13} /> Patient Uploaded Documents ({patientAttachments.length})
                    </div>
                    <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
                      {patientAttachments.map((att: any) => {
                        const isImg = (att.mime_type || "").startsWith("image/");
                        return (
                          <button
                            key={att.id}
                            type="button"
                            onClick={() => (isImg ? setPreviewAttachment(att) : window.open(att.signed_url, "_blank", "noopener,noreferrer"))}
                            style={{
                              display: "inline-flex",
                              alignItems: "center",
                              gap: 8,
                              padding: "6px 10px",
                              borderRadius: 10,
                              border: "1px solid #93c5fd",
                              background: "#ffffff",
                              cursor: "pointer",
                              fontSize: "0.78rem",
                              fontWeight: 600,
                              color: "#0f172a",
                            }}
                          >
                            {isImg && att.signed_url ? (
                              <img src={att.signed_url} alt={att.title} style={{ width: 28, height: 28, objectFit: "cover", borderRadius: 5 }} />
                            ) : (
                              <FileText size={16} color="#0284c7" />
                            )}
                            <span>{att.title}</span>
                            <ExternalLink size={12} color="#0284c7" />
                          </button>
                        );
                      })}
                    </div>
                  </div>
                )}

                {/* Allergies & Medications — shown exactly as recorded; never assumed. */}
                <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))", gap: 14, marginBottom: 20 }}>
                  {[
                    { label: "Known allergies", icon: AlertCircle, value: patientData.allergies },
                    { label: "Active medications", icon: Pill, value: patientData.medications },
                  ].map((f) => (
                    <div key={f.label}>
                      <div style={{ fontSize: "11px", fontWeight: 600, color: "var(--cm-ink-3)", textTransform: "uppercase", letterSpacing: "0.06em", marginBottom: 6, display: "flex", alignItems: "center", gap: 5 }}>
                        <f.icon size={13} /> {f.label}
                      </div>
                      <div style={{ padding: "12px 16px", borderRadius: 12, background: "var(--cm-surface-2)", border: "1px solid var(--cm-line)" }}>
                        <div style={{ fontSize: "0.9rem", color: "var(--cm-ink)", fontWeight: 600 }}>{f.value}</div>
                        <div style={{ fontSize: "12px", color: "var(--cm-ink-3)", marginTop: 2 }}>
                          Confirm with the patient before prescribing
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              </div>

              {/* Footer Consent & Action */}
              <div style={{ borderTop: "1px solid rgba(226, 232, 240, 0.95)", paddingTop: 20, display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 12 }}>
                <div style={{ fontSize: "0.82rem", color: "#64748b", fontWeight: 600, display: "flex", alignItems: "center", gap: 7, minWidth: 0 }}>
                  <ShieldCheck size={18} style={{ color: "var(--cm-active)", flexShrink: 0 }} />
                  <span>Confirm the patient's identity and consent at the start of the call</span>
                </div>
                <button
                  type="button"
                  onClick={startConsultation}
                  style={{
                    display: "flex",
                    alignItems: "center",
                    gap: 10,
                    fontWeight: 700,
                    fontSize: "0.94rem",
                    letterSpacing: "-0.01em",
                    padding: "12px 26px",
                    borderRadius: 14,
                    border: "none",
                    cursor: "pointer",
                    background: "var(--cm-navy)",
                    color: "#ffffff",
                    boxShadow: "0 6px 22px -2px rgba(15, 29, 51, 0.12)",
                    transition: "all 0.2s ease",
                  }}
                >
                  <span>Enter Room</span>
                  <ChevronRight size={17} />
                  <span style={{ background: "rgba(255,255,255,0.22)", fontSize: "10.5px", padding: "2px 6px", borderRadius: 4, fontWeight: 600 }}>↵</span>
                </button>
              </div>
            </div>

            {/* Doctor console readiness — every row is a live check, not a label. */}
            {(() => {
              const tone: Record<CheckLevel, { bg: string; line: string; fg: string; label: string }> = {
                ok: { bg: "var(--cm-done-bg)", line: "var(--cm-done-line)", fg: "var(--cm-done)", label: "Ready" },
                warn: { bg: "var(--cm-waiting-bg)", line: "var(--cm-waiting-line)", fg: "var(--cm-waiting)", label: "Review" },
                fail: { bg: "var(--cm-urgent-bg)", line: "var(--cm-urgent-line)", fg: "var(--cm-urgent)", label: "Action needed" },
                pending: { bg: "var(--cm-surface-2)", line: "var(--cm-line)", fg: "var(--cm-ink-3)", label: "Checking" },
              };
              const checks = [
                { key: "media", title: "Camera & microphone", icon: Video, check: mediaCheck },
                { key: "scribe", title: "Live speech-to-text notes", icon: Mic, check: scribeCheck },
                { key: "reg", title: "Medical registration", icon: ShieldCheck, check: regCheck },
                { key: "net", title: "Connection", icon: Activity, check: networkCheck },
              ];
              const ready = checks.filter((c) => c.check.level === "ok").length;
              const failing = checks.filter((c) => c.check.level === "fail").length;
              const pending = checks.some((c) => c.check.level === "pending");
              const summary: { level: CheckLevel; text: string } = pending
                ? { level: "pending", text: "Running checks" }
                : failing > 0
                ? { level: "fail", text: `${failing} need${failing === 1 ? "s" : ""} action` }
                : ready === checks.length
                ? { level: "ok", text: "All checks passed" }
                : { level: "warn", text: `${checks.length - ready} to review` };

              return (
                <div
                  style={{
                    background: "var(--cm-surface)",
                    borderRadius: 24,
                    border: "1px solid var(--cm-line)",
                    padding: "32px 30px",
                    boxShadow: "0 20px 45px -10px rgba(15, 23, 42, 0.08), 0 4px 12px rgba(15, 23, 42, 0.04)",
                    display: "flex",
                    flexDirection: "column",
                    gap: 22,
                  }}
                >
                  <div>
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, marginBottom: 8 }}>
                      <span
                        style={{
                          padding: "4px 11px",
                          borderRadius: 999,
                          background: tone[summary.level].bg,
                          color: tone[summary.level].fg,
                          border: `1px solid ${tone[summary.level].line}`,
                          fontSize: "11px",
                          fontWeight: 600,
                          letterSpacing: "0.06em",
                          textTransform: "uppercase",
                          display: "inline-flex",
                          alignItems: "center",
                          gap: 6,
                        }}
                        role="status"
                        aria-live="polite"
                      >
                        <span style={{ width: 6, height: 6, borderRadius: "50%", background: "currentColor" }} />
                        {summary.text}
                      </span>
                      <span style={{ fontSize: "12px", color: "var(--cm-ink-3)", fontVariantNumeric: "tabular-nums" }}>
                        {ready}/{checks.length} ready
                      </span>
                    </div>
                    <h3 style={{ margin: "4px 0 0", fontSize: "1.5rem", fontWeight: 700, letterSpacing: "-0.03em", color: "var(--cm-ink)" }}>
                      Console readiness
                    </h3>
                  </div>

                  <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                    {checks.map(({ key, title, icon: Glyph, check }) => (
                      <div
                        key={key}
                        style={{
                          display: "flex",
                          alignItems: "center",
                          justifyContent: "space-between",
                          gap: 14,
                          padding: "14px 18px",
                          borderRadius: 16,
                          background: check.level === "ok" || check.level === "pending" ? "var(--cm-surface)" : tone[check.level].bg,
                          border: `1px solid ${check.level === "ok" || check.level === "pending" ? "var(--cm-line)" : tone[check.level].line}`,
                        }}
                      >
                        <div style={{ display: "flex", alignItems: "center", gap: 14, minWidth: 0 }}>
                          <div style={{ width: 40, height: 40, flexShrink: 0, borderRadius: 11, background: tone[check.level].bg, color: tone[check.level].fg, display: "flex", alignItems: "center", justifyContent: "center" }}>
                            <Glyph size={20} />
                          </div>
                          <div style={{ minWidth: 0 }}>
                            <div style={{ fontWeight: 600, fontSize: "0.95rem", color: "var(--cm-ink)" }}>{title}</div>
                            <div style={{ fontSize: "0.82rem", color: "var(--cm-ink-3)", marginTop: 2, overflowWrap: "anywhere" }}>{check.detail}</div>
                            {key === "media" && check.level === "warn" && (
                              <button
                                type="button"
                                onClick={testMedia}
                                className="cm-btn cm-btn--secondary cm-btn--sm"
                                style={{ marginTop: 8 }}
                              >
                                <Video size={14} /> Test camera &amp; mic
                              </button>
                            )}
                          </div>
                        </div>
                        <span style={{ flexShrink: 0, display: "inline-flex", alignItems: "center", gap: 4, color: tone[check.level].fg, fontSize: "12px", fontWeight: 600 }}>
                          {check.level === "ok" ? <CheckCircle2 size={14} /> : check.level === "pending" ? <Clock size={14} /> : <AlertCircle size={14} />}
                          {tone[check.level].label}
                        </span>
                      </div>
                    ))}
                  </div>

                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
                    <span style={{ fontSize: "0.8rem", color: "var(--cm-ink-3)", display: "inline-flex", alignItems: "center", gap: 6 }}>
                      <ShieldCheck size={14} /> Video is encrypted in transit (WebRTC DTLS-SRTP)
                    </span>
                    <button
                      type="button"
                      onClick={() => {
                        checkMedia();
                        checkNetwork();
                      }}
                      className="cm-btn cm-btn--ghost cm-btn--sm"
                    >
                      <RefreshCw size={14} /> Run checks again
                    </button>
                  </div>

                  <div style={{ background: "var(--cm-surface-2)", border: "1px solid var(--cm-line)", borderRadius: 16, padding: "16px 20px" }}>
                    <div style={{ fontWeight: 600, fontSize: "0.86rem", color: "var(--cm-ink)", marginBottom: 6, display: "flex", alignItems: "center", gap: 7 }}>
                      <ShieldCheck size={16} /> NMC Telemedicine Practice Guidelines
                    </div>
                    <p style={{ margin: 0, fontSize: "0.82rem", color: "var(--cm-ink-2)", lineHeight: 1.6 }}>
                      Confirm the patient&apos;s identity and consent before you begin, and include your registration number on every prescription. Medicines on the guidelines&apos; prohibited list (for example Schedule X and NDPS drugs) must not be prescribed by teleconsultation.
                    </p>
                  </div>
                </div>
              );
            })()}
          </div>
        )}

        {/* VIEW 2: ACTIVE SECURE TELECONSULTATION SPLIT SCREEN */}
        {started && !aiAnalysis && (
          <div
            className="cm-mc-split"
            style={{
              display: "grid",
              gridTemplateColumns: "minmax(0, 1.3fr) minmax(0, 1fr)",
              gap: 20,
              height: "calc(100vh - 120px)",
              minHeight: "640px",
            }}
          >
            {/* Left: HD Video Room Frame */}
            <div
              className="cm-mc-video"
              style={{
                background: "var(--cm-navy)",
                borderRadius: "var(--cm-radius)",
                overflow: "hidden",
                border: "1px solid var(--cm-line)",
                display: "flex",
                flexDirection: "column",
                position: "relative",
              }}
            >
              <div
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                  padding: "8px 14px",
                  background: "rgba(15, 23, 42, 0.9)",
                  color: "#e2e8f0",
                  fontSize: "0.76rem",
                  fontWeight: 600,
                  borderBottom: "1px solid rgba(255,255,255,0.08)",
                }}
              >
                <span>{videoUrl.includes("daily.co") ? "Daily.co Encrypted HD Room" : "CallMedex Encrypted Room"}{meetingToken ? " (Host Token Verified)" : ""}</span>
                {videoUrl && (
                  <a
                    href={videoUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    style={{ color: "#38bdf8", textDecoration: "none", fontWeight: 700 }}
                  >
                    Open in Full Tab
                  </a>
                )}
              </div>
              <iframe
                src={videoUrl}
                allow="camera; microphone; fullscreen; display-capture; autoplay; clipboard-write"
                style={{ width: "100%", height: "100%", border: "none", flex: 1 }}
                title="CallMedex Telemedicine Room"
              />
            </div>

            {/* Right: Clinical Command Deck (AI Scribe + e-Prescription Pad) */}
            <div
              className="cm-mc-deck"
              style={{
                borderRadius: 20,
                border: "1px solid var(--cm-line)",
                background: "rgba(255, 255, 255, 0.97)",
                backdropFilter: "blur(20px)",
                WebkitBackdropFilter: "blur(20px)",
                display: "flex",
                flexDirection: "column",
                overflow: "hidden",
                boxShadow: "0 12px 36px -6px rgba(15, 23, 42, 0.04), 0 2px 8px rgba(0,0,0,0.02)",
              }}
            >
              {/* Right Deck Tabs */}
              <div
                style={{
                  display: "flex",
                  flexWrap: "wrap",
                  borderBottom: "1px solid rgba(226, 232, 240, 0.9)",
                  background: "var(--cm-surface-3)",
                  padding: "6px 8px 0 8px",
                  gap: 6,
                }}
              >
                <button
                  type="button"
                  onClick={() => setActiveRightTab("scribe")}
                  style={{
                    flex: 1,
                    padding: "12px 14px",
                    background: activeRightTab === "scribe" ? "#ffffff" : "transparent",
                    color: activeRightTab === "scribe" ? "var(--cm-active)" : "#64748b",
                    border: "none",
                    borderBottom: activeRightTab === "scribe" ? "3px solid var(--cm-active)" : "3px solid transparent",
                    borderTopLeftRadius: 10,
                    borderTopRightRadius: 10,
                    fontWeight: activeRightTab === "scribe" ? 600 : 600,
                    fontSize: "0.82rem",
                    letterSpacing: "-0.01em",
                    cursor: "pointer",
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "center",
                    gap: 7,
                    boxShadow: activeRightTab === "scribe" ? "0 -2px 8px rgba(15, 23, 42, 0.04)" : "none",
                    transition: "all 0.15s ease",
                  }}
                >
                  <span
                    style={{
                      width: 8,
                      height: 8,
                      borderRadius: "50%",
                      backgroundColor: isRecording ? "#ef4444" : "#10b981",
                      boxShadow: isRecording ? "0 0 8px rgba(239, 68, 68, 0.6)" : "none",
                    }}
                  />
                  Live AI Scribe
                </button>
                <button
                  type="button"
                  onClick={() => setActiveRightTab("erx")}
                  style={{
                    flex: 1,
                    padding: "12px 14px",
                    background: activeRightTab === "erx" ? "#ffffff" : "transparent",
                    color: activeRightTab === "erx" ? "var(--cm-active)" : "#64748b",
                    border: "none",
                    borderBottom: activeRightTab === "erx" ? "3px solid var(--cm-active)" : "3px solid transparent",
                    borderTopLeftRadius: 10,
                    borderTopRightRadius: 10,
                    fontWeight: activeRightTab === "erx" ? 600 : 600,
                    fontSize: "0.82rem",
                    letterSpacing: "-0.01em",
                    cursor: "pointer",
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "center",
                    gap: 7,
                    boxShadow: activeRightTab === "erx" ? "0 -2px 8px rgba(15, 23, 42, 0.04)" : "none",
                    transition: "all 0.15s ease",
                  }}
                >
                  <FileText size={15} style={{ color: activeRightTab === "erx" ? "var(--cm-active)" : "#94a3b8" }} />
                  <span>Digital e-Rx Pad</span>
                  <span
                    style={{
                      background: activeRightTab === "erx" ? "#e0f2fe" : "#e2e8f0",
                      color: activeRightTab === "erx" ? "var(--cm-active)" : "#64748b",
                      padding: "1px 7px",
                      borderRadius: 999,
                      fontSize: "0.72rem",
                      fontWeight: 600,
                    }}
                  >
                    {medicines.length}
                  </span>
                </button>
                <button
                  type="button"
                  onClick={() => setActiveRightTab("history")}
                  style={{
                    flex: 1,
                    padding: "12px 14px",
                    background: activeRightTab === "history" ? "#ffffff" : "transparent",
                    color: activeRightTab === "history" ? "var(--cm-active)" : "#64748b",
                    border: "none",
                    borderBottom: activeRightTab === "history" ? "3px solid var(--cm-active)" : "3px solid transparent",
                    borderTopLeftRadius: 10,
                    borderTopRightRadius: 10,
                    fontWeight: activeRightTab === "history" ? 600 : 600,
                    fontSize: "0.82rem",
                    letterSpacing: "-0.01em",
                    cursor: "pointer",
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "center",
                    gap: 7,
                    boxShadow: activeRightTab === "history" ? "0 -2px 8px rgba(15, 23, 42, 0.04)" : "none",
                    transition: "all 0.15s ease",
                  }}
                >
                  <User size={15} style={{ color: activeRightTab === "history" ? "var(--cm-active)" : "#94a3b8" }} />
                  <span>Files &amp; EHR</span>
                  {patientAttachments.length > 0 && (
                    <span
                      style={{
                        background: activeRightTab === "history" ? "#e0f2fe" : "#fef3c7",
                        color: activeRightTab === "history" ? "var(--cm-active)" : "#92400e",
                        padding: "1px 7px",
                        borderRadius: 999,
                        fontSize: "0.72rem",
                        fontWeight: 700,
                      }}
                    >
                      {patientAttachments.length}
                    </span>
                  )}
                </button>
              </div>

              {/* Tab Content Area */}
              <div style={{ flex: 1, overflowY: "auto", padding: "16px" }}>
                {/* TAB 1: AI SCRIBE */}
                {activeRightTab === "scribe" && (
                  <div style={{ display: "flex", flexDirection: "column", height: "100%" }}>
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 12 }}>
                      <div style={{ fontSize: "var(--cm-text-xs)", color: "var(--cm-ink-3)" }}>
                        Real-time speech converted to clinical SOAP notes
                      </div>
                      <span
                        className="cm-pill cm-pill--waiting"
                        style={{
                          fontSize: "var(--cm-text-xs)",
                          color: isRecording ? "var(--cm-done)" : "var(--cm-waiting)",
                        }}
                      >
                        {isRecording ? <Mic size={13} /> : <MicOff size={13} />}
                        {isRecording ? "Listening Live" : "Mic Idle"}
                      </span>
                    </div>

                    <div
                      style={{
                        flex: 1,
                        background: "var(--cm-surface-2)",
                        borderRadius: "var(--cm-radius-sm)",
                        border: "1px solid var(--cm-line)",
                        padding: "14px",
                        overflowY: "auto",
                        minHeight: "220px",
                        fontSize: "var(--cm-text-sm)",
                        lineHeight: 1.6,
                        color: transcript ? "var(--cm-ink)" : "var(--cm-ink-3)",
                        whiteSpace: "pre-wrap",
                      }}
                    >
                      {transcript ||
                        "Audio stream active. Speak normally into your microphone. CallMedex Clinical Scribe will capture conversation and automatically generate diagnosis and prescription suggestions."}
                    </div>

                    <div style={{ marginTop: 14 }}>
                      <label style={{ fontSize: "var(--cm-text-xs)", fontWeight: 600, color: "var(--cm-ink)", display: "block", marginBottom: 6 }}>
                        Doctor&apos;s Clinical Observations (Optional notes)
                      </label>
                      <textarea
                        rows={3}
                        value={clinicalNotes}
                        onChange={(e) => setClinicalNotes(e.target.value)}
                        placeholder="Add manual clinical observations here..."
                        style={{
                          width: "100%",
                          padding: "10px",
                          borderRadius: "var(--cm-radius-sm)",
                          background: "var(--cm-surface)",
                          border: "1px solid var(--cm-line-strong)",
                          color: "var(--cm-ink)",
                          fontSize: "var(--cm-text-sm)",
                          outline: "none",
                        }}
                      />
                    </div>
                  </div>
                )}

                {/* TAB 2: DIGITAL E-RX PAD (Multi-medicine, Injections, Dictation & Full Lab Search) */}
                {activeRightTab === "erx" && (
                  <ERxPad
                    diagnosis={diagnosis}
                    onDiagnosisChange={setDiagnosis}
                    medicines={medicines}
                    onMedicinesChange={setMedicines}
                    labTests={orderedLabTests}
                    onLabTestsChange={setOrderedLabTests}
                    clinicalNotes={clinicalNotes}
                    onClinicalNotesChange={setClinicalNotes}
                    advice={advice}
                    onAdviceChange={setAdvice}
                    followupDays={followupDays}
                    onFollowupDaysChange={setFollowupDays}
                    vitalsRecorded={vitalsRecorded}
                    onVitalsRecordedChange={setVitalsRecorded}
                    onDraftPendingChange={setPendingDraftMed}
                    clearDraftSignal={clearDraftSignal}
                    patientAllergies={patientData.allergies}
                  />
                )}

                {/* TAB 3: PATIENT FILES, CONCERNS & REAL EHR */}
                {activeRightTab === "history" && (
                  <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
                    {/* Patient Concerns & Vitals Summary */}
                    <div style={{ padding: 12, borderRadius: 10, background: "#f8fafc", border: "1px solid #e2e8f0" }}>
                      <div style={{ fontSize: "0.74rem", fontWeight: 700, color: "#0369a1", textTransform: "uppercase", marginBottom: 6 }}>
                        Patient Concerns &amp; Pre-Call Intake
                      </div>
                      <div style={{ fontSize: "0.84rem", fontWeight: 600, color: "#0f172a", marginBottom: 4 }}>
                        {patientData.symptoms}
                      </div>
                      <div style={{ fontSize: "0.76rem", color: "#475569", display: "flex", flexWrap: "wrap", gap: 10 }}>
                        {patientIntake?.duration && <span>Duration: <strong>{patientIntake.duration}</strong></span>}
                        {patientIntake?.pain_score !== undefined && <span>Pain: <strong>{patientIntake.pain_score}/10</strong></span>}
                        <span>Allergies: <strong>{patientData.allergies}</strong></span>
                        <span>Active Meds: <strong>{patientData.medications}</strong></span>
                      </div>
                      {patientIntake?.vitals && Object.values(patientIntake.vitals).some(Boolean) && (
                        <div style={{ marginTop: 8, display: "flex", flexWrap: "wrap", gap: 6 }}>
                          {patientIntake.vitals.bp && <span className="cm-pill cm-pill--active" style={{ fontSize: "0.72rem" }}>BP: {patientIntake.vitals.bp}</span>}
                          {patientIntake.vitals.temp && <span className="cm-pill cm-pill--active" style={{ fontSize: "0.72rem" }}>Temp: {patientIntake.vitals.temp}</span>}
                          {patientIntake.vitals.pulse && <span className="cm-pill cm-pill--active" style={{ fontSize: "0.72rem" }}>Pulse: {patientIntake.vitals.pulse}</span>}
                          {patientIntake.vitals.spo2 && <span className="cm-pill cm-pill--active" style={{ fontSize: "0.72rem" }}>SpO2: {patientIntake.vitals.spo2}</span>}
                          {patientIntake.vitals.sugar && <span className="cm-pill cm-pill--active" style={{ fontSize: "0.72rem" }}>Sugar: {patientIntake.vitals.sugar}</span>}
                        </div>
                      )}
                    </div>

                    {/* Uploaded Prescriptions, Lab Reports & Symptom Photos */}
                    <div>
                      <div style={{ fontSize: "0.74rem", fontWeight: 700, color: "#0369a1", textTransform: "uppercase", marginBottom: 8, display: "flex", alignItems: "center", gap: 6 }}>
                        <Paperclip size={13} /> Uploaded Prescriptions &amp; Reports ({patientAttachments.length})
                      </div>
                      {patientAttachments.length === 0 ? (
                        <div style={{ padding: 14, borderRadius: 10, background: "#f8fafc", border: "1px dashed #cbd5e1", fontSize: "0.8rem", color: "#64748b", textAlign: "center" }}>
                          No photos or PDFs uploaded by the patient yet. Files uploaded by the patient appear here automatically.
                        </div>
                      ) : (
                        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                          {patientAttachments.map((att: any) => {
                            const isImg = (att.mime_type || "").startsWith("image/");
                            return (
                              <div
                                key={att.id}
                                style={{
                                  padding: "10px 12px",
                                  borderRadius: 10,
                                  background: "#ffffff",
                                  border: "1px solid #e2e8f0",
                                  display: "flex",
                                  justifyContent: "space-between",
                                  alignItems: "center",
                                  gap: 10,
                                }}
                              >
                                <div style={{ display: "flex", alignItems: "center", gap: 10, minWidth: 0 }}>
                                  {isImg && att.signed_url ? (
                                    <img
                                      src={att.signed_url}
                                      alt={att.title}
                                      onClick={() => setPreviewAttachment(att)}
                                      style={{ width: 42, height: 42, objectFit: "cover", borderRadius: 8, border: "1px solid #cbd5e1", cursor: "pointer", flexShrink: 0 }}
                                    />
                                  ) : (
                                    <div style={{ width: 42, height: 42, borderRadius: 8, background: "#e0f2fe", color: "#0369a1", display: "grid", placeItems: "center", flexShrink: 0 }}>
                                      <FileText size={18} />
                                    </div>
                                  )}
                                  <div style={{ minWidth: 0 }}>
                                    <div style={{ fontWeight: 700, fontSize: "0.82rem", color: "#0f172a", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                                      {att.title}
                                    </div>
                                    <div style={{ fontSize: "0.72rem", color: "#64748b" }}>
                                      {String(att.category || "document").replace("_", " ")}
                                      {att.notes ? ` · ${att.notes}` : ""}
                                    </div>
                                  </div>
                                </div>
                                {att.signed_url && (
                                  <button
                                    type="button"
                                    onClick={() => (isImg ? setPreviewAttachment(att) : window.open(att.signed_url, "_blank", "noopener,noreferrer"))}
                                    className="cm-btn cm-btn--secondary cm-btn--sm"
                                    style={{ flexShrink: 0, fontSize: "0.74rem" }}
                                  >
                                    <ExternalLink size={13} /> Open
                                  </button>
                                )}
                              </div>
                            );
                          })}
                        </div>
                      )}
                    </div>

                    {/* Real Past Consultations & CallMedex Lab Reports */}
                    <div>
                      <div style={{ fontSize: "0.74rem", fontWeight: 700, color: "#0369a1", textTransform: "uppercase", marginBottom: 8 }}>
                        CallMedex EHR History · {patientData.name}
                      </div>
                      {patientEhr.past_consultations.length === 0 && patientEhr.lab_reports.length === 0 ? (
                        <div style={{ padding: 14, borderRadius: 10, background: "#f8fafc", border: "1px solid #e2e8f0", fontSize: "0.8rem", color: "#64748b" }}>
                          No prior completed CallMedex consultations or lab reports on file for this patient.
                        </div>
                      ) : (
                        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                          {patientEhr.past_consultations.map((pc: any, i: number) => (
                            <div key={pc.id || i} style={{ padding: "10px 12px", borderRadius: 10, background: "#f8fafc", border: "1px solid #e2e8f0" }}>
                              <div style={{ fontWeight: 700, fontSize: "0.82rem", color: "#0f172a" }}>
                                {pc.diagnosis || "Video Consultation"} · {pc.created_at ? new Date(pc.created_at).toLocaleDateString("en-IN") : ""}
                              </div>
                              <div style={{ fontSize: "0.74rem", color: "#475569", marginTop: 2 }}>
                                {pc.doctor_name || "Doctor"} · {(pc.medicines || []).length} medicine(s)
                              </div>
                            </div>
                          ))}
                          {patientEhr.lab_reports.map((lr: any, i: number) => (
                            <div key={lr.id || i} style={{ padding: "10px 12px", borderRadius: 10, background: "#f0fdf4", border: "1px solid #bbf7d0", display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                              <div>
                                <div style={{ fontWeight: 700, fontSize: "0.82rem", color: "#14532d" }}>
                                  {(lr.test_names || []).join(", ")}
                                </div>
                                <div style={{ fontSize: "0.72rem", color: "#166534" }}>
                                  {lr.report_status || "Verified"} {lr.date ? `· ${new Date(lr.date).toLocaleDateString("en-IN")}` : ""}
                                </div>
                              </div>
                              {lr.report_url && (
                                <a href={lr.report_url} target="_blank" rel="noopener noreferrer" className="cm-btn cm-btn--secondary cm-btn--sm" style={{ fontSize: "0.74rem" }}>
                                  <ExternalLink size={13} /> PDF
                                </a>
                              )}
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  </div>
                )}
              </div>
            </div>
          </div>
        )}

        {/* VIEW 3: FINALIZED E-PRESCRIPTION DOCUMENT VIEW */}
        {aiAnalysis && (
          <div
            style={{
              maxWidth: "880px",
              margin: "20px auto",
              background: "#ffffff",
              color: "var(--cm-ink)",
              borderRadius: "var(--cm-radius)",
              boxShadow: "0 10px 30px rgba(0,0,0,0.08)",
              border: "1px solid var(--cm-line)",
              overflow: "hidden",
            }}
          >
            {/* Header / Doctor Letterhead */}
            <div
              style={{
                background: "var(--cm-navy)",
                color: "#ffffff",
                padding: "24px 32px",
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
                flexWrap: "wrap",
                gap: 12,
              }}
            >
              <div>
                <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 4 }}>
                  <Stethoscope size={24} style={{ color: "var(--cm-active-line)" }} />
                  <span style={{ fontWeight: 600, fontSize: "1.3rem", letterSpacing: "-0.01em" }}>
                    {doctorName}
                  </span>
                </div>
                <div style={{ fontSize: "var(--cm-text-sm)", color: "#cbd5e1" }}>
                  {[doctorDegree, `NMC Reg: ${regNumber || "not on file"}`].filter(Boolean).join(" · ")}
                </div>
                <div style={{ fontSize: "var(--cm-text-xs)", color: "#93c5fd", marginTop: 2 }}>
                  CallMedex Digital Telehealth Network
                </div>
              </div>

              <div style={{ textAlign: "right" }}>
                <span className="cm-pill cm-pill--done" style={{ background: "rgba(255,255,255,0.15)", color: "#ffffff" }}>
                  <CheckCircle2 size={14} /> Digitally Signed
                </span>
                <div style={{ fontSize: "var(--cm-text-xs)", color: "#cbd5e1", marginTop: 4 }}>
                  Consultation #{resolvedParams.id}
                </div>
              </div>
            </div>

            {/* Patient Demographics Strip */}
            <div
              style={{
                background: "var(--cm-surface-2)",
                borderBottom: "1px solid var(--cm-line)",
                padding: "16px 32px",
                display: "grid",
                gridTemplateColumns: "repeat(auto-fit, minmax(150px, 1fr))",
                gap: 16,
                fontSize: "var(--cm-text-xs)",
              }}
            >
              <div>
                <div style={{ color: "var(--cm-ink-3)", textTransform: "uppercase" }}>Patient Name</div>
                <div style={{ fontWeight: 600, color: "var(--cm-ink)", fontSize: "var(--cm-text-sm)" }}>{patientData.name}</div>
              </div>
              <div>
                <div style={{ color: "var(--cm-ink-3)", textTransform: "uppercase" }}>Age / Gender</div>
                <div style={{ fontWeight: 600, color: "var(--cm-ink)" }}>{patientData.age} / {patientData.gender}</div>
              </div>
              <div style={{ minWidth: 0 }}>
                <div style={{ color: "var(--cm-ink-3)", textTransform: "uppercase" }}>Patient Email (Mandatory)</div>
                <div style={{ fontWeight: 600, color: "var(--cm-active)", overflowWrap: "anywhere", wordBreak: "break-word" }}>
                  {patientEmailInput || patientData.email || "Pending verification"}
                </div>
              </div>
              <div>
                <div style={{ color: "var(--cm-ink-3)", textTransform: "uppercase" }}>UHID</div>
                <div style={{ fontWeight: 600, color: "var(--cm-ink)" }}>{patientData.uhid}</div>
              </div>
              <div>
                <div style={{ color: "var(--cm-ink-3)", textTransform: "uppercase" }}>Consultation Date</div>
                <div style={{ fontWeight: 600, color: "var(--cm-ink)" }}>{new Date().toLocaleDateString("en-IN")}</div>
              </div>
            </div>

            {/* Body of Prescription */}
            <div style={{ padding: "28px 32px" }}>
              {/* Diagnosis & Clinical Summary */}
              <div style={{ marginBottom: 24 }}>
                <div style={{ fontSize: "var(--cm-text-xs)", color: "var(--cm-ink-3)", fontWeight: 600, textTransform: "uppercase", marginBottom: 4 }}>
                  Diagnosis
                </div>
                <div style={{ fontSize: "var(--cm-text-lg)", fontWeight: 600, color: "var(--cm-active)" }}>
                  {aiAnalysis.diagnosis || diagnosis}
                </div>
                <p style={{ margin: "8px 0 0 0", color: "var(--cm-ink-2)", fontSize: "var(--cm-text-sm)", lineHeight: 1.6 }}>
                  {aiAnalysis.summary || clinicalNotes}
                </p>
              </div>

              {/* Rx Medicines Table */}
              <div style={{ marginBottom: 28 }}>
                <div style={{ fontSize: "var(--cm-text-sm)", fontWeight: 600, color: "var(--cm-ink)", textTransform: "uppercase", borderBottom: "2px solid var(--cm-active)", paddingBottom: 6, marginBottom: 12 }}>
                  ℞ Prescribed Medications
                </div>

                <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                  {(aiAnalysis.medicines || medicines).map((med: any, idx: number) => (
                    <div
                      key={idx}
                      style={{
                        padding: "12px 14px",
                        borderRadius: "var(--cm-radius-sm)",
                        background: "var(--cm-surface-2)",
                        border: "1px solid var(--cm-line)",
                        display: "flex",
                        justifyContent: "space-between",
                        alignItems: "center",
                        flexWrap: "wrap",
                        gap: 8,
                      }}
                    >
                      <div>
                        <div style={{ fontWeight: 600, fontSize: "var(--cm-text-sm)", color: "var(--cm-ink)", display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                          <span>{idx + 1}. {med.generic_name || med.name}</span>
                          {(med.form || med.route) && (
                            <span style={{ fontSize: "0.7rem", fontWeight: 700, padding: "2px 7px", borderRadius: 6, background: "#e0f2fe", color: "#0369a1", display: "inline-flex", alignItems: "center", gap: 4 }}>
                              {(med.form || "").toLowerCase().includes("inj") ? <Syringe size={11} /> : <Pill size={11} />}
                              {[med.form, med.route].filter(Boolean).join(" · ")}
                            </span>
                          )}
                        </div>
                        <div style={{ fontSize: "var(--cm-text-xs)", color: "var(--cm-ink-3)", marginTop: 2 }}>
                          Instructions: {med.instructions || med.notes || "After food"}
                        </div>
                      </div>
                      <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                        <span className="cm-pill cm-pill--active">
                          {med.dosage || med.dose}
                        </span>
                        <span className="cm-pill cm-pill--active">
                          {med.frequency || med.freq}
                        </span>
                        <span className="cm-pill cm-pill--done">
                          {med.duration || med.days}
                        </span>
                      </div>
                    </div>
                  ))}
                </div>
              </div>

              {/* Advised Lab Investigations */}
              {((aiAnalysis.lab_tests?.length > 0) || orderedLabTests.length > 0) && (
                <div style={{ marginBottom: 24 }}>
                  <div style={{ fontSize: "var(--cm-text-xs)", color: "var(--cm-ink-3)", fontWeight: 600, textTransform: "uppercase", marginBottom: 6 }}>
                    Advised Investigations / Home Sample Collection
                  </div>
                  <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
                    {(aiAnalysis.lab_tests?.length ? aiAnalysis.lab_tests : orderedLabTests).map((test: string, idx: number) => (
                      <span key={idx} className="cm-pill cm-pill--active">
                        {test}
                      </span>
                    ))}
                  </div>
                </div>
              )}

              {(aiAnalysis.followup_in_days || followupDays) && (
                <div style={{ marginBottom: 20, padding: "10px 14px", borderRadius: 10, background: "#eff6ff", border: "1px solid #bfdbfe", fontSize: "0.84rem", color: "#1e40af", fontWeight: 600 }}>
                  Follow-up Recommended: Review in {aiAnalysis.followup_in_days || followupDays} day(s)
                </div>
              )}

              {/* Digital e-Prescription Email Dispatch Panel */}
              <div
                style={{
                  borderTop: "1px solid var(--cm-line)",
                  paddingTop: 24,
                  marginTop: 20,
                  display: "flex",
                  flexDirection: "column",
                  gap: 16,
                }}
              >
                <div
                  style={{
                    background: "var(--cm-surface-2)",
                    border: "1px solid var(--cm-line-strong)",
                    borderRadius: "var(--cm-radius-sm)",
                    padding: "16px 20px",
                  }}
                >
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 10, flexWrap: "wrap", gap: 8 }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                      <Mail size={16} style={{ color: "var(--cm-active)" }} />
                      <span style={{ fontWeight: 600, fontSize: "var(--cm-text-sm)", color: "var(--cm-ink)" }}>
                        Dispatch Official NMC-Compliant e-Prescription to Patient
                      </span>
                    </div>
                    <span className="cm-pill cm-pill--active" style={{ fontSize: "var(--cm-text-xs)" }}>
                      Mandatory for Teleconsultation
                    </span>
                  </div>

                  <p style={{ margin: "0 0 12px 0", fontSize: "var(--cm-text-xs)", color: "var(--cm-ink-2)" }}>
                    Under the NMC Telemedicine Practice Guidelines 2026, the consulting doctor must transmit the digitally signed prescription directly to the patient&apos;s verified email address.
                  </p>

                  <div className="cm-mc-stack" style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
                    <div style={{ flex: 1, minWidth: "260px" }}>
                      <input
                        type="email"
                        value={patientEmailInput}
                        onChange={(e) => {
                          setPatientEmailInput(e.target.value);
                          setRxEmailError("");
                        }}
                        placeholder="patient.email@example.com (Mandatory)"
                        style={{
                          width: "100%",
                          padding: "10px 14px",
                          borderRadius: "var(--cm-radius-sm)",
                          border: "1px solid var(--cm-line-strong)",
                          fontSize: "var(--cm-text-sm)",
                          outline: "none",
                        }}
                      />
                    </div>
                    <button
                      type="button"
                      onClick={handleSendRxEmail}
                      disabled={isSendingRxEmail || rxEmailSent}
                      className="cm-btn cm-btn--primary"
                      style={{ display: "inline-flex", alignItems: "center", gap: 8, fontWeight: 600 }}
                    >
                      {rxEmailSent ? (
                        <>
                          <CheckCircle2 size={16} /> e-Prescription Dispatched!
                        </>
                      ) : isSendingRxEmail ? (
                        "Transmitting e-Rx via SMTP..."
                      ) : (
                        <>
                          <Send size={16} /> Send e-Prescription to Patient Email
                        </>
                      )}
                    </button>
                  </div>

                  {rxEmailError && (
                    <div style={{ marginTop: 10, fontSize: "var(--cm-text-xs)", color: "var(--cm-urgent)", display: "flex", alignItems: "center", gap: 6 }}>
                      <AlertCircle size={14} /> {rxEmailError}
                    </div>
                  )}

                  {rxEmailSent && (
                    <div style={{ marginTop: 10, fontSize: "var(--cm-text-xs)", color: "var(--cm-done)", display: "flex", alignItems: "flex-start", gap: 6, fontWeight: 600, overflowWrap: "anywhere" }}>
                      <CheckCircle2 size={14} style={{ flexShrink: 0, marginTop: 2 }} /> <span>Official e-Prescription successfully delivered to {patientEmailInput || patientData.email}. A cryptographic audit trail was generated.</span>
                    </div>
                  )}
                </div>

                <div
                  style={{
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "center",
                    flexWrap: "wrap",
                    gap: 12,
                    paddingTop: 8,
                  }}
                >
                  <div style={{ fontSize: "var(--cm-text-xs)", color: "var(--cm-ink-3)" }}>
                    Digital Rx timestamped: {new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })} · Linked to Patient EHR
                  </div>
                  <div className="cm-mc-stack" style={{ display: "flex", gap: 10 }}>
                    <button
                      type="button"
                      onClick={() => window.print()}
                      className="cm-btn cm-btn--secondary cm-btn--sm"
                      style={{ display: "flex", alignItems: "center", gap: 6 }}
                    >
                      <Printer size={16} /> Print / Save PDF
                    </button>
                    <button
                      type="button"
                      onClick={() => router.push("/dashboard/doctor")}
                      className="cm-btn cm-btn--secondary cm-btn--sm"
                      style={{ display: "flex", alignItems: "center", gap: 6 }}
                    >
                      <ArrowLeft size={16} /> Return to Doctor Station
                    </button>
                  </div>
                </div>
              </div>
            </div>
          </div>
        )}
      </main>

      {/* Attachment Image Lightbox Modal */}
      {previewAttachment && previewAttachment.signed_url && (
        <div
          onClick={() => setPreviewAttachment(null)}
          style={{
            position: "fixed",
            inset: 0,
            background: "rgba(15, 23, 42, 0.85)",
            zIndex: 11000,
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            padding: 16,
          }}
        >
          <div
            onClick={(e) => e.stopPropagation()}
            style={{
              background: "#ffffff",
              borderRadius: 16,
              maxWidth: 780,
              width: "100%",
              maxHeight: "90dvh",
              overflow: "hidden",
              display: "flex",
              flexDirection: "column",
            }}
          >
            <div style={{ padding: "12px 16px", borderBottom: "1px solid #e2e8f0", display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <div>
                <strong style={{ fontSize: "0.95rem", color: "#0f172a" }}>{previewAttachment.title}</strong>
                {previewAttachment.notes && (
                  <div style={{ fontSize: "0.76rem", color: "#64748b" }}>{previewAttachment.notes}</div>
                )}
              </div>
              <button
                type="button"
                onClick={() => setPreviewAttachment(null)}
                style={{ background: "#f1f5f9", border: "none", borderRadius: 8, width: 36, height: 36, display: "grid", placeItems: "center", cursor: "pointer" }}
              >
                <X size={18} />
              </button>
            </div>
            <div style={{ padding: 12, overflow: "auto", textAlign: "center", background: "#0f172a" }}>
              <img
                src={previewAttachment.signed_url}
                alt={previewAttachment.title}
                style={{ maxWidth: "100%", maxHeight: "75dvh", objectFit: "contain", borderRadius: 8 }}
              />
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
