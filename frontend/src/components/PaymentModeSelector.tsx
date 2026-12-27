"use client";

import { useEffect, useState } from "react";
import { CheckCircle2, CreditCard, QrCode, Smartphone, Wallet } from "lucide-react";
import { MerchantUpiQrModalHost, openMerchantQrModal } from "@/components/MerchantUpiQrModal";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

export type SelectedPaymentMethod =
  | "razorpay"
  | "cashfree"
  | "phonepe"
  | "merchant_upi_qr"
  | "cash"
  | "test_bypass";

export interface PlatformPaymentConfig {
  payments_enabled: boolean;
  testing_bypass_enabled: boolean;
  online_razorpay_enabled: boolean;
  cashfree_enabled?: boolean;
  phonepe_enabled?: boolean;
  merchant_qr_enabled?: boolean;
  merchant_qr_merchant_name?: string;
  merchant_qr_upi_id?: string;
  merchant_qr_image_url?: string;
  merchant_qr_allow_immediate_access?: boolean;
  merchant_qr_instructions?: string;
  cash_on_visit_enabled: boolean;
  show_payment_options: boolean;
  show_price_breakdown: boolean;
  razorpay_configured?: boolean;
  cashfree_configured?: boolean;
  phonepe_configured?: boolean;
  require_upfront_payment?: Record<string, boolean>;
  loaded?: boolean;
}

const DEFAULT_CFG: PlatformPaymentConfig = {
  payments_enabled: true,
  testing_bypass_enabled: false,
  online_razorpay_enabled: true,
  cash_on_visit_enabled: true,
  show_payment_options: true,
  show_price_breakdown: true,
  loaded: false,
};

export function usePaymentConfig(): PlatformPaymentConfig {
  const [cfg, setCfg] = useState<PlatformPaymentConfig>(DEFAULT_CFG);
  useEffect(() => {
    fetch(`${API_BASE}/api/payments/config`)
      .then((r) => r.json())
      .then((d) => {
        if (d?.success) {
          setCfg({ ...d, loaded: true });
        } else {
          setCfg((prev) => ({ ...prev, loaded: true }));
        }
      })
      .catch(() => {
        setCfg((prev) => ({ ...prev, loaded: true }));
      });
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

/** A gateway is offered only when the admin switched it on AND the server has its keys. */
export function gatewayAvailable(cfg: PlatformPaymentConfig, g: "cashfree" | "phonepe"): boolean {
  return g === "cashfree"
    ? Boolean(cfg.cashfree_enabled && cfg.cashfree_configured)
    : Boolean(cfg.phonepe_enabled && cfg.phonepe_configured);
}

/** First live online option, else Merchant UPI QR, else pay-on-visit. */
export function defaultLiveMethod(cfg: PlatformPaymentConfig): SelectedPaymentMethod {
  if (cfg.online_razorpay_enabled && cfg.razorpay_configured !== false) return "razorpay";
  if (gatewayAvailable(cfg, "cashfree")) return "cashfree";
  if (gatewayAvailable(cfg, "phonepe")) return "phonepe";
  if (cfg.merchant_qr_enabled) return "merchant_upi_qr";
  return "cash";
}

function loadScript(src: string, globalName: string): Promise<boolean> {
  return new Promise((resolve) => {
    if (typeof window === "undefined") return resolve(false);
    if ((window as unknown as Record<string, unknown>)[globalName]) return resolve(true);
    const script = document.createElement("script");
    script.src = src;
    script.async = true;
    script.onload = () => resolve(true);
    script.onerror = () => resolve(false);
    document.body.appendChild(script);
  });
}

/** Ask the server (which asks the gateway) whether an order is paid. */
export async function verifyGatewayOrder(
  orderId: string,
  token: string,
): Promise<{ ok: boolean; status?: string; bookingId?: string; error?: string }> {
  try {
    const res = await fetch(`${API_BASE}/api/payments/gateway/verify`, {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
      body: JSON.stringify({ order_id: orderId }),
    });
    const d = await res.json();
    if (!res.ok) return { ok: false, error: d?.detail || "Could not confirm payment." };
    return { ok: Boolean(d?.data?.verified), status: d?.data?.status, bookingId: d?.data?.booking_id, error: d?.data?.error };
  } catch {
    return { ok: false, error: "Network error confirming payment." };
  }
}

async function payWithGateway(
  gateway: "cashfree" | "phonepe",
  bookingId: string,
  amount: number,
  description: string,
  token: string,
): Promise<{ ok: boolean; error?: string; redirected?: boolean }> {
  const res = await fetch(`${API_BASE}/api/payments/gateway/create-order`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
    body: JSON.stringify({ booking_id: bookingId, gateway, amount, description }),
  });
  const json = await res.json().catch(() => ({}));
  const order = json?.order;
  if (!res.ok || !order?.order_id) {
    return { ok: false, error: json?.detail || "Online payment is unavailable. Please choose another option." };
  }

  if (gateway === "phonepe") {
    // PhonePe Standard Checkout is a full-page redirect; /payment/return confirms it.
    window.location.assign(order.redirect_url);
    return { ok: true, redirected: true };
  }

  const loaded = await loadScript("https://sdk.cashfree.com/js/v3/cashfree.js", "Cashfree");
  const CashfreeFactory = (window as unknown as {
    Cashfree?: (o: { mode: string }) => {
      checkout: (o: { paymentSessionId: string; redirectTarget: string }) => Promise<{ error?: { message?: string }; redirect?: boolean }>;
    };
  }).Cashfree;
  if (!loaded || !CashfreeFactory) return { ok: false, error: "Could not load Cashfree Checkout." };

  const result = await CashfreeFactory({ mode: order.mode }).checkout({
    paymentSessionId: order.payment_session_id,
    redirectTarget: "_modal",
  });
  if (result?.redirect) return { ok: true, redirected: true };
  if (result?.error) {
    // The modal can close with an error even after a late success; ask the server once.
    const v = await verifyGatewayOrder(order.order_id, token);
    return v.ok ? { ok: true } : { ok: false, error: result.error.message || "Payment was not completed." };
  }
  const v = await verifyGatewayOrder(order.order_id, token);
  if (v.ok) return { ok: true };
  return {
    ok: false,
    error: v.status === "pending"
      ? "Payment is still processing. Your booking will confirm automatically once it completes."
      : v.error || "Payment was not completed.",
  };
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
}): Promise<{
  ok: boolean;
  error?: string;
  redirected?: boolean;
  paymentStatus?: string;
  bookingStatus?: string;
  utrNumber?: string;
  allowImmediateAccess?: boolean;
  message?: string;
}> {
  if (!bookingId || amount <= 0) return { ok: true };
  if (!payConfig.payments_enabled || method === "cash") return { ok: true };

  if (method === "merchant_upi_qr") {
    const intentRes = await fetch(`${API_BASE}/api/payments/merchant-qr/create-intent`, {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
      body: JSON.stringify({ booking_id: bookingId, amount, description }),
    });
    const intentJson = await intentRes.json().catch(() => ({}));
    if (!intentRes.ok || !intentJson?.upi_intent_uri) {
      return {
        ok: false,
        error: intentJson?.detail || "Merchant UPI QR is currently unavailable.",
      };
    }
    return openMerchantQrModal({
      payment_id: intentJson.payment_id,
      order_ref: intentJson.order_ref,
      amount: Number(intentJson.amount || amount),
      merchant_name: intentJson.merchant_name || payConfig.merchant_qr_merchant_name || "CallMedex",
      upi_id: intentJson.upi_id || payConfig.merchant_qr_upi_id || "",
      upi_intent_uri: intentJson.upi_intent_uri,
      static_qr_image_url: intentJson.static_qr_image_url || payConfig.merchant_qr_image_url || "",
      instructions: intentJson.instructions || payConfig.merchant_qr_instructions || "",
      allow_immediate_access: Boolean(intentJson.allow_immediate_access),
      booking_id: bookingId,
      description,
      token,
    });
  }

  if (method === "cashfree" || method === "phonepe") {
    return payWithGateway(method, bookingId, amount, description, token);
  }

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

  if (!config.show_payment_options && !showTestingBanner) {
    return <MerchantUpiQrModalHost />;
  }

  return (
    <div style={{ margin: "14px 0", display: "flex", flexDirection: "column", gap: 10 }}>
      <MerchantUpiQrModalHost />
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

          {(["cashfree", "phonepe"] as const).filter((g) => gatewayAvailable(config, g)).map((g) => (
            <button
              key={g}
              type="button"
              onClick={() => onChange(g)}
              aria-pressed={value === g}
              style={{
                textAlign: "left",
                padding: "10px 12px",
                borderRadius: 10,
                border: value === g ? "2px solid #6d28d9" : "1px solid #cbd5e1",
                background: value === g ? "#f5f3ff" : "#ffffff",
                cursor: "pointer",
              }}
            >
              <div style={{ display: "flex", alignItems: "center", gap: 6, fontWeight: 700, fontSize: "0.82rem", color: "#0f172a" }}>
                <Smartphone size={15} color="#6d28d9" /> {g === "cashfree" ? "Pay Online (Cashfree)" : "Pay with PhonePe"}
              </div>
              <div style={{ fontSize: "0.72rem", color: "#64748b", marginTop: 2 }}>
                {g === "cashfree" ? "UPI, Cards, NetBanking, Wallets" : "PhonePe UPI, Cards, NetBanking"}
              </div>
            </button>
          ))}

          {config.merchant_qr_enabled && (
            <button
              type="button"
              onClick={() => onChange("merchant_upi_qr")}
              aria-pressed={value === "merchant_upi_qr"}
              style={{
                textAlign: "left",
                padding: "10px 12px",
                borderRadius: 10,
                border: value === "merchant_upi_qr" ? "2px solid #0f4c5c" : "1px solid #cbd5e1",
                background: value === "merchant_upi_qr" ? "#f0fdfa" : "#ffffff",
                cursor: "pointer",
              }}
            >
              <div style={{ display: "flex", alignItems: "center", gap: 6, fontWeight: 700, fontSize: "0.82rem", color: "#0f172a" }}>
                <QrCode size={15} color="#0f4c5c" /> Pay via UPI QR (Any UPI App)
              </div>
              <div style={{ fontSize: "0.72rem", color: "#64748b", marginTop: 2 }}>
                PhonePe, GPay, BHIM, Paytm + UTR verification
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
