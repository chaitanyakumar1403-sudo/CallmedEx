"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { toast } from "sonner";
import {
  bookingsAPI,
  physioAPI,
  telemedAPI,
  type PhysioAssessmentRecord,
  type PhysioCoverageSlot,
  type PhysioExercisePlanRecord,
  type PhysioMode,
} from "@/lib/api";
import PrescriptionView, { PrescriptionData } from "@/app/(app)/consultation/components/PrescriptionView";
import RehabProtocolView from "@/app/(app)/consultation/components/RehabProtocolView";
import {
  PaymentModeSelector,
  settleBookingPayment,
  usePaymentConfig,
  type SelectedPaymentMethod,
} from "@/components/PaymentModeSelector";
import { resolvePaymentMethodForConfig } from "@/lib/nurseBookingHelpers.mjs";
import { customConfirm } from "@/lib/customConfirm";
import { parseBookingNotes, bookingKindLabel, formatINR, formatSlot } from "@/lib/bookingDisplay.mjs";
import { getPatientPaymentBadge, resolvePaymentServiceKey } from "@/lib/qrPaymentHelpers.mjs";
import DashboardShell from "../../components/DashboardShell";
import {
  Activity, Bike, Calendar, Video, FlaskConical, Stethoscope,
  Clock, CheckCircle2, XCircle, ArrowLeft, MapPin, FileText, Star, RefreshCw, CreditCard,
} from "lucide-react";

const CLOSED = ["arrived", "in_progress", "completed", "cancelled", "slot_rejected"];

interface BookingRow {
  id: string;
  provider_id?: string | null;
  provider_type?: string | null;
  service_type: string;
  consultation_mode?: string | null;
  consultation_id?: string | null;
  series_id?: string | null;
  series_day?: number | null;
  series_total_days?: number | null;
  slot_start?: string | null;
  slot_end?: string | null;
  notes?: string | null;
  status: string;
  payment_status?: string | null;
  payment_method?: string | null;
  utr_number?: string | null;
  qr_payment_status?: string | null;
  qr_rejection_reason?: string | null;
  qr_rejection_code?: string | null;
  qr_rejected_attempts?: number | null;
  qr_max_attempts?: number | null;
  qr_retry_locked?: boolean | null;
  total_price?: number | null;
  final_amount?: number | null;
  provider_name?: string | null;
}

function getISTToday(): string {
  return new Date(Date.now() + 5.5 * 3600000).toISOString().slice(0, 10);
}

export default function BookingsHistoryPage() {
  const router = useRouter();
  const [bookings, setBookings] = useState<BookingRow[]>([]);
  const [loading, setLoading] = useState(true);
  const [prescriptions, setPrescriptions] = useState<PrescriptionData[]>([]);
  const [activeRx, setActiveRx] = useState<PrescriptionData | null>(null);

  const [rehabModal, setRehabModal] = useState<{
    open: boolean;
    loading: boolean;
    booking: BookingRow | null;
    assessment: PhysioAssessmentRecord | null;
    exercisePlan: PhysioExercisePlanRecord | null;
    error: string;
  }>({ open: false, loading: false, booking: null, assessment: null, exercisePlan: null, error: "" });

  const [cancelModal, setCancelModal] = useState<{ open: boolean; booking: BookingRow | null; reason: string; submitting: boolean }>({
    open: false, booking: null, reason: "", submitting: false,
  });

  const [rescheduleModal, setRescheduleModal] = useState<{
    open: boolean;
    booking: BookingRow | null;
    date: string;
    slots: PhysioCoverageSlot[];
    selectedTime: string;
    loadingSlots: boolean;
    submitting: boolean;
    error: string;
  }>({ open: false, booking: null, date: getISTToday(), slots: [], selectedTime: "", loadingSlots: false, submitting: false, error: "" });

  const [ratingModal, setRatingModal] = useState<{
    open: boolean;
    booking: BookingRow | null;
    stars: number;
    comment: string;
    submitting: boolean;
    error: string;
  }>({ open: false, booking: null, stars: 5, comment: "", submitting: false, error: "" });

  const [nurseLogsModal, setNurseLogsModal] = useState<{
    open: boolean;
    booking: BookingRow | null;
    logs: Array<Record<string, unknown>>;
    loading: boolean;
    error: string;
  }>({ open: false, booking: null, logs: [], loading: false, error: "" });

  const payConfig = usePaymentConfig();
  const [payRetryModal, setPayRetryModal] = useState<{
    open: boolean;
    booking: BookingRow | null;
    method: SelectedPaymentMethod;
    submitting: boolean;
    error: string;
  }>({ open: false, booking: null, method: "razorpay", submitting: false, error: "" });

  useEffect(() => {
    if (!payConfig.loaded) return;
    const svcKey = payRetryModal.booking
      ? resolvePaymentServiceKey(payRetryModal.booking.service_type)
      : "nurse_visit";
    setPayRetryModal((p) => ({
      ...p,
      method: resolvePaymentMethodForConfig(p.method, payConfig, svcKey) as SelectedPaymentMethod,
    }));
  }, [payConfig, payRetryModal.booking]);

  const fetchBookings = async () => {
    const token = localStorage.getItem("token");
    if (!token) { setLoading(false); return; }
    try {
      const res = await fetch(`${process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000"}/api/bookings/my`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      const data = await res.json();
      if (data.success) {
        setBookings((data.data?.bookings || []) as BookingRow[]);
      }
    } catch (e) {
      console.error(e);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    fetchBookings();
    telemedAPI.listPrescriptions(30).then((d: { success?: boolean; prescriptions?: PrescriptionData[] }) => {
      if (d?.success && Array.isArray(d.prescriptions)) setPrescriptions(d.prescriptions);
    }).catch(() => {});
  }, []);

  const isPhysioBooking = (b: BookingRow) =>
    b.service_type === "physiotherapy" ||
    String(b.service_type || "").startsWith("physio") ||
    b.provider_type === "physiotherapist";

  const isNurseBooking = (b: BookingRow) =>
    b.service_type === "nurse_visit" || b.provider_type === "nurse";

  const openNurseLogs = async (booking: BookingRow) => {
    setNurseLogsModal({ open: true, booking, logs: [], loading: true, error: "" });
    try {
      const token = localStorage.getItem("token") || "";
      const res = await fetch(
        `${process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000"}/api/nurse/visits/${encodeURIComponent(booking.id)}/logs`,
        { headers: { Authorization: `Bearer ${token}` } },
      );
      const data = await res.json().catch(() => ({}));
      if (res.ok && data.success) {
        setNurseLogsModal({ open: true, booking, logs: Array.isArray(data.logs) ? data.logs : [], loading: false, error: "" });
      } else {
        setNurseLogsModal({ open: true, booking, logs: [], loading: false, error: data.detail || "Could not load bedside care logs." });
      }
    } catch {
      setNurseLogsModal({ open: true, booking, logs: [], loading: false, error: "Network error loading bedside care logs." });
    }
  };

  const handleTrackNurse = async (booking: BookingRow) => {
    try {
      const token = localStorage.getItem("token") || "";
      const res = await fetch(
        `${process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000"}/api/dispatch/for-booking/${encodeURIComponent(booking.id)}`,
        { headers: { Authorization: `Bearer ${token}` } },
      );
      const data = await res.json().catch(() => ({}));
      if (res.ok && data?.success && data.dispatch_id) {
        localStorage.setItem("activeDispatchId", data.dispatch_id);
        router.push("/dashboard/patient");
        return;
      }
      toast.info("No active nurse dispatch yet — tracking will appear once dispatch begins.");
    } catch {
      toast.error("Could not load live nurse tracking right now.");
    }
  };

  const handleCancelBooking = async (booking: BookingRow) => {
    if (isPhysioBooking(booking)) {
      if (Number(booking.series_total_days) > 1) {
        setCancelModal({ open: true, booking, reason: "", submitting: false });
        return;
      }
      const ok = await customConfirm("Cancel this physiotherapy session? Fee policy: free >24h before, 10% for 2–24h, 20% within 2h or en route.");
      if (!ok) return;
      try {
        const res = await physioAPI.cancelBooking(booking.id, { cancel_series: false });
        toast.success(res.message || "Session cancelled.");
        await fetchBookings();
      } catch (err) {
        toast.error(err instanceof Error ? err.message : "Could not cancel session.");
      }
      return;
    }

    let msg = "Cancel this booking?";
    if (booking.status === "provider_accepted" || booking.status === "en_route" || booking.status === "confirmed") {
      msg = "Cancel this booking? If the provider is already on the way, or it has been more than 5 minutes since they accepted, a cancellation fee may apply.";
    }
    if (!await customConfirm(msg)) return;

    try {
      const res = await bookingsAPI.cancelBooking(booking.id);
      if (res.success) {
        toast.success(res.message || "Booking cancelled.");
        setBookings((prev) => prev.map((b) => (b.id === booking.id ? { ...b, status: "cancelled" } : b)));
      } else {
        toast.error(res.message || "Could not cancel this booking.");
      }
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Could not cancel this booking.");
    }
  };

  const confirmPhysioCancel = async (cancelSeries: boolean) => {
    if (!cancelModal.booking) return;
    setCancelModal((p) => ({ ...p, submitting: true }));
    try {
      const res = await physioAPI.cancelBooking(cancelModal.booking.id, {
        cancel_series: cancelSeries,
        reason: cancelModal.reason.trim(),
      });
      toast.success(res.message || "Cancellation completed.");
      setCancelModal({ open: false, booking: null, reason: "", submitting: false });
      await fetchBookings();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Could not cancel physiotherapy booking.");
      setCancelModal((p) => ({ ...p, submitting: false }));
    }
  };

  const openRehabPlan = async (booking: BookingRow) => {
    setRehabModal({ open: true, loading: true, booking, assessment: null, exercisePlan: null, error: "" });
    try {
      const [aRes, pRes] = await Promise.all([
        physioAPI.listAssessments({ booking_id: booking.id }),
        physioAPI.listExercisePlans({ booking_id: booking.id }),
      ]);
      setRehabModal({
        open: true,
        loading: false,
        booking,
        assessment: aRes.assessments?.[0] || null,
        exercisePlan: pRes.exercise_plans?.[0] || null,
        error: "",
      });
    } catch (err) {
      setRehabModal({
        open: true,
        loading: false,
        booking,
        assessment: null,
        exercisePlan: null,
        error: err instanceof Error ? err.message : "Could not load rehab protocol.",
      });
    }
  };

  const loadRescheduleSlots = async (booking: BookingRow, targetDate: string) => {
    setRescheduleModal((p) => ({ ...p, loadingSlots: true, error: "", slots: [], selectedTime: "" }));
    try {
      const modeVal: PhysioMode =
        booking.consultation_mode === "home_visit" || booking.consultation_mode === "in_person"
          ? booking.consultation_mode
          : "online";
      const cov = await physioAPI.getCoverage({
        mode: modeVal,
        target_date: targetDate,
        provider_id: booking.provider_id || undefined,
      });
      setRescheduleModal((p) => ({
        ...p,
        loadingSlots: false,
        slots: cov.available_slots || [],
        error: cov.available_slots?.length ? "" : "No open slots on this date.",
      }));
    } catch (err) {
      setRescheduleModal((p) => ({
        ...p,
        loadingSlots: false,
        error: err instanceof Error ? err.message : "Could not load open slots.",
      }));
    }
  };

  const openReschedule = (booking: BookingRow) => {
    const startDate = getISTToday();
    setRescheduleModal({
      open: true,
      booking,
      date: startDate,
      slots: [],
      selectedTime: "",
      loadingSlots: true,
      submitting: false,
      error: "",
    });
    loadRescheduleSlots(booking, startDate);
  };

  const handleConfirmReschedule = async () => {
    if (!rescheduleModal.booking || !rescheduleModal.selectedTime) return;
    setRescheduleModal((p) => ({ ...p, submitting: true, error: "" }));
    try {
      const res = await physioAPI.rescheduleBooking(rescheduleModal.booking.id, {
        new_date: rescheduleModal.date,
        new_slot_time: rescheduleModal.selectedTime,
      });
      toast.success(res.message || "Session rescheduled.");
      setRescheduleModal((p) => ({ ...p, open: false, submitting: false }));
      await fetchBookings();
    } catch (err) {
      setRescheduleModal((p) => ({
        ...p,
        submitting: false,
        error: err instanceof Error ? err.message : "Could not reschedule session.",
      }));
    }
  };

  const handleSubmitRating = async () => {
    if (!ratingModal.booking) return;
    setRatingModal((p) => ({ ...p, submitting: true, error: "" }));
    try {
      if (isNurseBooking(ratingModal.booking)) {
        const token = localStorage.getItem("token") || "";
        const res = await fetch(
          `${process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000"}/api/nurse/bookings/${encodeURIComponent(ratingModal.booking.id)}/rate`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
            body: JSON.stringify({ stars: ratingModal.stars, comment: ratingModal.comment.trim() }),
          },
        );
        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data.success) {
          throw new Error(data.detail || "Could not submit rating.");
        }
      } else {
        await physioAPI.rateBooking(ratingModal.booking.id, {
          stars: ratingModal.stars,
          comment: ratingModal.comment.trim(),
        });
      }
      toast.success("Thanks — your rating has been saved.");
      setRatingModal({ open: false, booking: null, stars: 5, comment: "", submitting: false, error: "" });
    } catch (err) {
      setRatingModal((p) => ({
        ...p,
        submitting: false,
        error: err instanceof Error ? err.message : "Could not submit rating.",
      }));
    }
  };

  const handleRetryPayment = async () => {
    if (!payRetryModal.booking) return;
    const token = localStorage.getItem("token") || "";
    const amount = Number(payRetryModal.booking.final_amount ?? payRetryModal.booking.total_price ?? 0);
    if (amount <= 0) {
      setPayRetryModal((p) => ({ ...p, error: "Booking amount unavailable; cannot initiate payment." }));
      return;
    }
    setPayRetryModal((p) => ({ ...p, submitting: true, error: "" }));
    const res = await settleBookingPayment({
      bookingId: payRetryModal.booking.id,
      amount,
      description: `CallMedex Booking Payment`,
      method: payRetryModal.method,
      payConfig,
      token,
    });
    if (!res.ok) {
      setPayRetryModal((p) => ({ ...p, submitting: false, error: res.error || "Payment failed." }));
      return;
    }
    if (res.redirected) return;
    toast.success(
      res.paymentStatus === "qr_submitted_unverified"
        ? res.message || "Payment Submitted — Bank Verification Pending."
        : "Payment verified and booking confirmed."
    );
    setPayRetryModal((p) => ({ ...p, open: false, submitting: false }));
    await fetchBookings();
  };

  const serviceIcon = (type: string) => {
    if (type === "video_consult" || type === "video_consultation") return <Video size={20} />;
    if (type === "lab_test" || type === "home_collection" || type === "health_package") return <FlaskConical size={20} />;
    return <Stethoscope size={20} />;
  };

  return (
    <DashboardShell
      role="patient"
      title="Your Bookings"
      subtitle="Every test, visit and consultation you have booked, newest first."
      tabs={[]}
      activeTab=""
      onTabChange={() => {}}
      aside={
        <button
          type="button"
          onClick={() => router.push("/dashboard/patient")}
          className="cm-btn cm-btn--secondary cm-btn--sm"
        >
          <ArrowLeft size={14} /> Back to Dashboard
        </button>
      }
    >
      <div className="cm-pbk__list">
        {loading ? (
          <div className="cm-pbk-card cm-pbk-card--muted">Loading your bookings…</div>
        ) : bookings.length > 0 ? (
          bookings.map((booking) => {
            const isPhysio = isPhysioBooking(booking);
            const isNurse = isNurseBooking(booking);
            const shown = parseBookingNotes(booking.notes, booking.service_type, booking.provider_type);
            const isExpired = booking.status === "cancelled" && shown.autoExpired;
            const isCancelled = booking.status === "cancelled" || booking.status === "slot_rejected";
            const isCompleted = booking.status === "completed";
            const isPendingPayment =
              booking.status === "pending_payment" ||
              (booking.payment_status === "pending" &&
                (booking.payment_method === "online" || booking.payment_method === "merchant_upi_qr") &&
                !isCancelled &&
                !isCompleted);
            const payBadge = getPatientPaymentBadge(booking);
            const showRetryPaymentBtn = Boolean(
              payBadge?.canRetry || (isPendingPayment && !payBadge?.locked && booking.payment_status !== "qr_submitted_unverified")
            );
            const slotCutoffMs = booking.slot_end
              ? new Date(booking.slot_end).getTime() + 3600000
              : booking.slot_start
              ? new Date(booking.slot_start).getTime() + 5400000
              : null;
            const isPast = Boolean(slotCutoffMs && Number.isFinite(slotCutoffMs) && Date.now() > slotCutoffMs);
            const tone = isExpired ? "halted" : isCancelled ? "urgent" : isCompleted ? "done"
              : booking.payment_status === "payment_rejected" ? "urgent"
              : isPendingPayment || booking.payment_status === "qr_submitted_unverified" || booking.status === "slot_allotted" ? "waiting" : "active";
            const label = isExpired ? "Expired"
              : booking.payment_status === "qr_submitted_unverified" ? "Verification Pending"
              : isPendingPayment ? "Payment Pending"
              : booking.status === "slot_rejected" ? "Slot declined"
              : String(booking.status || "").replace(/_/g, " ");
            const kindTone = booking.service_type === "lab_test" || booking.service_type === "home_collection" ? "lab"
              : booking.service_type === "video_consult" || booking.consultation_mode === "online" ? "video" : "visit";

            const isVideoConsult =
              booking.service_type === "video_consult" ||
              booking.service_type === "video_consultation" ||
              booking.consultation_mode === "online" ||
              booking.consultation_mode === "video";
            const matchedRx = !isPhysio
              ? prescriptions.find(
                  (rx) =>
                    ((rx as { booking_id?: string }).booking_id && (rx as { booking_id?: string }).booking_id === booking.id) ||
                    (rx.consultation_id &&
                      (rx.consultation_id === booking.id ||
                        (booking.consultation_id && rx.consultation_id === booking.consultation_id)))
                )
              : undefined;
            const canJoin = isVideoConsult && (booking.status === "confirmed" || booking.status === "in_progress") && !isPast;
            const canCancel = !CLOSED.includes(booking.status) && !isPast;
            const canReschedule = isPhysio && !CLOSED.includes(booking.status) && !isPendingPayment && !isPast;

            return (
              <article key={booking.id} className="cm-pbk-card">
                <div className="cm-pbk-card__main">
                  <div className={`cm-pbk-card__icon cm-pbk-card__icon--${kindTone}`}>
                    {serviceIcon(booking.service_type)}
                  </div>
                  <div className="cm-pbk-card__text">
                    <div className="cm-pbk-card__kind">
                      {bookingKindLabel(booking.service_type)}
                      {Number(booking.series_total_days) > 1 && (
                        <span> · Session {booking.series_day || 1} of {booking.series_total_days}</span>
                      )}
                    </div>
                    <div className="cm-pbk-card__name">{shown.title}</div>
                    <div className="cm-pbk-card__meta">
                      {[formatSlot(booking.slot_start), shown.total != null ? formatINR(shown.total) : ""].filter(Boolean).join(" · ")}
                    </div>
                    {shown.address && (
                      <div className="cm-pbk-card__note">
                        <MapPin size={12} /> {shown.address}
                      </div>
                    )}
                    {shown.statusNote && <div className="cm-pbk-card__note">{shown.statusNote}</div>}
                    {payBadge && (
                      <div className="cm-pbk-card__note" data-payment-status={payBadge.key}>
                        <strong>{payBadge.label}</strong>
                        {payBadge.detail ? ` · ${payBadge.detail}` : ""}
                      </div>
                    )}
                    {payBadge?.locked && (
                      <div className="cm-pbk-card__note">
                        Self-submission is locked after {booking.qr_max_attempts || 5} rejected attempts. Contact CallMedex Support for manual verification.
                      </div>
                    )}
                  </div>
                </div>

                <div className="cm-pbk-card__side">
                  <span className={`cm-pbk-status cm-pbk-status--${tone}`}>
                    {isCancelled ? <XCircle size={13} /> : isCompleted || booking.status === "confirmed" ? <CheckCircle2 size={13} /> : <Clock size={13} />}
                    {label}
                  </span>

                  <div className="cm-pbk-card__actions">
                    {showRetryPaymentBtn && (
                      <button
                        type="button"
                        className="cm-pbk-btn cm-pbk-btn--primary"
                        onClick={() => setPayRetryModal((p) => ({ ...p, open: true, booking, error: "" }))}
                      >
                        <CreditCard size={14} />{" "}
                        {booking.payment_status === "payment_rejected" ? "Retry Payment / Re-submit UTR" : "Retry Payment"}
                      </button>
                    )}
                    {canJoin && (
                      <button
                        type="button"
                        onClick={() => {
                          const fallback = isPhysio ? "Physiotherapist" : "Doctor";
                          const provName = shown.providerName || booking.notes?.match(/(?:Doctor|Physiotherapist):\s*([^·\n]+)/i)?.[1]?.trim() || fallback;
                          router.push(`/consultation/${booking.provider_id || (isPhysio ? "physio" : "doc")}?booking_id=${booking.id}&name=${encodeURIComponent(provName)}`);
                        }}
                        className="cm-pbk-btn cm-pbk-btn--primary"
                      >
                        <Video size={14} /> {booking.status === "in_progress" ? "Rejoin Video Call" : "Join / Upload Reports"}
                      </button>
                    )}
                    {isNurse && !CLOSED.includes(booking.status) && !isPast && (
                      <button type="button" onClick={() => handleTrackNurse(booking)} className="cm-pbk-btn">
                        <Bike size={14} /> Track Nurse
                      </button>
                    )}
                    {isNurse && (
                      <button type="button" onClick={() => openNurseLogs(booking)} className="cm-pbk-btn">
                        <Activity size={14} /> Care Logs
                      </button>
                    )}
                    {isNurse && isCompleted && (
                      <button
                        type="button"
                        onClick={() => setRatingModal({ open: true, booking, stars: 5, comment: "", submitting: false, error: "" })}
                        className="cm-pbk-btn"
                      >
                        <Star size={14} /> Rate Nurse
                      </button>
                    )}
                    {isPhysio && (
                      <button type="button" onClick={() => openRehabPlan(booking)} className="cm-pbk-btn">
                        <FileText size={14} /> View Rehab Plan
                      </button>
                    )}
                    {isPhysio && isCompleted && (
                      <button
                        type="button"
                        onClick={() => setRatingModal({ open: true, booking, stars: 5, comment: "", submitting: false, error: "" })}
                        className="cm-pbk-btn"
                      >
                        <Star size={14} /> Rate Session
                      </button>
                    )}
                    {canReschedule && (
                      <button type="button" onClick={() => openReschedule(booking)} className="cm-pbk-btn">
                        <RefreshCw size={14} /> Reschedule
                      </button>
                    )}
                    {matchedRx && (
                      <button type="button" onClick={() => setActiveRx(matchedRx)} className="cm-pbk-btn">
                        <FileText size={14} /> View e-Rx
                      </button>
                    )}
                    {canCancel && (
                      <button type="button" onClick={() => handleCancelBooking(booking)} className="cm-pbk-btn cm-pbk-btn--quiet">
                        Cancel booking
                      </button>
                    )}
                  </div>
                </div>
              </article>
            );
          })
        ) : (
          <div className="cm-empty">
            <span className="cm-empty__icon">
              <Calendar size={28} />
            </span>
            <p className="cm-empty__title">No bookings yet</p>
            <p className="cm-empty__body">Tests, home visits and doctor consultations you book will appear here.</p>
            <button type="button" className="cm-btn cm-btn--primary cm-btn--sm" onClick={() => router.push("/booking")}>
              Book a service
            </button>
          </div>
        )}
      </div>

      {/* Cancel Single vs Series Modal (Physiotherapy) */}
      {cancelModal.open && cancelModal.booking && (
        <div className="cm-pt-modal-backdrop" onClick={() => setCancelModal((p) => ({ ...p, open: false }))}>
          <div className="cm-pt-modal-panel" onClick={(e) => e.stopPropagation()}>
            <div className="cm-rehab-body">
              <h3 className="cm-nb-card__title">Cancel Physiotherapy Series</h3>
              <p className="cm-pt-option__sub">
                This booking is Session {cancelModal.booking.series_day || 1} of {cancelModal.booking.series_total_days}. Choose whether to cancel only this session or the entire remaining series.
              </p>
              <textarea
                className="cm-pt-textarea"
                placeholder="Reason (optional)"
                value={cancelModal.reason}
                onChange={(e) => setCancelModal((p) => ({ ...p, reason: e.target.value }))}
              />
              <div className="cm-pt-actions-row">
                <button
                  type="button"
                  className="cm-btn cm-btn--secondary cm-btn--sm"
                  disabled={cancelModal.submitting}
                  onClick={() => confirmPhysioCancel(false)}
                >
                  Cancel This Session Only
                </button>
                <button
                  type="button"
                  className="cm-btn cm-btn--danger cm-btn--sm"
                  disabled={cancelModal.submitting}
                  onClick={() => confirmPhysioCancel(true)}
                >
                  Cancel Entire Series
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Reschedule Modal (Physiotherapy) */}
      {rescheduleModal.open && rescheduleModal.booking && (
        <div className="cm-pt-modal-backdrop" onClick={() => setRescheduleModal((p) => ({ ...p, open: false }))}>
          <div className="cm-pt-modal-panel" onClick={(e) => e.stopPropagation()}>
            <div className="cm-rehab-body">
              <h3 className="cm-nb-card__title">Reschedule Physiotherapy Session</h3>
              <input
                type="date"
                className="cm-pt-input"
                min={getISTToday()}
                value={rescheduleModal.date}
                onChange={(e) => {
                  const next = e.target.value;
                  setRescheduleModal((p) => ({ ...p, date: next }));
                  if (rescheduleModal.booking) loadRescheduleSlots(rescheduleModal.booking, next);
                }}
              />
              {rescheduleModal.loadingSlots ? (
                <p className="cm-pt-option__sub">Loading open slots…</p>
              ) : rescheduleModal.slots.length > 0 ? (
                <div className="cm-pt-slots-grid">
                  {rescheduleModal.slots.map((s) => (
                    <button
                      key={s.time}
                      type="button"
                      disabled={!s.is_available}
                      className={rescheduleModal.selectedTime === s.time ? "cm-pt-slot-btn cm-pt-slot-btn--active" : "cm-pt-slot-btn"}
                      onClick={() => setRescheduleModal((p) => ({ ...p, selectedTime: s.time }))}
                    >
                      {s.display}
                    </button>
                  ))}
                </div>
              ) : null}
              {rescheduleModal.error && <div className="cm-pt-banner cm-pt-banner--warn">{rescheduleModal.error}</div>}
              <div className="cm-pt-actions-row">
                <button
                  type="button"
                  className="cm-btn cm-btn--secondary cm-btn--sm"
                  onClick={() => setRescheduleModal((p) => ({ ...p, open: false }))}
                >
                  Close
                </button>
                <button
                  type="button"
                  className="cm-btn cm-btn--primary cm-btn--sm"
                  disabled={!rescheduleModal.selectedTime || rescheduleModal.submitting}
                  onClick={handleConfirmReschedule}
                >
                  {rescheduleModal.submitting ? "Rescheduling…" : "Confirm New Slot"}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Rehab Plan Modal */}
      {rehabModal.open && (
        <div className="cm-pt-modal-backdrop" onClick={() => setRehabModal((p) => ({ ...p, open: false }))}>
          <div className="cm-pt-modal-panel" onClick={(e) => e.stopPropagation()}>
            {rehabModal.loading ? (
              <div className="cm-rehab-body">Loading rehabilitation protocol…</div>
            ) : rehabModal.error ? (
              <div className="cm-rehab-body">
                <div className="cm-pt-banner cm-pt-banner--error">{rehabModal.error}</div>
                <button type="button" className="cm-btn cm-btn--secondary cm-btn--sm" onClick={() => setRehabModal((p) => ({ ...p, open: false }))}>
                  Close
                </button>
              </div>
            ) : (
              <RehabProtocolView
                assessment={rehabModal.assessment}
                exercisePlan={rehabModal.exercisePlan}
                providerName={rehabModal.booking?.provider_name || "Physiotherapist"}
                onClose={() => setRehabModal((p) => ({ ...p, open: false }))}
              />
            )}
          </div>
        </div>
      )}

      {/* Rate Session Modal */}
      {ratingModal.open && (
        <div className="cm-pt-modal-backdrop" onClick={() => setRatingModal((p) => ({ ...p, open: false }))}>
          <div className="cm-pt-modal-panel" onClick={(e) => e.stopPropagation()}>
            <div className="cm-rehab-body">
              <h3 className="cm-nb-card__title">
                {ratingModal.booking && isNurseBooking(ratingModal.booking)
                  ? "Rate Your Nursing Visit"
                  : "Rate Your Physiotherapy Session"}
              </h3>
              <div className="cm-pt-stars">
                {[1, 2, 3, 4, 5].map((s) => (
                  <button
                    key={s}
                    type="button"
                    aria-label={`${s} star${s > 1 ? "s" : ""}`}
                    className={ratingModal.stars >= s ? "cm-pt-star-btn cm-pt-star-btn--active" : "cm-pt-star-btn"}
                    onClick={() => setRatingModal((p) => ({ ...p, stars: s }))}
                  >
                    <Star size={20} fill={ratingModal.stars >= s ? "currentColor" : "none"} />
                  </button>
                ))}
              </div>
              <textarea
                className="cm-pt-textarea"
                placeholder="Share your feedback (optional)"
                value={ratingModal.comment}
                onChange={(e) => setRatingModal((p) => ({ ...p, comment: e.target.value }))}
              />
              {ratingModal.error && <div className="cm-pt-banner cm-pt-banner--error">{ratingModal.error}</div>}
              <div className="cm-pt-actions-row">
                <button type="button" className="cm-btn cm-btn--secondary cm-btn--sm" onClick={() => setRatingModal((p) => ({ ...p, open: false }))}>
                  Cancel
                </button>
                <button
                  type="button"
                  className="cm-btn cm-btn--primary cm-btn--sm"
                  disabled={ratingModal.submitting}
                  onClick={handleSubmitRating}
                >
                  {ratingModal.submitting ? "Submitting…" : "Submit Rating"}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Payment Retry Modal */}
      {payRetryModal.open && payRetryModal.booking && (
        <div className="cm-pt-modal-backdrop" onClick={() => setPayRetryModal((p) => ({ ...p, open: false }))}>
          <div className="cm-pt-modal-panel" onClick={(e) => e.stopPropagation()}>
            <div className="cm-rehab-body">
              <h3 className="cm-nb-card__title">Complete Pending Payment</h3>
              <PaymentModeSelector
                serviceKey={resolvePaymentServiceKey(payRetryModal.booking.service_type)}
                amount={Number(payRetryModal.booking.final_amount ?? payRetryModal.booking.total_price ?? 0)}
                value={payRetryModal.method}
                onChange={(m) => setPayRetryModal((p) => ({ ...p, method: m }))}
                config={payConfig}
              />
              {payRetryModal.error && <div className="cm-pt-banner cm-pt-banner--error">{payRetryModal.error}</div>}
              <div className="cm-pt-actions-row">
                <button type="button" className="cm-btn cm-btn--secondary cm-btn--sm" onClick={() => setPayRetryModal((p) => ({ ...p, open: false }))}>
                  Close
                </button>
                <button
                  type="button"
                  className="cm-btn cm-btn--primary cm-btn--sm"
                  disabled={payRetryModal.submitting}
                  onClick={handleRetryPayment}
                >
                  {payRetryModal.submitting ? "Processing…" : "Pay Now"}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Nurse Bedside Care Logs Modal */}
      {nurseLogsModal.open && (
        <div className="cm-pt-modal-backdrop" onClick={() => setNurseLogsModal({ open: false, booking: null, logs: [], loading: false, error: "" })}>
          <div className="cm-pt-modal-panel" onClick={(e) => e.stopPropagation()}>
            <div className="cm-rehab-body">
              <h3 className="cm-nb-card__title">Bedside Nursing Vitals &amp; Care Logs</h3>
              {nurseLogsModal.loading ? (
                <p className="cm-pt-option__sub">Loading care logs…</p>
              ) : nurseLogsModal.error ? (
                <div className="cm-pt-banner cm-pt-banner--error">{nurseLogsModal.error}</div>
              ) : nurseLogsModal.logs.length === 0 ? (
                <p className="cm-pt-option__sub">
                  No vitals or wound care entries logged yet for this visit.
                </p>
              ) : (
                <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                  {nurseLogsModal.logs.map((log, idx) => {
                    const v = (log.vitals && typeof log.vitals === "object" ? log.vitals : {}) as Record<string, unknown>;
                    const bpSys = log.bp_systolic ?? v.bp_systolic;
                    const bpDia = log.bp_diastolic ?? v.bp_diastolic;
                    const pulseVal = log.pulse ?? v.heart_rate ?? v.pulse;
                    const spo2Val = log.spo2 ?? v.spo2;
                    const tempVal = log.temperature ?? v.temperature_f;
                    const sugarVal = log.blood_sugar ?? v.blood_glucose;
                    const ts = String(log.created_at || log.recorded_at || "");
                    return (
                      <div key={String(log.id || idx)} className="cm-pbk-card cm-pbk-card--muted">
                        <div className="cm-pbk-card__meta">
                          Entry #{nurseLogsModal.logs.length - idx}{ts ? ` · ${new Date(ts).toLocaleString("en-IN")}` : ""}
                        </div>
                        <div className="cm-pbk-card__note">
                          {[
                            bpSys ? `BP: ${String(bpSys)}/${String(bpDia || "—")}` : null,
                            pulseVal ? `Pulse: ${String(pulseVal)} bpm` : null,
                            spo2Val ? `SpO2: ${String(spo2Val)}%` : null,
                            tempVal ? `Temp: ${String(tempVal)}°F` : null,
                            sugarVal ? `Sugar: ${String(sugarVal)} mg/dL` : null,
                          ].filter(Boolean).join(" · ")}
                        </div>
                        {Boolean(log.wound_care_notes) && (
                          <div className="cm-pbk-card__note">Wound Care: {String(log.wound_care_notes)}</div>
                        )}
                        {Boolean(log.procedure_notes) && (
                          <div className="cm-pbk-card__note">Procedure: {String(log.procedure_notes)}</div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
              <div className="cm-pt-actions-row">
                <button
                  type="button"
                  className="cm-btn cm-btn--secondary cm-btn--sm"
                  onClick={() => setNurseLogsModal({ open: false, booking: null, logs: [], loading: false, error: "" })}
                >
                  Close
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {activeRx && (
        <div className="cm-pt-modal-backdrop" onClick={() => setActiveRx(null)}>
          <div className="cm-pt-modal-panel" onClick={(e) => e.stopPropagation()}>
            <PrescriptionView
              prescription={activeRx}
              doctorName={activeRx.doctor_name || "Consulting Doctor"}
              consultationId={activeRx.consultation_id || activeRx.id || ""}
              consultationDate={activeRx.created_at || new Date().toISOString()}
              onClose={() => setActiveRx(null)}
            />
          </div>
        </div>
      )}
    </DashboardShell>
  );
}
