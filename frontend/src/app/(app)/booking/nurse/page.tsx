"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import LocationPicker from "../../../../components/LocationPicker";
import { PhlebotomistRadar } from "../../dashboard/components/PhlebotomistRadar";
import {
  Activity,
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  Bell,
  Calendar,
  CheckCircle2,
  Clock,
  CreditCard,
  HeartPulse,
  MapPin,
  Repeat,
  ShieldCheck,
  Sparkles,
  UserCheck,
  Users,
  Wallet,
  Zap,
} from "lucide-react";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

interface NursingService {
  id: string;
  category: string;
  service_name: string;
  duration: string;
  duration_minutes: number;
  benchmark_price: number;
  price: number;
  description: string;
  supports_daily_repeat?: boolean;
}

interface CoverageSlot {
  time: string;
  display: string;
  is_available: boolean;
  available_nurses: number;
  dispatch_mode: "urgent_radar" | "advance_assign";
}

interface NearbyNursePreview {
  first_name: string;
  nurse_type: string;
  distance_km: number | null;
  eta_minutes: number | null;
  rating: number | null;
  rating_count?: number;
  is_online: boolean;
  is_free_now: boolean;
  city?: string;
}

interface CoverageResponse {
  success: boolean;
  target_date: string;
  coverage_status: "immediate_available" | "scheduled_only" | "city_fallback" | "no_coverage";
  message: string;
  registered_nearby_count: number;
  online_now_count: number;
  immediate_free_count: number;
  full_time_count: number;
  part_time_count: number;
  nearest_distance_km: number | null;
  nearest_eta_minutes: number | null;
  nearby_nurses: NearbyNursePreview[];
  slots: CoverageSlot[];
}

interface FamilyMember {
  id: string;
  full_name: string;
  relationship?: string;
  age?: number;
  gender?: string;
  is_self?: boolean;
}

const FALLBACK_SERVICES: NursingService[] = [
  {
    id: "nurse_injection",
    category: "Basic Nursing Procedures",
    service_name: "Subcutaneous / Intramuscular (IM/SC) Injection Administration",
    duration: "Per Visit",
    duration_minutes: 25,
    benchmark_price: 250,
    price: 250,
    description: "Aseptic injection delivery strictly against a verified doctor's prescription.",
    supports_daily_repeat: true,
  },
  {
    id: "nurse_iv_cannulation",
    category: "Basic Nursing Procedures",
    service_name: "Intravenous (IV) Cannulation & Saline Infusion Setup",
    duration: "Per Procedure",
    duration_minutes: 45,
    benchmark_price: 450,
    price: 450,
    description: "Peripheral venipuncture, IV catheter fixation, and flow-rate regulation.",
    supports_daily_repeat: true,
  },
  {
    id: "nurse_minor_dressing",
    category: "Wound & Surgical Care",
    service_name: "Simple Aseptic Wound Dressing (Minor cuts, clean stitches, abrasions)",
    duration: "Per Dressing",
    duration_minutes: 35,
    benchmark_price: 350,
    price: 350,
    description: "Sterile wound cleaning, antiseptic application, and non-adherent dressing.",
    supports_daily_repeat: true,
  },
  {
    id: "nurse_catheter",
    category: "Device & Tube Management",
    service_name: "Urinary Catheterization (Foley's insertion / replacement / removal)",
    duration: "Per Procedure",
    duration_minutes: 40,
    benchmark_price: 600,
    price: 600,
    description: "Sterile urethral catheterization, balloon inflation, and drainage collection check.",
    supports_daily_repeat: false,
  },
  {
    id: "nurse_vitals",
    category: "Basic Nursing Procedures",
    service_name: "Vital Signs Monitoring (BP, PR, SpO2, Temp, RR) & Health Charting",
    duration: "Per Visit (30 min)",
    duration_minutes: 30,
    benchmark_price: 300,
    price: 300,
    description: "Bedside clinical parameter logging and immediate clinical triage alert.",
    supports_daily_repeat: true,
  },
  {
    id: "nurse_ryles_tube",
    category: "Device & Tube Management",
    service_name: "Ryle's Tube (Nasogastric / NG Tube) Insertion & Aspiration Check",
    duration: "Per Procedure",
    duration_minutes: 40,
    benchmark_price: 700,
    price: 700,
    description: "Nasogastric tube placement verification, fixation, and feeding guidance.",
    supports_daily_repeat: false,
  },
  {
    id: "nurse_complex_dressing",
    category: "Wound & Surgical Care",
    service_name: "Complex / Post-Surgical Incision & Bed Sore Care (Stages I & II)",
    duration: "Per Dressing",
    duration_minutes: 45,
    benchmark_price: 800,
    price: 800,
    description: "Debridement support, specialized alginate/foam dressings, and pressure ulcer care.",
    supports_daily_repeat: true,
  },
  {
    id: "nurse_suture_removal",
    category: "Wound & Surgical Care",
    service_name: "Suture / Surgical Staple Removal with Antiseptic Dressing",
    duration: "Per Procedure",
    duration_minutes: 30,
    benchmark_price: 400,
    price: 400,
    description: "Aseptic stitch/clip extraction, healing assessment, and protective covering.",
    supports_daily_repeat: false,
  },
];

function getISTDateString(offsetDays = 0): string {
  const now = new Date();
  const utc = now.getTime() + now.getTimezoneOffset() * 60000;
  const ist = new Date(utc + 5.5 * 3600000 + offsetDays * 86400000);
  const y = ist.getFullYear();
  const m = String(ist.getMonth() + 1).padStart(2, "0");
  const d = String(ist.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

function formatShortDateLabel(dateStr: string): string {
  const today = getISTDateString(0);
  const tomorrow = getISTDateString(1);
  if (dateStr === today) return "Today";
  if (dateStr === tomorrow) return "Tomorrow";
  const d = new Date(`${dateStr}T00:00:00`);
  if (Number.isNaN(d.getTime())) return dateStr;
  return d.toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short" });
}

function loadRazorpayScript(): Promise<boolean> {
  return new Promise((resolve) => {
    if (typeof window === "undefined") {
      resolve(false);
      return;
    }
    if ((window as any).Razorpay) {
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

export default function NurseBookingPage() {
  const router = useRouter();
  const [step, setStep] = useState<number>(1);

  // Step 1: Catalog
  const [services, setServices] = useState<NursingService[]>(FALLBACK_SERVICES);
  const [selectedService, setSelectedService] = useState<NursingService | null>(null);
  const [activeCategory, setActiveCategory] = useState<string>("All");

  // Step 2: Patient, Location & Live Coverage
  const [familyMembers, setFamilyMembers] = useState<FamilyMember[]>([]);
  const [selectedMemberId, setSelectedMemberId] = useState<string>("");
  const [location, setLocation] = useState<{
    lat: number;
    lng: number;
    address: string;
    city: string;
    state: string;
    pincode: string;
  } | null>(null);
  const [address, setAddress] = useState("");
  const [addressDetails, setAddressDetails] = useState({ house: "", landmark: "", floor: "" });
  const [coverage, setCoverage] = useState<CoverageResponse | null>(null);
  const [coverageLoading, setCoverageLoading] = useState(false);

  // Step 3: Schedule, Auto-Urgency & Multi-Day Series
  const todayStr = useMemo(() => getISTDateString(0), []);
  const tomorrowStr = useMemo(() => getISTDateString(1), []);
  const [targetDate, setTargetDate] = useState<string>(todayStr);
  const [bookingMode, setBookingMode] = useState<"now_urgent" | "slot">("now_urgent");
  const [selectedSlot, setSelectedSlot] = useState<string>("");
  const [seriesFrequency, setSeriesFrequency] = useState<"single" | "daily" | "alternate_days">("single");
  const [seriesDays, setSeriesDays] = useState<number>(5);
  const [notes, setNotes] = useState("");

  // Step 4: Payment & Submission
  const [paymentMethod, setPaymentMethod] = useState<"razorpay" | "cash">("razorpay");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  // Step 5: Live Radar & Tracking Result
  const [bookingResult, setBookingResult] = useState<any>(null);
  const [trackingData, setTrackingData] = useState<any>(null);
  const [patientOtp, setPatientOtp] = useState<string | null>(null);

  // Load services catalog + family members on mount
  useEffect(() => {
    const token = typeof window !== "undefined" ? localStorage.getItem("token") : null;
    fetch(`${API_BASE}/api/nurse/services`)
      .then((r) => r.json())
      .then((data) => {
        if (data?.success && Array.isArray(data.services) && data.services.length > 0) {
          setServices(data.services);
        }
      })
      .catch(() => {});

    if (token) {
      fetch(`${API_BASE}/api/family-members`, {
        headers: { Authorization: `Bearer ${token}` },
      })
        .then((r) => (r.ok ? r.json() : null))
        .then((data) => {
          const list: FamilyMember[] = Array.isArray(data)
            ? data
            : Array.isArray(data?.members)
            ? data.members
            : [];
          setFamilyMembers(list);
          if (list.length > 0) {
            const selfMember = list.find((m) => m.is_self) || list[0];
            setSelectedMemberId(selfMember.id);
          }
        })
        .catch(() => {});
    }
  }, []);

  const fetchCoverage = useCallback(
    async (lat: number, lng: number, dateStr: string, city?: string, serviceId?: string) => {
      setCoverageLoading(true);
      try {
        const params = new URLSearchParams({
          lat: String(lat),
          lng: String(lng),
          target_date: dateStr,
        });
        if (city) params.set("city", city);
        if (serviceId) params.set("service_id", serviceId);
        const res = await fetch(`${API_BASE}/api/nurse/coverage?${params.toString()}`);
        if (res.ok) {
          const data: CoverageResponse = await res.json();
          setCoverage(data);
          // Auto-select appropriate mode/slot
          if (dateStr === todayStr && data.immediate_free_count > 0) {
            setBookingMode("now_urgent");
          } else {
            const firstAvail = (data.slots || []).find((s) => s.is_available);
            if (firstAvail) {
              setBookingMode("slot");
              setSelectedSlot((prev) =>
                data.slots.some((s) => s.time === prev && s.is_available) ? prev : firstAvail.time
              );
            } else {
              setBookingMode("slot");
              setSelectedSlot("");
            }
          }
        }
      } catch {
        // Ignore transient network errors
      } finally {
        setCoverageLoading(false);
      }
    },
    [todayStr]
  );

  // Re-fetch coverage whenever location, targetDate, or selectedService changes
  useEffect(() => {
    if (location) {
      fetchCoverage(location.lat, location.lng, targetDate, location.city, selectedService?.id);
    }
  }, [location, targetDate, selectedService?.id, fetchCoverage]);

  // Poll live radar / tracking once bookingResult is populated in Step 5
  useEffect(() => {
    if (step !== 5 || !bookingResult?.dispatch_id) return;
    let cancelled = false;

    const poll = async () => {
      const token = localStorage.getItem("token");
      if (!token) return;
      try {
        const [trackRes, otpRes] = await Promise.all([
          fetch(`${API_BASE}/api/dispatch/track/${bookingResult.dispatch_id}`, {
            headers: { Authorization: `Bearer ${token}` },
          }),
          fetch(`${API_BASE}/api/dispatch/${bookingResult.dispatch_id}/patient-otp`, {
            headers: { Authorization: `Bearer ${token}` },
          }),
        ]);
        if (!cancelled && trackRes.ok) {
          const tData = await trackRes.json();
          setTrackingData(tData);
        }
        if (!cancelled && otpRes.ok) {
          const oData = await otpRes.json();
          if (oData?.otp_code) setPatientOtp(oData.otp_code);
        }
      } catch {
        // Ignore poll failure
      }
    };

    poll();
    const timer = setInterval(poll, 4000);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [step, bookingResult?.dispatch_id]);

  const categories = useMemo(() => {
    const set = new Set<string>(["All"]);
    services.forEach((s) => set.add(s.category || "General Nursing"));
    return Array.from(set);
  }, [services]);

  const filteredServices = useMemo(() => {
    if (activeCategory === "All") return services;
    return services.filter((s) => s.category === activeCategory);
  }, [services, activeCategory]);

  const totalDays = seriesFrequency === "single" ? 1 : Math.max(2, Math.min(30, seriesDays));
  const unitPrice = selectedService?.price || 449;
  const totalAmount = unitPrice * totalDays;

  const activeSlotObj = useMemo(
    () => (coverage?.slots || []).find((s) => s.time === selectedSlot) || null,
    [coverage, selectedSlot]
  );

  const computedDispatchMode = useMemo(() => {
    if (targetDate === todayStr && bookingMode === "now_urgent") return "urgent_radar";
    if (activeSlotObj?.dispatch_mode === "urgent_radar") return "urgent_radar";
    return "advance_assign";
  }, [targetDate, todayStr, bookingMode, activeSlotObj]);

  const canProceedSchedule = useMemo(() => {
    if (!location) return false;
    if (coverage && coverage.coverage_status === "no_coverage") return false;
    if (targetDate === todayStr && bookingMode === "now_urgent") return true;
    if (selectedSlot) return true;
    return false;
  }, [location, coverage, targetDate, todayStr, bookingMode, selectedSlot]);

  const handleConfirmAndBook = async () => {
    if (!selectedService || !location) return;
    const token = typeof window !== "undefined" ? localStorage.getItem("token") : null;
    if (!token) {
      router.push("/auth/login");
      return;
    }

    setSubmitting(true);
    setError("");

    try {
      const payload = {
        service_id: selectedService.id,
        family_member_id: selectedMemberId || undefined,
        patient_lat: location.lat,
        patient_lng: location.lng,
        patient_address: address || location.address,
        patient_address_details: addressDetails,
        city: location.city || "",
        booking_date: targetDate,
        slot_time: bookingMode === "now_urgent" && targetDate === todayStr ? "NOW" : selectedSlot,
        urgency: computedDispatchMode === "urgent_radar" ? "urgent" : "scheduled",
        repeat_days: totalDays,
        repeat_frequency: seriesFrequency === "alternate_days" ? "alternate_days" : "daily",
        payment_method: paymentMethod === "cash" ? "cash_on_visit" : "online",
        notes,
      };

      const res = await fetch(`${API_BASE}/api/nurse/bookings`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) {
        setError(data?.detail || "Could not create nursing visit booking.");
        setSubmitting(false);
        return;
      }

      if (data.requires_payment && paymentMethod === "razorpay") {
        // Step 4b: Open Razorpay Order & Checkout
        const orderRes = await fetch(`${API_BASE}/api/payments/create-order`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Authorization: `Bearer ${token}`,
          },
          body: JSON.stringify({
            booking_id: data.booking_id,
            amount: data.total_amount || totalAmount,
            description: `CallMedex Home Nursing: ${selectedService.service_name} (${totalDays} day${totalDays > 1 ? "s" : ""})`,
          }),
        });
        const orderJson = await orderRes.json();
        if (!orderRes.ok || !orderJson?.order) {
          setError(
            orderJson?.detail ||
              "Online payment gateway is currently unavailable. Please choose 'Pay After Visit (Cash / UPI)' to proceed immediately."
          );
          setSubmitting(false);
          return;
        }

        const order = orderJson.order;
        const scriptOk = await loadRazorpayScript();
        if (!scriptOk || !(window as any).Razorpay) {
          setError(
            "Unable to load Razorpay Checkout in your browser. You can select 'Pay After Visit' instead."
          );
          setSubmitting(false);
          return;
        }

        await new Promise<void>((resolve, reject) => {
          const rzp = new (window as any).Razorpay({
            key: order.key_id,
            amount: order.amount_paise,
            currency: order.currency || "INR",
            name: "CallMedex Healthcare",
            description: `${selectedService.service_name} (${totalDays} visit${totalDays > 1 ? "s" : ""})`,
            order_id: order.razorpay_order_id,
            handler: async (response: any) => {
              try {
                const verifyRes = await fetch(`${API_BASE}/api/payments/verify`, {
                  method: "POST",
                  headers: {
                    "Content-Type": "application/json",
                    Authorization: `Bearer ${token}`,
                  },
                  body: JSON.stringify({
                    razorpay_order_id: response.razorpay_order_id,
                    razorpay_payment_id: response.razorpay_payment_id,
                    razorpay_signature: response.razorpay_signature,
                  }),
                });
                const verifyData = await verifyRes.json();
                if (verifyRes.ok && verifyData?.data?.verified) {
                  // Re-fetch dispatches for the newly activated booking
                  try {
                    const fbRes = await fetch(
                      `${API_BASE}/api/dispatch/for-booking/${data.booking_id}`,
                      { headers: { Authorization: `Bearer ${token}` } }
                    );
                    if (fbRes.ok) {
                      const fbData = await fbRes.json();
                      if (fbData?.dispatch_id) {
                        data.dispatch_id = fbData.dispatch_id;
                        data.dispatch_mode = fbData.assignment_mode === "advance" ? "advance_assign" : "urgent_radar";
                      }
                    }
                  } catch {
                    // Fallback cleanly to Patient Dashboard
                  }
                  if (data.dispatch_id) localStorage.setItem("activeDispatchId", data.dispatch_id);
                  if (data.booking_id) localStorage.setItem("activeBookingId", data.booking_id);
                  setBookingResult(data);
                  setStep(5);
                  resolve();
                } else {
                  reject(new Error(verifyData?.detail || "Payment verification failed."));
                }
              } catch (err: any) {
                reject(err);
              }
            },
            modal: {
              ondismiss: () => reject(new Error("Payment cancelled before completion.")),
            },
            theme: { color: "#0F4C5C" },
          });
          rzp.open();
        });
      } else {
        if (data.dispatch_id) localStorage.setItem("activeDispatchId", data.dispatch_id);
        if (data.booking_id) localStorage.setItem("activeBookingId", data.booking_id);
        setBookingResult(data);
        setStep(5);
      }
    } catch (err: any) {
      setError(err?.message || "Failed to submit nursing booking.");
    } finally {
      setSubmitting(false);
    }
  };

  const dateTabs = useMemo(
    () => [0, 1, 2, 3, 4].map((offset) => getISTDateString(offset)),
    []
  );

  return (
    <div style={{ minHeight: "100vh", background: "#f8fafc", paddingBottom: "4rem" }}>
      <div style={{ maxWidth: 960, margin: "0 auto", padding: "1.5rem 1rem" }}>
        {/* Header */}
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            flexWrap: "wrap",
            gap: "1rem",
            marginBottom: "1.5rem",
          }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: "0.75rem" }}>
            <button
              type="button"
              onClick={() => (step > 1 && step < 5 ? setStep(step - 1) : router.push("/booking"))}
              style={{
                display: "inline-flex",
                alignItems: "center",
                gap: 6,
                padding: "0.5rem 0.85rem",
                borderRadius: 10,
                border: "1px solid #cbd5e1",
                background: "#fff",
                color: "#334155",
                fontWeight: 600,
                cursor: "pointer",
              }}
            >
              <ArrowLeft size={16} /> Back
            </button>
            <div>
              <h1
                style={{
                  margin: 0,
                  fontSize: "1.5rem",
                  fontWeight: 800,
                  color: "#0f172a",
                  display: "flex",
                  alignItems: "center",
                  gap: 8,
                }}
              >
                <HeartPulse size={24} color="#059669" /> Home Nursing Care
              </h1>
              <p style={{ margin: "2px 0 0", fontSize: "0.875rem", color: "#64748b" }}>
                Urgent 1-hour doorstep nurse radar & scheduled / multi-day home care
              </p>
            </div>
          </div>

          {/* Stepper indicator */}
          <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
            {[
              { n: 1, label: "Service" },
              { n: 2, label: "Location" },
              { n: 3, label: "Schedule" },
              { n: 4, label: "Payment" },
              { n: 5, label: "Radar" },
            ].map((s) => (
              <div
                key={s.n}
                style={{
                  padding: "4px 10px",
                  borderRadius: 999,
                  fontSize: "0.75rem",
                  fontWeight: 700,
                  background:
                    step === s.n ? "#0f4c5c" : step > s.n ? "#dcfce7" : "#e2e8f0",
                  color: step === s.n ? "#fff" : step > s.n ? "#166534" : "#64748b",
                }}
              >
                {s.n}. {s.label}
              </div>
            ))}
          </div>
        </div>

        {error && (
          <div
            style={{
              background: "#fef2f2",
              border: "1px solid #fca5a5",
              color: "#991b1b",
              padding: "0.85rem 1rem",
              borderRadius: 12,
              marginBottom: "1.25rem",
              display: "flex",
              alignItems: "center",
              gap: 10,
              fontSize: "0.875rem",
              fontWeight: 600,
            }}
          >
            <AlertTriangle size={18} />
            <span>{error}</span>
          </div>
        )}

        {/* STEP 1: SELECT NURSING SERVICE */}
        {step === 1 && (
          <div
            style={{
              background: "#fff",
              borderRadius: 16,
              border: "1px solid #e2e8f0",
              padding: "1.5rem",
              boxShadow: "0 2px 12px rgba(15, 23, 42, 0.04)",
            }}
          >
            <div
              style={{
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
                flexWrap: "wrap",
                gap: 12,
                marginBottom: "1rem",
              }}
            >
              <div>
                <h2 style={{ margin: 0, fontSize: "1.15rem", fontWeight: 700, color: "#0f172a" }}>
                  1. Choose Nursing Procedure or Care Plan
                </h2>
                <p style={{ margin: "2px 0 0", fontSize: "0.82rem", color: "#64748b" }}>
                  CallMedex transparent benchmark tariffs · Verified RN / ANM / GNM nurses
                </p>
              </div>
              <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                {categories.map((cat) => (
                  <button
                    key={cat}
                    type="button"
                    onClick={() => setActiveCategory(cat)}
                    style={{
                      padding: "6px 12px",
                      borderRadius: 999,
                      border: activeCategory === cat ? "1px solid #0f4c5c" : "1px solid #e2e8f0",
                      background: activeCategory === cat ? "#0f4c5c" : "#f8fafc",
                      color: activeCategory === cat ? "#fff" : "#475569",
                      fontSize: "0.78rem",
                      fontWeight: 600,
                      cursor: "pointer",
                    }}
                  >
                    {cat}
                  </button>
                ))}
              </div>
            </div>

            <div
              style={{
                display: "grid",
                gridTemplateColumns: "repeat(auto-fill, minmax(260px, 1fr))",
                gap: "0.85rem",
              }}
            >
              {filteredServices.map((svc) => {
                const isSelected = selectedService?.id === svc.id;
                return (
                  <button
                    key={svc.id}
                    type="button"
                    onClick={() => {
                      setSelectedService(svc);
                      setStep(2);
                    }}
                    style={{
                      textAlign: "left",
                      padding: "1rem",
                      borderRadius: 12,
                      border: isSelected ? "2px solid #059669" : "1px solid #e2e8f0",
                      background: isSelected ? "#f0fdf4" : "#fff",
                      cursor: "pointer",
                      display: "flex",
                      flexDirection: "column",
                      justifyContent: "space-between",
                      gap: 8,
                    }}
                  >
                    <div>
                      <div
                        style={{
                          display: "flex",
                          justifyContent: "space-between",
                          alignItems: "flex-start",
                          gap: 8,
                        }}
                      >
                        <span
                          style={{
                            fontSize: "0.7rem",
                            fontWeight: 700,
                            textTransform: "uppercase",
                            color: "#0f4c5c",
                            background: "#e0f2fe",
                            padding: "2px 8px",
                            borderRadius: 999,
                          }}
                        >
                          {svc.category}
                        </span>
                        <span style={{ fontWeight: 800, fontSize: "1rem", color: "#059669" }}>
                          ₹{svc.price}
                        </span>
                      </div>
                      <h3 style={{ margin: "8px 0 4px", fontSize: "0.95rem", fontWeight: 700, color: "#0f172a" }}>
                        {svc.service_name}
                      </h3>
                      <p style={{ margin: 0, fontSize: "0.78rem", color: "#64748b", lineHeight: 1.4 }}>
                        {svc.description}
                      </p>
                    </div>

                    <div
                      style={{
                        display: "flex",
                        justifyContent: "space-between",
                        alignItems: "center",
                        paddingTop: 8,
                        borderTop: "1px solid #f1f5f9",
                        fontSize: "0.72rem",
                        color: "#475569",
                        fontWeight: 600,
                      }}
                    >
                      <span style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                        <Clock size={12} /> {svc.duration}
                      </span>
                      {svc.supports_daily_repeat && (
                        <span style={{ color: "#0284c7", display: "inline-flex", alignItems: "center", gap: 4 }}>
                          <Repeat size={12} /> Daily Series Available
                        </span>
                      )}
                    </div>
                  </button>
                );
              })}
            </div>
          </div>
        )}

        {/* STEP 2: PATIENT & LOCATION + LIVE COVERAGE CHECK */}
        {step === 2 && selectedService && (
          <div
            style={{
              background: "#fff",
              borderRadius: 16,
              border: "1px solid #e2e8f0",
              padding: "1.5rem",
              display: "flex",
              flexDirection: "column",
              gap: "1.25rem",
            }}
          >
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8 }}>
              <div>
                <h2 style={{ margin: 0, fontSize: "1.15rem", fontWeight: 700, color: "#0f172a" }}>
                  2. Patient & Home Visit Location
                </h2>
                <p style={{ margin: "2px 0 0", fontSize: "0.82rem", color: "#64748b" }}>
                  Selected: <strong>{selectedService.service_name}</strong> (₹{selectedService.price}/visit)
                </p>
              </div>
              <button
                type="button"
                onClick={() => setStep(1)}
                style={{
                  background: "none",
                  border: "none",
                  color: "#0284c7",
                  fontWeight: 600,
                  fontSize: "0.82rem",
                  cursor: "pointer",
                }}
              >
                Change Service
              </button>
            </div>

            {familyMembers.length > 0 && (
              <div>
                <label style={{ display: "block", fontSize: "0.82rem", fontWeight: 700, color: "#334155", marginBottom: 6 }}>
                  <Users size={14} style={{ verticalAlign: "text-bottom", marginRight: 6 }} />
                  Who is this nursing visit for?
                </label>
                <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                  {familyMembers.map((fm) => (
                    <button
                      key={fm.id}
                      type="button"
                      onClick={() => setSelectedMemberId(fm.id)}
                      style={{
                        padding: "0.5rem 0.9rem",
                        borderRadius: 10,
                        border: selectedMemberId === fm.id ? "2px solid #0f4c5c" : "1px solid #cbd5e1",
                        background: selectedMemberId === fm.id ? "#f0f9ff" : "#fff",
                        color: "#0f172a",
                        fontSize: "0.82rem",
                        fontWeight: 600,
                        cursor: "pointer",
                      }}
                    >
                      {fm.full_name} {fm.is_self ? "(Self)" : fm.relationship ? `(${fm.relationship})` : ""}
                    </button>
                  ))}
                </div>
              </div>
            )}

            <div>
              <LocationPicker
                label="Pin Home Visit Address"
                required
                initialAddress={address}
                onLocationSelect={(loc) => {
                  setLocation(loc);
                  setAddress(loc.address);
                }}
              />
            </div>

            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))", gap: 10 }}>
              <input
                type="text"
                placeholder="House / Flat / Door No."
                value={addressDetails.house}
                onChange={(e) => setAddressDetails({ ...addressDetails, house: e.target.value })}
                style={{ padding: "0.65rem 0.85rem", borderRadius: 10, border: "1px solid #cbd5e1", fontSize: "0.875rem" }}
              />
              <input
                type="text"
                placeholder="Floor / Wing"
                value={addressDetails.floor}
                onChange={(e) => setAddressDetails({ ...addressDetails, floor: e.target.value })}
                style={{ padding: "0.65rem 0.85rem", borderRadius: 10, border: "1px solid #cbd5e1", fontSize: "0.875rem" }}
              />
              <input
                type="text"
                placeholder="Nearby Landmark"
                value={addressDetails.landmark}
                onChange={(e) => setAddressDetails({ ...addressDetails, landmark: e.target.value })}
                style={{ padding: "0.65rem 0.85rem", borderRadius: 10, border: "1px solid #cbd5e1", fontSize: "0.875rem" }}
              />
            </div>

            {/* Live Coverage & Nearby Nurse Radar Preview */}
            {location && (
              <div
                style={{
                  borderRadius: 12,
                  padding: "1rem",
                  border:
                    coverage?.coverage_status === "no_coverage"
                      ? "1.5px solid #f87171"
                      : "1.5px solid #34d399",
                  background:
                    coverage?.coverage_status === "no_coverage" ? "#fef2f2" : "#f0fdf4",
                }}
              >
                {coverageLoading ? (
                  <p style={{ margin: 0, fontSize: "0.85rem", color: "#334155", fontWeight: 600 }}>
                    Checking verified nurses registered around {location.city || "your locality"}…
                  </p>
                ) : coverage ? (
                  <>
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8 }}>
                      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                        {coverage.coverage_status === "no_coverage" ? (
                          <AlertTriangle size={18} color="#dc2626" />
                        ) : (
                          <ShieldCheck size={18} color="#059669" />
                        )}
                        <strong
                          style={{
                            fontSize: "0.92rem",
                            color: coverage.coverage_status === "no_coverage" ? "#991b1b" : "#14532d",
                          }}
                        >
                          {coverage.message}
                        </strong>
                      </div>
                      {coverage.registered_nearby_count > 0 && (
                        <span
                          style={{
                            fontSize: "0.75rem",
                            fontWeight: 700,
                            background: "#dcfce7",
                            color: "#166534",
                            padding: "3px 10px",
                            borderRadius: 999,
                          }}
                        >
                          {coverage.full_time_count} Full-Time · {coverage.part_time_count} Part-Time
                        </span>
                      )}
                    </div>

                    {coverage.nearby_nurses.length > 0 && (
                      <div
                        style={{
                          display: "grid",
                          gridTemplateColumns: "repeat(auto-fill, minmax(210px, 1fr))",
                          gap: 8,
                          marginTop: 10,
                        }}
                      >
                        {coverage.nearby_nurses.map((n, idx) => (
                          <div
                            key={`${n.first_name}-${idx}`}
                            style={{
                              background: "#fff",
                              borderRadius: 8,
                              padding: "0.55rem 0.75rem",
                              border: "1px solid #bbf7d0",
                              fontSize: "0.78rem",
                            }}
                          >
                            <div style={{ display: "flex", justifyContent: "space-between", fontWeight: 700, color: "#0f172a" }}>
                              <span>{n.first_name}</span>
                              <span>{n.distance_km !== null ? `${n.distance_km} km` : "Nearby"}</span>
                            </div>
                            <div style={{ color: "#64748b", marginTop: 2, display: "flex", justifyContent: "space-between" }}>
                              <span>{n.nurse_type === "part_time" ? "Part-Time" : "Full-Time"}</span>
                              <span style={{ color: n.is_free_now ? "#059669" : "#b45309", fontWeight: 600 }}>
                                {n.is_free_now ? "Free Now" : n.is_online ? "In Visit" : "Scheduled"}
                              </span>
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </>
                ) : null}
              </div>
            )}

            <div style={{ display: "flex", justifyContent: "flex-end", gap: 10 }}>
              <button
                type="button"
                disabled={!location || !address || coverage?.coverage_status === "no_coverage"}
                onClick={() => setStep(3)}
                style={{
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 8,
                  padding: "0.75rem 1.4rem",
                  borderRadius: 10,
                  border: "none",
                  background:
                    !location || !address || coverage?.coverage_status === "no_coverage"
                      ? "#cbd5e1"
                      : "#0f4c5c",
                  color: "#fff",
                  fontWeight: 700,
                  cursor:
                    !location || !address || coverage?.coverage_status === "no_coverage"
                      ? "not-allowed"
                      : "pointer",
                }}
              >
                Choose Slot & Urgency <ArrowRight size={16} />
              </button>
            </div>
          </div>
        )}

        {/* STEP 3: SCHEDULE, AUTO-URGENCY & MULTI-DAY DAILY SERIES */}
        {step === 3 && selectedService && (
          <div
            style={{
              background: "#fff",
              borderRadius: 16,
              border: "1px solid #e2e8f0",
              padding: "1.5rem",
              display: "flex",
              flexDirection: "column",
              gap: "1.25rem",
            }}
          >
            <div>
              <h2 style={{ margin: 0, fontSize: "1.15rem", fontWeight: 700, color: "#0f172a" }}>
                3. Select Visit Time, Urgency & Repeat Schedule
              </h2>
              <p style={{ margin: "2px 0 0", fontSize: "0.82rem", color: "#64748b" }}>
                CallMedex automatically switches between <strong>Urgent Radar (&lt;1 hr)</strong> and{" "}
                <strong>Full-Time / Part-Time Smart Assignment</strong>.
              </p>
            </div>

            {/* Date selector */}
            <div>
              <label style={{ display: "block", fontSize: "0.82rem", fontWeight: 700, color: "#334155", marginBottom: 8 }}>
                <Calendar size={14} style={{ verticalAlign: "text-bottom", marginRight: 6 }} />
                Start Date
              </label>
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
                {dateTabs.map((d) => (
                  <button
                    key={d}
                    type="button"
                    onClick={() => {
                      setTargetDate(d);
                      if (d !== todayStr) setBookingMode("slot");
                    }}
                    style={{
                      padding: "0.55rem 0.9rem",
                      borderRadius: 10,
                      border: targetDate === d ? "2px solid #0f4c5c" : "1px solid #cbd5e1",
                      background: targetDate === d ? "#0f4c5c" : "#fff",
                      color: targetDate === d ? "#fff" : "#334155",
                      fontSize: "0.82rem",
                      fontWeight: 700,
                      cursor: "pointer",
                    }}
                  >
                    {formatShortDateLabel(d)}
                  </button>
                ))}
                <input
                  type="date"
                  min={todayStr}
                  value={targetDate}
                  onChange={(e) => {
                    if (e.target.value) {
                      setTargetDate(e.target.value);
                      if (e.target.value !== todayStr) setBookingMode("slot");
                    }
                  }}
                  style={{
                    padding: "0.5rem 0.75rem",
                    borderRadius: 10,
                    border: "1px solid #cbd5e1",
                    fontSize: "0.82rem",
                  }}
                />
              </div>
            </div>

            {/* Urgent Radar within 1 hour (Only when Today) */}
            {targetDate === todayStr && (
              <div
                onClick={() => setBookingMode("now_urgent")}
                role="button"
                tabIndex={0}
                onKeyDown={(e) => e.key === "Enter" && setBookingMode("now_urgent")}
                style={{
                  padding: "1rem",
                  borderRadius: 12,
                  border: bookingMode === "now_urgent" ? "2px solid #dc2626" : "1px solid #cbd5e1",
                  background: bookingMode === "now_urgent" ? "#fef2f2" : "#fff",
                  cursor: "pointer",
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                  flexWrap: "wrap",
                  gap: 10,
                }}
              >
                <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                  <Zap size={20} color="#dc2626" />
                  <div>
                    <div style={{ fontWeight: 800, fontSize: "0.95rem", color: "#991b1b" }}>
                      Within 1 Hour — Instant Nurse Radar Dispatch
                    </div>
                    <div style={{ fontSize: "0.78rem", color: "#7f1d1d" }}>
                      Pings ALL free verified nurses in your locality simultaneously · First to accept arrives immediately
                    </div>
                  </div>
                </div>
                <span
                  style={{
                    fontSize: "0.72rem",
                    fontWeight: 800,
                    padding: "4px 10px",
                    borderRadius: 999,
                    background: "#fee2e2",
                    color: "#991b1b",
                  }}
                >
                  {coverage?.immediate_free_count || 0} FREE NEARBY
                </span>
              </div>
            )}

            {/* Scheduled Hourly Slots Grid */}
            <div>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8 }}>
                <label style={{ fontSize: "0.82rem", fontWeight: 700, color: "#334155" }}>
                  <Clock size={14} style={{ verticalAlign: "text-bottom", marginRight: 6 }} />
                  {targetDate === todayStr
                    ? "Or Pick a Specific Time Slot Today"
                    : `Available Time Slots for ${formatShortDateLabel(targetDate)}`}
                </label>
                {coverageLoading && (
                  <span style={{ fontSize: "0.75rem", color: "#64748b" }}>Refreshing slots…</span>
                )}
              </div>

              {!coverage || coverage.slots.length === 0 ? (
                <div style={{ padding: "1rem", borderRadius: 10, background: "#f8fafc", color: "#64748b", fontSize: "0.85rem" }}>
                  No remaining slots available for this date. Try Tomorrow or another date.
                </div>
              ) : (
                <div
                  style={{
                    display: "grid",
                    gridTemplateColumns: "repeat(auto-fill, minmax(145px, 1fr))",
                    gap: 8,
                  }}
                >
                  {coverage.slots.map((slot) => {
                    const active = bookingMode === "slot" && selectedSlot === slot.time;
                    const disabled = !slot.is_available;
                    return (
                      <button
                        key={slot.time}
                        type="button"
                        disabled={disabled}
                        onClick={() => {
                          setBookingMode("slot");
                          setSelectedSlot(slot.time);
                        }}
                        style={{
                          padding: "0.65rem 0.6rem",
                          borderRadius: 10,
                          border: active
                            ? "2px solid #059669"
                            : disabled
                            ? "1px solid #e2e8f0"
                            : "1px solid #cbd5e1",
                          background: active ? "#ecfdf5" : disabled ? "#f8fafc" : "#fff",
                          color: disabled ? "#94a3b8" : "#0f172a",
                          cursor: disabled ? "not-allowed" : "pointer",
                          textAlign: "left",
                        }}
                      >
                        <div style={{ fontWeight: 800, fontSize: "0.88rem" }}>{slot.display}</div>
                        <div style={{ fontSize: "0.68rem", marginTop: 3, fontWeight: 600 }}>
                          {disabled ? (
                            "Fully Booked"
                          ) : slot.dispatch_mode === "urgent_radar" ? (
                            <span style={{ color: "#dc2626" }}>⚡ Urgent Radar ({slot.available_nurses})</span>
                          ) : (
                            <span style={{ color: "#059669" }}>✓ {slot.available_nurses} free</span>
                          )}
                        </div>
                      </button>
                    );
                  })}
                </div>
              )}
            </div>

            {/* Recurring / Daily Visit Feasibility */}
            {selectedService.supports_daily_repeat && (
              <div
                style={{
                  borderRadius: 12,
                  border: "1px solid #cbd5e1",
                  padding: "1rem",
                  background: "#f8fafc",
                }}
              >
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8, marginBottom: 8 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 6, fontWeight: 700, fontSize: "0.88rem", color: "#0f172a" }}>
                    <Repeat size={16} color="#0284c7" /> Repeat Schedule (e.g., Daily Dressing / Injections)
                  </div>
                  <div style={{ display: "flex", gap: 6 }}>
                    {[
                      { id: "single", label: "Single Visit" },
                      { id: "daily", label: "Daily Series" },
                      { id: "alternate_days", label: "Alternate Days" },
                    ].map((opt) => (
                      <button
                        key={opt.id}
                        type="button"
                        onClick={() => setSeriesFrequency(opt.id as any)}
                        style={{
                          padding: "5px 10px",
                          borderRadius: 8,
                          border: seriesFrequency === opt.id ? "1.5px solid #0284c7" : "1px solid #cbd5e1",
                          background: seriesFrequency === opt.id ? "#e0f2fe" : "#fff",
                          color: "#0f172a",
                          fontSize: "0.76rem",
                          fontWeight: 700,
                          cursor: "pointer",
                        }}
                      >
                        {opt.label}
                      </button>
                    ))}
                  </div>
                </div>

                {seriesFrequency !== "single" && (
                  <div style={{ display: "flex", alignItems: "center", flexWrap: "wrap", gap: 10, marginTop: 8 }}>
                    <span style={{ fontSize: "0.8rem", fontWeight: 600, color: "#334155" }}>
                      Number of Visits:
                    </span>
                    {[3, 5, 7, 14].map((d) => (
                      <button
                        key={d}
                        type="button"
                        onClick={() => setSeriesDays(d)}
                        style={{
                          padding: "4px 10px",
                          borderRadius: 8,
                          border: seriesDays === d ? "1.5px solid #0f4c5c" : "1px solid #cbd5e1",
                          background: seriesDays === d ? "#0f4c5c" : "#fff",
                          color: seriesDays === d ? "#fff" : "#334155",
                          fontSize: "0.78rem",
                          fontWeight: 700,
                          cursor: "pointer",
                        }}
                      >
                        {d} Days
                      </button>
                    ))}
                    <input
                      type="number"
                      min={2}
                      max={30}
                      value={seriesDays}
                      onChange={(e) => setSeriesDays(Math.max(2, Math.min(30, Number(e.target.value) || 2)))}
                      style={{ width: 65, padding: "4px 8px", borderRadius: 8, border: "1px solid #cbd5e1", fontSize: "0.8rem" }}
                    />
                    <span style={{ fontSize: "0.75rem", color: "#0369a1", fontWeight: 600 }}>
                      Preferentially assigns your same verified nurse for continuity of care.
                    </span>
                  </div>
                )}
              </div>
            )}

            {/* Clinical Instructions / Notes */}
            <div>
              <label style={{ display: "block", fontSize: "0.82rem", fontWeight: 700, color: "#334155", marginBottom: 6 }}>
                Clinical Notes / Prescription Context (Optional)
              </label>
              <textarea
                rows={2}
                placeholder="E.g., Post-C-section suture dressing, bring sterile betadine gauze, patient allergic to penicillin..."
                value={notes}
                onChange={(e) => setNotes(e.target.value)}
                style={{ width: "100%", padding: "0.65rem 0.85rem", borderRadius: 10, border: "1px solid #cbd5e1", fontSize: "0.85rem" }}
              />
            </div>

            {/* Auto Dispatch Strategy Banner */}
            <div
              style={{
                background: computedDispatchMode === "urgent_radar" ? "#fef3c7" : "#ecfdf5",
                border: computedDispatchMode === "urgent_radar" ? "1px solid #fcd34d" : "1px solid #a7f3d0",
                borderRadius: 10,
                padding: "0.75rem 1rem",
                fontSize: "0.8rem",
                color: "#1e293b",
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
                flexWrap: "wrap",
                gap: 8,
              }}
            >
              <span>
                {computedDispatchMode === "urgent_radar" ? (
                  <>
                    <strong>⚡ Auto-Selected Urgent Radar:</strong> Notifies every free nurse nearby right away.
                  </>
                ) : (
                  <>
                    <strong>📅 Smart Pre-Assignment:</strong> Assigns nearest verified Full-Time nurse first (with Part-Time & T-90m Radar safety net).
                  </>
                )}
              </span>
              <strong style={{ fontSize: "0.95rem", color: "#0f4c5c" }}>
                Total: ₹{totalAmount} ({totalDays} visit{totalDays > 1 ? "s" : ""})
              </strong>
            </div>

            <div style={{ display: "flex", justifyContent: "space-between", gap: 10 }}>
              <button
                type="button"
                onClick={() => setStep(2)}
                style={{
                  padding: "0.75rem 1.2rem",
                  borderRadius: 10,
                  border: "1px solid #cbd5e1",
                  background: "#fff",
                  color: "#334155",
                  fontWeight: 700,
                  cursor: "pointer",
                }}
              >
                Back
              </button>
              <button
                type="button"
                disabled={!canProceedSchedule}
                onClick={() => setStep(4)}
                style={{
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 8,
                  padding: "0.75rem 1.4rem",
                  borderRadius: 10,
                  border: "none",
                  background: canProceedSchedule ? "#0f4c5c" : "#cbd5e1",
                  color: "#fff",
                  fontWeight: 700,
                  cursor: canProceedSchedule ? "pointer" : "not-allowed",
                }}
              >
                Review & Pay (₹{totalAmount}) <ArrowRight size={16} />
              </button>
            </div>
          </div>
        )}

        {/* STEP 4: CONFIRM & PAY */}
        {step === 4 && selectedService && location && (
          <div
            style={{
              background: "#fff",
              borderRadius: 16,
              border: "1px solid #e2e8f0",
              padding: "1.5rem",
              display: "flex",
              flexDirection: "column",
              gap: "1.25rem",
            }}
          >
            <h2 style={{ margin: 0, fontSize: "1.15rem", fontWeight: 700, color: "#0f172a" }}>
              4. Review Booking & Complete Payment
            </h2>

            <div
              style={{
                background: "#f8fafc",
                borderRadius: 12,
                padding: "1rem 1.25rem",
                border: "1px solid #e2e8f0",
                display: "grid",
                gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))",
                gap: "0.85rem",
                fontSize: "0.85rem",
              }}
            >
              <div>
                <div style={{ color: "#64748b", fontSize: "0.75rem" }}>Service</div>
                <div style={{ fontWeight: 700, color: "#0f172a" }}>{selectedService.service_name}</div>
              </div>
              <div>
                <div style={{ color: "#64748b", fontSize: "0.75rem" }}>Schedule</div>
                <div style={{ fontWeight: 700, color: "#0f172a" }}>
                  {formatShortDateLabel(targetDate)} ·{" "}
                  {bookingMode === "now_urgent" && targetDate === todayStr
                    ? "Within 1 Hour (Urgent Radar)"
                    : activeSlotObj?.display || selectedSlot}
                </div>
              </div>
              <div>
                <div style={{ color: "#64748b", fontSize: "0.75rem" }}>Frequency</div>
                <div style={{ fontWeight: 700, color: "#0f172a" }}>
                  {totalDays === 1
                    ? "Single Visit"
                    : `${totalDays} Visits (${seriesFrequency === "alternate_days" ? "Alternate Days" : "Daily"})`}
                </div>
              </div>
              <div>
                <div style={{ color: "#64748b", fontSize: "0.75rem" }}>Visit Address</div>
                <div style={{ fontWeight: 600, color: "#0f172a" }}>
                  {[addressDetails.house, addressDetails.floor, address, addressDetails.landmark].filter(Boolean).join(", ")}
                </div>
              </div>
            </div>

            {/* Payment Method Choice */}
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(240px, 1fr))", gap: 12 }}>
              <button
                type="button"
                onClick={() => setPaymentMethod("razorpay")}
                style={{
                  textAlign: "left",
                  padding: "1rem",
                  borderRadius: 12,
                  border: paymentMethod === "razorpay" ? "2px solid #0f4c5c" : "1px solid #cbd5e1",
                  background: paymentMethod === "razorpay" ? "#f0f9ff" : "#fff",
                  cursor: "pointer",
                }}
              >
                <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 800, color: "#0f172a" }}>
                  <CreditCard size={18} color="#0284c7" /> Pay Online (Razorpay)
                </div>
                <div style={{ fontSize: "0.78rem", color: "#64748b", marginTop: 4 }}>
                  UPI, Debit/Credit Card, NetBanking · Nurse dispatched immediately after verification
                </div>
              </button>

              <button
                type="button"
                onClick={() => setPaymentMethod("cash")}
                style={{
                  textAlign: "left",
                  padding: "1rem",
                  borderRadius: 12,
                  border: paymentMethod === "cash" ? "2px solid #059669" : "1px solid #cbd5e1",
                  background: paymentMethod === "cash" ? "#ecfdf5" : "#fff",
                  cursor: "pointer",
                }}
              >
                <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 800, color: "#0f172a" }}>
                  <Wallet size={18} color="#059669" /> Pay After Visit (Cash / UPI)
                </div>
                <div style={{ fontSize: "0.78rem", color: "#64748b", marginTop: 4 }}>
                  Dispatches nearby verified nurse right now · Settle directly upon care completion
                </div>
              </button>
            </div>

            <div
              style={{
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
                borderTop: "1px solid #e2e8f0",
                paddingTop: "1rem",
              }}
            >
              <div>
                <div style={{ fontSize: "0.78rem", color: "#64748b" }}>Payable Total</div>
                <div style={{ fontSize: "1.4rem", fontWeight: 800, color: "#0f4c5c" }}>₹{totalAmount}</div>
              </div>
              <button
                type="button"
                disabled={submitting}
                onClick={handleConfirmAndBook}
                style={{
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 8,
                  padding: "0.85rem 1.6rem",
                  borderRadius: 12,
                  border: "none",
                  background: submitting ? "#94a3b8" : "#059669",
                  color: "#fff",
                  fontSize: "0.95rem",
                  fontWeight: 800,
                  cursor: submitting ? "not-allowed" : "pointer",
                }}
              >
                <Bell size={18} />
                {submitting
                  ? "Confirming & Dispatching…"
                  : paymentMethod === "razorpay"
                  ? `Pay ₹${totalAmount} & Dispatch Nurse`
                  : "Confirm & Dispatch Nurse"}
              </button>
            </div>
          </div>
        )}

        {/* STEP 5: LIVE RADAR & NURSE ASSIGNMENT */}
        {step === 5 && bookingResult && (
          <div
            style={{
              background: "#fff",
              borderRadius: 16,
              border: "1px solid #e2e8f0",
              padding: "1.5rem",
              display: "flex",
              flexDirection: "column",
              gap: "1rem",
            }}
          >
            <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
              <CheckCircle2 size={28} color="#059669" />
              <div>
                <h2 style={{ margin: 0, fontSize: "1.2rem", fontWeight: 800, color: "#0f172a" }}>
                  {bookingResult.dispatch_mode === "urgent_radar"
                    ? "Urgent Nurse Radar Live!"
                    : "Home Nursing Visit Scheduled!"}
                </h2>
                <p style={{ margin: "2px 0 0", fontSize: "0.85rem", color: "#475569" }}>
                  {bookingResult.message}
                </p>
              </div>
            </div>

            {bookingResult.dispatch_id && (
              <PhlebotomistRadar
                providerType="nurse"
                status={
                  trackingData?.status ||
                  (bookingResult.assigned_nurse_name ? "provider_notified" : "searching")
                }
                phleboName={trackingData?.provider?.name || bookingResult.assigned_nurse_name}
                etaMinutes={trackingData?.provider?.eta_minutes}
                distanceKm={trackingData?.provider?.distance_km}
                speedKmh={trackingData?.provider?.speed_kmh}
                candidates={
                  Array.isArray(trackingData?.searching_candidates)
                    ? trackingData.searching_candidates
                    : Array.isArray(bookingResult.all_candidates)
                    ? bookingResult.all_candidates
                    : coverage?.nearby_nurses || []
                }
                locationSource={trackingData?.provider?.location_source}
                otpPin={patientOtp ?? undefined}
                scheduled={
                  bookingResult.dispatch_mode === "advance_assign"
                    ? {
                        date: trackingData?.scheduled_for || targetDate,
                        time: trackingData?.slot_time || selectedSlot,
                      }
                    : undefined
                }
              />
            )}

            {bookingResult.days_count > 1 && Array.isArray(bookingResult.dispatches) && (
              <div style={{ background: "#f8fafc", borderRadius: 12, padding: "1rem", border: "1px solid #e2e8f0" }}>
                <div style={{ fontWeight: 700, fontSize: "0.85rem", color: "#0f172a", marginBottom: 8 }}>
                  Multi-Day Nursing Care Series ({bookingResult.days_count} visits)
                </div>
                <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                  {bookingResult.dispatches.map((d: any, idx: number) => (
                    <div
                      key={d.booking_id || idx}
                      style={{
                        display: "flex",
                        justifyContent: "space-between",
                        fontSize: "0.8rem",
                        padding: "6px 10px",
                        background: "#fff",
                        borderRadius: 8,
                        border: "1px solid #e2e8f0",
                      }}
                    >
                      <span style={{ fontWeight: 700 }}>
                        Day {d.day} · {formatShortDateLabel(d.scheduled_for)} ({d.slot_time})
                      </span>
                      <span style={{ color: d.assigned_nurse_name ? "#059669" : "#b45309", fontWeight: 600 }}>
                        {d.assigned_nurse_name
                          ? `Assigned: ${d.assigned_nurse_name}`
                          : "Searching / Radar"}
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            )}

            <div style={{ display: "flex", gap: 10, justifyContent: "flex-end", flexWrap: "wrap" }}>
              <button
                type="button"
                onClick={() => {
                  setStep(1);
                  setBookingResult(null);
                  setTrackingData(null);
                  setPatientOtp(null);
                }}
                style={{
                  padding: "0.7rem 1.2rem",
                  borderRadius: 10,
                  border: "1px solid #cbd5e1",
                  background: "#fff",
                  color: "#334155",
                  fontWeight: 700,
                  cursor: "pointer",
                }}
              >
                Book Another Visit
              </button>
              <button
                type="button"
                onClick={() => router.push("/dashboard/patient")}
                style={{
                  padding: "0.7rem 1.4rem",
                  borderRadius: 10,
                  border: "none",
                  background: "#0f4c5c",
                  color: "#fff",
                  fontWeight: 700,
                  cursor: "pointer",
                }}
              >
                Go to Patient Dashboard →
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
