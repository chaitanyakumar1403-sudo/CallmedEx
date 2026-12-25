"use client";

import { Suspense, useEffect, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { CheckCircle2, Clock, XCircle } from "lucide-react";
import { verifyGatewayOrder } from "@/components/PaymentModeSelector";

type State = "checking" | "paid" | "pending" | "failed";

// Where Cashfree / PhonePe send the patient back. The server asks the gateway
// itself; this page only shows the answer (webhooks confirm in the background too).
function PaymentReturn() {
  const params = useSearchParams();
  const orderId = params.get("order_id") || "";
  const [state, setState] = useState<State>("checking");
  const [message, setMessage] = useState("");
  const [bookingId, setBookingId] = useState("");

  useEffect(() => {
    const token = localStorage.getItem("token") || "";
    if (!orderId || !token) {
      setState("failed");
      setMessage("Missing payment reference.");
      return;
    }
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    const check = async (attempt: number) => {
      const r = await verifyGatewayOrder(orderId, token);
      if (cancelled) return;
      if (r.bookingId) setBookingId(r.bookingId);
      if (r.ok) return setState("paid");
      if (r.status === "pending" && attempt < 6) {
        setState("pending");
        timer = setTimeout(() => check(attempt + 1), 4000);
        return;
      }
      setState(r.status === "pending" ? "pending" : "failed");
      setMessage(r.error || "");
    };
    check(0);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [orderId]);

  const view = {
    checking: { icon: <Clock size={44} color="#0284c7" />, title: "Confirming your payment…", body: "Please don't close this page." },
    paid: { icon: <CheckCircle2 size={44} color="#059669" />, title: "Payment successful", body: "Your booking is confirmed. You'll get updates on your dashboard and WhatsApp." },
    pending: { icon: <Clock size={44} color="#d97706" />, title: "Payment processing", body: "Your bank is still confirming. Your booking will update automatically — no need to pay again." },
    failed: { icon: <XCircle size={44} color="#dc2626" />, title: "Payment not completed", body: message || "No money was taken, or it will be refunded by your bank. You can try again from your dashboard or bookings page." },
  }[state];

  return (
    <main style={{ minHeight: "70vh", display: "grid", placeItems: "center", padding: 16 }}>
      <div className="cm-card" role="status" aria-live="polite" style={{ maxWidth: 440, width: "100%", padding: 28, textAlign: "center" }}>
        <div style={{ display: "flex", justifyContent: "center", marginBottom: 12 }}>{view.icon}</div>
        <h1 style={{ fontSize: "1.3rem", margin: "0 0 8px", color: "#0f172a" }}>{view.title}</h1>
        <p style={{ color: "#475569", fontSize: "0.92rem", margin: "0 0 12px" }}>{view.body}</p>
        {bookingId && (
          <p style={{ color: "#64748b", fontSize: "0.78rem", margin: "0 0 18px", fontFamily: "monospace" }}>
            Booking Ref: {bookingId.slice(0, 8).toUpperCase()}
          </p>
        )}
        <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          <Link href="/dashboard/patient/bookings" className="cm-btn cm-btn--primary" style={{ width: "100%" }}>
            View my bookings
          </Link>
          <Link href="/dashboard/patient" className="cm-btn cm-btn--secondary" style={{ width: "100%" }}>
            Go to my dashboard
          </Link>
          {state === "failed" && (
            <Link href="/booking/therapy?role=physiotherapist" className="cm-btn cm-btn--ghost" style={{ width: "100%" }}>
              Book / retry physiotherapy
            </Link>
          )}
        </div>
      </div>
    </main>
  );
}

export default function PaymentReturnPage() {
  return (
    <Suspense fallback={null}>
      <PaymentReturn />
    </Suspense>
  );
}
