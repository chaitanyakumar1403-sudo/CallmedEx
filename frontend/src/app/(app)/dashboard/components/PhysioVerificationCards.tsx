"use client";

import { useCallback, useEffect, useState } from "react";
import { Banner, Button, Icon, Panel, Pill } from "@/components/ui";
import { AlertCircle, Camera, CheckCircle2, FileText, RefreshCw, ShieldCheck, Upload } from "@/components/ui/icons";

const apiBase = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
const getToken = () => (typeof window !== "undefined" ? localStorage.getItem("token") : null);

interface VerificationCheck {
  check?: string;
  passed?: boolean;
  detail?: string;
}

interface VerificationDocument {
  id?: string;
  document_type?: string;
  file_name?: string;
  verification_status?: string;
  verification_notes?: string;
  uploaded_at?: string;
  verified_at?: string;
}

interface VerificationStatusPayload {
  verification_status?: string;
  documents?: VerificationDocument[];
  profile_complete?: boolean;
}

interface UploadResult {
  success: boolean;
  message: string;
  status?: string;
  checks?: VerificationCheck[];
}

export default function PhysioVerificationCards({
  onStatusChanged,
}: {
  onStatusChanged?: (status: string) => void;
}) {
  const [statusLoading, setStatusLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [statusData, setStatusData] = useState<VerificationStatusPayload | null>(null);

  const [certFile, setCertFile] = useState<File | null>(null);
  const [certUploading, setCertUploading] = useState(false);
  const [certResult, setCertResult] = useState<UploadResult | null>(null);

  const [aadhaarFile, setAadhaarFile] = useState<File | null>(null);
  const [aadhaarUploading, setAadhaarUploading] = useState(false);
  const [aadhaarResult, setAadhaarResult] = useState<UploadResult | null>(null);

  const [selfieFile, setSelfieFile] = useState<File | null>(null);
  const [selfieUploading, setSelfieUploading] = useState(false);
  const [selfieResult, setSelfieResult] = useState<UploadResult | null>(null);

  const fetchStatus = useCallback(async () => {
    const token = getToken();
    if (!token) return;
    setStatusLoading(true);
    setLoadError("");
    try {
      const res = await fetch(`${apiBase}/api/verification/status`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.success) {
        setLoadError(data.detail || data.message || "Could not load verification status.");
        return;
      }
      setStatusData(data.data || {});
      if (data.data?.verification_status && onStatusChanged) {
        onStatusChanged(String(data.data.verification_status));
      }
    } catch {
      setLoadError("Network error while checking verification status.");
    } finally {
      setStatusLoading(false);
    }
  }, [onStatusChanged]);

  useEffect(() => {
    fetchStatus();
  }, [fetchStatus]);

  const uploadVerification = async (
    endpoint: string,
    file: File | null,
    setBusy: (b: boolean) => void,
    setResult: (r: UploadResult | null) => void,
    clearFile: () => void
  ) => {
    if (!file) {
      setResult({ success: false, message: "Select a file (JPEG, PNG, WEBP, or PDF up to 10MB) first." });
      return;
    }
    if (file.size > 10 * 1024 * 1024) {
      setResult({ success: false, message: "File exceeds the 10MB maximum size limit." });
      return;
    }
    const token = getToken();
    if (!token) return;

    setBusy(true);
    setResult(null);
    const fd = new FormData();
    fd.append("file", file);

    try {
      const res = await fetch(`${apiBase}${endpoint}`, {
        method: "POST",
        headers: { Authorization: `Bearer ${token}` },
        body: fd,
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setResult({
          success: false,
          message: data.detail || data.message || `Verification request failed (${res.status}).`,
        });
        return;
      }
      setResult({
        success: Boolean(data.success),
        message: data.message || "Verification check completed.",
        status: data.data?.status,
        checks: Array.isArray(data.data?.checks) ? data.data.checks : [],
      });
      if (data.success) {
        clearFile();
      }
      await fetchStatus();
    } catch {
      setResult({ success: false, message: "Network error uploading document for verification." });
    } finally {
      setBusy(false);
    }
  };

  const docs = statusData?.documents || [];
  const latestDocOf = (types: string[]) =>
    docs.find((d) => types.includes(String(d.document_type || "").toLowerCase()));
  const latestCert = latestDocOf(["degree_certificate", "registration_certificate", "license", "physio_license", "certificate"]);
  const latestAadhaar = latestDocOf(["aadhaar_card"]);
  const latestSelfie = latestDocOf(["live_selfie", "selfie"]);
  const overallStatus = String(statusData?.verification_status || "pending").toLowerCase();

  const toneForStatus = (s?: string): "done" | "waiting" | "urgent" => {
    const norm = String(s || "").toLowerCase();
    if (norm === "verified") return "done";
    if (norm.includes("reject") || norm.includes("flag")) return "urgent";
    return "waiting";
  };

  return (
    <div className="cm-physio-verify-grid">
      {loadError && (
        <div className="cm-physio-verify-full">
          <Banner tone="urgent">
            {loadError}{" "}
            <button type="button" className="cm-physio-inline-btn" onClick={fetchStatus}>
              Retry
            </button>
          </Banner>
        </div>
      )}

      <Panel>
        <div className="cm-physio-verify-card__head">
          <div className="cm-physio-verify-card__title-wrap">
            <Icon as={FileText} size={20} />
            <h3 className="cm-physio-verify-card__title">Degree &amp; License Certificate</h3>
          </div>
          <Pill tone={toneForStatus(latestCert?.verification_status || overallStatus)}>
            {statusLoading ? "CHECKING…" : (latestCert?.verification_status || overallStatus).toUpperCase()}
          </Pill>
        </div>
        <p className="cm-physio-verify-card__desc">
          Upload your BPT / MPT degree or state physiotherapy council certificate (JPEG, PNG, WEBP, or PDF, max 10MB).
          Verified via server-side OCR against your profile details.
        </p>
        {latestCert && (
          <p className="cm-physio-verify-card__meta">
            Latest submission: <strong>{latestCert.file_name || latestCert.document_type}</strong>
            {latestCert.verification_notes ? ` · ${latestCert.verification_notes}` : ""}
          </p>
        )}
        <div className="cm-physio-verify-card__controls">
          <input
            type="file"
            accept=".pdf,.jpg,.jpeg,.png,.webp"
            aria-label="Upload physiotherapy degree or license certificate"
            className="cm-input"
            onChange={(e) => {
              setCertFile(e.target.files?.[0] || null);
              setCertResult(null);
            }}
          />
          <Button
            variant="primary"
            size="sm"
            loading={certUploading}
            onClick={() =>
              uploadVerification(
                "/api/verification/verify-document",
                certFile,
                setCertUploading,
                setCertResult,
                () => setCertFile(null)
              )
            }
          >
            <Icon as={Upload} size={14} /> Verify Certificate
          </Button>
          <Button variant="ghost" size="sm" onClick={fetchStatus} aria-label="Refresh verification status">
            <Icon as={RefreshCw} size={14} />
          </Button>
        </div>
        {certResult && (
          <div className={`cm-physio-verify-result ${certResult.success ? "cm-physio-verify-result--ok" : "cm-physio-verify-result--err"}`} role="status">
            <p className="cm-physio-verify-result__msg">
              <Icon as={certResult.success ? CheckCircle2 : AlertCircle} size={16} />
              <span>{certResult.message}</span>
            </p>
            {certResult.checks && certResult.checks.length > 0 && (
              <ul className="cm-physio-verify-checks">
                {certResult.checks.map((c, idx) => (
                  <li key={idx} className={c.passed ? "cm-physio-verify-check--ok" : "cm-physio-verify-check--fail"}>
                    <strong>{c.passed ? "PASS" : "CHECK"}</strong> {c.check || "rule"}{c.detail ? `: ${c.detail}` : ""}
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </Panel>

      <Panel>
        <div className="cm-physio-verify-card__head">
          <div className="cm-physio-verify-card__title-wrap">
            <Icon as={ShieldCheck} size={20} />
            <h3 className="cm-physio-verify-card__title">Aadhaar Identity Verification</h3>
          </div>
          <Pill tone={toneForStatus(latestAadhaar?.verification_status)}>
            {statusLoading ? "CHECKING…" : (latestAadhaar?.verification_status || "NOT UPLOADED").replace(/_/g, " ").toUpperCase()}
          </Pill>
        </div>
        <p className="cm-physio-verify-card__desc">
          Upload a clear photo or PDF of your Aadhaar card. Required for doorstep home-visit identity trust and matched
          against your registered full name.
        </p>
        {latestAadhaar && (
          <p className="cm-physio-verify-card__meta">
            Latest submission: <strong>{latestAadhaar.file_name || "Aadhaar card"}</strong>
            {latestAadhaar.verification_notes ? ` · ${latestAadhaar.verification_notes}` : ""}
          </p>
        )}
        <div className="cm-physio-verify-card__controls">
          <input
            type="file"
            accept=".pdf,.jpg,.jpeg,.png,.webp"
            aria-label="Upload Aadhaar card for identity verification"
            className="cm-input"
            onChange={(e) => {
              setAadhaarFile(e.target.files?.[0] || null);
              setAadhaarResult(null);
            }}
          />
          <Button
            variant="primary"
            size="sm"
            loading={aadhaarUploading}
            onClick={() =>
              uploadVerification(
                "/api/verification/verify-aadhaar",
                aadhaarFile,
                setAadhaarUploading,
                setAadhaarResult,
                () => setAadhaarFile(null)
              )
            }
          >
            <Icon as={Upload} size={14} /> Verify Aadhaar
          </Button>
        </div>
        {aadhaarResult && (
          <div className={`cm-physio-verify-result ${aadhaarResult.success ? "cm-physio-verify-result--ok" : "cm-physio-verify-result--err"}`} role="status">
            <p className="cm-physio-verify-result__msg">
              <Icon as={aadhaarResult.success ? CheckCircle2 : AlertCircle} size={16} />
              <span>{aadhaarResult.message}</span>
            </p>
            {aadhaarResult.checks && aadhaarResult.checks.length > 0 && (
              <ul className="cm-physio-verify-checks">
                {aadhaarResult.checks.map((c, idx) => (
                  <li key={idx} className={c.passed ? "cm-physio-verify-check--ok" : "cm-physio-verify-check--fail"}>
                    <strong>{c.passed ? "PASS" : "CHECK"}</strong> {c.check || "rule"}{c.detail ? `: ${c.detail}` : ""}
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </Panel>

      <Panel>
        <div className="cm-physio-verify-card__head">
          <div className="cm-physio-verify-card__title-wrap">
            <Icon as={Camera} size={20} />
            <h3 className="cm-physio-verify-card__title">Live Selfie Verification</h3>
          </div>
          <Pill tone={toneForStatus(latestSelfie?.verification_status)}>
            {statusLoading ? "CHECKING…" : (latestSelfie?.verification_status || "NOT UPLOADED").replace(/_/g, " ").toUpperCase()}
          </Pill>
        </div>
        <p className="cm-physio-verify-card__desc">
          Capture or upload a clear, well-lit portrait photo facing the camera. Required for doorstep home-visit
          patient trust and matched against your identity review.
        </p>
        {latestSelfie && (
          <p className="cm-physio-verify-card__meta">
            Latest submission: <strong>{latestSelfie.file_name || "Live selfie"}</strong>
            {latestSelfie.verification_notes ? ` · ${latestSelfie.verification_notes}` : ""}
          </p>
        )}
        <div className="cm-physio-verify-card__controls">
          <input
            type="file"
            accept="image/jpeg,image/png,image/webp"
            capture="user"
            aria-label="Capture or upload live selfie for identity verification"
            className="cm-input"
            onChange={(e) => {
              setSelfieFile(e.target.files?.[0] || null);
              setSelfieResult(null);
            }}
          />
          <Button
            variant="primary"
            size="sm"
            loading={selfieUploading}
            onClick={() =>
              uploadVerification(
                "/api/verification/verify-selfie",
                selfieFile,
                setSelfieUploading,
                setSelfieResult,
                () => setSelfieFile(null)
              )
            }
          >
            <Icon as={Camera} size={14} /> Verify Selfie
          </Button>
        </div>
        {selfieResult && (
          <div className={`cm-physio-verify-result ${selfieResult.success ? "cm-physio-verify-result--ok" : "cm-physio-verify-result--err"}`} role="status">
            <p className="cm-physio-verify-result__msg">
              <Icon as={selfieResult.success ? CheckCircle2 : AlertCircle} size={16} />
              <span>{selfieResult.message}</span>
            </p>
            {selfieResult.checks && selfieResult.checks.length > 0 && (
              <ul className="cm-physio-verify-checks">
                {selfieResult.checks.map((c, idx) => (
                  <li key={idx} className={c.passed ? "cm-physio-verify-check--ok" : "cm-physio-verify-check--fail"}>
                    <strong>{c.passed ? "PASS" : "CHECK"}</strong> {c.check || "rule"}{c.detail ? `: ${c.detail}` : ""}
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </Panel>
    </div>
  );
}
