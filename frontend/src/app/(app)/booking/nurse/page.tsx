"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import LocationPicker from "../../../../components/LocationPicker";
import { PhlebotomistRadar } from "../../dashboard/components/PhlebotomistRadar";
import {
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  Bell,
  Calendar,
  CheckCircle2,
  Clock,
  CreditCard,
  HeartPulse,
  Repeat,
  ShieldCheck,
  Users,
  Wallet,
  Zap,
} from "lucide-react";

import { gatewayAvailable, settleBookingPayment, type PlatformPaymentConfig } from "@/components/PaymentModeSelector";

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

interface PaymentConfig {
  payments_enabled: boolean;
  testing_bypass_enabled: boolean;
  online_razorpay_enabled: boolean;
  cashfree_enabled?: boolean;
  phonepe_enabled?: boolean;
  cash_on_visit_enabled: boolean;
  show_payment_options: boolean;
  show_price_breakdown: boolean;
  razorpay_configured?: boolean;
  cashfree_configured?: boolean;
  phonepe_configured?: boolean;
  require_upfront_payment?: {
    nurse_visit?: boolean;
  };
}

interface BookingDispatchItem {
  booking_id?: string;
  dispatch_id?: string;
  day?: number;
  scheduled_for: string;
  slot_time?: string;
  assigned_nurse_name?: string | null;
}

interface NurseBookingResult {
  success?: boolean;
  booking_id?: string;
  dispatch_id?: string;
  dispatch_mode?: string;
  assigned_nurse_name?: string | null;
  all_candidates?: number | NearbyNursePreview[];
  days_count: number;
  dispatches?: BookingDispatchItem[];
  message?: string;
}

interface TrackingPayload {
  status?: string;
  scheduled_for?: string | null;
  slot_time?: string | null;
  searching_candidates?: NearbyNursePreview[];
  provider?: {
    name?: string | null;
    eta_minutes?: number | null;
    distance_km?: number | null;
    speed_kmh?: number | null;
    location_source?: string;
    qualification?: string | null;
    years_of_experience?: number | null;
    rating?: number | null;
    rating_count?: number;
    profile_photo_url?: string | null;
  };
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
  const [targetDate, setTargetDate] = useState<string>(todayStr);
  const [bookingMode, setBookingMode] = useState<"now_urgent" | "slot">("now_urgent");
  const [selectedSlot, setSelectedSlot] = useState<string>("");
  const [seriesFrequency, setSeriesFrequency] = useState<"single" | "daily" | "alternate_days">("single");
  const [seriesDays, setSeriesDays] = useState<number>(5);
  const [notes, setNotes] = useState("");

  // Step 4: Payment & Submission
  const [payConfig, setPayConfig] = useState<PaymentConfig>({
    payments_enabled: true,
    testing_bypass_enabled: true,
    online_razorpay_enabled: true,
    cash_on_visit_enabled: true,
    show_payment_options: true,
    show_price_breakdown: true,
  });
  const [paymentMethod, setPaymentMethod] = useState<"razorpay" | "cashfree" | "phonepe" | "cash" | "test_bypass">("razorpay");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");
  // The banner sits at the top of a long page; on phones a failed submit far
  // below looked like nothing happened. Bring each new error into view.
  const errorRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (error) errorRef.current?.scrollIntoView({ behavior: "smooth", block: "center" });
  }, [error]);

  // Step 5: Live Radar & Tracking Result
  const [bookingResult, setBookingResult] = useState<NurseBookingResult | null>(null);
  const [trackingData, setTrackingData] = useState<TrackingPayload | null>(null);
  const [patientOtp, setPatientOtp] = useState<string | null>(null);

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

    fetch(`${API_BASE}/api/payments/config`)
      .then((r) => r.json())
      .then((cfg) => {
        if (cfg?.success) {
          setPayConfig(cfg);
          if (!cfg.payments_enabled || cfg.testing_bypass_enabled) {
            setPaymentMethod(cfg.testing_bypass_enabled && !cfg.razorpay_configured ? "test_bypass" : "razorpay");
          } else if (!cfg.online_razorpay_enabled) {
            const live = (["cashfree", "phonepe"] as const).find((g) => gatewayAvailable(cfg, g));
            if (live) setPaymentMethod(live);
            else if (cfg.cash_on_visit_enabled) setPaymentMethod("cash");
          }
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
        // Ignore transient errors while user picks location
      } finally {
        setCoverageLoading(false);
      }
    },
    [todayStr]
  );

  useEffect(() => {
    if (location) {
      fetchCoverage(location.lat, location.lng, targetDate, location.city, selectedService?.id);
    }
  }, [location, targetDate, selectedService?.id, fetchCoverage]);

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
          setTrackingData(await trackRes.json());
        }
        if (!cancelled && otpRes.ok) {
          const oData = await otpRes.json();
          if (oData?.otp) setPatientOtp(oData.otp);
        }
      } catch {
        // Ignore polling errors
      }
    };

    poll();
    const timer = setInterval(() => {
      if (document.visibilityState !== "hidden") poll();
    }, 4000);
    const onVisible = () => { if (document.visibilityState === "visible") poll(); };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      cancelled = true;
      clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisible);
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
  const unitPrice = selectedService?.price || 350;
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
        payment_method:
          !payConfig.payments_enabled || paymentMethod === "test_bypass"
            ? "test_bypass"
            : paymentMethod === "cash"
            ? "cash_on_visit"
            : "online",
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

      if (data.requires_payment && (paymentMethod === "cashfree" || paymentMethod === "phonepe")) {
        const payRes = await settleBookingPayment({
          bookingId: data.booking_id,
          amount: data.total_amount || totalAmount,
          description: `CallMedex Home Nursing: ${selectedService.service_name} (${totalDays} day${totalDays > 1 ? "s" : ""})`,
          method: paymentMethod,
          payConfig: payConfig as PlatformPaymentConfig,
          token,
        });
        if (!payRes.ok) {
          setError(payRes.error || "Payment was not completed.");
          setSubmitting(false);
          return;
        }
        if (payRes.redirected) return;
        try {
          const fbRes = await fetch(`${API_BASE}/api/dispatch/for-booking/${data.booking_id}`, {
            headers: { Authorization: `Bearer ${token}` },
          });
          if (fbRes.ok) {
            const fbData = await fbRes.json();
            if (fbData?.dispatch_id) {
              data.dispatch_id = fbData.dispatch_id;
              data.dispatch_mode = fbData.assignment_mode === "advance" ? "advance_assign" : "urgent_radar";
            }
          }
        } catch {
          // Dashboard tracker picks it up
        }
        if (data.dispatch_id) localStorage.setItem("activeDispatchId", data.dispatch_id);
        if (data.booking_id) localStorage.setItem("activeBookingId", data.booking_id);
        setBookingResult(data);
        setStep(5);
        return;
      }

      if (data.requires_payment && paymentMethod === "razorpay") {
        // In Testing Mode without live Razorpay keys, cleanly complete via server-verified test bypass
        if (payConfig.testing_bypass_enabled && !payConfig.razorpay_configured) {
          const testRes = await fetch(`${API_BASE}/api/payments/test-confirm`, {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              Authorization: `Bearer ${token}`,
            },
            body: JSON.stringify({ booking_id: data.booking_id }),
          });
          const testData = await testRes.json();
          if (testRes.ok && testData?.data?.verified) {
            try {
              const fbRes = await fetch(`${API_BASE}/api/dispatch/for-booking/${data.booking_id}`, {
                headers: { Authorization: `Bearer ${token}` },
              });
              if (fbRes.ok) {
                const fbData = await fbRes.json();
                if (fbData?.dispatch_id) {
                  data.dispatch_id = fbData.dispatch_id;
                  data.dispatch_mode = fbData.assignment_mode === "advance" ? "advance_assign" : "urgent_radar";
                }
              }
            } catch {
              // Fallback cleanly
            }
            if (data.dispatch_id) localStorage.setItem("activeDispatchId", data.dispatch_id);
            if (data.booking_id) localStorage.setItem("activeBookingId", data.booking_id);
            setBookingResult(data);
            setStep(5);
            return;
          }
          setError(testData?.detail || "Test payment confirmation failed.");
          setSubmitting(false);
          return;
        }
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
        const RazorpayCtor = (window as unknown as { Razorpay?: new (opts: Record<string, unknown>) => { open: () => void } }).Razorpay;
        if (!scriptOk || !RazorpayCtor) {
          setError("Unable to load Razorpay Checkout. You can select 'Pay After Visit' instead.");
          setSubmitting(false);
          return;
        }

        await new Promise<void>((resolve, reject) => {
          const rzp = new RazorpayCtor({
            key: order.key_id,
            amount: order.amount_paise,
            currency: order.currency || "INR",
            name: "CallMedex Healthcare",
            description: `${selectedService.service_name} (${totalDays} visit${totalDays > 1 ? "s" : ""})`,
            order_id: order.razorpay_order_id,
            handler: async (response: { razorpay_order_id: string; razorpay_payment_id: string; razorpay_signature: string }) => {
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
                  try {
                    const fbRes = await fetch(`${API_BASE}/api/dispatch/for-booking/${data.booking_id}`, {
                      headers: { Authorization: `Bearer ${token}` },
                    });
                    if (fbRes.ok) {
                      const fbData = await fbRes.json();
                      if (fbData?.dispatch_id) {
                        data.dispatch_id = fbData.dispatch_id;
                        data.dispatch_mode = fbData.assignment_mode === "advance" ? "advance_assign" : "urgent_radar";
                      }
                    }
                  } catch {
                    // Fallback to Patient Dashboard
                  }
                  if (data.dispatch_id) localStorage.setItem("activeDispatchId", data.dispatch_id);
                  if (data.booking_id) localStorage.setItem("activeBookingId", data.booking_id);
                  setBookingResult(data);
                  setStep(5);
                  resolve();
                } else {
                  reject(new Error(verifyData?.detail || "Payment verification failed."));
                }
              } catch (err) {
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
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Failed to submit nursing booking.";
      setError(msg);
    } finally {
      setSubmitting(false);
    }
  };

  const dateTabs = useMemo(() => [0, 1, 2, 3, 4].map((offset) => getISTDateString(offset)), []);
  const selectedMember = useMemo(
    () => familyMembers.find((m) => m.id === selectedMemberId) || null,
    [familyMembers, selectedMemberId]
  );

  return (
    <div className="cm-nb-page">
      <div className="cm-nb-shell">
        {/* Hero Bar */}
        <div className="cm-nb-hero">
          <div className="cm-nb-hero__left">
            <button
              type="button"
              onClick={() => (step > 1 && step < 5 ? setStep(step - 1) : router.push("/booking"))}
              className="cm-nb-back"
            >
              <ArrowLeft size={15} /> Back
            </button>
            <div>
              <h1 className="cm-nb-hero__title">
                <HeartPulse size={24} /> Home Nursing Care
              </h1>
              <p className="cm-nb-hero__sub">
                Urgent 1-hour doorstep Nurse Radar &amp; verified Full-Time / Part-Time scheduled visits
              </p>
            </div>
          </div>

          <div className="cm-nb-stepper">
            {[
              { n: 1, label: "Service" },
              { n: 2, label: "Location" },
              { n: 3, label: "Schedule" },
              { n: 4, label: "Payment" },
              { n: 5, label: "Radar" },
            ].map((s) => (
              <span
                key={s.n}
                className={
                  step === s.n
                    ? "cm-nb-step-pill cm-nb-step-pill--active"
                    : step > s.n
                    ? "cm-nb-step-pill cm-nb-step-pill--done"
                    : "cm-nb-step-pill"
                }
              >
                {s.n}. {s.label}
              </span>
            ))}
          </div>
        </div>

        {error && (
          <div ref={errorRef} className="cm-nb-alert" role="alert">
            <AlertTriangle size={18} />
            <span>{error}</span>
          </div>
        )}

        <div className="cm-nb-layout">
          <div>
            {/* STEP 1: SELECT NURSING SERVICE */}
            {step === 1 && (
              <section className="cm-nb-card">
                <div className="cm-nb-card__head">
                  <div>
                    <h2 className="cm-nb-card__title">1. Choose Nursing Procedure or Care Plan</h2>
                    <p className="cm-nb-card__sub">
                      Transparent CallMedex benchmark tariffs · Council-verified RN / ANM / GNM nurses
                    </p>
                  </div>
                  <div className="cm-nb-chips">
                    {categories.map((cat) => (
                      <button
                        key={cat}
                        type="button"
                        onClick={() => setActiveCategory(cat)}
                        className={activeCategory === cat ? "cm-nb-chip cm-nb-chip--active" : "cm-nb-chip"}
                      >
                        {cat}
                      </button>
                    ))}
                  </div>
                </div>

                <div className="cm-nb-service-grid">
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
                        className={
                          isSelected
                            ? "cm-nb-service-card cm-nb-service-card--selected"
                            : "cm-nb-service-card"
                        }
                      >
                        <div>
                          <div className="cm-nb-service-card__top">
                            <span className="cm-nb-service-card__cat">{svc.category}</span>
                            <span className="cm-nb-service-card__price">₹{svc.price}</span>
                          </div>
                          <h3 className="cm-nb-service-card__name">{svc.service_name}</h3>
                          <p className="cm-nb-service-card__desc">{svc.description}</p>
                        </div>

                        <div className="cm-nb-service-card__foot">
                          <span>
                            <Clock size={12} /> {svc.duration}
                          </span>
                          {svc.supports_daily_repeat && (
                            <span className="cm-nb-service-card__repeat">
                              <Repeat size={12} /> Daily Series Eligible
                            </span>
                          )}
                        </div>
                      </button>
                    );
                  })}
                </div>
              </section>
            )}

            {/* STEP 2: PATIENT & LOCATION + LIVE COVERAGE CHECK */}
            {step === 2 && selectedService && (
              <section className="cm-nb-card">
                <div className="cm-nb-card__head">
                  <div>
                    <h2 className="cm-nb-card__title">2. Patient &amp; Home Visit Location</h2>
                    <p className="cm-nb-card__sub">
                      Selected: <strong>{selectedService.service_name}</strong> (₹{selectedService.price}/visit)
                    </p>
                  </div>
                  <button
                    type="button"
                    onClick={() => setStep(1)}
                    className="cm-btn cm-btn--ghost cm-btn--sm"
                  >
                    Change Service
                  </button>
                </div>

                {familyMembers.length > 0 && (
                  <div>
                    <label className="cm-profile__form-label">
                      <Users size={14} /> Who is this nursing visit for?
                    </label>
                    <div className="cm-nb-chips">
                      {familyMembers.map((fm) => (
                        <button
                          key={fm.id}
                          type="button"
                          onClick={() => setSelectedMemberId(fm.id)}
                          className={selectedMemberId === fm.id ? "cm-nb-chip cm-nb-chip--active" : "cm-nb-chip"}
                        >
                          {fm.full_name}{" "}
                          {fm.is_self ? "(Self)" : fm.relationship ? `(${fm.relationship})` : ""}
                        </button>
                      ))}
                    </div>
                  </div>
                )}

                <LocationPicker
                  label="Pin Home Visit Address"
                  required
                  initialAddress={address}
                  onLocationSelect={(loc) => {
                    setLocation(loc);
                    setAddress(loc.address);
                  }}
                />

                <div className="cm-nb-input-grid">
                  <input
                    type="text"
                    placeholder="House / Flat / Door No."
                    value={addressDetails.house}
                    onChange={(e) => setAddressDetails({ ...addressDetails, house: e.target.value })}
                    className="cm-input"
                  />
                  <input
                    type="text"
                    placeholder="Floor / Wing"
                    value={addressDetails.floor}
                    onChange={(e) => setAddressDetails({ ...addressDetails, floor: e.target.value })}
                    className="cm-input"
                  />
                  <input
                    type="text"
                    placeholder="Nearby Landmark"
                    value={addressDetails.landmark}
                    onChange={(e) => setAddressDetails({ ...addressDetails, landmark: e.target.value })}
                    className="cm-input"
                  />
                </div>

                {location && (
                  <div
                    className={
                      coverage?.coverage_status === "no_coverage"
                        ? "cm-nb-coverage cm-nb-coverage--empty"
                        : "cm-nb-coverage"
                    }
                  >
                    {coverageLoading ? (
                      <p className="cm-nb-card__sub">
                        Checking verified nurses registered around {location.city || "your locality"}…
                      </p>
                    ) : coverage ? (
                      <>
                        <div className="cm-nb-coverage__head">
                          <strong>{coverage.message}</strong>
                          {coverage.registered_nearby_count > 0 && (
                            <span className="cm-nurse-series-tag">
                              {coverage.full_time_count} Full-Time · {coverage.part_time_count} Part-Time
                            </span>
                          )}
                        </div>

                        {coverage.nearby_nurses.length > 0 && (
                          <div className="cm-nb-coverage__grid">
                            {coverage.nearby_nurses.map((n, idx) => (
                              <div key={`${n.first_name}-${idx}`} className="cm-nb-nurse-mini">
                                <div className="cm-nb-nurse-mini__top">
                                  <span>{n.first_name}</span>
                                  <span>{n.distance_km !== null ? `${n.distance_km} km` : "Nearby"}</span>
                                </div>
                                <div className="cm-nb-nurse-mini__meta">
                                  <span>{n.nurse_type === "part_time" ? "Part-Time" : "Full-Time"}</span>
                                  <span>{n.is_free_now ? "Free Now" : n.is_online ? "In Visit" : "Scheduled"}</span>
                                </div>
                              </div>
                            ))}
                          </div>
                        )}
                      </>
                    ) : null}
                  </div>
                )}

                <div className="cm-nb-actions">
                  <button
                    type="button"
                    onClick={() => setStep(1)}
                    className="cm-btn cm-btn--secondary cm-btn--sm"
                  >
                    Back
                  </button>
                  <button
                    type="button"
                    disabled={!location || !address || coverage?.coverage_status === "no_coverage"}
                    onClick={() => setStep(3)}
                    className="cm-btn cm-btn--primary"
                  >
                    Choose Slot &amp; Urgency <ArrowRight size={16} />
                  </button>
                </div>
              </section>
            )}

            {/* STEP 3: SCHEDULE, AUTO-URGENCY & MULTI-DAY DAILY SERIES */}
            {step === 3 && selectedService && (
              <section className="cm-nb-card">
                <div>
                  <h2 className="cm-nb-card__title">3. Visit Time, Urgency &amp; Repeat Plan</h2>
                  <p className="cm-nb-card__sub">
                    Automatically toggles between <strong>Urgent Radar (&lt;1 hr)</strong> and{" "}
                    <strong>Full-Time / Part-Time Smart Pre-Assignment</strong>.
                  </p>
                </div>

                <div>
                  <label className="cm-profile__form-label">
                    <Calendar size={14} /> Start Date
                  </label>
                  <div className="cm-nb-chips">
                    {dateTabs.map((d) => (
                      <button
                        key={d}
                        type="button"
                        onClick={() => {
                          setTargetDate(d);
                          if (d !== todayStr) setBookingMode("slot");
                        }}
                        className={targetDate === d ? "cm-nb-chip cm-nb-chip--active" : "cm-nb-chip"}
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
                      className="cm-input cm-nb-date-input"
                    />
                  </div>
                </div>

                {targetDate === todayStr && (
                  <div
                    onClick={() => setBookingMode("now_urgent")}
                    role="button"
                    tabIndex={0}
                    onKeyDown={(e) => e.key === "Enter" && setBookingMode("now_urgent")}
                    className={
                      bookingMode === "now_urgent"
                        ? "cm-nb-radar-banner cm-nb-radar-banner--active"
                        : "cm-nb-radar-banner"
                    }
                  >
                    <div>
                      <strong>
                        <Zap size={16} /> Within 1 Hour — Instant Nurse Radar Dispatch
                      </strong>
                      <p className="cm-nb-card__sub">
                        Broadcasts simultaneously to all free local verified nurses · First nurse to accept arrives immediately
                      </p>
                    </div>
                    <span className="cm-nurse-priority-badge cm-nurse-priority-badge--high">
                      {coverage?.immediate_free_count || 0} FREE NEARBY
                    </span>
                  </div>
                )}

                <div>
                  <label className="cm-profile__form-label">
                    <Clock size={14} />{" "}
                    {targetDate === todayStr
                      ? "Or Pick a Specific Time Slot Today"
                      : `Available Time Slots for ${formatShortDateLabel(targetDate)}`}
                  </label>

                  {!coverage || coverage.slots.length === 0 ? (
                    <p className="cm-nb-card__sub">
                      No remaining slots available for this date. Select Tomorrow or another date.
                    </p>
                  ) : (
                    <div className="cm-nb-slot-grid">
                      {coverage.slots.map((slot) => {
                        const active = bookingMode === "slot" && selectedSlot === slot.time;
                        const disabled = !slot.is_available;
                        return (
                          <button
                            key={slot.time}
                            type="button"
                            disabled={disabled}
                            aria-pressed={active}
                            onClick={() => {
                              setBookingMode("slot");
                              setSelectedSlot(slot.time);
                            }}
                            className={active ? "cm-nb-slot cm-nb-slot--active" : "cm-nb-slot"}
                          >
                            <strong>{slot.display}</strong>
                            <div className="cm-nb-card__sub">
                              {disabled
                                ? "Booked"
                                : slot.dispatch_mode === "urgent_radar"
                                ? `Urgent Radar (${slot.available_nurses})`
                                : `${slot.available_nurses} free`}
                            </div>
                          </button>
                        );
                      })}
                    </div>
                  )}
                </div>

                {selectedService.supports_daily_repeat && (
                  <div className="cm-nb-series-box">
                    <div className="cm-nb-card__head">
                      <strong>
                        <Repeat size={15} /> Multi-Day Repeat Schedule (e.g., Daily Dressing)
                      </strong>
                      <div className="cm-nb-chips">
                        {[
                          { id: "single", label: "Single Visit" },
                          { id: "daily", label: "Daily Series" },
                          { id: "alternate_days", label: "Alternate Days" },
                        ].map((opt) => (
                          <button
                            key={opt.id}
                            type="button"
                            onClick={() => setSeriesFrequency(opt.id as "single" | "daily" | "alternate_days")}
                            className={seriesFrequency === opt.id ? "cm-nb-chip cm-nb-chip--active" : "cm-nb-chip"}
                          >
                            {opt.label}
                          </button>
                        ))}
                      </div>
                    </div>

                    {seriesFrequency !== "single" && (
                      <div className="cm-nb-chips cm-nb-series-days">
                        {[3, 5, 7, 14].map((d) => (
                          <button
                            key={d}
                            type="button"
                            onClick={() => setSeriesDays(d)}
                            className={seriesDays === d ? "cm-nb-chip cm-nb-chip--active" : "cm-nb-chip"}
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
                          className="cm-input cm-nb-days-input"
                        />
                      </div>
                    )}
                  </div>
                )}

                <div>
                  <label className="cm-profile__form-label">Clinical Notes / Prescription Context (Optional)</label>
                  <textarea
                    rows={2}
                    placeholder="E.g., Post-surgical suture dressing, bring sterile gauze, medication timing..."
                    value={notes}
                    onChange={(e) => setNotes(e.target.value)}
                    className="cm-input cm-input--area"
                  />
                </div>

                <div className="cm-nb-actions">
                  <button
                    type="button"
                    onClick={() => setStep(2)}
                    className="cm-btn cm-btn--secondary cm-btn--sm"
                  >
                    Back
                  </button>
                  <button
                    type="button"
                    disabled={!canProceedSchedule}
                    onClick={() => setStep(4)}
                    className="cm-btn cm-btn--primary"
                  >
                    Review &amp; Pay (₹{totalAmount}) <ArrowRight size={16} />
                  </button>
                </div>
              </section>
            )}

            {/* STEP 4: CONFIRM & PAY */}
            {step === 4 && selectedService && location && (
              <section className="cm-nb-card">
                <h2 className="cm-nb-card__title">4. Review Booking &amp; Payment</h2>

                <div className="cm-nb-summary-box">
                  <div>
                    <div className="cm-nb-card__sub">Service</div>
                    <strong>{selectedService.service_name}</strong>
                  </div>
                  <div>
                    <div className="cm-nb-card__sub">Schedule</div>
                    <strong>
                      {formatShortDateLabel(targetDate)} ·{" "}
                      {bookingMode === "now_urgent" && targetDate === todayStr
                        ? "Within 1 Hour (Urgent Radar)"
                        : activeSlotObj?.display || selectedSlot}
                    </strong>
                  </div>
                  <div>
                    <div className="cm-nb-card__sub">Frequency</div>
                    <strong>
                      {totalDays === 1
                        ? "Single Visit"
                        : `${totalDays} Visits (${seriesFrequency === "alternate_days" ? "Alternate Days" : "Daily"})`}
                    </strong>
                  </div>
                  <div>
                    <div className="cm-nb-card__sub">Visit Address</div>
                    <strong>
                      {[addressDetails.house, addressDetails.floor, address, addressDetails.landmark].filter(Boolean).join(", ")}
                    </strong>
                  </div>
                </div>

                {(payConfig.testing_bypass_enabled || !payConfig.payments_enabled) && (
                  <div className="cm-nb-coverage">
                    <div className="cm-nb-coverage__head">
                      <strong>
                        {!payConfig.payments_enabled
                          ? "Payments Waived by Platform Admin (Pilot / Testing Mode)"
                          : "Testing Mode Active — Payment Options Displayed Without Real Charge"}
                      </strong>
                      <span className="cm-nurse-series-tag">
                        {payConfig.razorpay_configured ? "Razorpay Test/Live Ready" : "Simulated Checkout Active"}
                      </span>
                    </div>
                  </div>
                )}

                {payConfig.show_payment_options && payConfig.payments_enabled && (
                  <div className="cm-nb-pay-grid">
                    {payConfig.online_razorpay_enabled && (
                      <button
                        type="button"
                        onClick={() => setPaymentMethod("razorpay")}
                        aria-pressed={paymentMethod === "razorpay"}
                        className={paymentMethod === "razorpay" ? "cm-nb-pay-card cm-nb-pay-card--active" : "cm-nb-pay-card"}
                      >
                        <strong>
                          <CreditCard size={16} /> Pay Online (Razorpay)
                        </strong>
                        <p className="cm-nb-card__sub">
                          {payConfig.testing_bypass_enabled && !payConfig.razorpay_configured
                            ? "UPI, Card, NetBanking · Simulates instant checkout while in Testing Mode"
                            : "UPI, Card, NetBanking · Dispatches nearby nurse immediately after verification"}
                        </p>
                      </button>
                    )}

                    {(["cashfree", "phonepe"] as const)
                      .filter((g) => gatewayAvailable(payConfig as PlatformPaymentConfig, g))
                      .map((g) => (
                        <button
                          key={g}
                          type="button"
                          onClick={() => setPaymentMethod(g)}
                          aria-pressed={paymentMethod === g}
                          className={paymentMethod === g ? "cm-nb-pay-card cm-nb-pay-card--active" : "cm-nb-pay-card"}
                        >
                          <strong>
                            <CreditCard size={16} /> {g === "cashfree" ? "Pay Online (Cashfree)" : "Pay with PhonePe"}
                          </strong>
                          <p className="cm-nb-card__sub">UPI, Card, NetBanking · Dispatches nurse after verified payment</p>
                        </button>
                      ))}

                    {payConfig.cash_on_visit_enabled &&
                      (!payConfig.require_upfront_payment?.nurse_visit || payConfig.testing_bypass_enabled) && (
                      <button
                        type="button"
                        onClick={() => setPaymentMethod("cash")}
                        aria-pressed={paymentMethod === "cash"}
                        className={paymentMethod === "cash" ? "cm-nb-pay-card cm-nb-pay-card--active" : "cm-nb-pay-card"}
                      >
                        <strong>
                          <Wallet size={16} /> Pay After Visit (Cash / UPI)
                        </strong>
                        <p className="cm-nb-card__sub">
                          Dispatches nearby nurse now · Pay directly at your doorstep after completion
                        </p>
                      </button>
                    )}

                    {payConfig.testing_bypass_enabled && (
                      <button
                        type="button"
                        onClick={() => setPaymentMethod("test_bypass")}
                        aria-pressed={paymentMethod === "test_bypass"}
                        className={paymentMethod === "test_bypass" ? "cm-nb-pay-card cm-nb-pay-card--active" : "cm-nb-pay-card"}
                      >
                        <strong>
                          <CheckCircle2 size={16} /> Test Mode Confirm (Zero Charge)
                        </strong>
                        <p className="cm-nb-card__sub">
                          Admin Testing Bypass ON · Marks test_bypass paid and triggers full dispatch immediately
                        </p>
                      </button>
                    )}
                  </div>
                )}

                <div className="cm-nb-actions">
                  <button
                    type="button"
                    onClick={() => setStep(3)}
                    className="cm-btn cm-btn--secondary cm-btn--sm"
                  >
                    Back
                  </button>
                  <button
                    type="button"
                    disabled={submitting}
                    onClick={handleConfirmAndBook}
                    className="cm-btn cm-btn--primary"
                  >
                    <Bell size={16} />
                    {submitting
                      ? "Confirming & Dispatching…"
                      : !payConfig.payments_enabled || paymentMethod === "test_bypass"
                      ? "Confirm Test Booking & Dispatch Nurse"
                      : paymentMethod === "cashfree" || paymentMethod === "phonepe"
                      ? `Pay ₹${totalAmount} & Dispatch Nurse`
                      : paymentMethod === "razorpay"
                      ? payConfig.testing_bypass_enabled && !payConfig.razorpay_configured
                        ? `Simulate ₹${totalAmount} Payment & Dispatch Nurse`
                        : `Pay ₹${totalAmount} & Dispatch Nurse`
                      : "Confirm & Dispatch Nurse"}
                  </button>
                </div>
              </section>
            )}

            {/* STEP 5: LIVE RADAR & NURSE ASSIGNMENT */}
            {step === 5 && bookingResult && (
              <section className="cm-nb-card">
                <div className="cm-nb-card__head">
                  <div>
                    <h2 className="cm-nb-card__title">
                      <CheckCircle2 size={20} />{" "}
                      {bookingResult.dispatch_mode === "urgent_radar"
                        ? "Urgent Nurse Radar Live!"
                        : "Home Nursing Visit Scheduled!"}
                    </h2>
                    <p className="cm-nb-card__sub">{bookingResult.message}</p>
                  </div>
                </div>

                {trackingData?.provider?.name && (
                  <div
                    className="cm-nb-card"
                    aria-label="Your assigned nurse"
                    style={{ display: "flex", alignItems: "center", gap: 14, margin: "12px 0", padding: 14 }}
                  >
                    {trackingData.provider.profile_photo_url ? (
                      // eslint-disable-next-line @next/next/no-img-element
                      <img
                        src={trackingData.provider.profile_photo_url}
                        alt=""
                        width={56}
                        height={56}
                        style={{ borderRadius: "50%", objectFit: "cover", flexShrink: 0 }}
                      />
                    ) : (
                      <div
                        aria-hidden
                        style={{
                          width: 56, height: 56, borderRadius: "50%", flexShrink: 0,
                          display: "grid", placeItems: "center", background: "#e0f2fe", color: "#0369a1",
                          fontWeight: 800, fontSize: "1.3rem",
                        }}
                      >
                        {trackingData.provider.name.charAt(0)}
                      </div>
                    )}
                    <div style={{ minWidth: 0 }}>
                      <div className="cm-nb-card__sub">Your nurse</div>
                      <strong style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                        {trackingData.provider.name} <ShieldCheck size={15} color="#059669" aria-label="Verified" />
                      </strong>
                      <div className="cm-nb-card__sub">
                        {[
                          trackingData.provider.qualification,
                          trackingData.provider.years_of_experience
                            ? `${trackingData.provider.years_of_experience} yrs experience`
                            : null,
                          trackingData.provider.rating
                            ? `★ ${Number(trackingData.provider.rating).toFixed(1)} (${trackingData.provider.rating_count || 0})`
                            : null,
                        ]
                          .filter(Boolean)
                          .join(" · ")}
                      </div>
                    </div>
                  </div>
                )}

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
                  <div className="cm-nb-series-box">
                    <strong>Multi-Day Nursing Care Series ({bookingResult.days_count} visits)</strong>
                    <div className="cm-nb-coverage__grid">
                      {bookingResult.dispatches.map((d: BookingDispatchItem, idx: number) => (
                        <div key={d.booking_id || idx} className="cm-nb-nurse-mini">
                          <div className="cm-nb-nurse-mini__top">
                            <span>Day {d.day}</span>
                            <span>{d.slot_time}</span>
                          </div>
                          <div className="cm-nb-nurse-mini__meta">
                            <span>{formatShortDateLabel(d.scheduled_for)}</span>
                            <span>{d.assigned_nurse_name || "Searching / Radar"}</span>
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                <div className="cm-nb-actions">
                  <button
                    type="button"
                    onClick={() => {
                      setStep(1);
                      setBookingResult(null);
                      setTrackingData(null);
                      setPatientOtp(null);
                    }}
                    className="cm-btn cm-btn--secondary cm-btn--sm"
                  >
                    Book Another Visit
                  </button>
                  <button
                    type="button"
                    onClick={() => router.push("/dashboard/patient")}
                    className="cm-btn cm-btn--primary"
                  >
                    Go to Patient Dashboard <ArrowRight size={16} />
                  </button>
                </div>
              </section>
            )}
          </div>

          {/* Sticky Live Care Summary Rail */}
          <aside className="cm-nb-summary">
            <h3 className="cm-nb-summary__title">Care Plan Summary</h3>
            <div className="cm-nb-summary__row">
              <span>Service</span>
              <strong>{selectedService ? selectedService.service_name : "Select a service"}</strong>
            </div>
            <div className="cm-nb-summary__row">
              <span>Patient</span>
              <strong>{selectedMember ? selectedMember.full_name : "Self / Selected Patient"}</strong>
            </div>
            <div className="cm-nb-summary__row">
              <span>Area Coverage</span>
              <strong>
                {coverage
                  ? coverage.registered_nearby_count > 0
                    ? `${coverage.registered_nearby_count} Verified Nearby`
                    : "Uncovered Area"
                  : location?.city || "Pin location"}
              </strong>
            </div>
            <div className="cm-nb-summary__row">
              <span>Dispatch Engine</span>
              <strong>
                {computedDispatchMode === "urgent_radar" ? "Urgent Radar (<1 hr)" : "Smart Advance Assign"}
              </strong>
            </div>
            <div className="cm-nb-summary__row">
              <span>Visits</span>
              <strong>
                {totalDays} × ₹{unitPrice}
              </strong>
            </div>
            <div className="cm-nb-summary__total">
              <span>Estimated Total</span>
              <strong>{selectedService ? `₹${totalAmount}` : "—"}</strong>
            </div>
            <div className="cm-nb-trust-list">
              <div className="cm-nb-trust-item">
                <ShieldCheck size={14} /> Verified RN / GNM Nurses Only
              </div>
              <div className="cm-nb-trust-item">
                <CheckCircle2 size={14} /> 6-Digit Doorstep Arrival OTP
              </div>
              <div className="cm-nb-trust-item">
                <Repeat size={14} /> Automatic Reassignment Guarantee
              </div>
            </div>
          </aside>
        </div>
      </div>
    </div>
  );
}
