"use client";

import { useEffect, useState } from "react";
import { CheckCircle2, CreditCard, Wallet } from "lucide-react";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

export type SelectedPaymentMethod = "razorpay" | "cash" | "test_bypass";

export interface PlatformPaymentConfig {
  payments_enabled: boolean;
  testing_bypass_enabled: boolean;
  online_razorpay_enabled: boolean;
  cash_on_visit_enabled: boolean;
  show_payment_options: boolean;
  show_price_breakdown: boolean;
  razorpay_configured?: boolean;
  require_upfront_payment?: Record<string, boolean>;
}

const DEFAULT_CFG: PlatformPaymentConfig = {
  payments_enabled: true,
  testing_bypass_enabled: true,
  online_razorpay_enabled: true,
  cash_on_visit_enabled: true,
  show_payment_options: true,
  show_price_breakdown: true,
};

export function usePaymentConfig(): PlatformPaymentConfig {
  const [cfg, setCfg] = useState<PlatformPaymentConfig>(DEFAULT_CFG);
  useEffect(() => {
    fetch(`${API_BASE}/api/payments/config`)
      .then((r) => r.json())
      .then((d) => {
        if (d?.success) setCfg(d);
      })
      .catch(() => {});
  }, []);
  return cfg;
}

export async function loadRazorpayCheckoutScript(): Promise<boolean> {
  return new Promise((resolve) => {
    if (typeof window === "undefined") {
      resolve(false);
      return;
    }
    if ((window as unknown as { Razorpay?: unknown }).Razorpay) {
      resolve(true);
      return;
    }
    const script = document.createElement("script");
    script.src = "https://checkout.razorpay.com/v1/checkout.js";
    script.async = true;
    script.onload = () => resolve(true);
    script.onerror = () => resolve(false);
    document.body.appendChild(script);
  });
}

export async function settleBookingPayment({
  bookingId,
  amount,
  description,
  method,
  payConfig,
  token,
}: {
  bookingId: string;
  amount: number;
  description: string;
  method: SelectedPaymentMethod;
  payConfig: PlatformPaymentConfig;
  token: string;
}): Promise<{ ok: boolean; error?: string }> {
  if (!bookingId || amount <= 0) return { ok: true };
  if (!payConfig.payments_enabled || method === "cash") return { ok: true };

  if (method === "test_bypass" || (payConfig.testing_bypass_enabled && !payConfig.razorpay_configured)) {
    const res = await fetch(`${API_BASE}/api/payments/test-confirm`, {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
      body: JSON.stringify({ booking_id: bookingId }),
    });
    const d = await res.json();
    if (!res.ok) return { ok: false, error: d?.detail || "Test payment bypass failed." };
    return { ok: true };
  }

  const orderRes = await fetch(`${API_BASE}/api/payments/create-order`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
    body: JSON.stringify({ booking_id: bookingId, amount, description }),
  });
  const orderJson = await orderRes.json();
  if (!orderRes.ok || !orderJson?.order) {
    return {
      ok: false,
      error: orderJson?.detail || "Online payment unavailable. Switch to Pay After Visit or Testing Mode.",
    };
  }
  const order = orderJson.order;
  const loaded = await loadRazorpayCheckoutScript();
  const RazorpayCtor = (window as unknown as { Razorpay?: new (opts: Record<string, unknown>) => { open: () => void } }).Razorpay;
  if (!loaded || !RazorpayCtor) {
    return { ok: false, error: "Could not load Razorpay Checkout." };
  }

  return new Promise((resolve) => {
    const rzp = new RazorpayCtor({
      key: order.key_id,
      amount: order.amount_paise,
      currency: order.currency || "INR",
      name: "CallMedex Healthcare",
      description,
      order_id: order.razorpay_order_id,
      handler: async (resp: { razorpay_order_id: string; razorpay_payment_id: string; razorpay_signature: string }) => {
        try {
          const vRes = await fetch(`${API_BASE}/api/payments/verify`, {
            method: "POST",
            headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
            body: JSON.stringify(resp),
          });
          const vData = await vRes.json();
          if (vRes.ok && vData?.data?.verified) {
            resolve({ ok: true });
          } else {
            resolve({ ok: false, error: vData?.detail || "Payment verification failed." });
          }
        } catch {
          resolve({ ok: false, error: "Network error verifying payment." });
        }
      },
      modal: {
        ondismiss: () => resolve({ ok: false, error: "Payment cancelled before completion." }),
      },
      theme: { color: "#0F4C5C" },
    });
    rzp.open();
  });
}

export function PaymentModeSelector({
  serviceKey,
  amount,
  value,
  onChange,
  config,
}: {
  serviceKey: "lab_test" | "consultation" | "therapy" | "nurse_visit" | "pharmacy";
  amount: number;
  value: SelectedPaymentMethod;
  onChange: (m: SelectedPaymentMethod) => void;
  config: PlatformPaymentConfig;
}) {
  const upfrontRequired = Boolean(config.require_upfront_payment?.[serviceKey]);
  const showTestingBanner = !config.payments_enabled || config.testing_bypass_enabled;

  if (!config.show_payment_options && !showTestingBanner) return null;

  return (
    <div style={{ margin: "14px 0", display: "flex", flexDirection: "column", gap: 10 }}>
      {showTestingBanner && (
        <div
          style={{
            padding: "8px 12px",
            borderRadius: 10,
            background: "#f0fdf4",
            border: "1px solid #86efac",
            fontSize: "0.78rem",
            color: "#14532d",
            fontWeight: 700,
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            flexWrap: "wrap",
            gap: 6,
          }}
        >
          <span>
            {!config.payments_enabled
              ? "Payments Waived by Platform Admin (Testing / Pilot Mode)"
              : "Testing Mode Active — Payment options shown without real charge"}
          </span>
          {config.show_price_breakdown && amount > 0 && <span>Est. Tariff: ₹{amount}</span>}
        </div>
      )}

      {config.show_payment_options && config.payments_enabled && (
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(175px, 1fr))", gap: 8 }}>
          {config.online_razorpay_enabled && (
            <button
              type="button"
              onClick={() => onChange("razorpay")}
              style={{
                textAlign: "left",
                padding: "10px 12px",
                borderRadius: 10,
                border: value === "razorpay" ? "2px solid #0284c7" : "1px solid #cbd5e1",
                background: value === "razorpay" ? "#f0f9ff" : "#ffffff",
                cursor: "pointer",
              }}
            >
              <div style={{ display: "flex", alignItems: "center", gap: 6, fontWeight: 700, fontSize: "0.82rem", color: "#0f172a" }}>
                <CreditCard size={15} color="#0284c7" /> Pay Online (Razorpay)
              </div>
              <div style={{ fontSize: "0.72rem", color: "#64748b", marginTop: 2 }}>
                {config.testing_bypass_enabled && !config.razorpay_configured
                  ? "Simulates instant test checkout"
                  : "UPI, Cards, NetBanking"}
              </div>
            </button>
          )}

          {config.cash_on_visit_enabled && (!upfrontRequired || config.testing_bypass_enabled) && (
            <button
              type="button"
              onClick={() => onChange("cash")}
              style={{
                textAlign: "left",
                padding: "10px 12px",
                borderRadius: 10,
                border: value === "cash" ? "2px solid #059669" : "1px solid #cbd5e1",
                background: value === "cash" ? "#ecfdf5" : "#ffffff",
                cursor: "pointer",
              }}
            >
              <div style={{ display: "flex", alignItems: "center", gap: 6, fontWeight: 700, fontSize: "0.82rem", color: "#0f172a" }}>
                <Wallet size={15} color="#059669" /> Pay on Visit / Counter
              </div>
              <div style={{ fontSize: "0.72rem", color: "#64748b", marginTop: 2 }}>
                Cash or UPI upon service
              </div>
            </button>
          )}

          {config.testing_bypass_enabled && (
            <button
              type="button"
              onClick={() => onChange("test_bypass")}
              style={{
                textAlign: "left",
                padding: "10px 12px",
                borderRadius: 10,
                border: value === "test_bypass" ? "2px solid #0f4c5c" : "1px solid #cbd5e1",
                background: value === "test_bypass" ? "#f0fdfa" : "#ffffff",
                cursor: "pointer",
              }}
            >
              <div style={{ display: "flex", alignItems: "center", gap: 6, fontWeight: 700, fontSize: "0.82rem", color: "#0f172a" }}>
                <CheckCircle2 size={15} color="#0f4c5c" /> Test Mode Bypass
              </div>
              <div style={{ fontSize: "0.72rem", color: "#64748b", marginTop: 2 }}>
                Confirm booking with ₹0 charge
              </div>
            </button>
          )}
        </div>
      )}
    </div>
  );
}
