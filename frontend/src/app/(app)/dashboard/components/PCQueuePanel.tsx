"use client";

/**
 * PCQueuePanel — Capacity & Queue Tiles
 *
 * Shows upcoming booking volume and expected tube counts by type.
 * e.g. "140 EDTA Lavender, 80 SST Gold for tomorrow"
 */

import { useCallback, useEffect, useState } from "react";
import { Button, Stat, StatGrid } from "@/components/ui";
import { Icon } from "@/components/ui";
import {
  TestTube, Package, ShieldCheck, Ban, BarChart3, Clock, RefreshCw,
} from "@/components/ui/icons";
import { pcAPI } from "@/lib/api";

type QueueScope = "today" | "tomorrow" | "upcoming";

const TUBE_COLOURS: Record<string, string> = {
  lavender: "#9b59b6",
  gold: "#f39c12",
  blue: "#3498db",
  grey: "#95a5a6",
  red: "#e74c3c",
  green: "#2ecc71",
  yellow: "#f1c40f",
};

function capToHex(cap: string): string {
  const key = (cap || "").toLowerCase().trim();
  return TUBE_COLOURS[key] || "#64748b";
}

export default function PCQueuePanel() {
  const [data, setData] = useState<any>(null);
  const [scope, setScope] = useState<QueueScope>("today");
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState("");

  const load = useCallback(async (targetScope: QueueScope, isRefresh = false) => {
    if (isRefresh) setRefreshing(true);
    else setLoading(true);
    setError("");
    try {
      const json = await pcAPI.getQueue(targetScope);
      setData(json);
    } catch (e: any) {
      setError(e.message || "Failed to load queue data");
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  useEffect(() => { load(scope); }, [load, scope]);

  if (loading && !data) {
    return (
      <div style={{ padding: 40, textAlign: "center", color: "#64748b" }}>
        Loading queue data…
      </div>
    );
  }

  if (error && !data) {
    return (
      <div style={{
        padding: "16px 20px", borderRadius: 12,
        background: "#fee2e2", color: "#991b1b",
        border: "1px solid #fca5a5", fontWeight: 600,
        display: "flex", alignItems: "center", justifyContent: "space-between",
        gap: 12, flexWrap: "wrap",
      }}>
        <span>{error}</span>
        <Button variant="secondary" size="sm" onClick={() => load(scope)}>
          <Icon as={RefreshCw} size={14} /> Retry
        </Button>
      </div>
    );
  }

  if (!data) return null;

  const capacity = data.daily_capacity || 0;
  const totalToday =
    typeof data.daily_capacity_used === "number"
      ? data.daily_capacity_used
      : (data.pending_collection_today ?? data.pending_collection ?? 0) +
        (data.collected_awaiting_submission ?? 0) +
        (data.in_transit_to_centre ?? 0) +
        (data.received ?? data.awaiting_verification ?? 0) +
        (data.verified_today ?? 0) +
        (data.processing ?? 0) +
        (data.delivered_today ?? 0);
  const utilPct = capacity > 0 ? Math.round((totalToday / capacity) * 100) : 0;

  const tubeList =
    scope === "today"
      ? (data.tube_breakdown_today ?? data.tube_breakdown ?? [])
      : scope === "tomorrow"
        ? (data.tube_breakdown_tomorrow ?? data.tube_breakdown ?? [])
        : (data.tube_breakdown_upcoming ?? data.tube_breakdown ?? []);
  const scopeCount = tubeList.reduce((acc: number, t: any) => acc + (Number(t.count) || 0), 0);
  const staleCount = data.stale_uncollected_count ?? 0;
  const closedCount = data.cancelled_expired_count ?? 0;
  const rejectedTotal = data.rejected_total ?? data.rejected_today ?? 0;
  const mediassistEnabled = Boolean(data.mediassist_enabled);

  return (
    <div style={{ display: "grid", gap: 20 }}>
      {error && (
        <div style={{
          padding: "12px 16px", borderRadius: 10,
          background: "#fee2e2", color: "#991b1b",
          border: "1px solid #fca5a5", fontWeight: 600,
          display: "flex", alignItems: "center", justifyContent: "space-between",
          gap: 12, flexWrap: "wrap",
        }}>
          <span>{error}</span>
          <Button variant="secondary" size="sm" onClick={() => load(scope, true)}>
            <Icon as={RefreshCw} size={14} /> Retry
          </Button>
        </div>
      )}

      {/* ── Active Laboratory Workflow Pipeline ───────────────────────── */}
      <div>
        <div style={{
          display: "flex", justifyContent: "space-between",
          alignItems: "center", flexWrap: "wrap", gap: 10, marginBottom: 12,
        }}>
          <div>
            <h3 style={{ margin: 0, fontSize: "1rem", color: "#0f172a", fontWeight: 700 }}>
              Laboratory Workflow Pipeline
            </h3>
            {data.today_ist && (
              <div style={{ fontSize: "0.78rem", color: "#64748b", marginTop: 2 }}>
                Live active workload (IST {data.today_ist}) · Tomorrow expected: {data.tomorrow_expected_count ?? 0}
              </div>
            )}
          </div>
          <Button
            variant="secondary"
            size="sm"
            onClick={() => load(scope, true)}
            disabled={refreshing}
          >
            <Icon as={RefreshCw} size={14} /> {refreshing ? "Refreshing…" : "Refresh"}
          </Button>
        </div>
        <StatGrid>
          <Stat
            label="Pending Receipt"
            value={data.pending_receipt ?? data.pending_collection}
            meta="Active tubes not yet at intake"
            icon={Clock}
            tone="default"
          />
          <Stat
            label="Collected in field"
            value={data.collected_awaiting_submission ?? 0}
            meta="Barcoded, still with the collector"
            icon={Package}
            tone="default"
          />
          <Stat
            label="In transit to us"
            value={data.in_transit_to_centre ?? 0}
            meta="Run submitted — expect arrival"
            icon={Clock}
            tone={(data.in_transit_to_centre ?? 0) > 0 ? "active" : "default"}
          />
          <Stat
            label="Received"
            value={data.received ?? data.awaiting_verification}
            meta="Intake desk scanned"
            icon={Package}
            tone="default"
          />
          <Stat
            label="Verification Queue"
            value={data.verification_queue ?? data.awaiting_verification}
            meta="Awaiting 5-point quality check"
            icon={ShieldCheck}
            tone={(data.verification_queue ?? 0) > 0 ? "urgent" : "default"}
          />
          <Stat
            label="Verified"
            value={data.verified ?? data.verified_today}
            meta={`Passed QC (${data.verified_today ?? 0} today)`}
            icon={ShieldCheck}
            tone="done"
          />
          <Stat
            label="Delivered"
            value={data.delivered ?? 0}
            meta="Report published to patient (in-app, push & email)"
            icon={Package}
            tone="done"
          />
          <Stat
            label="Rejected (Today)"
            value={data.rejected_today ?? 0}
            meta={`${rejectedTotal} total in history`}
            icon={Ban}
            tone={(data.rejected_today ?? 0) > 0 ? "urgent" : "default"}
          />
        </StatGrid>
      </div>

      {/* ── Optional MediAssist Automation Pipeline ──────────────────── */}
      <div>
        <div style={{
          display: "flex", alignItems: "center", gap: 8, marginBottom: 10, flexWrap: "wrap",
        }}>
          <span style={{ fontSize: "0.88rem", color: "#334155", fontWeight: 700 }}>
            MediAssist Automation Pipeline
          </span>
          <span style={{
            fontSize: "0.72rem", fontWeight: 700, padding: "2px 8px", borderRadius: 999,
            background: mediassistEnabled ? "#dcfce7" : "#f1f5f9",
            color: mediassistEnabled ? "#166534" : "#64748b",
            border: `1px solid ${mediassistEnabled ? "#86efac" : "#cbd5e1"}`,
          }}>
            {mediassistEnabled ? "Optional · Active" : "Optional · Paused (direct PDF upload active)"}
          </span>
        </div>
        <StatGrid>
          <Stat
            label="Submitted to MediAssist"
            value={data.submitted_to_mediassist ?? 0}
            meta="Optional handoff payload sent"
            icon={Package}
            tone="default"
          />
          <Stat
            label="Awaiting Report"
            value={data.awaiting_report ?? 0}
            meta="MediAssist jobs pending"
            icon={Clock}
            tone="default"
          />
          <Stat
            label="Report Processing"
            value={data.report_processing ?? 0}
            meta="OCR / interpretation active"
            icon={BarChart3}
            tone="default"
          />
          <Stat
            label="Corrected Reports"
            value={data.corrected_reports ?? 0}
            meta="Updated version released"
            icon={ShieldCheck}
            tone="default"
          />
          <Stat
            label="Failed Jobs"
            value={data.failed_jobs ?? 0}
            meta="Requires admin retry"
            icon={Ban}
            tone={(data.failed_jobs ?? 0) > 0 ? "urgent" : "default"}
          />
        </StatGrid>
      </div>

      {/* ── Capacity bar (strictly today's IST active workload) ──────── */}
      {capacity > 0 && (
        <div className="card" style={{ padding: 20 }}>
          <div style={{
            display: "flex", justifyContent: "space-between",
            alignItems: "center", marginBottom: 10,
          }}>
            <div style={{ fontWeight: 700, fontSize: "0.95rem", color: "#0f172a" }}>
              <Icon as={BarChart3} size={16} /> Daily Capacity (Today IST)
            </div>
            <span style={{
              fontWeight: 800, fontSize: "1.1rem",
              color: utilPct > 90 ? "#dc2626" : utilPct > 70 ? "#f59e0b" : "#16a34a",
            }}>
              {utilPct}%
            </span>
          </div>
          <div style={{
            height: 10, borderRadius: 999,
            background: "#e2e8f0", overflow: "hidden",
          }}>
            <div style={{
              height: "100%",
              width: `${Math.min(utilPct, 100)}%`,
              borderRadius: 999,
              background: utilPct > 90
                ? "linear-gradient(90deg, #dc2626, #ef4444)"
                : utilPct > 70
                  ? "linear-gradient(90deg, #f59e0b, #fbbf24)"
                  : "linear-gradient(90deg, #16a34a, #22c55e)",
              transition: "width 0.6s ease",
            }} />
          </div>
          <div style={{
            fontSize: "0.8rem", color: "#64748b", marginTop: 6,
          }}>
            {totalToday} of {capacity} daily capacity · excludes cancelled, expired, and past-date uncollected rows
          </div>
        </div>
      )}

      {/* ── Tube breakdown with Today / Tomorrow / All Active toggle ─── */}
      <div className="card" style={{ padding: 20 }}>
        <div style={{
          display: "flex", justifyContent: "space-between",
          alignItems: "center", flexWrap: "wrap", gap: 10, marginBottom: 14,
        }}>
          <h3 style={{ margin: 0, fontSize: "1.05rem", color: "#0f172a" }}>
            <Icon as={TestTube} size={16} /> Expected Tubes by Type ({scopeCount})
          </h3>
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
            {([
              { id: "today", label: "Today" },
              { id: "tomorrow", label: "Tomorrow" },
              { id: "upcoming", label: "All Active" },
            ] as const).map((opt) => (
              <button
                key={opt.id}
                type="button"
                onClick={() => setScope(opt.id)}
                style={{
                  padding: "5px 14px", borderRadius: 999,
                  border: "1px solid #cbd5e1", fontSize: "0.78rem",
                  fontWeight: 700, cursor: "pointer",
                  background: scope === opt.id ? "#1a2b4a" : "#fff",
                  color: scope === opt.id ? "#fff" : "#475569",
                  transition: "all 0.15s",
                }}
              >
                {opt.label}
              </button>
            ))}
          </div>
        </div>

        {tubeList.length === 0 ? (
          <p style={{ color: "#64748b", margin: 0 }}>
            No active expected tubes for {scope === "today" ? "today" : scope === "tomorrow" ? "tomorrow" : "upcoming dates"}.
          </p>
        ) : (
          <div style={{ display: "grid", gap: 8 }}>
            {tubeList.map((tube: any) => (
              <div
                key={tube.tube_type_code}
                style={{
                  display: "flex", alignItems: "center", gap: 12,
                  padding: "12px 16px", borderRadius: 10,
                  background: "#f8fafc", border: "1px solid #e2e8f0",
                }}
              >
                <div style={{
                  width: 28, height: 28, borderRadius: "50%",
                  background: capToHex(tube.cap_colour),
                  border: "2px solid #fff",
                  boxShadow: "0 1px 3px rgba(0,0,0,0.15)",
                  flexShrink: 0,
                }} />
                <div style={{ flex: 1 }}>
                  <div style={{ fontWeight: 700, color: "#0f172a", fontSize: "0.92rem" }}>
                    {tube.name}
                  </div>
                  <div style={{ fontSize: "0.78rem", color: "#64748b" }}>
                    {tube.cap_colour ? `${tube.cap_colour} cap` : tube.tube_type_code}
                  </div>
                </div>
                <div style={{
                  fontWeight: 800, fontSize: "1.2rem",
                  color: "#1a2b4a", fontFamily: "monospace",
                }}>
                  {tube.count}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* ── Separated Closed / Expired History strip (muted) ─────────── */}
      <div style={{
        padding: "12px 16px",
        borderRadius: 10,
        background: "#f8fafc",
        border: "1px solid #e2e8f0",
        color: "#64748b",
        fontSize: "0.82rem",
        display: "flex",
        justifyContent: "space-between",
        alignItems: "center",
        flexWrap: "wrap",
        gap: 10,
      }}>
        <span style={{ fontWeight: 700, color: "#475569" }}>
          Closed / Expired History (excluded from live capacity)
        </span>
        <div style={{ display: "flex", gap: 14, flexWrap: "wrap" }}>
          <span>Cancelled / Expired: <strong>{closedCount}</strong></span>
          <span>Past-date uncollected: <strong>{staleCount}</strong></span>
          <span>Rejected total: <strong>{rejectedTotal}</strong></span>
          <span>Completed reports: <strong>{data.delivered_direct_total ?? 0}</strong></span>
        </div>
      </div>
    </div>
  );
}
