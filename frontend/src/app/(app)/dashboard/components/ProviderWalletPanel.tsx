"use client";

/**
 * Universal Provider Wallet & Ledger Panel — CallMedex.
 *
 * Single authoritative wallet statement component mounted across Doctor, Nurse,
 * Physiotherapist, Dietitian, Dentist, Pharmacy, and Organization/Lab dashboards.
 *
 * Backed by GET /api/wallet/summary (and /api/payments/config for live UPI QR
 * visibility). Never invents fake zero balances on API error: always surfaces
 * an honest error banner with a retry button.
 */

import { useCallback, useEffect, useState, type ReactNode } from "react";
import { toast } from "sonner";
import {
  Banner,
  Button,
  Field,
  Icon,
  Panel,
  Pill,
  Select,
  SkeletonRows,
  Stat,
  StatGrid,
  TextInput,
} from "@/components/ui";
import {
  AlertTriangle,
  Building2,
  CheckCircle2,
  Clock,
  Download,
  IndianRupee,
  RefreshCw,
  ShieldAlert,
  Wallet,
} from "@/components/ui/icons";

const apiBase = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
const getToken = () =>
  typeof window !== "undefined" ? localStorage.getItem("token") : null;

const REASON_LABEL: Record<string, string> = {
  collection_payout: "Sample collection",
  service_payout: "Service payout",
  incentive: "Incentive",
  penalty: "Penalty",
  adjustment: "Adjustment",
  settlement: "Settled to bank",
  reversal: "Reversal",
  refund_clawback: "Refund clawback",
};

export interface WalletTx {
  id: string;
  reason?: string;
  direction?: string;
  amount: number;
  booking_id?: string | null;
  sample_id?: string | null;
  settlement_id?: string | null;
  balance_after?: number | null;
  notes?: string;
  created_at?: string;
}

export interface WalletSummary {
  balance: number;
  available_to_settle: number;
  pending_bank_verification: number;
  pending_payout_queued: number;
  lifetime_earned: number;
  lifetime_paid: number;
  settled_amount: number;
  cash_commission_owed: number;
  on_hold: boolean;
  hold_reason: string;
  last_settled_at?: string | null;
  platform_fee_pct?: number;
  transactions: WalletTx[];
}

export interface ProviderWalletPanelProps {
  title?: string;
  subtitle?: string;
  roleLabel?: string;
  providerUserId?: string;
  allowCsvExport?: boolean;
  extraSection?: ReactNode;
  onSummaryLoaded?: (summary: WalletSummary) => void;
}

function inr(value: number | null | undefined) {
  return `₹${Number(value || 0).toLocaleString("en-IN", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}`;
}

function shortRef(id: string | null | undefined) {
  if (!id) return "";
  return String(id).slice(0, 8);
}

export default function ProviderWalletPanel({
  title = "Wallet & Payout Ledger",
  subtitle = "Authoritative earnings from verified real-money bookings, bank settlements, and adjustments.",
  roleLabel = "provider",
  providerUserId,
  allowCsvExport = true,
  extraSection,
  onSummaryLoaded,
}: ProviderWalletPanelProps) {
  const [summary, setSummary] = useState<WalletSummary | null>(null);
  const [qrEnabled, setQrEnabled] = useState(false);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState("");

  // Payout Bank / UPI Details state (self-service for authenticated provider)
  const [payoutLoading, setPayoutLoading] = useState(false);
  const [payoutError, setPayoutError] = useState("");
  const [payoutSaving, setPayoutSaving] = useState(false);
  const [payoutEncConfigured, setPayoutEncConfigured] = useState(true);
  const [payoutSaved, setPayoutSaved] = useState<{
    payout_mode?: string;
    account_holder_name?: string;
    bank_name?: string;
    account_number_masked?: string;
    ifsc_code?: string;
    upi_vpa?: string;
    verified?: boolean;
  } | null>(null);
  const [payoutMode, setPayoutMode] = useState<"upi" | "bank_transfer">("upi");
  const [holderName, setHolderName] = useState("");
  const [bankName, setBankName] = useState("");
  const [accountNumber, setAccountNumber] = useState("");
  const [ifscCode, setIfscCode] = useState("");
  const [upiVpa, setUpiVpa] = useState("");

  const loadPayoutAccount = useCallback(async () => {
    if (providerUserId) return;
    setPayoutLoading(true);
    setPayoutError("");
    try {
      const token = getToken();
      const res = await fetch(`${apiBase}/api/wallet/payout-account`, {
        headers: token ? { Authorization: `Bearer ${token}` } : {},
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setPayoutError(data?.detail || `Could not load payout details (${res.status}).`);
        return;
      }
      setPayoutEncConfigured(Boolean(data?.encryption_configured));
      const pa = data?.payout_account || null;
      setPayoutSaved(pa);
      if (pa) {
        setPayoutMode(pa.payout_mode === "bank_transfer" ? "bank_transfer" : "upi");
        setHolderName(String(pa.account_holder_name || ""));
        setBankName(String(pa.bank_name || ""));
        setIfscCode(String(pa.ifsc_code || ""));
        setUpiVpa(String(pa.upi_vpa || ""));
      }
    } catch {
      setPayoutError("Network error while loading payout account details.");
    } finally {
      setPayoutLoading(false);
    }
  }, [providerUserId]);

  const handleSavePayoutAccount = async (e: React.FormEvent) => {
    e.preventDefault();
    setPayoutSaving(true);
    setPayoutError("");
    try {
      const token = getToken();
      const payload: Record<string, string> = {
        payout_mode: payoutMode,
        account_holder_name: holderName.trim(),
      };
      if (upiVpa.trim()) payload.upi_vpa = upiVpa.trim();
      if (bankName.trim()) payload.bank_name = bankName.trim();
      if (ifscCode.trim()) payload.ifsc_code = ifscCode.trim().toUpperCase();
      if (accountNumber.trim()) payload.account_number = accountNumber.trim();

      const res = await fetch(`${apiBase}/api/wallet/payout-account`, {
        method: "PUT",
        headers: {
          "Content-Type": "application/json",
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
        },
        body: JSON.stringify(payload),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        const msg = data?.detail || "Could not save payout account details.";
        setPayoutError(msg);
        toast.error(msg);
        return;
      }
      setPayoutSaved(data?.payout_account || null);
      setPayoutEncConfigured(Boolean(data?.encryption_configured));
      setAccountNumber("");
      toast.success("Payout bank / UPI details saved.");
    } catch {
      setPayoutError("Network error while saving payout details.");
      toast.error("Network error while saving payout details.");
    } finally {
      setPayoutSaving(false);
    }
  };

  const load = useCallback(
    async (isRefresh = false) => {
      if (isRefresh) {
        setRefreshing(true);
      } else {
        setLoading(true);
      }
      setError("");

      try {
        const qs = providerUserId
          ? `?provider_user_id=${encodeURIComponent(providerUserId)}`
          : "";
        const token = getToken();
        const [walletRes, cfgRes] = await Promise.all([
          fetch(`${apiBase}/api/wallet/summary${qs}`, {
            headers: token ? { Authorization: `Bearer ${token}` } : {},
          }),
          fetch(`${apiBase}/api/payments/config`).catch(() => null),
        ]);

        const data = await walletRes.json().catch(() => ({}));
        if (!walletRes.ok) {
          setSummary(null);
          setError(
            data?.detail ||
              data?.message ||
              `Could not load your wallet ledger (${walletRes.status}).`
          );
          return;
        }

        if (cfgRes && cfgRes.ok) {
          const cfg = await cfgRes.json().catch(() => ({}));
          setQrEnabled(Boolean(cfg?.merchant_qr_enabled));
        }

        const normalized: WalletSummary = {
          balance: Number(data?.balance ?? 0),
          available_to_settle: Number(
            data?.available_to_settle ?? data?.pending_settlement ?? Math.max(0, Number(data?.balance ?? 0))
          ),
          pending_bank_verification: Number(data?.pending_bank_verification ?? 0),
          pending_payout_queued: Number(data?.pending_payout_queued ?? 0),
          lifetime_earned: Number(data?.lifetime_earned ?? 0),
          lifetime_paid: Number(data?.lifetime_paid ?? 0),
          settled_amount: Number(data?.settled_amount ?? data?.lifetime_paid ?? 0),
          cash_commission_owed: Number(data?.cash_commission_owed ?? 0),
          on_hold: Boolean(data?.on_hold),
          hold_reason: String(data?.hold_reason || ""),
          last_settled_at: data?.last_settled_at || null,
          platform_fee_pct:
            typeof data?.platform_fee_pct === "number" ? data.platform_fee_pct : 20,
          transactions: Array.isArray(data?.transactions)
            ? data.transactions.map((t: Record<string, unknown>) => ({
                id: String(t.id ?? ""),
                reason: t.reason != null ? String(t.reason) : undefined,
                direction: t.direction != null ? String(t.direction) : undefined,
                amount: Number(t.amount ?? 0),
                booking_id: t.booking_id != null ? String(t.booking_id) : null,
                sample_id: t.sample_id != null ? String(t.sample_id) : null,
                settlement_id: t.settlement_id != null ? String(t.settlement_id) : null,
                balance_after: t.balance_after != null ? Number(t.balance_after) : null,
                notes: t.notes != null ? String(t.notes) : "",
                created_at: t.created_at != null ? String(t.created_at) : undefined,
              }))
            : [],
        };

        setSummary(normalized);
        onSummaryLoaded?.(normalized);
      } catch {
        setSummary(null);
        setError("Network error while loading your wallet ledger. Please try again.");
      } finally {
        setLoading(false);
        setRefreshing(false);
      }
    },
    [providerUserId, onSummaryLoaded]
  );

  useEffect(() => {
    load(false);
    loadPayoutAccount();
  }, [load, loadPayoutAccount]);

  const handleExportCsv = () => {
    if (!summary || summary.transactions.length === 0) return;
    const headers = [
      "Date",
      "Reason",
      "Direction",
      "Amount (INR)",
      "Balance After (INR)",
      "Booking Ref",
      "Settlement Ref",
      "Notes",
    ];
    const rows = summary.transactions.map((tx) => [
      tx.created_at ? new Date(tx.created_at).toISOString() : "",
      REASON_LABEL[tx.reason || ""] || tx.reason || "",
      tx.direction || "",
      Number(tx.amount || 0).toFixed(2),
      tx.balance_after != null ? Number(tx.balance_after).toFixed(2) : "",
      tx.booking_id || "",
      tx.settlement_id || "",
      `"${String(tx.notes || "").replace(/"/g, '""')}"`,
    ]);
    const csv = [headers.join(","), ...rows.map((r) => r.join(","))].join("\n");
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    const today = new Date().toISOString().slice(0, 10);
    link.download = `callmedex-${roleLabel}-wallet-${today}.csv`;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
  };

  const feePct = summary?.platform_fee_pct ?? 20;
  const providerPct = Math.round((100 - feePct) * 100) / 100;
  const showPendingVerification =
    Boolean(summary) && (summary!.pending_bank_verification > 0 || qrEnabled);
  const showCashCommission = Boolean(summary) && summary!.cash_commission_owed > 0;
  const txns = summary?.transactions || [];

  return (
    <div className="cm-wallet">
      <div className="cm-wallet__head">
        <div>
          <h2 className="cm-wallet__heading">{title}</h2>
          <p className="cm-wallet__sub">{subtitle}</p>
        </div>
        <div className="cm-wallet__actions">
          {allowCsvExport && summary && txns.length > 0 && (
            <Button variant="secondary" size="sm" onClick={handleExportCsv}>
              <Icon as={Download} size={14} /> Export CSV
            </Button>
          )}
          <Button
            variant="secondary"
            size="sm"
            disabled={loading || refreshing}
            onClick={() => load(true)}
          >
            <Icon as={RefreshCw} size={14} /> {refreshing ? "Refreshing..." : "Refresh"}
          </Button>
        </div>
      </div>

      {loading ? (
        <SkeletonRows rows={4} />
      ) : error || !summary ? (
        <Banner tone="urgent">
          <div>
            <strong>Wallet ledger unavailable.</strong>{" "}
            {error || "Could not load wallet summary from the server."}
            <div className="cm-wallet__retry">
              <Button variant="secondary" size="sm" onClick={() => load(true)}>
                <Icon as={RefreshCw} size={14} /> Retry
              </Button>
            </div>
          </div>
        </Banner>
      ) : (
        <>
          {summary.on_hold && (
            <Banner tone="waiting">
              <Icon as={ShieldAlert} size={16} />{" "}
              <strong>Payout on hold.</strong>{" "}
              {summary.hold_reason || "Contact CallMedex operations for details."} Your verified
              earnings continue accruing on the ledger; only bank transfers are paused.
            </Banner>
          )}

          <StatGrid>
            <Stat
              label="Receivable from CallMedex"
              value={inr(summary.available_to_settle)}
              meta={`Lifetime earned: ${inr(summary.lifetime_earned)}`}
              icon={Wallet}
              tone="done"
            />
            {showPendingVerification && (
              <Stat
                label="Pending Bank Verification (UPI QR)"
                value={inr(summary.pending_bank_verification)}
                meta="Not yet withdrawable until UTR is verified"
                icon={Clock}
                tone="default"
              />
            )}
            <Stat
              label="Queued for Bank Transfer"
              value={inr(summary.pending_payout_queued)}
              meta="Awaiting verified NEFT / IMPS / Route transfer"
              icon={IndianRupee}
              tone={summary.pending_payout_queued > 0 ? "active" : undefined}
            />
            <Stat
              label="Total Paid / Settled"
              value={inr(summary.settled_amount)}
              meta={
                summary.last_settled_at
                  ? `Last settled ${new Date(summary.last_settled_at).toLocaleDateString("en-IN")}`
                  : "Confirmed bank transfers"
              }
              icon={CheckCircle2}
            />
            {showCashCommission && (
              <Stat
                label="Cash Commission Owed"
                value={inr(summary.cash_commission_owed)}
                meta="Platform fee owed on cash-on-visit bookings"
                icon={AlertTriangle}
                tone="urgent"
              />
            )}
          </StatGrid>

          <div className="cm-wallet__tip">
            <Icon as={CheckCircle2} size={16} />
            <span>
              <strong>Platform Split ({providerPct}% / {feePct}%):</strong> You retain{" "}
              <strong>{providerPct}%</strong> of each completed, bank-verified real-money service;
              CallMedex retains <strong>{feePct}%</strong> platform fee. Test or waived bookings
              accrue ₹0.00. Direct cash bookings do not credit your wallet and log commission owed
              separately.
            </span>
          </div>

          <Panel title={`Transaction Statement (${txns.length})`}>
            {txns.length === 0 ? (
              <p className="cm-wallet__empty">
                No ledger entries yet. Verified earnings from completed real-money services will
                appear here automatically.
              </p>
            ) : (
              <div className="cm-ledger">
                {txns.map((t) => {
                  const isCredit = String(t.direction || "").toLowerCase() === "credit";
                  const label = REASON_LABEL[t.reason || ""] || t.reason || "Entry";
                  const refs = [
                    t.booking_id ? `Booking #${shortRef(t.booking_id)}` : "",
                    t.settlement_id ? `Settlement #${shortRef(t.settlement_id)}` : "",
                  ]
                    .filter(Boolean)
                    .join(" · ");
                  return (
                    <div key={t.id} className="cm-ledger__row">
                      <div className="cm-ledger__info">
                        <div className="cm-ledger__reason">{label}</div>
                        <div className="cm-ledger__meta">
                          {t.created_at
                            ? new Date(t.created_at).toLocaleString("en-IN")
                            : "—"}
                          {refs ? ` · ${refs}` : ""}
                          {t.notes ? ` · ${t.notes}` : ""}
                        </div>
                      </div>
                      <Pill tone={isCredit ? "done" : "halted"}>
                        {isCredit ? "Credit" : "Debit"}
                      </Pill>
                      <div className="cm-ledger__side">
                        <span
                          className={`cm-amount ${
                            isCredit ? "cm-amount--credit" : "cm-amount--debit"
                          }`}
                        >
                          {isCredit ? "+" : "−"}
                          {inr(t.amount)}
                        </span>
                        {t.balance_after != null && (
                          <span className="cm-wallet__balance-after">
                            Bal {inr(t.balance_after)}
                          </span>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </Panel>

          {!providerUserId && (
            <Panel
              title="Payout Bank / UPI Details"
              note="Where CallMedex sends your 80% settlements. Bank account numbers are masked on display and encrypted at rest."
            >
              {payoutLoading ? (
                <SkeletonRows rows={2} />
              ) : (
                <>
                  {payoutError && (
                    <Banner tone="urgent">
                      <div>
                        {payoutError}
                        <div className="cm-payout__retry">
                          <Button variant="secondary" size="sm" onClick={loadPayoutAccount}>
                            <Icon as={RefreshCw} size={14} /> Retry
                          </Button>
                        </div>
                      </div>
                    </Banner>
                  )}

                  {payoutSaved && (
                    <div className="cm-payout__summary">
                      <div>
                        <div className="cm-ledger__reason">
                          <Icon as={Building2} size={14} />{" "}
                          {payoutSaved.payout_mode === "bank_transfer"
                            ? `${payoutSaved.bank_name || "Bank Transfer"} (${payoutSaved.account_number_masked || "—"})`
                            : `UPI: ${payoutSaved.upi_vpa || "—"}`}
                        </div>
                        <div className="cm-ledger__meta">
                          Holder: {payoutSaved.account_holder_name || "—"}
                          {payoutSaved.ifsc_code ? ` · IFSC ${payoutSaved.ifsc_code}` : ""}
                        </div>
                      </div>
                      <Pill tone={payoutSaved.verified ? "done" : "waiting"}>
                        {payoutSaved.verified ? "Verified" : "Pending Review"}
                      </Pill>
                    </div>
                  )}

                  {!payoutEncConfigured && (
                    <Banner tone="waiting">
                      Bank account encryption is not yet configured on the server. Save your <strong>UPI VPA</strong> now to receive settlements, or ask Platform Admin to configure <code>PAYOUT_ENCRYPTION_KEY</code> before entering a bank account number.
                    </Banner>
                  )}

                  <form onSubmit={handleSavePayoutAccount}>
                    <div className="cm-payout__grid">
                      <Field id="payout-mode" label="Preferred Settlement Mode" required>
                        <Select
                          value={payoutMode}
                          onChange={(e) =>
                            setPayoutMode(e.target.value === "bank_transfer" ? "bank_transfer" : "upi")
                          }
                        >
                          <option value="upi">UPI VPA</option>
                          <option value="bank_transfer">Bank Transfer (NEFT / IMPS)</option>
                        </Select>
                      </Field>
                      <Field id="payout-holder-name" label="Account Holder Name" required>
                        <TextInput
                          value={holderName}
                          onChange={(e) => setHolderName(e.target.value)}
                          placeholder="As printed on bank / UPI account"
                        />
                      </Field>
                      {payoutMode === "upi" ? (
                        <Field id="payout-upi-vpa" label="UPI VPA" required>
                          <TextInput
                            value={upiVpa}
                            onChange={(e) => setUpiVpa(e.target.value)}
                            placeholder="name@bank"
                          />
                        </Field>
                      ) : (
                        <>
                          <Field id="payout-bank-name" label="Bank Name" required>
                            <TextInput
                              value={bankName}
                              onChange={(e) => setBankName(e.target.value)}
                              placeholder="e.g. State Bank of India"
                            />
                          </Field>
                          <Field
                            id="payout-acct-number"
                            label={
                              payoutSaved?.account_number_masked
                                ? "New Account Number (leave blank to keep existing)"
                                : "Bank Account Number"
                            }
                            required={!payoutSaved?.account_number_masked}
                          >
                            <TextInput
                              type="password"
                              autoComplete="off"
                              value={accountNumber}
                              onChange={(e) => setAccountNumber(e.target.value)}
                              placeholder="9 to 18 digits"
                            />
                          </Field>
                          <Field id="payout-ifsc" label="IFSC Code" required>
                            <TextInput
                              value={ifscCode}
                              onChange={(e) => setIfscCode(e.target.value.toUpperCase())}
                              placeholder="e.g. SBIN0001234"
                            />
                          </Field>
                          <Field id="payout-upi-optional" label="UPI VPA (optional backup)">
                            <TextInput
                              value={upiVpa}
                              onChange={(e) => setUpiVpa(e.target.value)}
                              placeholder="name@bank"
                            />
                          </Field>
                        </>
                      )}
                    </div>
                    <p className="cm-payout__hint">
                      Updating payout details resets verification status until CallMedex Accounts reviews them.
                    </p>
                    <div className="cm-payout__actions">
                      <Button type="submit" variant="primary" size="sm" disabled={payoutSaving}>
                        {payoutSaving ? "Saving..." : "Save Payout Details"}
                      </Button>
                    </div>
                  </form>
                </>
              )}
            </Panel>
          )}

          {extraSection}
        </>
      )}
    </div>
  );
}
