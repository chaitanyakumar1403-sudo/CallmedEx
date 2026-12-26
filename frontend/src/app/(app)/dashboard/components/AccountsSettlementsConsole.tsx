"use client";

/**
 * Accounts & Universal Provider Settlements Console — Phase D.
 *
 * Mounted inside both:
 *   - Admin Dashboard (`Accounts & Settlements` tab)
 *   - Dedicated Finance Staff Portal (`/dashboard/accounts`)
 *
 * Zero fabricated KPIs or balances: every tab shows real server errors / 503
 * banners with Retry buttons. Uses only CallMedex design-system primitives and
 * semantic `.cm-finance*` classes so it passes `ui-lint` with zero violations.
 */

import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import {
  Banner,
  Button,
  EmptyState,
  Field,
  Icon,
  Modal,
  Panel,
  Pill,
  Select,
  SkeletonRows,
  Stat,
  StatGrid,
  Tabs,
  TextArea,
  TextInput,
} from "@/components/ui";
import type { DashTab, Tone } from "@/components/ui";
import {
  AlertTriangle,
  Banknote,
  Building2,
  CheckCircle2,
  Clock,
  Copy,
  Download,
  Eye,
  FileCheck,
  IndianRupee,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  Wallet,
  XCircle,
} from "@/components/ui/icons";
import {
  QR_REJECT_PRESETS,
  classifyQrSla,
  csvCellSafe,
  isApproveChecklistComplete,
  validateRejectPayload,
} from "@/lib/qrPaymentHelpers.mjs";

const apiBase = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
const getToken = () =>
  typeof window !== "undefined" ? localStorage.getItem("token") : null;

const ROLE_OPTIONS = [
  { value: "all", label: "All Provider Roles" },
  { value: "doctor", label: "Doctor" },
  { value: "physiotherapist", label: "Physiotherapist" },
  { value: "nurse", label: "Nurse" },
  { value: "phlebotomist", label: "Phlebotomist" },
  { value: "dietitian", label: "Dietitian" },
  { value: "dentist", label: "Dentist" },
  { value: "pharmacy", label: "Pharmacy" },
  { value: "organization", label: "Organization / Lab" },
];

function inr(value: number | null | undefined) {
  return `₹${Number(value || 0).toLocaleString("en-IN", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}`;
}

function fmtDate(iso?: string | null) {
  if (!iso) return "—";
  try {
    return new Date(iso).toLocaleString("en-IN");
  } catch {
    return String(iso);
  }
}

function csvCell(val: unknown) {
  return csvCellSafe(val);
}

function downloadCsv(filename: string, headers: string[], rows: unknown[][]) {
  const csv = [
    headers.map(csvCell).join(","),
    ...rows.map((r) => r.map(csvCell).join(",")),
  ].join("\n");
  const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  URL.revokeObjectURL(url);
}

function statusTone(status: string): Tone {
  const st = (status || "").toLowerCase();
  if (st === "captured" || st === "settled" || st === "completed" || st === "verified") return "done";
  if (st === "verification_pending" || st === "pending_payout" || st === "pending" || st === "manual_pending") return "waiting";
  if (st === "processing") return "active";
  if (st === "rejected" || st === "failed" || st === "reversed") return "halted";
  return "waiting";
}

function prettyLabel(text: string) {
  return (text || "").replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
}

interface RolePayable {
  role: string;
  provider_count: number;
  receivable: number;
  queued: number;
  settled: number;
  cash_commission_owed: number;
}

interface FinanceOverview {
  qr_pending_count: number;
  qr_pending_amount: number;
  total_receivable_by_providers: number;
  queued_settlements_count: number;
  queued_settlements_amount: number;
  total_settled_paid: number;
  total_cash_commission_pending: number;
  manual_refunds_pending_count: number;
  manual_refunds_pending_amount: number;
  platform_fee_pct: number;
  role_payables: RolePayable[];
}

interface QrItem {
  payment_id: string;
  booking_id: string;
  booking_ref: string;
  booking_status: string;
  booking_payment_status: string;
  service_type: string;
  patient_name: string;
  patient_phone_masked: string;
  provider_name: string;
  provider_role: string;
  gross_amount: number;
  platform_fee: number;
  provider_share: number;
  utr_number: string;
  payer_upi_id: string;
  status: string;
  has_proof: boolean;
  proof_signed_url: string | null;
  submitted_at: string | null;
  age_minutes?: number | null;
  sla_level?: string;
  attempt_number?: number;
  cancelled_while_pending?: boolean;
  service_already_started_or_done?: boolean;
  bank_statement_checked?: boolean;
  bank_credit_date?: string;
  bank_statement_ref?: string;
  rejection_code?: string;
  verified_at: string | null;
  verified_by_name: string;
  rejection_reason: string;
}

interface PayoutSummary {
  payout_mode?: string;
  account_holder_name?: string;
  bank_name?: string;
  account_number_masked?: string;
  account_number?: string;
  ifsc_code?: string;
  upi_vpa?: string;
  verified?: boolean;
  has_encrypted_account_number?: boolean;
  updated_at?: string | null;
}

interface ProviderBalance {
  provider_user_id: string;
  name: string;
  email: string;
  role: string;
  city: string;
  is_test_persona: boolean;
  available_to_settle: number;
  max_creatable_payout: number;
  pending_bank_verification: number;
  pending_payout_queued: number;
  lifetime_earned: number;
  lifetime_paid: number;
  cash_commission_owed: number;
  on_hold: boolean;
  hold_reason: string;
  payout_account: PayoutSummary | null;
}

interface SettlementItem {
  id: string;
  provider_user_id: string;
  provider_name: string;
  provider_role: string;
  provider_email: string;
  payment_id: string | null;
  booking_ref: string;
  amount: number;
  status: string;
  bank_reference: string;
  notes: string;
  payout_account: PayoutSummary | null;
  created_at: string | null;
  completed_at: string | null;
}

interface CommissionItem {
  id: string;
  provider_name: string;
  provider_role: string;
  booking_ref: string;
  service_type: string;
  gross_amount: number;
  commission_pct: number;
  commission_amount: number;
  status: string;
  notes: string;
  settled_at: string | null;
  created_at: string | null;
}

interface RefundItem {
  id: string;
  booking_ref: string;
  patient_name: string;
  patient_phone_masked: string;
  amount: number;
  original_utr: string;
  payer_upi_id: string;
  refund_utr: string;
  reason: string;
  status: string;
  provider_credited: boolean;
  payment_was_settled: boolean;
  created_at: string | null;
}

export interface AccountsSettlementsConsoleProps {
  externalTab?: string;
  hideInternalTabs?: boolean;
  onTabChange?: (tabId: string) => void;
}

export default function AccountsSettlementsConsole({
  externalTab,
  hideInternalTabs = false,
  onTabChange,
}: AccountsSettlementsConsoleProps) {
  const [innerTab, setInnerTab] = useState("overview");
  const activeTab = externalTab || innerTab;
  const setTab = (id: string) => {
    setInnerTab(id);
    onTabChange?.(id);
  };

  // ── Overview state
  const [overview, setOverview] = useState<FinanceOverview | null>(null);
  const [ovLoading, setOvLoading] = useState(true);
  const [ovError, setOvError] = useState("");

  // ── QR verifications state
  const [qrStatus, setQrStatus] = useState("verification_pending");
  const [qrSort, setQrSort] = useState("oldest_first");
  const [qrSearch, setQrSearch] = useState("");
  const [qrItems, setQrItems] = useState<QrItem[]>([]);
  const [qrLoading, setQrLoading] = useState(false);
  const [qrError, setQrError] = useState("");
  const [proofModal, setProofModal] = useState<QrItem | null>(null);
  const [proofRefreshing, setProofRefreshing] = useState(false);
  const [proofRefreshError, setProofRefreshError] = useState("");
  const [approveModal, setApproveModal] = useState<QrItem | null>(null);
  const [approveNotes, setApproveNotes] = useState("");
  const [approveChecklist, setApproveChecklist] = useState({
    amountMatches: false,
    utrMatches: false,
    beneficiaryMatches: false,
  });
  const [bankCreditDate, setBankCreditDate] = useState("");
  const [bankStatementRef, setBankStatementRef] = useState("");
  const [rejectModal, setRejectModal] = useState<QrItem | null>(null);
  const [rejectCode, setRejectCode] = useState("utr_not_found");
  const [rejectReason, setRejectReason] = useState("UTR not found in bank statement");
  const [submitting, setSubmitting] = useState(false);

  // ── Provider balances & settlements state
  const [roleFilter, setRoleFilter] = useState("all");
  const [provSearch, setProvSearch] = useState("");
  const [onlyDue, setOnlyDue] = useState(true);
  const [includeTest, setIncludeTest] = useState(false);
  const [providers, setProviders] = useState<ProviderBalance[]>([]);
  const [provLoading, setProvLoading] = useState(false);
  const [provError, setProvError] = useState("");

  const [settlementStatus, setSettlementStatus] = useState("all");
  const [settlements, setSettlements] = useState<SettlementItem[]>([]);
  const [settleLoading, setSettleLoading] = useState(false);
  const [settleError, setSettleError] = useState("");

  const [payoutModal, setPayoutModal] = useState<{
    name: string;
    providerId: string;
    loading: boolean;
    error: string;
    data: PayoutSummary | null;
    revealed: boolean;
  } | null>(null);
  const [createBatchModal, setCreateBatchModal] = useState<ProviderBalance | null>(null);
  const [batchAmount, setBatchAmount] = useState("");
  const [batchNotes, setBatchNotes] = useState("");
  const [confirmModal, setConfirmModal] = useState<SettlementItem | null>(null);
  const [bankRefInput, setBankRefInput] = useState("");
  const [confirmNotes, setConfirmNotes] = useState("");

  // ── Cash commissions state
  const [commStatus, setCommStatus] = useState("pending");
  const [commItems, setCommItems] = useState<CommissionItem[]>([]);
  const [commLoading, setCommLoading] = useState(false);
  const [commError, setCommError] = useState("");
  const [commModal, setCommModal] = useState<CommissionItem | null>(null);
  const [commRefInput, setCommRefInput] = useState("");
  const [commNotes, setCommNotes] = useState("");

  // ── Manual refunds state
  const [refundStatus, setRefundStatus] = useState("manual_pending");
  const [refundItems, setRefundItems] = useState<RefundItem[]>([]);
  const [refundLoading, setRefundLoading] = useState(false);
  const [refundError, setRefundError] = useState("");
  const [refundModal, setRefundModal] = useState<RefundItem | null>(null);
  const [refundUtrInput, setRefundUtrInput] = useState("");
  const [refundNotes, setRefundNotes] = useState("");

  const authHeaders = (): Record<string, string> => {
    const token = getToken();
    return token ? { Authorization: `Bearer ${token}` } : {};
  };

  const fetchOverview = useCallback(async () => {
    setOvLoading(true);
    setOvError("");
    try {
      const qs = includeTest ? "?include_test_personas=true" : "";
      const res = await fetch(`${apiBase}/api/finance/overview${qs}`, {
        headers: authHeaders(),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setOverview(null);
        setOvError(data?.detail || `Failed to load finance overview (${res.status}).`);
        return;
      }
      setOverview(data as FinanceOverview);
    } catch {
      setOverview(null);
      setOvError("Network error while loading platform finance overview.");
    } finally {
      setOvLoading(false);
    }
  }, [includeTest]);

  const fetchQrQueue = useCallback(async () => {
    setQrLoading(true);
    setQrError("");
    try {
      const params = new URLSearchParams({
        status: qrStatus,
        sort: qrSort,
        limit: "100",
        offset: "0",
      });
      if (qrSearch.trim()) params.set("q", qrSearch.trim());
      const res = await fetch(`${apiBase}/api/finance/qr-verifications?${params}`, {
        headers: authHeaders(),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setQrItems([]);
        setQrError(data?.detail || `Failed to load QR verifications (${res.status}).`);
        return;
      }
      setQrItems(Array.isArray(data?.items) ? data.items : []);
    } catch {
      setQrItems([]);
      setQrError("Network error while loading UPI QR verification queue.");
    } finally {
      setQrLoading(false);
    }
  }, [qrStatus, qrSort, qrSearch]);

  const fetchProviders = useCallback(async () => {
    setProvLoading(true);
    setProvError("");
    try {
      const params = new URLSearchParams({
        only_due: onlyDue ? "true" : "false",
        include_test_personas: includeTest ? "true" : "false",
      });
      if (roleFilter && roleFilter !== "all") params.set("role", roleFilter);
      if (provSearch.trim()) params.set("q", provSearch.trim());
      const res = await fetch(`${apiBase}/api/finance/provider-balances?${params}`, {
        headers: authHeaders(),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setProviders([]);
        setProvError(data?.detail || `Failed to load provider balances (${res.status}).`);
        return;
      }
      setProviders(Array.isArray(data?.providers) ? data.providers : []);
    } catch {
      setProviders([]);
      setProvError("Network error while loading provider wallet balances.");
    } finally {
      setProvLoading(false);
    }
  }, [roleFilter, provSearch, onlyDue, includeTest]);

  const fetchSettlements = useCallback(async () => {
    setSettleLoading(true);
    setSettleError("");
    try {
      const params = new URLSearchParams({ limit: "200", offset: "0" });
      if (settlementStatus && settlementStatus !== "all") params.set("status", settlementStatus);
      const res = await fetch(`${apiBase}/api/finance/settlements?${params}`, {
        headers: authHeaders(),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setSettlements([]);
        setSettleError(data?.detail || `Failed to load settlements (${res.status}).`);
        return;
      }
      setSettlements(Array.isArray(data?.items) ? data.items : []);
    } catch {
      setSettlements([]);
      setSettleError("Network error while loading settlement queue.");
    } finally {
      setSettleLoading(false);
    }
  }, [settlementStatus]);

  const fetchCommissions = useCallback(async () => {
    setCommLoading(true);
    setCommError("");
    try {
      const params = new URLSearchParams({ status: commStatus });
      const res = await fetch(`${apiBase}/api/finance/commission-receivables?${params}`, {
        headers: authHeaders(),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setCommItems([]);
        setCommError(data?.detail || `Failed to load commission receivables (${res.status}).`);
        return;
      }
      setCommItems(Array.isArray(data?.items) ? data.items : []);
    } catch {
      setCommItems([]);
      setCommError("Network error while loading cash commission receivables.");
    } finally {
      setCommLoading(false);
    }
  }, [commStatus]);

  const fetchRefunds = useCallback(async () => {
    setRefundLoading(true);
    setRefundError("");
    try {
      const params = new URLSearchParams({ status: refundStatus });
      const res = await fetch(`${apiBase}/api/finance/manual-refunds?${params}`, {
        headers: authHeaders(),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setRefundItems([]);
        setRefundError(data?.detail || `Failed to load manual refunds (${res.status}).`);
        return;
      }
      setRefundItems(Array.isArray(data?.items) ? data.items : []);
    } catch {
      setRefundItems([]);
      setRefundError("Network error while loading manual refunds.");
    } finally {
      setRefundLoading(false);
    }
  }, [refundStatus]);

  useEffect(() => {
    fetchOverview();
  }, [fetchOverview]);

  useEffect(() => {
    if (activeTab === "qr") fetchQrQueue();
    if (activeTab === "settlements") {
      fetchProviders();
      fetchSettlements();
    }
    if (activeTab === "commissions") fetchCommissions();
    if (activeTab === "refunds") fetchRefunds();
  }, [activeTab, fetchQrQueue, fetchProviders, fetchSettlements, fetchCommissions, fetchRefunds]);

  const refreshActive = () => {
    fetchOverview();
    if (activeTab === "qr") fetchQrQueue();
    if (activeTab === "settlements") {
      fetchProviders();
      fetchSettlements();
    }
    if (activeTab === "commissions") fetchCommissions();
    if (activeTab === "refunds") fetchRefunds();
  };

  // ── Actions
  const copyText = async (value: string, label: string) => {
    try {
      await navigator.clipboard.writeText(value);
      toast.success(`${label} copied.`);
    } catch {
      toast.error(`Could not copy ${label.toLowerCase()}.`);
    }
  };

  const handleRefreshProofUrl = async (item: QrItem) => {
    setProofRefreshing(true);
    setProofRefreshError("");
    try {
      const res = await fetch(
        `${apiBase}/api/payments/merchant-qr/proof-url?payment_id=${encodeURIComponent(item.payment_id)}`,
        { headers: authHeaders() }
      );
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data?.signed_url) {
        setProofRefreshError(data?.detail || "Could not refresh signed proof URL.");
        return;
      }
      const nextUrl = String(data.signed_url);
      setProofModal((prev) => (prev && prev.payment_id === item.payment_id ? { ...prev, proof_signed_url: nextUrl } : prev));
      setQrItems((prev) => prev.map((row) => (row.payment_id === item.payment_id ? { ...row, proof_signed_url: nextUrl } : row)));
      toast.success("Proof preview link refreshed.");
    } catch {
      setProofRefreshError("Network error refreshing proof preview link.");
    } finally {
      setProofRefreshing(false);
    }
  };

  const handleApproveQr = async () => {
    if (!approveModal) return;
    if (!isApproveChecklistComplete(approveChecklist)) {
      toast.error("Tick all three bank-statement verification checks before approving.");
      return;
    }
    setSubmitting(true);
    try {
      const res = await fetch(
        `${apiBase}/api/finance/qr-verifications/${encodeURIComponent(approveModal.payment_id)}/approve`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json", ...authHeaders() },
          body: JSON.stringify({
            notes: approveNotes.trim(),
            bank_statement_checked: true,
            bank_credit_date: bankCreditDate.trim() || undefined,
            bank_statement_ref: bankStatementRef.trim() || undefined,
          }),
        }
      );
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        toast.error(data?.detail || "Could not verify payment.");
        return;
      }
      const credited = Number(data?.credit_result?.total_credited || 0);
      toast.success(
        data?.routed_to_manual_refund
          ? "Payment verified for cancelled booking and queued for Manual Refund (provider NOT credited)."
          : credited > 0
          ? `Payment verified. ${inr(credited)} credited to provider wallet immediately.`
          : "Payment verified and booking marked paid."
      );
      setApproveModal(null);
      setApproveNotes("");
      setBankCreditDate("");
      setBankStatementRef("");
      setApproveChecklist({ amountMatches: false, utrMatches: false, beneficiaryMatches: false });
      fetchOverview();
      fetchQrQueue();
    } catch {
      toast.error("Network error verifying payment.");
    } finally {
      setSubmitting(false);
    }
  };

  const handleRejectQr = async () => {
    if (!rejectModal) return;
    const validation = validateRejectPayload(rejectCode, rejectReason);
    if (!validation.ok) {
      toast.error(validation.error || "Enter a valid rejection reason.");
      return;
    }
    setSubmitting(true);
    try {
      const res = await fetch(
        `${apiBase}/api/finance/qr-verifications/${encodeURIComponent(rejectModal.payment_id)}/reject`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json", ...authHeaders() },
          body: JSON.stringify({
            reason: validation.reason,
            rejection_code: validation.rejection_code || undefined,
          }),
        }
      );
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        toast.error(data?.detail || "Could not reject payment.");
        return;
      }
      toast.success(
        data?.post_service_alert_created
          ? "Payment rejected. Critical follow-up alert raised because service already started/completed."
          : data?.max_attempts_locked
          ? "Payment rejected and booking locked after max retry attempts."
          : "Payment rejected and patient notified."
      );
      setRejectModal(null);
      setRejectCode("utr_not_found");
      setRejectReason("UTR not found in bank statement");
      fetchOverview();
      fetchQrQueue();
    } catch {
      toast.error("Network error rejecting payment.");
    } finally {
      setSubmitting(false);
    }
  };

  const openPayoutDetails = async (providerId: string, name: string, reveal: boolean) => {
    setPayoutModal({ name, providerId, loading: true, error: "", data: null, revealed: reveal });
    try {
      const qs = reveal ? "?reveal=true" : "";
      const res = await fetch(
        `${apiBase}/api/finance/providers/${encodeURIComponent(providerId)}/payout-account${qs}`,
        { headers: authHeaders() }
      );
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setPayoutModal({
          name,
          providerId,
          loading: false,
          error: data?.detail || `Could not load payout details (${res.status}).`,
          data: null,
          revealed: reveal,
        });
        return;
      }
      setPayoutModal({
        name,
        providerId,
        loading: false,
        error: "",
        data: data?.payout_account || null,
        revealed: reveal,
      });
    } catch {
      setPayoutModal({
        name,
        providerId,
        loading: false,
        error: "Network error loading payout account.",
        data: null,
        revealed: reveal,
      });
    }
  };

  const handleCreateBatch = async () => {
    if (!createBatchModal) return;
    const amt = Number(batchAmount);
    if (!Number.isFinite(amt) || amt <= 0) {
      toast.error("Enter a valid payout amount greater than ₹0.");
      return;
    }
    setSubmitting(true);
    try {
      const res = await fetch(`${apiBase}/api/finance/settlements/create`, {
        method: "POST",
        headers: { "Content-Type": "application/json", ...authHeaders() },
        body: JSON.stringify({
          provider_user_id: createBatchModal.provider_user_id,
          amount: amt,
          notes: batchNotes.trim(),
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        toast.error(data?.detail || "Could not create settlement batch.");
        return;
      }
      toast.success(`Queued ${inr(amt)} payout batch for ${createBatchModal.name}.`);
      setCreateBatchModal(null);
      setBatchAmount("");
      setBatchNotes("");
      fetchOverview();
      fetchProviders();
      fetchSettlements();
    } catch {
      toast.error("Network error creating settlement batch.");
    } finally {
      setSubmitting(false);
    }
  };

  const handleConfirmTransfer = async () => {
    if (!confirmModal) return;
    const ref = bankRefInput.trim();
    if (ref.length < 3) {
      toast.error("Enter the NEFT / IMPS / UPI bank transfer reference.");
      return;
    }
    setSubmitting(true);
    try {
      const res = await fetch(
        `${apiBase}/api/finance/settlements/${encodeURIComponent(confirmModal.id)}/confirm-transfer`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json", ...authHeaders() },
          body: JSON.stringify({ bank_reference: ref, notes: confirmNotes.trim() }),
        }
      );
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        toast.error(data?.detail || "Could not confirm transfer.");
        return;
      }
      toast.success(`Settled ${inr(confirmModal.amount)} to ${confirmModal.provider_name} (Ref: ${ref}).`);
      setConfirmModal(null);
      setBankRefInput("");
      setConfirmNotes("");
      fetchOverview();
      fetchProviders();
      fetchSettlements();
    } catch {
      toast.error("Network error confirming settlement transfer.");
    } finally {
      setSubmitting(false);
    }
  };

  const handleMarkCommissionSettled = async () => {
    if (!commModal) return;
    const ref = commRefInput.trim();
    if (ref.length < 3) {
      toast.error("Enter the collection payment reference.");
      return;
    }
    setSubmitting(true);
    try {
      const res = await fetch(
        `${apiBase}/api/finance/commission-receivables/${encodeURIComponent(commModal.id)}/mark-settled`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json", ...authHeaders() },
          body: JSON.stringify({ payment_reference: ref, notes: commNotes.trim() }),
        }
      );
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        toast.error(data?.detail || "Could not close commission receivable.");
        return;
      }
      toast.success(`Commission receivable marked settled (Ref: ${ref}).`);
      setCommModal(null);
      setCommRefInput("");
      setCommNotes("");
      fetchOverview();
      fetchCommissions();
    } catch {
      toast.error("Network error closing commission receivable.");
    } finally {
      setSubmitting(false);
    }
  };

  const handleCompleteRefund = async () => {
    if (!refundModal) return;
    const utr = refundUtrInput.trim();
    if (utr.length < 3) {
      toast.error("Enter the refund bank / UPI UTR reference.");
      return;
    }
    setSubmitting(true);
    try {
      const res = await fetch(
        `${apiBase}/api/finance/manual-refunds/${encodeURIComponent(refundModal.id)}/complete`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json", ...authHeaders() },
          body: JSON.stringify({ refund_utr: utr, notes: refundNotes.trim() }),
        }
      );
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        toast.error(data?.detail || "Could not complete manual refund.");
        return;
      }
      toast.success(`Manual refund marked completed (UTR: ${utr}).`);
      setRefundModal(null);
      setRefundUtrInput("");
      setRefundNotes("");
      fetchOverview();
      fetchRefunds();
    } catch {
      toast.error("Network error completing manual refund.");
    } finally {
      setSubmitting(false);
    }
  };

  const exportQrCsv = () => {
    const today = new Date().toISOString().slice(0, 10);
    downloadCsv(
      `callmedex-upi-qr-verifications-${today}.csv`,
      [
        "Payment ID",
        "Booking Ref",
        "Service Type",
        "Booking Status",
        "Payment Status",
        "Gross (INR)",
        "Platform Fee (INR)",
        "Provider Share (INR)",
        "UTR Reference",
        "Payer UPI ID",
        "Attempt #",
        "Cancelled While Pending",
        "Has Proof",
        "Submitted At",
        "Bank Credit Date",
        "Statement Ref",
        "Verified By",
        "Verified At",
        "Rejection Code",
        "Rejection Reason",
      ],
      qrItems.map((it) => [
        it.payment_id,
        it.booking_ref,
        it.service_type,
        it.booking_status,
        it.status,
        it.gross_amount.toFixed(2),
        it.platform_fee.toFixed(2),
        it.provider_share.toFixed(2),
        it.utr_number,
        it.payer_upi_id,
        it.attempt_number || 1,
        it.cancelled_while_pending ? "YES" : "NO",
        it.has_proof ? "YES" : "NO",
        it.submitted_at || "",
        it.bank_credit_date || "",
        it.bank_statement_ref || "",
        it.verified_by_name || "",
        it.verified_at || "",
        it.rejection_code || "",
        it.rejection_reason || "",
      ])
    );
  };

  const exportOverviewCsv = () => {
    if (!overview) return;
    const today = new Date().toISOString().slice(0, 10);
    downloadCsv(
      `callmedex-finance-payables-${today}.csv`,
      ["Role", "Active Providers", "Receivable (INR)", "Queued Payouts (INR)", "Settled Paid (INR)", "Cash Commission Owed (INR)"],
      overview.role_payables.map((r) => [
        prettyLabel(r.role),
        r.provider_count,
        r.receivable.toFixed(2),
        r.queued.toFixed(2),
        r.settled.toFixed(2),
        r.cash_commission_owed.toFixed(2),
      ])
    );
  };

  const exportProvidersCsv = () => {
    const today = new Date().toISOString().slice(0, 10);
    downloadCsv(
      `callmedex-provider-balances-${today}.csv`,
      [
        "Provider",
        "Role",
        "Email",
        "City",
        "Available To Settle (INR)",
        "Pending Bank Verification (INR)",
        "Queued Payout (INR)",
        "Lifetime Earned (INR)",
        "Lifetime Paid (INR)",
        "Cash Commission Owed (INR)",
        "On Hold",
        "Payout Mode",
        "UPI VPA",
        "IFSC",
        "Masked Account",
      ],
      providers.map((p) => [
        p.name,
        p.role,
        p.email,
        p.city,
        p.available_to_settle.toFixed(2),
        p.pending_bank_verification.toFixed(2),
        p.pending_payout_queued.toFixed(2),
        p.lifetime_earned.toFixed(2),
        p.lifetime_paid.toFixed(2),
        p.cash_commission_owed.toFixed(2),
        p.on_hold ? "YES" : "NO",
        p.payout_account?.payout_mode || "",
        p.payout_account?.upi_vpa || "",
        p.payout_account?.ifsc_code || "",
        p.payout_account?.account_number_masked || "",
      ])
    );
  };

  const consoleTabs: DashTab[] = [
    { id: "overview", label: "Overview & Analytics", icon: IndianRupee },
    {
      id: "qr",
      label: "UPI QR Verifications",
      icon: FileCheck,
      count: overview?.qr_pending_count || 0,
      alert: Boolean(overview && overview.qr_pending_count > 0),
    },
    {
      id: "settlements",
      label: "Wallets & Settlements",
      icon: Wallet,
      count: overview?.queued_settlements_count || 0,
    },
    { id: "commissions", label: "Cash Commissions Owed", icon: Banknote },
    {
      id: "refunds",
      label: "Manual Refunds",
      icon: RotateCcw,
      count: overview?.manual_refunds_pending_count || 0,
      alert: Boolean(overview && overview.manual_refunds_pending_count > 0),
    },
  ];

  return (
    <div className="cm-finance">
      <div className="cm-finance__head">
        <div>
          <h2 className="cm-finance__title">Accounts &amp; Provider Settlements</h2>
          <p className="cm-finance__sub">
            Verify static Merchant UPI QR receipts, reconcile cash commissions, close manual refunds, and settle provider wallets.
          </p>
        </div>
        <div className="cm-finance__actions">
          <Button variant="secondary" size="sm" onClick={refreshActive}>
            <Icon as={RefreshCw} size={14} /> Refresh
          </Button>
        </div>
      </div>

      {!hideInternalTabs && (
        <Tabs
          tabs={consoleTabs}
          activeTab={activeTab}
          onTabChange={setTab}
          label="Accounts and settlements sections"
        />
      )}

      {/* ── 1. Overview & Analytics ───────────────────────────────────── */}
      {activeTab === "overview" && (
        <div className="cm-finance">
          {ovLoading ? (
            <SkeletonRows rows={4} />
          ) : ovError || !overview ? (
            <Banner tone="urgent">
              <div>
                <strong>Finance overview unavailable.</strong>{" "}
                {ovError || "Could not load platform totals."}
                <div className="cm-finance__retry">
                  <Button variant="secondary" size="sm" onClick={fetchOverview}>
                    <Icon as={RefreshCw} size={14} /> Retry
                  </Button>
                </div>
              </div>
            </Banner>
          ) : (
            <>
              <StatGrid>
                <Stat
                  label="UPI QR Pending Verification"
                  value={overview.qr_pending_count}
                  meta={`Total: ${inr(overview.qr_pending_amount)}`}
                  icon={Clock}
                  tone={overview.qr_pending_count > 0 ? "active" : undefined}
                />
                <Stat
                  label="Total Receivable by Providers"
                  value={inr(overview.total_receivable_by_providers)}
                  meta="Positive withdrawable wallet balances"
                  icon={Wallet}
                  tone="done"
                />
                <Stat
                  label="Queued Settlements"
                  value={inr(overview.queued_settlements_amount)}
                  meta={`${overview.queued_settlements_count} payout batch(es) pending`}
                  icon={IndianRupee}
                  tone={overview.queued_settlements_count > 0 ? "active" : undefined}
                />
                <Stat
                  label="Total Settled / Paid"
                  value={inr(overview.total_settled_paid)}
                  meta="Completed bank transfers"
                  icon={CheckCircle2}
                />
                <Stat
                  label="Cash Commission Pending"
                  value={inr(overview.total_cash_commission_pending)}
                  meta={`${overview.platform_fee_pct}% due from cash-on-visit`}
                  icon={Banknote}
                  tone={overview.total_cash_commission_pending > 0 ? "active" : undefined}
                />
                <Stat
                  label="Manual Refunds Pending"
                  value={overview.manual_refunds_pending_count}
                  meta={`Total: ${inr(overview.manual_refunds_pending_amount)}`}
                  icon={RotateCcw}
                  tone={overview.manual_refunds_pending_count > 0 ? "urgent" : undefined}
                />
              </StatGrid>

              <Panel title="Role-Wise Payables Summary">
                <div className="cm-finance__head">
                  <p className="cm-finance__alert-note">
                    All figures exclude test_bypass and waived bookings. Test personas are excluded by default.
                  </p>
                  <Button variant="secondary" size="sm" onClick={exportOverviewCsv}>
                    <Icon as={Download} size={14} /> Export CA CSV
                  </Button>
                </div>
                <div className="cm-finance__table-wrap">
                  <table className="cm-finance__table">
                    <thead>
                      <tr>
                        <th>Provider Role</th>
                        <th className="cm-finance__num">Accounts</th>
                        <th className="cm-finance__num">Receivable</th>
                        <th className="cm-finance__num">Queued Payout</th>
                        <th className="cm-finance__num">Settled Paid</th>
                        <th className="cm-finance__num">Cash Comm. Owed</th>
                      </tr>
                    </thead>
                    <tbody>
                      {overview.role_payables.map((rp) => (
                        <tr key={rp.role}>
                          <td className="cm-finance__cell-primary cm-finance__role-tag">
                            {prettyLabel(rp.role)}
                          </td>
                          <td className="cm-finance__num">{rp.provider_count}</td>
                          <td className="cm-finance__num">{inr(rp.receivable)}</td>
                          <td className="cm-finance__num">{inr(rp.queued)}</td>
                          <td className="cm-finance__num">{inr(rp.settled)}</td>
                          <td className="cm-finance__num">{inr(rp.cash_commission_owed)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </Panel>
            </>
          )}
        </div>
      )}

      {/* ── 2. UPI QR Verifications ───────────────────────────────────── */}
      {activeTab === "qr" && (
        <Panel title="Merchant UPI QR Verifications">
          <div className="cm-finance__toolbar">
            <Field id="finance-qr-status" label="Status">
              <Select
                value={qrStatus}
                onChange={(e) => {
                  const next = e.target.value;
                  setQrStatus(next);
                  setQrSort(next === "verification_pending" ? "oldest_first" : "newest_first");
                }}
              >
                <option value="verification_pending">Pending Verification</option>
                <option value="captured">Verified (Captured)</option>
                <option value="settled">Settled</option>
                <option value="rejected">Rejected</option>
                <option value="all">All</option>
              </Select>
            </Field>
            <Field id="finance-qr-sort" label="Sort Order">
              <Select value={qrSort} onChange={(e) => setQrSort(e.target.value)}>
                <option value="oldest_first">Oldest Pending First (FIFO SLA)</option>
                <option value="newest_first">Newest First</option>
              </Select>
            </Field>
            <Field id="finance-qr-search" label="Search UTR / Booking / Name">
              <TextInput
                value={qrSearch}
                onChange={(e) => setQrSearch(e.target.value)}
                placeholder="Search UTR, payer UPI, patient, statement ref..."
              />
            </Field>
            <Button variant="secondary" size="sm" onClick={fetchQrQueue}>
              Apply
            </Button>
            <Button variant="secondary" size="sm" disabled={qrItems.length === 0} onClick={exportQrCsv}>
              <Icon as={Download} size={14} /> Export CSV
            </Button>
          </div>

          {qrLoading ? (
            <SkeletonRows rows={4} />
          ) : qrError ? (
            <Banner tone="urgent">
              <div>
                <strong>QR queue unavailable.</strong> {qrError}
                <div className="cm-finance__retry">
                  <Button variant="secondary" size="sm" onClick={fetchQrQueue}>
                    <Icon as={RefreshCw} size={14} /> Retry
                  </Button>
                </div>
              </div>
            </Banner>
          ) : qrItems.length === 0 ? (
            <EmptyState
              icon={FileCheck}
              title="No matching UPI QR payments"
              body="Submitted UTR references awaiting bank verification will appear here automatically."
            />
          ) : (
            <div className="cm-finance__card-list">
              {qrItems.map((item) => {
                const sla = classifyQrSla(item.age_minutes, item.status);
                const isCancelled = Boolean(item.cancelled_while_pending);
                const isPostService = Boolean(item.service_already_started_or_done);
                const isRetry = Number(item.attempt_number || 1) > 1;
                return (
                  <div key={item.payment_id} className="cm-finance__card">
                    <div className="cm-finance__card-top">
                      <div>
                        <div className="cm-finance__cell-primary">
                          Booking #{item.booking_ref} · {prettyLabel(item.service_type || "service")}
                        </div>
                        <div className="cm-finance__cell-meta">
                          Patient: {item.patient_name} ({item.patient_phone_masked || "no phone"}) · Provider: {item.provider_name} ({prettyLabel(item.provider_role || "provider")})
                        </div>
                      </div>
                      <div className="cm-finance__badges">
                        {sla.label && <Pill tone={sla.tone}>{sla.label}</Pill>}
                        {isCancelled && <Pill tone="halted">Booking Cancelled</Pill>}
                        {isPostService && <Pill tone="waiting">Service Completed/Active</Pill>}
                        {isRetry && <Pill tone="active">Retry #{item.attempt_number}</Pill>}
                        {!item.has_proof && <Pill tone="waiting">No Proof Attached</Pill>}
                        <Pill tone={statusTone(item.status)}>{prettyLabel(item.status)}</Pill>
                      </div>
                    </div>

                    {isCancelled && item.status === "verification_pending" && (
                      <Banner tone="urgent">
                        <Icon as={AlertTriangle} size={16} />{" "}
                        <strong>Booking cancelled while UTR pending.</strong> Check bank statement: if funds arrived, click Verify Received (queues a manual refund with zero provider credit). If no funds arrived, reject with &quot;Booking cancelled — no funds received&quot;.
                      </Banner>
                    )}

                    <div className="cm-finance__card-grid">
                      <div>
                        <div className="cm-finance__kv-label">Gross Amount</div>
                        <div className="cm-finance__kv-value cm-finance__inline-val">
                          <span>{inr(item.gross_amount)}</span>
                          <button
                            type="button"
                            className="cm-finance__copy-btn"
                            onClick={() => copyText(item.gross_amount.toFixed(2), "Amount")}
                          >
                            <Icon as={Copy} size={14} /> Copy
                          </button>
                        </div>
                      </div>
                      <div>
                        <div className="cm-finance__kv-label">Platform Fee</div>
                        <div className="cm-finance__kv-value">{inr(item.platform_fee)}</div>
                      </div>
                      <div>
                        <div className="cm-finance__kv-label">Provider Share</div>
                        <div className="cm-finance__kv-value">{inr(item.provider_share)}</div>
                      </div>
                      <div>
                        <div className="cm-finance__kv-label">UTR Reference</div>
                        <div className="cm-finance__kv-value cm-finance__inline-val cm-finance__mono">
                          <span>{item.utr_number || "—"}</span>
                          {item.utr_number && (
                            <button
                              type="button"
                              className="cm-finance__copy-btn"
                              onClick={() => copyText(item.utr_number, "UTR")}
                            >
                              <Icon as={Copy} size={14} /> Copy
                            </button>
                          )}
                        </div>
                      </div>
                      <div>
                        <div className="cm-finance__kv-label">Payer UPI ID</div>
                        <div className="cm-finance__kv-value cm-finance__mono">{item.payer_upi_id || "—"}</div>
                      </div>
                      <div>
                        <div className="cm-finance__kv-label">Submitted</div>
                        <div className="cm-finance__kv-value">{fmtDate(item.submitted_at)}</div>
                      </div>
                    </div>

                    {(item.bank_credit_date || item.bank_statement_ref || item.verified_by_name) && (
                      <p className="cm-finance__alert-note">
                        {item.verified_by_name ? `Verified by ${item.verified_by_name} (${fmtDate(item.verified_at)}). ` : ""}
                        {item.bank_credit_date ? `Bank credit date: ${item.bank_credit_date}. ` : ""}
                        {item.bank_statement_ref ? `Statement ref: ${item.bank_statement_ref}.` : ""}
                      </p>
                    )}

                    {item.rejection_reason && (
                      <Banner tone="urgent">
                        <strong>Rejection reason{item.rejection_code ? ` (${prettyLabel(item.rejection_code)})` : ""}:</strong> {item.rejection_reason}
                      </Banner>
                    )}

                    <div className="cm-finance__row-actions">
                      {item.has_proof && (
                        <Button
                          variant="secondary"
                          size="sm"
                          onClick={() => {
                            setProofRefreshError("");
                            setProofModal(item);
                          }}
                        >
                          <Icon as={Eye} size={14} /> Preview Proof
                        </Button>
                      )}
                      {item.status === "verification_pending" && (
                        <>
                          <Button
                            variant="primary"
                            size="sm"
                            onClick={() => {
                              setApproveModal(item);
                              setApproveNotes("");
                              setBankCreditDate("");
                              setBankStatementRef("");
                              setApproveChecklist({
                                amountMatches: false,
                                utrMatches: false,
                                beneficiaryMatches: false,
                              });
                            }}
                          >
                            <Icon as={CheckCircle2} size={14} /> Verify Received
                          </Button>
                          <Button
                            variant="danger"
                            size="sm"
                            onClick={() => {
                              setRejectModal(item);
                              if (isCancelled) {
                                setRejectCode("cancelled_no_funds");
                                setRejectReason("Booking cancelled — no funds received in bank statement");
                              } else {
                                setRejectCode("utr_not_found");
                                setRejectReason("UTR not found in bank statement");
                              }
                            }}
                          >
                            <Icon as={XCircle} size={14} /> Reject
                          </Button>
                        </>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </Panel>
      )}

      {/* ── 3. Provider Wallets & Settlements ─────────────────────────── */}
      {activeTab === "settlements" && (
        <div className="cm-finance">
          <Panel title="Provider Wallet Balances">
            <div className="cm-finance__toolbar">
              <Field id="finance-role-filter" label="Provider Role">
                <Select value={roleFilter} onChange={(e) => setRoleFilter(e.target.value)}>
                  {ROLE_OPTIONS.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </Select>
              </Field>
              <Field id="finance-provider-search" label="Search Provider">
                <TextInput
                  value={provSearch}
                  onChange={(e) => setProvSearch(e.target.value)}
                  placeholder="Name, email, city, UPI VPA..."
                />
              </Field>
              <div className="cm-finance__checks">
                <label className="cm-finance__check">
                  <input
                    type="checkbox"
                    checked={onlyDue}
                    onChange={(e) => setOnlyDue(e.target.checked)}
                  />
                  Only due
                </label>
                <label className="cm-finance__check">
                  <input
                    type="checkbox"
                    checked={includeTest}
                    onChange={(e) => setIncludeTest(e.target.checked)}
                  />
                  Show test personas
                </label>
              </div>
              <Button variant="secondary" size="sm" onClick={fetchProviders}>
                Apply
              </Button>
              <Button variant="secondary" size="sm" disabled={providers.length === 0} onClick={exportProvidersCsv}>
                <Icon as={Download} size={14} /> Export CSV
              </Button>
            </div>

            {provLoading ? (
              <SkeletonRows rows={4} />
            ) : provError ? (
              <Banner tone="urgent">
                <div>
                  <strong>Provider balances unavailable.</strong> {provError}
                  <div className="cm-finance__retry">
                    <Button variant="secondary" size="sm" onClick={fetchProviders}>
                      <Icon as={RefreshCw} size={14} /> Retry
                    </Button>
                  </div>
                </div>
              </Banner>
            ) : providers.length === 0 ? (
              <EmptyState
                icon={Wallet}
                title="No matching provider balances"
                body="Uncheck 'Only due' to inspect all providers including zero-balance accounts."
              />
            ) : (
              <div className="cm-finance__table-wrap">
                <table className="cm-finance__table">
                  <thead>
                    <tr>
                      <th>Provider</th>
                      <th className="cm-finance__num">Receivable</th>
                      <th className="cm-finance__num">Pending QR</th>
                      <th className="cm-finance__num">Queued</th>
                      <th className="cm-finance__num">Paid</th>
                      <th className="cm-finance__num">Cash Owed</th>
                      <th>Payout Account</th>
                      <th>Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {providers.map((p) => (
                      <tr key={p.provider_user_id}>
                        <td>
                          <div className="cm-finance__cell-primary">{p.name}</div>
                          <div className="cm-finance__cell-meta">
                            {prettyLabel(p.role)}
                            {p.city ? ` · ${p.city}` : ""}
                            {p.is_test_persona ? " · TEST PERSONA" : ""}
                          </div>
                          {p.on_hold && (
                            <Pill tone="halted">On Hold</Pill>
                          )}
                        </td>
                        <td className="cm-finance__num">{inr(p.available_to_settle)}</td>
                        <td className="cm-finance__num">{inr(p.pending_bank_verification)}</td>
                        <td className="cm-finance__num">{inr(p.pending_payout_queued)}</td>
                        <td className="cm-finance__num">{inr(p.lifetime_paid)}</td>
                        <td className="cm-finance__num">{inr(p.cash_commission_owed)}</td>
                        <td>
                          {p.payout_account ? (
                            <div>
                              <div className="cm-finance__cell-primary">
                                {p.payout_account.payout_mode === "upi" ? "UPI" : "Bank"}
                              </div>
                              <div className="cm-finance__cell-meta cm-finance__mono">
                                {p.payout_account.payout_mode === "upi"
                                  ? p.payout_account.upi_vpa || "—"
                                  : `${p.payout_account.account_number_masked || "—"} · ${p.payout_account.ifsc_code || ""}`}
                              </div>
                            </div>
                          ) : (
                            <Pill tone="waiting">Not added</Pill>
                          )}
                        </td>
                        <td>
                          <div className="cm-finance__row-actions">
                            {p.payout_account && (
                              <Button
                                variant="secondary"
                                size="sm"
                                onClick={() => openPayoutDetails(p.provider_user_id, p.name, false)}
                              >
                                <Icon as={Building2} size={14} /> Bank/UPI
                              </Button>
                            )}
                            <Button
                              variant="primary"
                              size="sm"
                              disabled={p.on_hold || p.max_creatable_payout <= 0}
                              onClick={() => {
                                setCreateBatchModal(p);
                                setBatchAmount(p.max_creatable_payout.toFixed(2));
                                setBatchNotes("");
                              }}
                            >
                              Create Payout
                            </Button>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Panel>

          <Panel title="Settlement Queue">
            <div className="cm-finance__toolbar">
              <Field id="finance-settlement-status" label="Settlement Status">
                <Select value={settlementStatus} onChange={(e) => setSettlementStatus(e.target.value)}>
                  <option value="all">All Statuses</option>
                  <option value="pending_payout">Pending Payout</option>
                  <option value="pending">Pending</option>
                  <option value="processing">Processing</option>
                  <option value="completed">Completed</option>
                  <option value="failed">Failed</option>
                  <option value="reversed">Reversed</option>
                </Select>
              </Field>
              <Button variant="secondary" size="sm" onClick={fetchSettlements}>
                Refresh Queue
              </Button>
            </div>

            {settleLoading ? (
              <SkeletonRows rows={3} />
            ) : settleError ? (
              <Banner tone="urgent">
                <div>
                  <strong>Settlement queue unavailable.</strong> {settleError}
                  <div className="cm-finance__retry">
                    <Button variant="secondary" size="sm" onClick={fetchSettlements}>
                      <Icon as={RefreshCw} size={14} /> Retry
                    </Button>
                  </div>
                </div>
              </Banner>
            ) : settlements.length === 0 ? (
              <EmptyState
                icon={IndianRupee}
                title="No settlements found"
                body="Create a payout batch above for any provider with a positive withdrawable balance."
              />
            ) : (
              <div className="cm-finance__table-wrap">
                <table className="cm-finance__table">
                  <thead>
                    <tr>
                      <th>Provider</th>
                      <th>Booking / Ref</th>
                      <th className="cm-finance__num">Amount</th>
                      <th>Status</th>
                      <th>Bank Ref</th>
                      <th>Created / Completed</th>
                      <th>Action</th>
                    </tr>
                  </thead>
                  <tbody>
                    {settlements.map((s) => (
                      <tr key={s.id}>
                        <td>
                          <div className="cm-finance__cell-primary">{s.provider_name}</div>
                          <div className="cm-finance__cell-meta">{prettyLabel(s.provider_role)}</div>
                        </td>
                        <td className="cm-finance__mono">
                          {s.booking_ref ? `#${s.booking_ref}` : "Consolidated"}
                        </td>
                        <td className="cm-finance__num">{inr(s.amount)}</td>
                        <td>
                          <Pill tone={statusTone(s.status)}>{prettyLabel(s.status)}</Pill>
                        </td>
                        <td className="cm-finance__mono">{s.bank_reference || "—"}</td>
                        <td>
                          <div className="cm-finance__cell-meta">{fmtDate(s.created_at)}</div>
                          {s.completed_at && (
                            <div className="cm-finance__cell-meta">Paid: {fmtDate(s.completed_at)}</div>
                          )}
                        </td>
                        <td>
                          {(s.status === "pending_payout" || s.status === "pending" || s.status === "processing") && (
                            <Button
                              variant="primary"
                              size="sm"
                              onClick={() => {
                                setConfirmModal(s);
                                setBankRefInput("");
                                setConfirmNotes(s.notes || "");
                              }}
                            >
                              Mark Settled &amp; Close
                            </Button>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Panel>
        </div>
      )}

      {/* ── 4. Cash Commissions Owed ──────────────────────────────────── */}
      {activeTab === "commissions" && (
        <Panel title="Cash-on-Visit Commission Receivables">
          <div className="cm-finance__toolbar">
            <Field id="finance-comm-status" label="Status">
              <Select value={commStatus} onChange={(e) => setCommStatus(e.target.value)}>
                <option value="pending">Pending Collection</option>
                <option value="settled">Settled</option>
                <option value="waived">Waived</option>
                <option value="all">All</option>
              </Select>
            </Field>
            <Button variant="secondary" size="sm" onClick={fetchCommissions}>
              Refresh
            </Button>
          </div>

          {commLoading ? (
            <SkeletonRows rows={3} />
          ) : commError ? (
            <Banner tone="urgent">
              <div>
                <strong>Commission receivables unavailable.</strong> {commError}
                <div className="cm-finance__retry">
                  <Button variant="secondary" size="sm" onClick={fetchCommissions}>
                    <Icon as={RefreshCw} size={14} /> Retry
                  </Button>
                </div>
              </div>
            </Banner>
          ) : commItems.length === 0 ? (
            <EmptyState
              icon={Banknote}
              title="No cash commission receivables"
              body="Platform fees owed from completed cash-on-visit bookings are tracked here."
            />
          ) : (
            <div className="cm-finance__table-wrap">
              <table className="cm-finance__table">
                <thead>
                  <tr>
                    <th>Provider</th>
                    <th>Booking</th>
                    <th className="cm-finance__num">Gross</th>
                    <th className="cm-finance__num">Fee %</th>
                    <th className="cm-finance__num">Commission</th>
                    <th>Status</th>
                    <th>Notes</th>
                    <th>Action</th>
                  </tr>
                </thead>
                <tbody>
                  {commItems.map((c) => (
                    <tr key={c.id}>
                      <td>
                        <div className="cm-finance__cell-primary">{c.provider_name}</div>
                        <div className="cm-finance__cell-meta">{prettyLabel(c.provider_role)}</div>
                      </td>
                      <td className="cm-finance__mono">#{c.booking_ref}</td>
                      <td className="cm-finance__num">{inr(c.gross_amount)}</td>
                      <td className="cm-finance__num">{c.commission_pct}%</td>
                      <td className="cm-finance__num">{inr(c.commission_amount)}</td>
                      <td>
                        <Pill tone={statusTone(c.status)}>{prettyLabel(c.status)}</Pill>
                      </td>
                      <td>
                        <div className="cm-finance__cell-meta">{c.notes || "—"}</div>
                      </td>
                      <td>
                        {c.status === "pending" && (
                          <Button
                            variant="primary"
                            size="sm"
                            onClick={() => {
                              setCommModal(c);
                              setCommRefInput("");
                              setCommNotes("");
                            }}
                          >
                            Mark Collected
                          </Button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Panel>
      )}

      {/* ── 5. Manual Refunds ─────────────────────────────────────────── */}
      {activeTab === "refunds" && (
        <Panel title="Manual Bank / UPI Refunds (Merchant QR)">
          <div className="cm-finance__toolbar">
            <Field id="finance-refund-status" label="Status">
              <Select value={refundStatus} onChange={(e) => setRefundStatus(e.target.value)}>
                <option value="manual_pending">Manual Pending</option>
                <option value="completed">Completed</option>
                <option value="all">All</option>
              </Select>
            </Field>
            <Button variant="secondary" size="sm" onClick={fetchRefunds}>
              Refresh
            </Button>
          </div>

          {refundLoading ? (
            <SkeletonRows rows={3} />
          ) : refundError ? (
            <Banner tone="urgent">
              <div>
                <strong>Manual refunds unavailable.</strong> {refundError}
                <div className="cm-finance__retry">
                  <Button variant="secondary" size="sm" onClick={fetchRefunds}>
                    <Icon as={RefreshCw} size={14} /> Retry
                  </Button>
                </div>
              </div>
            </Banner>
          ) : refundItems.length === 0 ? (
            <EmptyState
              icon={RotateCcw}
              title="No manual refunds in this filter"
              body="Cancelled Merchant UPI QR bookings needing bank/UPI refund appear here."
            />
          ) : (
            <div className="cm-finance__card-list">
              {refundItems.map((r) => (
                <div key={r.id} className="cm-finance__card">
                  <div className="cm-finance__card-top">
                    <div>
                      <div className="cm-finance__cell-primary">
                        Booking #{r.booking_ref} · {r.patient_name} ({r.patient_phone_masked || "no phone"})
                      </div>
                      <div className="cm-finance__cell-meta">Reason: {r.reason || "—"}</div>
                    </div>
                    <div className="cm-finance__row-actions">
                      {r.provider_credited && (
                        <Pill tone="halted">Wallet Clawback Applies</Pill>
                      )}
                      <Pill tone={statusTone(r.status)}>{prettyLabel(r.status)}</Pill>
                    </div>
                  </div>
                  <div className="cm-finance__card-grid">
                    <div>
                      <div className="cm-finance__kv-label">Refund Amount</div>
                      <div className="cm-finance__kv-value">{inr(r.amount)}</div>
                    </div>
                    <div>
                      <div className="cm-finance__kv-label">Original UTR</div>
                      <div className="cm-finance__kv-value cm-finance__mono">{r.original_utr || "—"}</div>
                    </div>
                    <div>
                      <div className="cm-finance__kv-label">Payer UPI ID</div>
                      <div className="cm-finance__kv-value cm-finance__mono">{r.payer_upi_id || "—"}</div>
                    </div>
                    <div>
                      <div className="cm-finance__kv-label">Refund UTR</div>
                      <div className="cm-finance__kv-value cm-finance__mono">{r.refund_utr || "—"}</div>
                    </div>
                  </div>
                  {r.status === "manual_pending" && (
                    <div className="cm-finance__row-actions">
                      <Button
                        variant="primary"
                        size="sm"
                        onClick={() => {
                          setRefundModal(r);
                          setRefundUtrInput("");
                          setRefundNotes("");
                        }}
                      >
                        Complete Manual Refund
                      </Button>
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </Panel>
      )}

      {/* ── Modals ────────────────────────────────────────────────────── */}
      <Modal
        open={Boolean(proofModal)}
        onClose={() => setProofModal(null)}
        title={`Payment Proof · UTR ${proofModal?.utr_number || ""}`}
      >
        {proofModal && (
          <div className="cm-finance__modal-stack">
            {proofModal.proof_signed_url ? (
              <img
                src={proofModal.proof_signed_url}
                alt={`Payment proof screenshot for UTR ${proofModal.utr_number}`}
                className="cm-finance__proof-img"
              />
            ) : (
              <Banner tone="waiting">
                Preview link unavailable or expired. Click Refresh Link to generate a new 5-minute signed URL.
              </Banner>
            )}
            {proofRefreshError && <p className="cm-finance__proof-error">{proofRefreshError}</p>}
            <p className="cm-finance__alert-note">
              Short-lived signed preview URL (expires in 5 minutes). If this proof is a PDF or failed to load, refresh the link or open it directly.
            </p>
            <div className="cm-finance__modal-actions">
              <Button
                variant="secondary"
                size="sm"
                disabled={proofRefreshing}
                onClick={() => handleRefreshProofUrl(proofModal)}
              >
                <Icon as={RefreshCw} size={14} /> {proofRefreshing ? "Refreshing..." : "Refresh Link"}
              </Button>
              {proofModal.proof_signed_url && (
                <a
                  href={proofModal.proof_signed_url}
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  <Button variant="secondary" size="sm">Open Full File</Button>
                </a>
              )}
              <Button variant="secondary" size="sm" onClick={() => setProofModal(null)}>
                Close
              </Button>
            </div>
          </div>
        )}
      </Modal>

      <Modal
        open={Boolean(approveModal)}
        onClose={() => setApproveModal(null)}
        title="Verify UPI Payment Received"
      >
        {approveModal && (
          <div className="cm-finance__modal-stack">
            {approveModal.cancelled_while_pending ? (
              <Banner tone="urgent">
                <Icon as={AlertTriangle} size={16} />{" "}
                This booking is <strong>cancelled/expired</strong>. Approving will mark funds received and immediately queue a <strong>manual refund</strong> with <strong>zero provider wallet credit</strong>.
              </Banner>
            ) : (
              <Banner tone="waiting">
                <Icon as={AlertTriangle} size={16} />{" "}
                Confirm <strong>{inr(approveModal.gross_amount)}</strong> with UTR{" "}
                <strong className="cm-finance__mono">{approveModal.utr_number}</strong> on the CallMedex bank statement.{" "}
                {approveModal.service_already_started_or_done
                  ? "Service is already completed/active — provider wallet credits immediately upon verification."
                  : "Provider wallet will credit automatically once the session is completed."}
              </Banner>
            )}

            <div className="cm-finance__split-preview">
              <div>
                <div className="cm-finance__kv-label">Gross</div>
                <div className="cm-finance__kv-value">{inr(approveModal.gross_amount)}</div>
              </div>
              <div>
                <div className="cm-finance__kv-label">Platform Fee</div>
                <div className="cm-finance__kv-value">{inr(approveModal.platform_fee)}</div>
              </div>
              <div>
                <div className="cm-finance__kv-label">Provider Share</div>
                <div className="cm-finance__kv-value">
                  {approveModal.cancelled_while_pending ? inr(0) : inr(approveModal.provider_share)}
                </div>
              </div>
            </div>

            <div className="cm-finance__checklist">
              <p className="cm-finance__checklist-title">Mandatory Bank-Statement Checklist</p>
              <label className="cm-finance__checklist-item">
                <input
                  type="checkbox"
                  checked={approveChecklist.amountMatches}
                  onChange={(e) => setApproveChecklist((p) => ({ ...p, amountMatches: e.target.checked }))}
                />
                <span>Exact amount ({inr(approveModal.gross_amount)}) is credited in the bank statement.</span>
              </label>
              <label className="cm-finance__checklist-item">
                <input
                  type="checkbox"
                  checked={approveChecklist.utrMatches}
                  onChange={(e) => setApproveChecklist((p) => ({ ...p, utrMatches: e.target.checked }))}
                />
                <span>Exact UTR ({approveModal.utr_number}) matches the bank entry.</span>
              </label>
              <label className="cm-finance__checklist-item">
                <input
                  type="checkbox"
                  checked={approveChecklist.beneficiaryMatches}
                  onChange={(e) => setApproveChecklist((p) => ({ ...p, beneficiaryMatches: e.target.checked }))}
                />
                <span>Beneficiary account matches CallMedex&apos;s configured merchant bank account.</span>
              </label>
            </div>

            <div className="cm-finance__form-grid">
              <Field id="finance-bank-credit-date" label="Bank Credit Date (optional)">
                <TextInput
                  type="date"
                  value={bankCreditDate}
                  onChange={(e) => setBankCreditDate(e.target.value)}
                />
              </Field>
              <Field id="finance-statement-ref" label="Statement Line Ref (optional)">
                <TextInput
                  value={bankStatementRef}
                  onChange={(e) => setBankStatementRef(e.target.value)}
                  placeholder="e.g. STMT-2026-12-26-L14"
                />
              </Field>
            </div>

            <Field id="finance-approve-notes" label="Verification Notes (optional)">
              <TextArea
                value={approveNotes}
                onChange={(e) => setApproveNotes(e.target.value)}
                placeholder="Internal audit note..."
              />
            </Field>
            <div className="cm-finance__modal-actions">
              <Button variant="secondary" onClick={() => setApproveModal(null)}>
                Cancel
              </Button>
              <Button
                variant="primary"
                disabled={submitting || !isApproveChecklistComplete(approveChecklist)}
                onClick={handleApproveQr}
              >
                {submitting ? "Verifying..." : "Confirm & Verify Received"}
              </Button>
            </div>
          </div>
        )}
      </Modal>

      <Modal
        open={Boolean(rejectModal)}
        onClose={() => setRejectModal(null)}
        title="Reject UPI QR Payment"
      >
        {rejectModal && (
          <div className="cm-finance__modal-stack">
            {rejectModal.service_already_started_or_done && (
              <Banner tone="urgent">
                <Icon as={AlertTriangle} size={16} />{" "}
                <strong>Post-service rejection:</strong> This booking has already started or completed. Rejecting will fire a critical ops alert and request the patient to re-pay immediately.
              </Banner>
            )}
            <p className="cm-finance__alert-note">
              UTR <strong className="cm-finance__mono">{rejectModal.utr_number}</strong> for {inr(rejectModal.gross_amount)} will be marked rejected and the patient will be notified with your reason.
            </p>
            <div>
              <p className="cm-finance__checklist-title">Quick-Select Reason</p>
              <div className="cm-finance__chip-group">
                {QR_REJECT_PRESETS.map((preset) => (
                  <button
                    key={preset.code}
                    type="button"
                    className={
                      rejectCode === preset.code
                        ? "cm-finance__chip cm-finance__chip--active"
                        : "cm-finance__chip"
                    }
                    onClick={() => {
                      setRejectCode(preset.code);
                      if (preset.code !== "other") {
                        setRejectReason(preset.label);
                      } else {
                        setRejectReason("");
                      }
                    }}
                  >
                    {preset.label}
                  </button>
                ))}
              </div>
            </div>
            <Field id="finance-reject-reason" label={rejectCode === "other" ? "Rejection Reason (required, min 5 chars)" : "Rejection Details (required)"}>
              <TextArea
                value={rejectReason}
                onChange={(e) => setRejectReason(e.target.value)}
                placeholder="Describe why this UTR could not be verified on the bank statement..."
              />
            </Field>
            <div className="cm-finance__modal-actions">
              <Button variant="secondary" onClick={() => setRejectModal(null)}>
                Cancel
              </Button>
              <Button variant="danger" disabled={submitting} onClick={handleRejectQr}>
                {submitting ? "Rejecting..." : "Reject Payment"}
              </Button>
            </div>
          </div>
        )}
      </Modal>

      <Modal
        open={Boolean(payoutModal)}
        onClose={() => setPayoutModal(null)}
        title={`Payout Details · ${payoutModal?.name || ""}`}
      >
        {payoutModal && (
          <div className="cm-finance__modal-stack">
            {payoutModal.loading ? (
              <SkeletonRows rows={3} />
            ) : payoutModal.error ? (
              <Banner tone="urgent">{payoutModal.error}</Banner>
            ) : !payoutModal.data ? (
              <p className="cm-finance__alert-note">No payout account saved by this provider yet.</p>
            ) : (
              <>
                <div className="cm-finance__card-grid">
                  <div>
                    <div className="cm-finance__kv-label">Mode</div>
                    <div className="cm-finance__kv-value">{prettyLabel(payoutModal.data.payout_mode || "")}</div>
                  </div>
                  <div>
                    <div className="cm-finance__kv-label">Account Holder</div>
                    <div className="cm-finance__kv-value">{payoutModal.data.account_holder_name || "—"}</div>
                  </div>
                  <div>
                    <div className="cm-finance__kv-label">UPI VPA</div>
                    <div className="cm-finance__kv-value cm-finance__mono">{payoutModal.data.upi_vpa || "—"}</div>
                  </div>
                  <div>
                    <div className="cm-finance__kv-label">Bank Name</div>
                    <div className="cm-finance__kv-value">{payoutModal.data.bank_name || "—"}</div>
                  </div>
                  <div>
                    <div className="cm-finance__kv-label">IFSC</div>
                    <div className="cm-finance__kv-value cm-finance__mono">{payoutModal.data.ifsc_code || "—"}</div>
                  </div>
                  <div>
                    <div className="cm-finance__kv-label">Account Number</div>
                    <div className="cm-finance__kv-value cm-finance__mono">
                      {payoutModal.revealed && payoutModal.data.account_number
                        ? payoutModal.data.account_number
                        : payoutModal.data.account_number_masked || "—"}
                    </div>
                  </div>
                </div>
                {payoutModal.data.has_encrypted_account_number && !payoutModal.revealed && (
                  <Banner tone="waiting">
                    <Icon as={ShieldAlert} size={16} /> Revealing the full bank account number is recorded in the audit log.
                  </Banner>
                )}
                <div className="cm-finance__modal-actions">
                  {payoutModal.data.has_encrypted_account_number && !payoutModal.revealed && (
                    <Button
                      variant="secondary"
                      onClick={() => openPayoutDetails(payoutModal.providerId, payoutModal.name, true)}
                    >
                      Reveal Full Account Number
                    </Button>
                  )}
                  <Button variant="primary" onClick={() => setPayoutModal(null)}>
                    Done
                  </Button>
                </div>
              </>
            )}
          </div>
        )}
      </Modal>

      <Modal
        open={Boolean(createBatchModal)}
        onClose={() => setCreateBatchModal(null)}
        title={`Create Payout Batch · ${createBatchModal?.name || ""}`}
      >
        {createBatchModal && (
          <div className="cm-finance__modal-stack">
            <p className="cm-finance__alert-note">
              Available wallet balance: <strong>{inr(createBatchModal.available_to_settle)}</strong> · Already queued:{" "}
              <strong>{inr(createBatchModal.pending_payout_queued)}</strong> · Max creatable:{" "}
              <strong>{inr(createBatchModal.max_creatable_payout)}</strong>
            </p>
            <Field id="finance-batch-amount" label="Payout Amount (INR)">
              <TextInput
                type="number"
                step="0.01"
                value={batchAmount}
                onChange={(e) => setBatchAmount(e.target.value)}
              />
            </Field>
            <Field id="finance-batch-notes" label="Notes (optional)">
              <TextArea
                value={batchNotes}
                onChange={(e) => setBatchNotes(e.target.value)}
                placeholder="Weekly settlement batch note..."
              />
            </Field>
            <div className="cm-finance__modal-actions">
              <Button variant="secondary" onClick={() => setCreateBatchModal(null)}>
                Cancel
              </Button>
              <Button variant="primary" disabled={submitting} onClick={handleCreateBatch}>
                {submitting ? "Creating..." : "Queue Settlement"}
              </Button>
            </div>
          </div>
        )}
      </Modal>

      <Modal
        open={Boolean(confirmModal)}
        onClose={() => setConfirmModal(null)}
        title={`Mark Settled & Close · ${confirmModal?.provider_name || ""}`}
      >
        {confirmModal && (
          <div className="cm-finance__modal-stack">
            <Banner tone="waiting">
              Confirm bank transfer of <strong>{inr(confirmModal.amount)}</strong> is completed. This debits the provider&apos;s wallet atomically and sends an email/push notification with the bank reference.
            </Banner>
            <Field id="finance-bank-ref" label="Bank Reference (UTR / NEFT / IMPS — required)">
              <TextInput
                value={bankRefInput}
                onChange={(e) => setBankRefInput(e.target.value)}
                placeholder="e.g. NEFT426123456789"
              />
            </Field>
            <Field id="finance-confirm-notes" label="Notes (optional)">
              <TextArea
                value={confirmNotes}
                onChange={(e) => setConfirmNotes(e.target.value)}
              />
            </Field>
            <div className="cm-finance__modal-actions">
              <Button variant="secondary" onClick={() => setConfirmModal(null)}>
                Cancel
              </Button>
              <Button variant="primary" disabled={submitting} onClick={handleConfirmTransfer}>
                {submitting ? "Settling..." : "Mark Settled & Close"}
              </Button>
            </div>
          </div>
        )}
      </Modal>

      <Modal
        open={Boolean(commModal)}
        onClose={() => setCommModal(null)}
        title="Close Cash Commission Receivable"
      >
        {commModal && (
          <div className="cm-finance__modal-stack">
            <p className="cm-finance__alert-note">
              Record collection of <strong>{inr(commModal.commission_amount)}</strong> from{" "}
              <strong>{commModal.provider_name}</strong> (Booking #{commModal.booking_ref}).
            </p>
            <Field id="finance-comm-ref" label="Payment Reference (UTR / Receipt — required)">
              <TextInput
                value={commRefInput}
                onChange={(e) => setCommRefInput(e.target.value)}
                placeholder="e.g. UPI426123456789"
              />
            </Field>
            <Field id="finance-comm-notes" label="Notes (optional)">
              <TextArea
                value={commNotes}
                onChange={(e) => setCommNotes(e.target.value)}
              />
            </Field>
            <div className="cm-finance__modal-actions">
              <Button variant="secondary" onClick={() => setCommModal(null)}>
                Cancel
              </Button>
              <Button variant="primary" disabled={submitting} onClick={handleMarkCommissionSettled}>
                {submitting ? "Closing..." : "Mark Collected & Close"}
              </Button>
            </div>
          </div>
        )}
      </Modal>

      <Modal
        open={Boolean(refundModal)}
        onClose={() => setRefundModal(null)}
        title="Complete Manual Bank / UPI Refund"
      >
        {refundModal && (
          <div className="cm-finance__modal-stack">
            {refundModal.provider_credited && (
              <Banner tone="urgent">
                <Icon as={AlertTriangle} size={16} />{" "}
                Provider was already credited for this booking. Completing this refund will trigger an idempotent <strong>refund_clawback</strong> debit on the provider wallet.
              </Banner>
            )}
            <p className="cm-finance__alert-note">
              Refund <strong>{inr(refundModal.amount)}</strong> to <strong>{refundModal.patient_name}</strong> (Payer UPI: <strong className="cm-finance__mono">{refundModal.payer_upi_id || "—"}</strong>).
            </p>
            <Field id="finance-refund-utr" label="Refund UTR / Bank Reference (required)">
              <TextInput
                value={refundUtrInput}
                onChange={(e) => setRefundUtrInput(e.target.value)}
                placeholder="e.g. 426198765432"
              />
            </Field>
            <Field id="finance-refund-notes" label="Notes (optional)">
              <TextArea
                value={refundNotes}
                onChange={(e) => setRefundNotes(e.target.value)}
              />
            </Field>
            <div className="cm-finance__modal-actions">
              <Button variant="secondary" onClick={() => setRefundModal(null)}>
                Cancel
              </Button>
              <Button variant="primary" disabled={submitting} onClick={handleCompleteRefund}>
                {submitting ? "Completing..." : "Mark Refund Completed"}
              </Button>
            </div>
          </div>
        )}
      </Modal>
    </div>
  );
}
