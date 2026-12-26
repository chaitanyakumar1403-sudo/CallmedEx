"use client";

import React, { useEffect, useId, useRef, useState } from "react";
import QRCode from "qrcode";
import {
  CheckCircle2,
  Copy,
  ExternalLink,
  Image as ImageIcon,
  QrCode,
  ShieldAlert,
  Upload,
  X,
} from "lucide-react";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

export interface MerchantQrIntent {
  payment_id: string;
  order_ref: string;
  amount: number;
  merchant_name: string;
  upi_id: string;
  upi_intent_uri: string;
  static_qr_image_url?: string;
  instructions?: string;
  allow_immediate_access: boolean;
  booking_id: string;
  description?: string;
  token: string;
}

export interface MerchantQrResult {
  ok: boolean;
  error?: string;
  paymentStatus?: string;
  bookingStatus?: string;
  utrNumber?: string;
  allowImmediateAccess?: boolean;
  message?: string;
}

const UTR_RE = /^[A-Z0-9]{10,22}$/;
const VPA_RE = /^[a-zA-Z0-9._-]{2,}@[a-zA-Z0-9.-]{2,}$/;
const ALLOWED_PROOF_TYPES = new Set([
  "image/jpeg",
  "image/png",
  "image/webp",
  "application/pdf",
]);
const MAX_PROOF_BYTES = 5 * 1024 * 1024;

function isSafeDisplayUrl(url?: string): boolean {
  const cleaned = (url || "").trim();
  if (!cleaned) return false;
  const lower = cleaned.toLowerCase();
  if (lower.startsWith("https://")) return !/\s/.test(cleaned);
  if (cleaned.startsWith("/") && !cleaned.startsWith("//")) {
    return !cleaned.includes("..") && !cleaned.includes("\\");
  }
  return false;
}

type ModalRequest = {
  intent: MerchantQrIntent;
  resolve: (res: MerchantQrResult) => void;
};

let activeModalRequest: ModalRequest | null = null;
const modalSubscribers: Array<(req: ModalRequest | null) => void> = [];

function notifyModalSubscribers() {
  const tail = modalSubscribers[modalSubscribers.length - 1];
  modalSubscribers.forEach((fn) => fn(fn === tail ? activeModalRequest : null));
}

export function openMerchantQrModal(intent: MerchantQrIntent): Promise<MerchantQrResult> {
  return new Promise((resolve) => {
    if (activeModalRequest) {
      activeModalRequest.resolve({
        ok: false,
        error: "Replaced by a new UPI QR payment session.",
      });
    }
    activeModalRequest = { intent, resolve };
    notifyModalSubscribers();
  });
}

function closeActiveModal(result: MerchantQrResult) {
  const req = activeModalRequest;
  activeModalRequest = null;
  notifyModalSubscribers();
  if (req) req.resolve(result);
}

export function MerchantUpiQrModalHost() {
  const [request, setRequest] = useState<ModalRequest | null>(null);

  useEffect(() => {
    const handler = (req: ModalRequest | null) => setRequest(req);
    modalSubscribers.push(handler);
    notifyModalSubscribers();
    return () => {
      const idx = modalSubscribers.indexOf(handler);
      if (idx !== -1) modalSubscribers.splice(idx, 1);
      notifyModalSubscribers();
    };
  }, []);

  if (!request) return null;
  return (
    <MerchantUpiQrModal
      intent={request.intent}
      onDone={(res) => closeActiveModal(res)}
    />
  );
}

function MerchantUpiQrModal({
  intent,
  onDone,
}: {
  intent: MerchantQrIntent;
  onDone: (res: MerchantQrResult) => void;
}) {
  const titleId = useId();
  const submitLockRef = useRef(false);
  const [qrDataUrl, setQrDataUrl] = useState<string>("");
  const [showStaticFallback, setShowStaticFallback] = useState(false);
  const [copied, setCopied] = useState(false);
  const [copiedAmount, setCopiedAmount] = useState(false);
  const [utr, setUtr] = useState("");
  const [payerUpi, setPayerUpi] = useState("");
  const [proofPath, setProofPath] = useState("");
  const [proofName, setProofName] = useState("");
  const [uploadingProof, setUploadingProof] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  const hasSafeStaticQr = isSafeDisplayUrl(intent.static_qr_image_url);

  useEffect(() => {
    let alive = true;
    QRCode.toDataURL(intent.upi_intent_uri, {
      width: 240,
      margin: 2,
      errorCorrectionLevel: "M",
    })
      .then((url) => {
        if (alive) setQrDataUrl(url);
      })
      .catch(() => {
        if (alive && hasSafeStaticQr) setShowStaticFallback(true);
      });
    return () => {
      alive = false;
    };
  }, [intent.upi_intent_uri, hasSafeStaticQr]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !submitting) {
        onDone({
          ok: false,
          error: "UPI QR payment was not submitted yet. Retry payment or cancel your hold below.",
        });
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onDone, submitting]);

  const handleCopyVpa = async () => {
    try {
      await navigator.clipboard.writeText(intent.upi_id);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      setError("Could not copy automatically. Please select and copy the UPI ID manually.");
    }
  };

  const handleCopyAmount = async () => {
    try {
      await navigator.clipboard.writeText(Number(intent.amount).toFixed(2));
      setCopiedAmount(true);
      setTimeout(() => setCopiedAmount(false), 1800);
    } catch {
      setError("Could not copy amount automatically. Please pay the exact amount shown.");
    }
  };

  const handleProofUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setError("");
    if (!ALLOWED_PROOF_TYPES.has(file.type)) {
      setError("Only JPEG, PNG, WebP, or PDF payment proofs are allowed.");
      e.target.value = "";
      return;
    }
    if (file.size <= 0 || file.size > MAX_PROOF_BYTES) {
      setError("Payment proof must be at most 5 MB.");
      e.target.value = "";
      return;
    }
    setUploadingProof(true);
    try {
      const form = new FormData();
      form.append("booking_id", intent.booking_id);
      form.append("file", file);
      const res = await fetch(`${API_BASE}/api/payments/merchant-qr/upload-proof`, {
        method: "POST",
        headers: { Authorization: `Bearer ${intent.token}` },
        body: form,
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data?.proof_url) {
        setError(data?.detail || "Could not upload payment screenshot.");
        return;
      }
      setProofPath(data.proof_url);
      setProofName(file.name);
    } catch {
      setError("Network error uploading payment proof.");
    } finally {
      setUploadingProof(false);
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (submitLockRef.current || submitting || uploadingProof) return;
    setError("");
    const cleanedUtr = utr.replace(/\s+/g, "").toUpperCase();
    if (!UTR_RE.test(cleanedUtr)) {
      setError("Enter the valid 12-digit UTR / UPI Reference ID (10-22 alphanumeric characters).");
      return;
    }
    const cleanedPayer = payerUpi.trim();
    if (cleanedPayer && !VPA_RE.test(cleanedPayer)) {
      setError("Enter a valid payer UPI ID (for example: name@okhdfcbank), or leave blank.");
      return;
    }

    submitLockRef.current = true;
    setSubmitting(true);
    try {
      const res = await fetch(`${API_BASE}/api/payments/merchant-qr/submit-utr`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${intent.token}`,
        },
        body: JSON.stringify({
          booking_id: intent.booking_id,
          payment_id: intent.payment_id,
          utr_number: cleanedUtr,
          payer_upi_id: cleanedPayer || undefined,
          proof_url: proofPath || undefined,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        if (res.status === 429) {
          setError("Too many UTR submission attempts. Please wait a minute before trying again.");
          return;
        }
        setError(data?.detail || "Could not submit UTR. Please double-check and try again.");
        return;
      }
      onDone({
        ok: true,
        paymentStatus: data.payment_status || "qr_submitted_unverified",
        bookingStatus: data.booking_status,
        utrNumber: data.utr_number || cleanedUtr,
        allowImmediateAccess: Boolean(data.allow_immediate_access),
        message: data.message,
      });
    } catch {
      setError("Network error submitting UTR. Please retry.");
    } finally {
      submitLockRef.current = false;
      setSubmitting(false);
    }
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby={titleId}
      style={{
        position: "fixed",
        inset: 0,
        zIndex: 1200,
        backgroundColor: "rgba(15, 23, 42, 0.65)",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        padding: 16,
        overflowY: "auto",
      }}
    >
      <div
        style={{
          backgroundColor: "#ffffff",
          borderRadius: 16,
          width: "100%",
          maxWidth: 460,
          maxHeight: "94vh",
          overflowY: "auto",
          boxShadow: "0 24px 60px rgba(15, 23, 42, 0.25)",
          border: "1px solid #e2e8f0",
          padding: 20,
        }}
      >
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "flex-start",
            gap: 12,
            marginBottom: 12,
          }}
        >
          <div>
            <div
              style={{
                display: "flex",
                alignItems: "center",
                gap: 8,
                fontSize: "1.05rem",
                fontWeight: 800,
                color: "#0f172a",
              }}
              id={titleId}
            >
              <QrCode size={20} color="#0f4c5c" />
              Pay via Bank UPI QR
            </div>
            <div style={{ fontSize: "0.78rem", color: "#64748b", marginTop: 2 }}>
              Scan using PhonePe, Google Pay, BHIM, Paytm, or any UPI app
            </div>
          </div>
          <button
            type="button"
            disabled={submitting}
            onClick={() =>
              onDone({
                ok: false,
                error: "UPI QR payment was not submitted yet. Retry payment or cancel your hold below.",
              })
            }
            aria-label="Close UPI QR payment modal"
            style={{
              border: "1px solid #e2e8f0",
              background: "#f8fafc",
              borderRadius: 8,
              padding: 6,
              cursor: submitting ? "not-allowed" : "pointer",
            }}
          >
            <X size={18} color="#475569" />
          </button>
        </div>

        <div
          style={{
            background: "#f8fafc",
            border: "1px solid #e2e8f0",
            borderRadius: 12,
            padding: 12,
            marginBottom: 14,
            display: "flex",
            flexDirection: "column",
            gap: 6,
          }}
        >
          <div style={{ fontSize: "0.75rem", color: "#64748b", fontWeight: 600 }}>
            PAYING TO
          </div>
          <div style={{ fontSize: "0.88rem", fontWeight: 800, color: "#0f172a" }}>
            {intent.merchant_name}
          </div>
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
              gap: 8,
              flexWrap: "wrap",
            }}
          >
            <code
              style={{
                fontSize: "0.82rem",
                background: "#ffffff",
                border: "1px solid #cbd5e1",
                padding: "3px 8px",
                borderRadius: 6,
                color: "#0f172a",
              }}
            >
              {intent.upi_id}
            </code>
            <button
              type="button"
              onClick={handleCopyVpa}
              style={{
                display: "inline-flex",
                alignItems: "center",
                gap: 5,
                padding: "4px 10px",
                borderRadius: 6,
                border: "1px solid #0f4c5c",
                background: copied ? "#ecfdf5" : "#ffffff",
                color: copied ? "#047857" : "#0f4c5c",
                fontSize: "0.75rem",
                fontWeight: 700,
                cursor: "pointer",
              }}
            >
              {copied ? <CheckCircle2 size={13} /> : <Copy size={13} />}
              {copied ? "Copied" : "Copy UPI ID"}
            </button>
          </div>
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
              borderTop: "1px solid #e2e8f0",
              paddingTop: 8,
              marginTop: 4,
              gap: 8,
              flexWrap: "wrap",
            }}
          >
            <span style={{ fontSize: "0.78rem", color: "#475569", fontWeight: 600 }}>
              Exact Payable Amount (Ref: {intent.order_ref})
            </span>
            <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
              <span style={{ fontSize: "1.15rem", fontWeight: 900, color: "#0f4c5c" }}>
                ₹{Number(intent.amount).toFixed(2)}
              </span>
              <button
                type="button"
                onClick={handleCopyAmount}
                style={{
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 4,
                  padding: "3px 8px",
                  borderRadius: 6,
                  border: "1px solid #cbd5e1",
                  background: copiedAmount ? "#ecfdf5" : "#ffffff",
                  color: copiedAmount ? "#047857" : "#334155",
                  fontSize: "0.7rem",
                  fontWeight: 700,
                  cursor: "pointer",
                }}
              >
                {copiedAmount ? <CheckCircle2 size={12} /> : <Copy size={12} />}
                {copiedAmount ? "Copied" : "Copy"}
              </button>
            </span>
          </div>
        </div>

        <ol
          style={{
            margin: "0 0 12px",
            padding: "8px 12px 8px 28px",
            background: "#f0fdfa",
            border: "1px solid #99f6e4",
            borderRadius: 10,
            fontSize: "0.74rem",
            color: "#115e59",
            lineHeight: 1.5,
          }}
        >
          <li>Scan the QR or tap <strong>Open UPI App</strong> and pay exact <strong>₹{Number(intent.amount).toFixed(2)}</strong>.</li>
          <li>Copy the <strong>12-digit UTR / UPI Reference ID</strong> from your PhonePe, GPay, BHIM, or Paytm receipt.</li>
          <li>Optionally attach a screenshot or PDF receipt (max 5 MB).</li>
          <li>Click <strong>Submit UTR &amp; Continue</strong> for CallMedex Accounts verification.</li>
        </ol>

        <div
          style={{
            display: "flex",
            flexDirection: "column",
            alignItems: "center",
            gap: 10,
            marginBottom: 14,
          }}
        >
          <div
            style={{
              background: "#ffffff",
              border: "2px solid #e2e8f0",
              borderRadius: 12,
              padding: 10,
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              minWidth: 210,
              minHeight: 210,
            }}
          >
            {showStaticFallback && hasSafeStaticQr ? (
              <img
                src={intent.static_qr_image_url}
                alt={`Static UPI QR for ${intent.merchant_name}`}
                style={{ width: 200, height: 200, objectFit: "contain" }}
              />
            ) : qrDataUrl ? (
              <img
                src={qrDataUrl}
                alt={`UPI QR code to pay Rs ${Number(intent.amount).toFixed(2)} to ${intent.merchant_name}`}
                style={{ width: 200, height: 200 }}
              />
            ) : (
              <span style={{ fontSize: "0.8rem", color: "#64748b" }}>Generating QR...</span>
            )}
          </div>

          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", justifyContent: "center" }}>
            <a
              href={intent.upi_intent_uri}
              style={{
                display: "inline-flex",
                alignItems: "center",
                gap: 6,
                padding: "8px 14px",
                borderRadius: 8,
                background: "#0f4c5c",
                color: "#ffffff",
                textDecoration: "none",
                fontWeight: 700,
                fontSize: "0.82rem",
              }}
            >
              <ExternalLink size={14} /> Open UPI App
            </a>
            {hasSafeStaticQr && (
              <button
                type="button"
                onClick={() => setShowStaticFallback((v) => !v)}
                style={{
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 6,
                  padding: "8px 12px",
                  borderRadius: 8,
                  border: "1px solid #cbd5e1",
                  background: "#f8fafc",
                  color: "#0f172a",
                  fontWeight: 600,
                  fontSize: "0.78rem",
                  cursor: "pointer",
                }}
              >
                <ImageIcon size={14} />
                {showStaticFallback ? "Show Dynamic Amount QR" : "Show Bank Static QR"}
              </button>
            )}
          </div>
        </div>

        {intent.instructions && (
          <div
            style={{
              fontSize: "0.78rem",
              color: "#334155",
              background: "#f1f5f9",
              borderRadius: 8,
              padding: "8px 10px",
              marginBottom: 12,
              lineHeight: 1.4,
            }}
          >
            {intent.instructions}
          </div>
        )}

        <form onSubmit={handleSubmit} style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          <div>
            <label
              htmlFor="merchant-qr-utr"
              style={{
                display: "block",
                fontSize: "0.8rem",
                fontWeight: 700,
                color: "#0f172a",
                marginBottom: 4,
              }}
            >
              12-Digit UTR / UPI Reference ID *
            </label>
            <input
              id="merchant-qr-utr"
              type="text"
              required
              value={utr}
              onChange={(e) => setUtr(e.target.value.toUpperCase())}
              placeholder="e.g. 436123456789"
              maxLength={28}
              style={{
                width: "100%",
                padding: "9px 12px",
                borderRadius: 8,
                border: "1px solid #cbd5e1",
                fontSize: "0.9rem",
                fontWeight: 700,
                letterSpacing: "0.04em",
                boxSizing: "border-box",
              }}
            />
          </div>

          <div>
            <label
              htmlFor="merchant-qr-payer-upi"
              style={{
                display: "block",
                fontSize: "0.78rem",
                fontWeight: 600,
                color: "#334155",
                marginBottom: 4,
              }}
            >
              Your UPI ID (optional, helps faster matching)
            </label>
            <input
              id="merchant-qr-payer-upi"
              type="text"
              value={payerUpi}
              onChange={(e) => setPayerUpi(e.target.value)}
              placeholder="e.g. name@ybl"
              maxLength={100}
              style={{
                width: "100%",
                padding: "8px 12px",
                borderRadius: 8,
                border: "1px solid #cbd5e1",
                fontSize: "0.85rem",
                boxSizing: "border-box",
              }}
            />
          </div>

          <div>
            <label
              style={{
                display: "block",
                fontSize: "0.78rem",
                fontWeight: 600,
                color: "#334155",
                marginBottom: 4,
              }}
            >
              Payment Screenshot / PDF Proof (optional, max 5 MB)
            </label>
            <label
              style={{
                display: "flex",
                alignItems: "center",
                gap: 8,
                padding: "8px 12px",
                borderRadius: 8,
                border: "1px dashed #94a3b8",
                background: "#f8fafc",
                fontSize: "0.8rem",
                color: "#334155",
                cursor: uploadingProof ? "wait" : "pointer",
              }}
            >
              <Upload size={15} color="#0f4c5c" />
              <span>
                {uploadingProof
                  ? "Uploading proof..."
                  : proofName
                  ? `Uploaded: ${proofName}`
                  : "Attach screenshot or PDF receipt"}
              </span>
              <input
                type="file"
                accept="image/jpeg,image/png,image/webp,application/pdf"
                onChange={handleProofUpload}
                disabled={uploadingProof || submitting}
                style={{ display: "none" }}
              />
            </label>
          </div>

          <div
            style={{
              display: "flex",
              alignItems: "flex-start",
              gap: 8,
              background: "#fffbeb",
              border: "1px solid #fde68a",
              borderRadius: 8,
              padding: "8px 10px",
              fontSize: "0.74rem",
              color: "#92400e",
              lineHeight: 1.4,
            }}
          >
            <ShieldAlert size={15} style={{ flexShrink: 0, marginTop: 1 }} />
            <span>
              <strong>Bank verification required:</strong> Static QR payments show{" "}
              <em>Payment Submitted — Bank Verification Pending</em> until our accounts team
              verifies your UTR against the bank statement.{" "}
              {intent.allow_immediate_access
                ? "You may proceed with your booking right after submitting your UTR."
                : "Your booking will activate once verification completes."}
            </span>
          </div>

          {error && (
            <div
              role="alert"
              style={{
                background: "#fef2f2",
                border: "1px solid #fecaca",
                color: "#b91c1c",
                borderRadius: 8,
                padding: "8px 10px",
                fontSize: "0.78rem",
                fontWeight: 600,
              }}
            >
              {error}
            </div>
          )}

          <div style={{ display: "flex", gap: 8, marginTop: 4 }}>
            <button
              type="button"
              disabled={submitting}
              onClick={() =>
                onDone({
                  ok: false,
                  error: "UPI QR payment was not submitted yet. Retry payment or cancel your hold below.",
                })
              }
              style={{
                padding: "10px 14px",
                borderRadius: 8,
                border: "1px solid #cbd5e1",
                background: "#ffffff",
                color: "#334155",
                fontWeight: 700,
                fontSize: "0.85rem",
                cursor: submitting ? "not-allowed" : "pointer",
              }}
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={submitting || uploadingProof}
              style={{
                flex: 1,
                padding: "10px 14px",
                borderRadius: 8,
                border: "none",
                background: submitting || uploadingProof ? "#94a3b8" : "#0f4c5c",
                color: "#ffffff",
                fontWeight: 800,
                fontSize: "0.85rem",
                cursor: submitting || uploadingProof ? "not-allowed" : "pointer",
              }}
            >
              {submitting ? "Submitting UTR..." : "Submit UTR & Continue"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
