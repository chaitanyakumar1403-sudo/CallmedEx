"use client";

import { useState, useEffect, useRef } from "react";
import { Icon, Panel, Pill, Modal } from "@/components/ui";
import {
  Building2, Clock, FileText, FlaskConical, GraduationCap, Mail,
  MapPin, Package, Phone, Stethoscope, Syringe, User, Pencil, Check,
  X, ShieldCheck, Sparkles, AlertCircle, CheckCircle2, Award, Lock, Download,
  Camera, Upload, Trash2, RefreshCw
} from "@/components/ui/icons";
import type { LucideIcon } from "@/components/ui/icons";
import MouDocuments, { type MouDocument } from "@/components/MouDocuments";

interface DashboardProfileProps {
  profile: any;
  role: string;
  onProfileUpdated?: (updated: any) => void;
}

const apiBase = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
const getToken = () => (typeof window !== "undefined" ? localStorage.getItem("token") : null);

export default function DashboardProfile({ profile, role, onProfileUpdated }: DashboardProfileProps) {
  const [currentProfile, setCurrentProfile] = useState<any>(profile || {});
  const [isEditing, setIsEditing] = useState(false);
  const [saving, setSaving] = useState(false);
  const [verifying, setVerifying] = useState(false);
  const [saveMsg, setSaveMsg] = useState<{ text: string; ok: boolean } | null>(null);

  // Profile Photo Studio state
  const [profilePhoto, setProfilePhoto] = useState<string>(
    profile?.profile_photo_url || ""
  );
  const [photoUploading, setPhotoUploading] = useState(false);
  const [photoError, setPhotoError] = useState<string | null>(null);
  const [photoSuccess, setPhotoSuccess] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const cameraInputRef = useRef<HTMLInputElement>(null);

  // Live camera studio. `capture="user"` on a file input is ignored by every
  // desktop browser, which is why "Take Live Photo" used to open the same
  // file picker as "Choose Profile Photo". getUserMedia opens the real camera
  // everywhere; the capture input stays only as the no-camera-API fallback.
  const [cameraOpen, setCameraOpen] = useState(false);
  const [cameraReady, setCameraReady] = useState(false);
  const [cameraError, setCameraError] = useState<string | null>(null);
  const [capturedBlob, setCapturedBlob] = useState<Blob | null>(null);
  const [capturedUrl, setCapturedUrl] = useState<string | null>(null);
  const [cameraAttempt, setCameraAttempt] = useState(0);
  const videoRef = useRef<HTMLVideoElement>(null);
  const streamRef = useRef<MediaStream | null>(null);

  const stopCameraStream = () => {
    streamRef.current?.getTracks().forEach((t) => t.stop());
    streamRef.current = null;
    setCameraReady(false);
  };

  // The <video> only exists once the modal has rendered, so the stream is
  // attached from an effect rather than from the click handler. `cancelled`
  // stops a slow permission prompt from attaching a stream to a closed modal.
  useEffect(() => {
    if (!cameraOpen || capturedBlob) return;
    let cancelled = false;
    setCameraError(null);
    setCameraReady(false);
    (async () => {
      const attempts: MediaStreamConstraints[] = [
        { video: { facingMode: "user", width: { ideal: 1280 }, height: { ideal: 960 } }, audio: false },
        { video: { facingMode: "user" }, audio: false },
        { video: true, audio: false },
      ];
      let lastErr: unknown = null;
      for (const c of attempts) {
        try {
          const s = await navigator.mediaDevices.getUserMedia(c);
          if (cancelled) { s.getTracks().forEach((t) => t.stop()); return; }
          streamRef.current = s;
          const v = videoRef.current;
          if (v) {
            v.srcObject = s;
            v.onloadedmetadata = () => { if (!cancelled) setCameraReady(true); };
            v.play().catch(() => {});
          }
          return;
        } catch (err) {
          lastErr = err;
        }
      }
      if (cancelled) return;
      const name = lastErr instanceof DOMException ? lastErr.name : "";
      setCameraError(
        name === "NotAllowedError" || name === "PermissionDeniedError"
          ? "Camera permission was blocked. Allow camera access from your browser's address bar, then press Retry."
          : name === "NotFoundError" || name === "DevicesNotFoundError"
          ? "No camera was found on this device. Use Choose Profile Photo instead."
          : name === "NotReadableError"
          ? "Your camera is in use by another app. Close that app, then press Retry."
          : "The camera could not be started. Press Retry or use Choose Profile Photo."
      );
    })();
    return () => { cancelled = true; stopCameraStream(); };
  }, [cameraOpen, capturedBlob, cameraAttempt]);

  useEffect(() => () => {
    if (capturedUrl) URL.revokeObjectURL(capturedUrl);
  }, [capturedUrl]);

  const openCamera = () => {
    setPhotoError(null);
    setPhotoSuccess(null);
    if (typeof navigator === "undefined" || !navigator.mediaDevices?.getUserMedia) {
      // No camera API (insecure origin, old WebView): the OS capture sheet is
      // the only remaining route to the camera.
      cameraInputRef.current?.click();
      return;
    }
    setCapturedBlob(null);
    setCapturedUrl(null);
    setCameraOpen(true);
  };

  const closeCamera = () => {
    stopCameraStream();
    setCameraOpen(false);
    setCameraError(null);
    setCapturedBlob(null);
    setCapturedUrl(null);
  };

  const capturePhoto = () => {
    const video = videoRef.current;
    if (!video || !video.videoWidth) return;
    const canvas = document.createElement("canvas");
    canvas.width = video.videoWidth;
    canvas.height = video.videoHeight;
    const ctx = canvas.getContext("2d");
    if (!ctx) {
      setCameraError("This browser could not capture the frame. Use Choose Profile Photo instead.");
      return;
    }
    // The preview is mirrored; the saved photo is mirrored the same way so the
    // practitioner publishes exactly the image they approved.
    ctx.translate(canvas.width, 0);
    ctx.scale(-1, 1);
    ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
    canvas.toBlob((blob) => {
      if (!blob) {
        setCameraError("The photo could not be captured. Please try again.");
        return;
      }
      stopCameraStream();
      setCapturedBlob(blob);
      setCapturedUrl(URL.createObjectURL(blob));
    }, "image/jpeg", 0.9);
  };

  const retakePhoto = () => {
    setCapturedBlob(null);
    setCapturedUrl(null);
  };

  const confirmCapturedPhoto = async () => {
    if (!capturedBlob) return;
    const file = new File([capturedBlob], `live_photo_${Date.now()}.jpg`, { type: "image/jpeg" });
    closeCamera();
    await handlePhotoUpload(file);
  };

  useEffect(() => {
    if (["doctor", "dentist", "physiotherapist", "dietitian", "nurse", "phlebotomist"].includes(role)) {
      fetch(`${apiBase}/api/providers/my-profile-photo`, {
        headers: { Authorization: `Bearer ${getToken()}` },
      })
        .then((res) => res.json())
        .then((data) => {
          if (data.success && data.profile_photo_url) {
            setProfilePhoto(data.profile_photo_url);
          }
        })
        .catch(() => {});
    }
  }, [role]);

  // Edit form state
  const profileSpecsText = (src: any) =>
    Array.isArray(src?.specializations)
      ? src.specializations.filter(Boolean).join(", ")
      : src?.specialization || "";

  const [formData, setFormData] = useState({
    full_name: profile?.full_name || profile?.organization_name || "",
    mobile: profile?.mobile || profile?.mobile_number || profile?.phone || "",
    specialization: profileSpecsText(profile),
    qualification: profile?.qualification || "",
    hospital_clinic_name: profile?.clinic_center_name || profile?.hospital_clinic_name || profile?.clinic_name || "",
    medical_license_number:
      profile?.physio_license_number ||
      profile?.nursing_license_number ||
      profile?.dental_license_number ||
      profile?.certification_number ||
      profile?.medical_license_number ||
      profile?.license_number ||
      profile?.registration_number ||
      "",
    years_of_experience: profile?.years_of_experience || 0,
    bio: profile?.bio || "",
    fee_justification: profile?.fee_justification || "",
    urgent_home_visit_fee: profile?.urgent_home_visit_fee || "",
    normal_home_visit_fee: profile?.normal_home_visit_fee || "",
    nurse_type: profile?.nurse_type || "full_time",
  });

  // Pharmacy operational details (pharmacies table). Licence, drug licence and
  // GST numbers are verification-bound, so they are shown but not editable.
  const pharmacyFormFrom = (src: any) => ({
    pharmacy_name: src?.pharmacy_name || src?.full_name || "",
    mobile: src?.mobile || src?.mobile_number || src?.phone || "",
    pharmacist_in_charge: src?.pharmacist_in_charge || "",
    operating_hours: src?.operating_hours || "",
    home_delivery: Boolean(src?.home_delivery),
    available_24x7: Boolean(src?.available_24x7),
    service_radius_km: src?.service_radius_km ? String(src.service_radius_km) : "",
  });
  const [pharmForm, setPharmForm] = useState(() => pharmacyFormFrom(profile));

  // MOU Modal State
  const [showMOUModal, setShowMOUModal] = useState(false);
  const [mouLoading, setMOULoading] = useState(false);
  const [mouData, setMOUData] = useState<any>(null);
  const [mouError, setMOUError] = useState<string | null>(null);

  if (!profile && !currentProfile) return null;

  const p = currentProfile || profile;

  // Open MOU Modal & fetch this provider's own original agreement(s)
  const handleOpenMOU = async () => {
    setShowMOUModal(true);
    setMOULoading(true);
    setMOUError(null);
    try {
      const res = await fetch(`${apiBase}/api/providers/mou`, {
        headers: {
          Authorization: `Bearer ${getToken()}`,
        },
      });
      const data = await res.json();
      if (res.ok && data.success) {
        setMOUData(data);
      } else {
        setMOUError(data.detail || "Your agreement could not be loaded. Please try again.");
      }
    } catch (e) {
      console.error("Failed to load MOU:", e);
      setMOUError("Your agreement could not be loaded. Please check your connection and try again.");
    } finally {
      setMOULoading(false);
    }
  };

  const mouDocuments: MouDocument[] = Array.isArray(mouData?.documents) ? mouData.documents : [];
  const mouAcceptedAt: string | null = mouData?.acceptance?.accepted_at || null;

  // Run instant credential verification check
  const handleRunVerification = async () => {
    setVerifying(true);
    setSaveMsg(null);
    try {
      const token = getToken();
      if (!token) return;
      const res = await fetch(`${apiBase}/api/verification/verify`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${token}`,
        },
      });
      const data = await res.json();
      if (res.ok && data.success && data.data?.status === "verified") {
        const updated = { ...currentProfile, verification_status: "verified" };
        setCurrentProfile(updated);
        if (onProfileUpdated) onProfileUpdated(updated);
        setSaveMsg({ text: "Credentials verified successfully! Your account is now active.", ok: true });
      } else {
        const msg = data.message || (data.data?.checks?.filter((c: any) => !c.passed).map((c: any) => c.detail).join(", ")) || "Verification is in progress.";
        setSaveMsg({ text: msg, ok: false });
      }
    } catch {
      setSaveMsg({ text: "Network error connecting to verification service.", ok: false });
    } finally {
      setVerifying(false);
    }
  };

  // Save edited profile
  const handleSaveProfile = async (e: React.FormEvent) => {
    e.preventDefault();
    setSaving(true);
    setSaveMsg(null);
    if (role === "pharmacy") {
      const radius = pharmForm.service_radius_km ? Number(pharmForm.service_radius_km) : undefined;
      if (!pharmForm.pharmacy_name.trim()) {
        setSaveMsg({ text: "Pharmacy name cannot be empty.", ok: false });
        setSaving(false);
        return;
      }
      if (radius !== undefined && !(radius > 0 && radius <= 50)) {
        setSaveMsg({ text: "Delivery radius must be between 1 and 50 km.", ok: false });
        setSaving(false);
        return;
      }
      try {
        const res = await fetch(`${apiBase}/api/providers/profile`, {
          method: "PUT",
          headers: { "Content-Type": "application/json", Authorization: `Bearer ${getToken()}` },
          body: JSON.stringify({
            full_name: pharmForm.pharmacy_name.trim(),
            pharmacy_name: pharmForm.pharmacy_name.trim(),
            mobile: pharmForm.mobile.trim(),
            pharmacist_in_charge: pharmForm.pharmacist_in_charge.trim(),
            operating_hours: pharmForm.operating_hours.trim(),
            home_delivery: pharmForm.home_delivery,
            available_24x7: pharmForm.available_24x7,
            service_radius_km: radius,
          }),
        });
        const data = await res.json();
        if (res.ok && data.success) {
          const updated = {
            ...currentProfile,
            ...pharmForm,
            full_name: pharmForm.pharmacy_name.trim(),
            service_radius_km: radius ?? currentProfile?.service_radius_km,
            verification_status: data.data?.verification_status || currentProfile?.verification_status,
          };
          setCurrentProfile(updated);
          if (onProfileUpdated) onProfileUpdated(updated);
          setSaveMsg({ text: "Pharmacy details saved.", ok: true });
          setIsEditing(false);
        } else {
          setSaveMsg({ text: data.detail || "Could not save your pharmacy details.", ok: false });
        }
      } catch {
        setSaveMsg({ text: "Network error saving your pharmacy details.", ok: false });
      } finally {
        setSaving(false);
      }
      return;
    }
    try {
      const res = await fetch(`${apiBase}/api/providers/profile`, {
        method: "PUT",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${getToken()}`,
        },
        body: JSON.stringify({
          full_name: formData.full_name,
          mobile: formData.mobile,
          specialization: formData.specialization,
          specializations:
            role === "physiotherapist"
              ? formData.specialization
                  .split(",")
                  .map((s: string) => s.trim())
                  .filter(Boolean)
              : undefined,
          qualification: formData.qualification,
          hospital_clinic_name: formData.hospital_clinic_name,
          medical_license_number: formData.medical_license_number,
          certification_number: formData.medical_license_number,
          years_of_experience: Number(formData.years_of_experience) || 0,
          bio: formData.bio,
          fee_justification: formData.fee_justification,
          urgent_home_visit_fee: formData.urgent_home_visit_fee ? Number(formData.urgent_home_visit_fee) : undefined,
          normal_home_visit_fee: formData.normal_home_visit_fee ? Number(formData.normal_home_visit_fee) : undefined,
          nurse_type: role === "nurse" ? formData.nurse_type : undefined,
        }),
      });

      const data = await res.json();
      if (res.ok && data.success) {
        const newStatus = data.data?.verification_status || currentProfile?.verification_status;
        setSaveMsg({
          text: newStatus === "verified"
            ? "Professional credentials updated and verified successfully."
            : "Professional credentials and fee presentation updated successfully.",
          ok: true
        });
        setIsEditing(false);
        const updated = {
          ...currentProfile,
          ...formData,
          ...(role === "physiotherapist"
            ? {
                physio_license_number: formData.medical_license_number || currentProfile?.physio_license_number,
                clinic_center_name: formData.hospital_clinic_name,
                specializations: formData.specialization
                  .split(",")
                  .map((s: string) => s.trim())
                  .filter(Boolean),
              }
            : {}),
          certification_number: formData.medical_license_number || currentProfile?.certification_number,
          verification_status: newStatus,
        };
        setCurrentProfile(updated);
        if (onProfileUpdated) onProfileUpdated(updated);
      } else {
        setSaveMsg({ text: data.detail || "Failed to update profile.", ok: false });
      }
    } catch {
      setSaveMsg({ text: "Network error saving profile changes.", ok: false });
    } finally {
      setSaving(false);
    }
  };

  const handlePhotoFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (file) handlePhotoUpload(file);
    e.target.value = "";
  };

  const handlePhotoUpload = async (file: File) => {
    if (!file) return;
    setPhotoError(null);
    setPhotoSuccess(null);

    // Guard: max 4MB
    if (file.size > 4 * 1024 * 1024) {
      setPhotoError("Profile photo must be less than 4MB.");
      return;
    }

    const ext = file.name.split(".").pop()?.toLowerCase();
    if (!["jpg", "jpeg", "png", "webp"].includes(ext || "")) {
      setPhotoError("Please select a JPEG, PNG, or WebP image.");
      return;
    }

    setPhotoUploading(true);
    const fd = new FormData();
    fd.append("file", file);

    try {
      const res = await fetch(`${apiBase}/api/providers/profile-photo`, {
        method: "POST",
        headers: {
          Authorization: `Bearer ${getToken()}`,
        },
        body: fd,
      });
      const data = await res.json();
      if (res.ok && data.success) {
        setProfilePhoto(data.profile_photo_url);
        setPhotoSuccess("Practitioner photo verified and published to consultation & booking.");
        if (onProfileUpdated) {
          onProfileUpdated({ ...currentProfile, profile_photo_url: data.profile_photo_url });
        }
      } else {
        setPhotoError(data.detail || "Failed to upload photo. Please verify image format.");
      }
    } catch (err) {
      console.error(err);
      setPhotoError("Network error while uploading photo.");
    } finally {
      setPhotoUploading(false);
    }
  };

  const handleDeletePhoto = async () => {
    if (!confirm("Are you sure you want to remove your profile photo?")) return;
    setPhotoUploading(true);
    setPhotoError(null);
    setPhotoSuccess(null);

    try {
      const res = await fetch(`${apiBase}/api/providers/profile-photo`, {
        method: "DELETE",
        headers: {
          Authorization: `Bearer ${getToken()}`,
        },
      });
      const data = await res.json();
      if (res.ok && data.success) {
        setProfilePhoto("");
        setPhotoSuccess("Profile photo removed.");
        if (onProfileUpdated) {
          onProfileUpdated({ ...currentProfile, profile_photo_url: "" });
        }
      } else {
        setPhotoError(data.detail || "Failed to remove photo.");
      }
    } catch (err) {
      console.error(err);
      setPhotoError("Network error while removing photo.");
    } finally {
      setPhotoUploading(false);
    }
  };

  const isPractitioner = ["doctor", "dentist", "physiotherapist", "dietitian", "nurse", "phlebotomist"].includes(role);
  const initials = (formData.full_name || p.full_name || (role === "phlebotomist" ? "PH" : "DR"))
    .split(" ")
    .map((s: string) => s[0])
    .filter(Boolean)
    .slice(0, 2)
    .join("")
    .toUpperCase();

  const field = (icon: LucideIcon, label: string, value: unknown, capitalize = false) => {
    const valText = value ? String(value) : "N/A";
    return (
      <div className="cm-profile__item">
        <dt className="cm-profile__label">
          <Icon as={icon} size={14} />
          {label}
        </dt>
        <dd className={`cm-profile__value${capitalize ? " cm-profile__value--cap" : ""}`}>
          {valText}
        </dd>
      </div>
    );
  };

  return (
    <div className="cm-profile-stack">
      {saveMsg && (
        <div className={`cm-profile-alert ${saveMsg.ok ? "cm-profile-alert--ok" : "cm-profile-alert--err"}`}>
          <div className="cm-profile-alert__content">
            <Icon as={saveMsg.ok ? CheckCircle2 : AlertCircle} size={16} />
            <span>{saveMsg.text}</span>
          </div>
          <button
            type="button"
            onClick={() => setSaveMsg(null)}
            className="cm-profile-alert__close"
            aria-label="Dismiss message"
          >
            <Icon as={X} size={16} />
          </button>
        </div>
      )}

      {/* Practitioner Profile Photo Studio (CallMedex Style) */}
      {isPractitioner && (
        <div className="cm-profile-studio">
          {/* Avatar Preview */}
          <div className="cm-profile-studio__avatar-col">
            <div className="cm-profile-studio__avatar-wrap">
              {profilePhoto ? (
                <img
                  src={profilePhoto}
                  alt={formData.full_name || "Practitioner"}
                  className="cm-profile-studio__avatar-img"
                />
              ) : (
                <div className="cm-profile-studio__avatar-placeholder">
                  {initials}
                </div>
              )}
              {profilePhoto && (
                <div className="cm-profile-studio__verified-badge" title="Photo Verified">
                  <CheckCircle2 size={16} />
                </div>
              )}
            </div>

            <span
              className={`cm-profile-studio__status ${
                profilePhoto ? "cm-profile-studio__status--active" : "cm-profile-studio__status--pending"
              }`}
            >
              ● {profilePhoto ? "PHOTO ACTIVE" : "PHOTO RECOMMENDED"}
            </span>
          </div>

          {/* Controls & Guidance */}
          <div className="cm-profile-studio__body">
            <div className="cm-profile-studio__header">
              <Sparkles size={16} className="cm-profile-studio__icon" />
              <h3 className="cm-profile-studio__title">
                Practitioner Profile Photo &amp; Patient Trust Representation
              </h3>
            </div>
            <p className="cm-profile-studio__desc">
              Your verified photo replaces generic placeholder icons on the {role === "phlebotomist" ? (
                <><strong>Doorstep Sample Collection Tracker</strong>, <strong>Patient Booking Receipt</strong>, and <strong>Direct Dispatch Console</strong>.</>
              ) : (
                <>public <strong>Consultation Directory</strong>, <strong>Tariff Justification Modal</strong>, and <strong>Video Consultation Waiting Room</strong>.</>
              )} Photos must be under 4MB (JPEG, PNG, or WebP).
            </p>

            {/* Hidden File Inputs */}
            <input
              type="file"
              ref={fileInputRef}
              accept="image/jpeg,image/png,image/webp"
              onChange={handlePhotoFileChange}
              className="cm-profile-studio__file-input"
            />
            <input
              type="file"
              ref={cameraInputRef}
              accept="image/*"
              capture="user"
              onChange={handlePhotoFileChange}
              className="cm-profile-studio__file-input"
            />

            {/* Buttons */}
            <div className="cm-profile-studio__actions">
              <button
                type="button"
                onClick={() => fileInputRef.current?.click()}
                disabled={photoUploading}
                className="cm-profile-studio__btn-primary"
              >
                {photoUploading ? (
                  <RefreshCw size={15} className="animate-spin" />
                ) : (
                  <Upload size={15} />
                )}
                <span>{photoUploading ? "Uploading Photo..." : "Choose Profile Photo"}</span>
              </button>

              <button
                type="button"
                onClick={openCamera}
                disabled={photoUploading}
                className="cm-profile-studio__btn-secondary"
              >
                <Camera size={15} />
                <span>Take Live Photo</span>
              </button>

              {profilePhoto && (
                <button
                  type="button"
                  onClick={handleDeletePhoto}
                  disabled={photoUploading}
                  className="cm-profile-studio__btn-danger"
                >
                  <Trash2 size={14} />
                  <span>Remove</span>
                </button>
              )}
            </div>

            <Modal
              open={cameraOpen}
              onClose={closeCamera}
              title={capturedUrl ? "Review your live photo" : "Take a live photo"}
              footer={
                capturedUrl ? (
                  <>
                    <button type="button" onClick={retakePhoto} className="cm-profile-studio__btn-secondary">
                      <RefreshCw size={15} />
                      <span>Retake</span>
                    </button>
                    <button type="button" onClick={confirmCapturedPhoto} className="cm-profile-studio__btn-primary">
                      <Check size={15} />
                      <span>Use this photo</span>
                    </button>
                  </>
                ) : cameraError ? (
                  <>
                    <button type="button" onClick={closeCamera} className="cm-profile-studio__btn-secondary">
                      <span>Cancel</span>
                    </button>
                    <button type="button" onClick={() => setCameraAttempt((n) => n + 1)} className="cm-profile-studio__btn-primary">
                      <RefreshCw size={15} />
                      <span>Retry</span>
                    </button>
                  </>
                ) : (
                  <>
                    <button type="button" onClick={closeCamera} className="cm-profile-studio__btn-secondary">
                      <span>Cancel</span>
                    </button>
                    <button
                      type="button"
                      onClick={capturePhoto}
                      disabled={!cameraReady}
                      className="cm-profile-studio__btn-primary"
                    >
                      <Camera size={15} />
                      <span>{cameraReady ? "Capture photo" : "Starting camera..."}</span>
                    </button>
                  </>
                )
              }
            >
              <div className="cm-camera-studio">
                {capturedUrl ? (
                  <img src={capturedUrl} alt="Captured live photo preview" className="cm-camera-studio__media" />
                ) : cameraError ? (
                  <div className="cm-camera-studio__error" role="alert">
                    <AlertCircle size={20} />
                    <span>{cameraError}</span>
                  </div>
                ) : (
                  <>
                    <video
                      ref={videoRef}
                      autoPlay
                      playsInline
                      muted
                      className="cm-camera-studio__media cm-camera-studio__media--mirror"
                    />
                    <div className="cm-camera-studio__guide" aria-hidden="true" />
                    {!cameraReady && (
                      <div className="cm-camera-studio__loading">
                        <RefreshCw size={18} className="animate-spin" />
                        <span>Waiting for camera permission...</span>
                      </div>
                    )}
                  </>
                )}
              </div>
              <p className="cm-camera-studio__hint">
                Face the camera in good light, centre your face in the oval, and remove sunglasses.
              </p>
            </Modal>

            {/* Success & Error alerts */}
            {photoSuccess && (
              <div className="cm-profile-studio__alert-success">
                <CheckCircle2 size={15} />
                <span>{photoSuccess}</span>
              </div>
            )}
            {photoError && (
              <div className="cm-profile-studio__alert-error">
                <AlertCircle size={15} />
                <span>{photoError}</span>
              </div>
            )}
          </div>
        </div>
      )}

      {/* Top Header Actions: Edit & View MOU */}
      <Panel>
        <div className="cm-profile__head">
          <div className="cm-profile__actions">
            <h2 className="cm-profile__title">
              <Icon as={User} size={20} />
              {role === "pharmacy" ? "Pharmacy Registration & Licences" : "Registration & Clinical Service Profile"}
            </h2>
            {(() => {
              const status = String(p.verification_status || "").toLowerCase();
              if (status === "verified") return <Pill tone="done">{role.toUpperCase()} VERIFIED</Pill>;
              if (status === "rejected") return <Pill tone="urgent">VERIFICATION REJECTED</Pill>;
              return (
                <>
                  <Pill tone="waiting">VERIFICATION PENDING</Pill>
                  <button
                    type="button"
                    onClick={handleRunVerification}
                    disabled={verifying}
                    className="cm-btn cm-btn--secondary cm-btn--sm"
                  >
                    <Icon as={RefreshCw} size={14} className={verifying ? "animate-spin" : ""} />
                    <span>{verifying ? "Verifying..." : "Verify Credentials Now"}</span>
                  </button>
                </>
              );
            })()}
          </div>

          <div className="cm-profile__actions">
            {/* View Agreed MOU Glassmorphic Button */}
            <button
              type="button"
              onClick={() => handleOpenMOU()}
              className="cm-profile__mou-btn"
            >
              <Icon as={FileText} size={16} />
              <span>View Agreed MOU &amp; Terms</span>
            </button>

            {/* Toggle Edit Credentials */}
            <button
              type="button"
              onClick={() => {
                setIsEditing(!isEditing);
                setPharmForm(pharmacyFormFrom(p));
                setFormData({
                  full_name: p.full_name || p.organization_name || "",
                  mobile: p.mobile || p.mobile_number || p.phone || "",
                  specialization: profileSpecsText(p),
                  qualification: p.qualification || "",
                  hospital_clinic_name: p.clinic_center_name || p.hospital_clinic_name || p.clinic_name || "",
                  medical_license_number:
                    p.physio_license_number ||
                    p.nursing_license_number ||
                    p.dental_license_number ||
                    p.certification_number ||
                    p.medical_license_number ||
                    p.license_number ||
                    p.registration_number ||
                    "",
                  years_of_experience: p.years_of_experience || 0,
                  bio: p.bio || "",
                  fee_justification: p.fee_justification || "",
                  urgent_home_visit_fee: p.urgent_home_visit_fee || "",
                  normal_home_visit_fee: p.normal_home_visit_fee || "",
                  nurse_type: p.nurse_type || "full_time",
                });
              }}
              className="cm-btn cm-btn--secondary cm-btn--sm"
            >
              <Icon as={isEditing ? X : Pencil} size={14} />
              <span>{isEditing ? "Cancel Edit" : role === "pharmacy" ? "Edit Pharmacy Details" : "Edit Profile & Credentials"}</span>
            </button>
          </div>
        </div>

        {String(p.verification_status || "").toLowerCase() !== "verified" && (
          <p className="cm-profile__notice">
            <Icon as={ShieldCheck} size={16} /> <strong>Verification pending:</strong>{" "}
            {role === "pharmacy"
              ? "Your drug licence and registration documents are being reviewed. You can keep your operating details up to date below."
              : "Your credentials are pending verification. Complete your profile details and click 'Verify Credentials Now' to activate your account instantly."}
          </p>
        )}

        {/* Edit Form Mode */}
        {isEditing && role === "pharmacy" ? (
          <form onSubmit={handleSaveProfile} className="cm-profile__edit-form">
            <div className="cm-profile__form-grid">
              <div className="cm-profile__form-group">
                <label className="cm-profile__form-label" htmlFor="ph-p-name">Pharmacy Name</label>
                <input id="ph-p-name" type="text" required className="cm-input" value={pharmForm.pharmacy_name}
                  onChange={(e) => setPharmForm({ ...pharmForm, pharmacy_name: e.target.value })} />
              </div>
              <div className="cm-profile__form-group">
                <label className="cm-profile__form-label" htmlFor="ph-p-mobile">Contact Mobile Number</label>
                <input id="ph-p-mobile" type="tel" className="cm-input" value={pharmForm.mobile}
                  onChange={(e) => setPharmForm({ ...pharmForm, mobile: e.target.value })} />
              </div>
              <div className="cm-profile__form-group">
                <label className="cm-profile__form-label" htmlFor="ph-p-pic">Pharmacist in Charge</label>
                <input id="ph-p-pic" type="text" className="cm-input" value={pharmForm.pharmacist_in_charge}
                  onChange={(e) => setPharmForm({ ...pharmForm, pharmacist_in_charge: e.target.value })} />
              </div>
              <div className="cm-profile__form-group">
                <label className="cm-profile__form-label" htmlFor="ph-p-hours">Operating Hours</label>
                <input id="ph-p-hours" type="text" className="cm-input" placeholder="e.g. 8:00 AM – 10:00 PM" value={pharmForm.operating_hours}
                  onChange={(e) => setPharmForm({ ...pharmForm, operating_hours: e.target.value })} />
              </div>
              <div className="cm-profile__form-group">
                <label className="cm-profile__form-label" htmlFor="ph-p-radius">Delivery Radius (km)</label>
                <input id="ph-p-radius" type="number" min={1} max={50} step={0.5} className="cm-input" value={pharmForm.service_radius_km}
                  onChange={(e) => setPharmForm({ ...pharmForm, service_radius_km: e.target.value })} />
              </div>
              <div className="cm-profile__form-group">
                <label className="cm-pharm-check">
                  <input type="checkbox" checked={pharmForm.home_delivery}
                    onChange={(e) => setPharmForm({ ...pharmForm, home_delivery: e.target.checked })} />
                  Home delivery available
                </label>
                <label className="cm-pharm-check">
                  <input type="checkbox" checked={pharmForm.available_24x7}
                    onChange={(e) => setPharmForm({ ...pharmForm, available_24x7: e.target.checked })} />
                  Open 24×7
                </label>
              </div>
            </div>
            <div className="cm-profile__form-actions">
              <button type="button" onClick={() => setIsEditing(false)} className="cm-btn cm-btn--secondary cm-btn--sm">Cancel</button>
              <button type="submit" disabled={saving} className="cm-btn cm-btn--primary cm-btn--sm">
                <Icon as={Check} size={14} />
                <span>{saving ? "Saving..." : "Save Pharmacy Details"}</span>
              </button>
            </div>
          </form>
        ) : isEditing ? (
          <form onSubmit={handleSaveProfile} className="cm-profile__edit-form">
            <div className="cm-profile__form-grid">
              <div className="cm-profile__form-group">
                <label className="cm-profile__form-label">
                  Practitioner Full Name
                </label>
                <input
                  type="text"
                  value={formData.full_name}
                  onChange={(e) => setFormData({ ...formData, full_name: e.target.value })}
                  className="cm-input"
                  required
                />
              </div>

              <div className="cm-profile__form-group">
                <label className="cm-profile__form-label">
                  Contact Mobile Number
                </label>
                <input
                  type="tel"
                  value={formData.mobile}
                  onChange={(e) => setFormData({ ...formData, mobile: e.target.value })}
                  className="cm-input"
                />
              </div>

              <div className="cm-profile__form-group">
                <label className="cm-profile__form-label">
                  {role === "physiotherapist" ? "Specializations (comma-separated)" : "Clinical Specialization"}
                </label>
                <input
                  type="text"
                  value={formData.specialization}
                  onChange={(e) => setFormData({ ...formData, specialization: e.target.value })}
                  placeholder={role === "physiotherapist" ? "e.g. Orthopedic Rehab, Neuro Rehab, Sports Injury" : "e.g. General Medicine, Cardiology, Orthopaedics"}
                  className="cm-input"
                />
              </div>

              <div className="cm-profile__form-group">
                <label className="cm-profile__form-label">
                  Degrees / Qualification
                </label>
                <input
                  type="text"
                  value={formData.qualification}
                  onChange={(e) => setFormData({ ...formData, qualification: e.target.value })}
                  placeholder={role === "physiotherapist" ? "e.g. BPT, MPT (Orthopedics)" : "e.g. MBBS, MD (General Medicine)"}
                  className="cm-input"
                />
              </div>

              <div className="cm-profile__form-group">
                <label className="cm-profile__form-label">
                  {role === "physiotherapist" ? "Clinic / Rehab Center Name" : "Hospital / Solo Clinic Name"}
                </label>
                <input
                  type="text"
                  value={formData.hospital_clinic_name}
                  onChange={(e) => setFormData({ ...formData, hospital_clinic_name: e.target.value })}
                  placeholder={role === "physiotherapist" ? "e.g. Spine & Joint Rehab Center" : "e.g. Naidu Healthcare Clinic"}
                  className="cm-input"
                />
              </div>

              <div className="cm-profile__form-group">
                <label className="cm-profile__form-label">
                  {role === "phlebotomist"
                    ? "Phlebotomy Certification / Council Reg Number"
                    : role === "nurse"
                    ? "Nursing Council Registration Number"
                    : role === "physiotherapist"
                    ? "Physiotherapy Council / IAP License Number"
                    : "Medical Council License / Reg Number"}
                </label>
                <input
                  type="text"
                  value={formData.medical_license_number}
                  onChange={(e) => setFormData({ ...formData, medical_license_number: e.target.value })}
                  placeholder={
                    role === "phlebotomist"
                      ? "e.g. 6483 or DMLT-AP-1029"
                      : role === "nurse"
                      ? "e.g. APNC-84912"
                      : role === "physiotherapist"
                      ? "e.g. State Council / IAP Reg Number"
                      : "e.g. APMC-64821-NMC"
                  }
                  className="cm-input"
                />
              </div>

              <div className="cm-profile__form-group">
                <label className="cm-profile__form-label">
                  Years of Clinical Experience
                </label>
                <input
                  type="number"
                  min={0}
                  max={60}
                  value={formData.years_of_experience}
                  onChange={(e) => setFormData({ ...formData, years_of_experience: Number(e.target.value) })}
                  className="cm-input"
                />
              </div>

              {role === "nurse" && (
                <div className="cm-profile__form-group">
                  <label className="cm-profile__form-label">
                    Nursing Engagement Type
                  </label>
                  <select
                    value={formData.nurse_type}
                    onChange={(e) => setFormData({ ...formData, nurse_type: e.target.value })}
                    className="cm-input"
                  >
                    <option value="full_time">Full-Time Staff Nurse (Priority Scheduled &amp; Advance Slots)</option>
                    <option value="part_time">Part-Time / On-Demand Nurse (Urgent Radar &amp; Overflow)</option>
                  </select>
                </div>
              )}
            </div>

            {/* Presentation & Fee Justification Fields */}
            <div className="cm-profile__justification-box">
              <h4 className="cm-profile__justification-title">
                <Icon as={Sparkles} size={16} />
                <span>Public Presentation &amp; Fee Justification</span>
              </h4>

              <div className="cm-profile__form-group">
                <label className="cm-profile__form-label">
                  Fee Justification Statement (Visible to patients when booking your service)
                </label>
                <textarea
                  rows={3}
                  value={formData.fee_justification}
                  onChange={(e) => setFormData({ ...formData, fee_justification: e.target.value })}
                  placeholder="Explain the clinical quality, dedicated evaluation time, diagnostic thoroughness, and digital prescription window justifying your fees..."
                  className="cm-input cm-input--area"
                />
              </div>

              <div className="cm-profile__form-group">
                <label className="cm-profile__form-label">
                  Clinical Background &amp; Practice Focus (Bio)
                </label>
                <textarea
                  rows={3}
                  value={formData.bio}
                  onChange={(e) => setFormData({ ...formData, bio: e.target.value })}
                  placeholder="Briefly describe your clinical philosophy, specialty focus, training, and patient care approach..."
                  className="cm-input cm-input--area"
                />
              </div>
            </div>

            <div className="cm-profile__form-actions">
              <button
                type="button"
                onClick={() => setIsEditing(false)}
                className="cm-btn cm-btn--secondary cm-btn--sm"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={saving}
                className="cm-btn cm-btn--primary cm-btn--sm"
              >
                <Icon as={Check} size={14} />
                <span>{saving ? "Saving Changes..." : "Save Profile Changes"}</span>
              </button>
            </div>
          </form>
        ) : (
          /* View Profile Mode */
          <dl className="cm-profile">
            {role === "pharmacy"
              ? field(Building2, "Pharmacy Name", p.pharmacy_name || p.full_name)
              : field(User, "Full Name", p.full_name || p.organization_name || p.pharmacy_name)}
            {field(Mail, "Email Address", p.email)}
            {field(Phone, "Phone Number", p.mobile || p.mobile_number || p.phone)}

            {/* Doctor specific details */}
            {role === "doctor" && (
              <>
                {field(Stethoscope, "Specialization", p.specialization)}
                {field(GraduationCap, "Qualification", p.qualification)}
                {field(FileText, "Medical License Number", p.medical_license_number)}
                {field(Building2, "Hospital / Clinic Name", p.hospital_clinic_name)}
                {field(Clock, "Years of Experience", p.years_of_experience ? `${p.years_of_experience} Years` : "N/A")}
              </>
            )}

            {/* Nurse specific details */}
            {role === "nurse" && (
              <>
                {field(Stethoscope, "Engagement Type", p.nurse_type === "part_time" ? "Part-Time On-Demand Nurse" : "Full-Time Nurse", true)}
                {field(Stethoscope, "Nursing Specialization", p.specialization || (Array.isArray(p.specializations) ? p.specializations.join(", ") : ""))}
                {field(FileText, "Nursing Council Reg No", p.nursing_license_number || p.license_number || p.registration_number)}
                {field(MapPin, "Service City", p.district || p.city)}
              </>
            )}

            {/* Phlebotomist specific details */}
            {role === "phlebotomist" && (
              <>
                {field(Syringe, "Employment Type", p.phleb_type?.replace("_", " "), true)}
                {field(FileText, "Certification Number", p.certification_number || p.medical_license_number)}
                {p.qualification && field(GraduationCap, "Qualification", p.qualification)}
                {field(FlaskConical, "Specimen Handling", "Cold-Chain Certified (2C-8C)")}
              </>
            )}

            {/* Dentist specific details */}
            {role === "dentist" && (
              <>
                {field(Building2, "Dental Clinic Name", p.clinic_name || p.hospital_clinic_name)}
                {field(FileText, "Dental Council Reg No", p.dental_council_reg || p.registration_number || p.license_number)}
                {field(GraduationCap, "Dental Qualification", p.qualification || "BDS / MDS")}
              </>
            )}

            {/* Physiotherapist specific details */}
            {role === "physiotherapist" && (
              <>
                {field(
                  Stethoscope,
                  "Therapy Specializations",
                  Array.isArray(p.specializations) && p.specializations.length > 0
                    ? p.specializations.join(", ")
                    : p.specialization
                )}
                {field(
                  FileText,
                  "Physiotherapy License No",
                  p.physio_license_number || p.license_number || p.registration_number
                )}
                {field(Building2, "Clinic / Rehab Center", p.clinic_center_name || p.hospital_clinic_name)}
                {field(GraduationCap, "Clinical Qualification", p.qualification)}
                {field(Clock, "Years of Experience", p.years_of_experience ? `${p.years_of_experience} Years` : null)}
              </>
            )}

            {/* Pharmacy specific details */}
            {role === "pharmacy" && (
              <>
                {field(User, "Pharmacist in Charge", p.pharmacist_in_charge)}
                {field(FileText, "Registration Number", p.registration_number)}
                {field(ShieldCheck, "Drug Licence Number", p.drug_license_number)}
                {field(FileText, "GST Number", p.gst_number)}
                {field(Clock, "Operating Hours", p.available_24x7 ? "Open 24×7" : p.operating_hours)}
                {field(Package, "Home Delivery", p.home_delivery ? "Available" : "Store pick-up only")}
                {field(MapPin, "Delivery Radius", p.home_delivery && p.service_radius_km ? `${p.service_radius_km} km` : null)}
                {field(MapPin, "Address", [p.address, p.city, p.pincode].filter(Boolean).join(", "))}
              </>
            )}

            {/* Organization specific details */}
            {role === "organization" && (
              <>
                {field(Building2, "Organization Type", p.organization_type, true)}
                {field(FileText, "Hospital License No", p.license_number)}
                {field(Clock, "Operating Hours", p.operating_hours || "24x7 Emergency OPD")}
              </>
            )}
          </dl>
        )}
      </Panel>

      {/* Professional Presentation & Fee Justification — practitioners who
          charge a consultation fee only. A pharmacy was shown invented doctor
          copy ("Senior clinician…") under a fee it does not charge. */}
      {isPractitioner && (
      <div className="cm-presentation-card">
        <div className="cm-presentation-card__head">
          <div>
            <div className="cm-presentation-card__meta">
              <span className="cm-presentation-card__badge">
                Patient-Facing Presentation
              </span>
              <span className="cm-presentation-card__sub">
                Visible to patients on booking
              </span>
            </div>
            <h3 className="cm-presentation-card__title">
              <Icon as={Award} size={20} />
              <span>Professional Presentation &amp; Fee Justification</span>
            </h3>
          </div>
          <button
            type="button"
            onClick={() => setIsEditing(true)}
            className="cm-presentation-card__edit-btn"
          >
            <Icon as={Pencil} size={14} />
            <span>Update Presentation</span>
          </button>
        </div>

        <div className="cm-presentation-card__grid">
          {/* Clinical Bio & Philosophy */}
          <div className="cm-presentation-card__col">
            <div className="cm-presentation-card__col-title cm-presentation-card__col-title--bio">
              <Icon as={Stethoscope} size={14} />
              <span>Clinical Background &amp; Focus</span>
            </div>
            <p className="cm-presentation-card__text">
              {p.bio || "Not added yet. Use Update Presentation to describe your background — patients see it when booking."}
            </p>
          </div>

          {/* Fee Justification */}
          <div className="cm-presentation-card__col cm-presentation-card__col--justification">
            <div className="cm-presentation-card__col-title">
              <Icon as={ShieldCheck} size={14} />
              <span>Consultation Fee Justification</span>
            </div>
            <p className="cm-presentation-card__text">
              {p.fee_justification || "Not added yet. Explain what your consultation fee covers — patients see it when booking."}
            </p>
          </div>
        </div>
      </div>
      )}

      {/* Glassmorphic MOU Viewer Modal */}
      {showMOUModal && (
        <div
          className="cm-overlay"
          onClick={() => setShowMOUModal(false)}
        >
          <div
            className="cm-modal cm-modal--mou"
            onClick={(e) => e.stopPropagation()}
            role="dialog"
            aria-modal="true"
          >
            {/* Modal Header */}
            <div className="cm-modal__head">
              <div className="cm-profile__actions">
                <div className="cm-mou-header-icon">
                  <Icon as={FileText} size={20} />
                </div>
                <div>
                  <h3 className="cm-mou-header-title">
                    {mouDocuments.length > 1
                      ? `Your CallMedex Agreements (${mouDocuments.length} documents)`
                      : mouDocuments[0]?.title || mouData?.document?.title || "Official Memorandum of Understanding (MOU)"}
                  </h3>
                  <div className="cm-mou-header-subtitle">
                    CallMedex Provider Agreement · Role: <span className="cm-mou-header-role">{role}</span> · Legal Document Store
                  </div>
                </div>
              </div>
              <button
                type="button"
                onClick={() => setShowMOUModal(false)}
                className="cm-modal__x"
                aria-label="Close dialog"
              >
                <Icon as={X} size={20} />
              </button>
            </div>

            {/* Modal Body */}
            <div className="cm-mou-body">
              {mouLoading ? (
                <div className="cm-mou-loading">
                  <Icon as={Clock} size={24} />
                  <div>Loading verified official agreement text...</div>
                </div>
              ) : mouError ? (
                <div className="cm-mou-loading" role="alert">
                  <Icon as={AlertCircle} size={24} />
                  <div>{mouError}</div>
                  <button type="button" onClick={() => handleOpenMOU()} className="cm-btn cm-btn--secondary cm-btn--sm">
                    Try again
                  </button>
                </div>
              ) : (
                <>
                  {/* Acceptance record */}
                  <div className="cm-mou-audit-strip">
                    <div>
                      <div className="cm-mou-audit-title">
                        <Icon as={CheckCircle2} size={16} />
                        <span>Digitally Accepted &amp; Legally Binding</span>
                      </div>
                      <div className="cm-mou-audit-meta">
                        Practitioner / Facility: <strong>{p.full_name || p.organization_name || "Enrolled Provider"}</strong>
                      </div>
                    </div>
                    <div className="cm-mou-audit-meta-right">
                      <div>
                        Accepted:{" "}
                        <strong>
                          {mouAcceptedAt
                            ? new Date(mouAcceptedAt).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" })
                            : "At account activation"}
                        </strong>
                      </div>
                      {mouData?.acceptance?.ip_address && (
                        <div>Recorded IP: <strong>{mouData.acceptance.ip_address}</strong></div>
                      )}
                      <div>
                        {mouDocuments.length > 0
                          ? <>Original documents: <strong>{mouDocuments.length}</strong></>
                          : <>Document Version: <strong>{mouData?.document?.version || "v1.0"}</strong></>}
                      </div>
                    </div>
                  </div>

                  {mouDocuments.length > 0 ? (
                    <MouDocuments
                      documents={mouDocuments}
                      bearer={getToken()}
                      downloadUrl={(d) => `${apiBase}/api/providers/mou/documents/${encodeURIComponent(d.key)}/download`}
                      paperMaxHeight="56vh"
                    />
                  ) : (
                    <div className="cm-mou-content">
                      {mouData?.document?.content_text || "Document text currently unavailable."}
                    </div>
                  )}
                </>
              )}
            </div>

            {/* Modal Footer */}
            <div className="cm-mou-foot">
              <div className="cm-mou-foot-legal">
                <Icon as={Lock} size={14} />
                <span>CallMedex Legal Protocol · ABDM &amp; DPDP Act 2023 Compliant</span>
              </div>
              <div className="cm-mou-foot-actions">
                {!mouLoading && !mouError && mouDocuments.length === 0 && mouData?.document?.content_text && (
                  <button
                    type="button"
                    onClick={() => {
                      const element = document.createElement("a");
                      const file = new Blob([mouData.document.content_text], { type: "text/plain;charset=utf-8" });
                      element.href = URL.createObjectURL(file);
                      element.download = `${(mouData.document.title || `CallMedex_${role}_MOU`).replace(/[^a-zA-Z0-9_-]/g, "_")}.txt`;
                      document.body.appendChild(element);
                      element.click();
                      document.body.removeChild(element);
                    }}
                    className="cm-btn cm-btn--secondary cm-btn--sm cm-mou-download-btn"
                  >
                    <Icon as={Download} size={14} />
                    <span>Download Text</span>
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => setShowMOUModal(false)}
                  className="cm-btn cm-btn--primary cm-btn--sm"
                >
                  Close MOU Details
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
