"use client";

import React, { useState, useEffect, useMemo } from "react";
import {
  Activity,
  ShieldCheck,
  MapPin,
  Clock,
  Star,
  Calendar,
  CheckCircle2,
  X,
  ChevronRight,
  Filter,
  Sparkles,
  Search,
  Building2,
} from "lucide-react";
import { toast } from "sonner";

export interface DiagnosticOffer {
  provider_id: string;
  center_name: string;
  address: string;
  city: string;
  /** Null until a real patient rating exists. Never a placeholder score. */
  rating: number | null;
  reviews_count: number;
  turnaround_hours: number;
  /** The centre's own published list price. */
  mrp: number;
  callmedex_price: number;
  savings: number;
  discount_pct: number;
  license_number?: string;
  operating_hours?: string;
  verified: boolean;
  is_live?: boolean;
}

export interface RadiologyService {
  id: string;
  slug: string;
  name: string;
  category: string;
  sub_category: string;
  typical_turnaround_hours: number;
  /** Catalogue benchmark, not any centre's quote. Never shown as bookable. */
  benchmark_mrp: number;
  /** Null when no centre offers this study yet. */
  min_price: number | null;
  max_savings: number;
  preparation?: string;
  description?: string;
  offers_count: number;
  offers: DiagnosticOffer[];
}

interface RadiologyCentersSectionProps {
  onBookingCreated?: () => void;
  lang?: string;
}

export default function RadiologyCentersSection({
  onBookingCreated,
  lang = "en",
}: RadiologyCentersSectionProps) {
  const [services, setServices] = useState<RadiologyService[]>([]);
  const [selectedServiceId, setSelectedServiceId] = useState<string>("");
  const [selectedCategory, setSelectedCategory] = useState<string>("all");
  const [searchQuery, setSearchQuery] = useState<string>("");
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const [cityFilter, setCityFilter] = useState<string>("");
  const [sortBy, setSortBy] = useState<"price" | "rating" | "turnaround">("price");

  // Booking Modal State
  const [bookingModal, setBookingModal] = useState<{
    service: RadiologyService;
    offer: DiagnosticOffer;
  } | null>(null);
  const [bookingDate, setBookingDate] = useState<string>("");
  const [bookingSlot, setBookingSlot] = useState<string>("09:00 - 11:00");
  const [submittingBooking, setSubmittingBooking] = useState<boolean>(false);

  const apiBase = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

  useEffect(() => {
    async function loadRadiologyServices() {
      try {
        setLoading(true);
        setError(null);
        const url = cityFilter
          ? `${apiBase}/api/marketplace/radiology/services?city=${encodeURIComponent(cityFilter)}`
          : `${apiBase}/api/marketplace/radiology/services`;

        const res = await fetch(url);
        if (!res.ok) throw new Error("Failed to fetch radiology services");
        const data = await res.json();
        if (data.success && Array.isArray(data.services)) {
          setServices(data.services);
          if (data.services.length > 0 && !selectedServiceId) {
            setSelectedServiceId(data.services[0].id);
          }
        }
      } catch (err: any) {
        console.error("Error loading radiology services:", err);
        setError("Unable to load diagnostic center services. Please retry.");
      } finally {
        setLoading(false);
      }
    }

    loadRadiologyServices();
  }, [apiBase, cityFilter]);

  const RADIOLOGY_CATEGORY_TABS = [
    { key: "all", label: "All Studies" },
    { key: "mri", label: "MRI Scans" },
    { key: "ct_scans", label: "CT Scans" },
    { key: "scans", label: "Ultrasound & Scans" },
    { key: "blood_tests", label: "Core Blood Tests" },
    { key: "radiography", label: "General Radiography" },
  ] as const;

  const filteredServices = useMemo(() => {
    return services.filter((svc) => {
      let catMatch = true;
      if (selectedCategory === "radiography") {
        catMatch = ["xray", "ecg", "spirometry", "audiometry"].includes(svc.sub_category) ||
          svc.name.toLowerCase().includes("x-ray") ||
          svc.name.toLowerCase().includes("ecg");
      } else if (selectedCategory !== "all") {
        catMatch = svc.sub_category === selectedCategory;
      }

      const q = searchQuery.trim().toLowerCase();
      const searchMatch = !q ||
        svc.name.toLowerCase().includes(q) ||
        (svc.description || "").toLowerCase().includes(q) ||
        (svc.sub_category || "").toLowerCase().includes(q);

      return catMatch && searchMatch;
    });
  }, [services, selectedCategory, searchQuery]);

  useEffect(() => {
    if (filteredServices.length > 0) {
      if (!filteredServices.some((s) => s.id === selectedServiceId)) {
        setSelectedServiceId(filteredServices[0].id);
      }
    }
  }, [filteredServices, selectedServiceId]);

  const activeService = useMemo(() => {
    return filteredServices.find((s) => s.id === selectedServiceId) || filteredServices[0] || null;
  }, [filteredServices, selectedServiceId]);

  const sortedOffers = useMemo(() => {
    if (!activeService) return [];
    const list = [...activeService.offers];
    if (sortBy === "price") {
      list.sort((a, b) => a.callmedex_price - b.callmedex_price);
    } else if (sortBy === "rating") {
      list.sort((a, b) => (b.rating ?? 0) - (a.rating ?? 0));
    } else if (sortBy === "turnaround") {
      list.sort((a, b) => a.turnaround_hours - b.turnaround_hours);
    }
    return list;
  }, [activeService, sortBy]);

  const handleBookAppointment = async () => {
    if (!bookingModal || !bookingDate) {
      toast("Please select an appointment date");
      return;
    }

    const token = typeof window !== "undefined" ? localStorage.getItem("token") : null;
    if (!token) {
      toast("Please sign in as a patient to book appointments");
      return;
    }

    setSubmittingBooking(true);
    try {
      const res = await fetch(`${apiBase}/api/bookings`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify({
          provider_id: bookingModal.offer.provider_id || "diagnostic_center",
          provider_type: "organization",
          service_type: "imaging",
          slot_id: `diag|${bookingDate}|${bookingSlot.replace(/\s+/g, "")}`,
          notes: `${bookingModal.service.name} at ${bookingModal.offer.center_name} (${bookingSlot})`,
          // The server re-prices this study from the centre's live offer.
          selected_tests: [bookingModal.service.name],
          total_price: bookingModal.offer.callmedex_price,
        }),
      });

      const data = await res.json();
      if (res.ok && data.success) {
        toast.success(
          `Appointment requested at ${bookingModal.offer.center_name} for ${bookingModal.service.name}`
        );
        setBookingModal(null);
        setBookingDate("");
        if (onBookingCreated) {
          onBookingCreated();
        }
      } else {
        toast.error(data.detail || data.message || "Failed to schedule appointment");
      }
    } catch (e) {
      console.error(e);
      toast.error("Network error while booking appointment");
    } finally {
      setSubmittingBooking(false);
    }
  };

  return (
    <div
      className="card cm-panel"
      style={{
        borderRadius: "var(--cm-radius)",
        border: "1px solid var(--cm-line)",
        padding: "24px",
        marginBottom: "24px",
        boxShadow: "0 2px 10px rgba(0, 0, 0, 0.03)",
      }}
    >
      {/* Header Banner */}
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "flex-start",
          flexWrap: "wrap",
          gap: "16px",
          marginBottom: "20px",
          borderBottom: "1px solid var(--cm-line)",
          paddingBottom: "16px",
        }}
      >
        <div>
          <div
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: "6px",
              padding: "4px 10px",
              borderRadius: "9999px",
              background: "var(--cm-active-surface)",
              color: "var(--cm-active)",
              fontSize: "0.75rem",
              fontWeight: 700,
              marginBottom: "8px",
            }}
          >
            <ShieldCheck size={14} />
            {/* Was "AERB & NABL Certified Imaging Network" -- a regulatory
                claim made on behalf of every listed centre with nothing on
                record behind it. Each centre's own registration number is
                shown on its card when it has one. */}
            <span>Registered Diagnostic Centres</span>
          </div>
          <h3
            style={{
              margin: 0,
              fontSize: "1.25rem",
              fontWeight: 800,
              color: "var(--cm-ink)",
              letterSpacing: "-0.01em",
            }}
          >
            Radiology & Diagnostic Imaging Centers
          </h3>
          <p
            style={{
              margin: "4px 0 0 0",
              fontSize: "0.85rem",
              color: "var(--cm-ink-3)",
            }}
          >
            Compare verified diagnostic centers offering X-Ray, ECG, PFT &amp; specialized scans with transparent center-wise pricing.
          </p>
        </div>

        {/* Filters / Sort / Search */}
        <div style={{ display: "flex", alignItems: "center", gap: "10px", flexWrap: "wrap" }}>
          <div
            style={{
              position: "relative",
              display: "flex",
              alignItems: "center",
            }}
          >
            <Search size={14} style={{ position: "absolute", left: 10, color: "var(--cm-ink-3)" }} />
            <input
              type="text"
              placeholder="Search scans (Brain, Spine, Knee, CBC)..."
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              style={{
                padding: "6px 12px 6px 30px",
                borderRadius: "8px",
                border: "1px solid var(--cm-line)",
                background: "var(--cm-surface-2)",
                fontSize: "0.8rem",
                color: "var(--cm-ink)",
                outline: "none",
                width: "220px",
              }}
            />
          </div>

          <div
            style={{
              display: "flex",
              alignItems: "center",
              gap: "6px",
              padding: "6px 12px",
              borderRadius: "8px",
              border: "1px solid var(--cm-line)",
              background: "var(--cm-surface-2)",
              fontSize: "0.8rem",
            }}
          >
            <Filter size={14} style={{ color: "var(--cm-ink-3)" }} />
            <select
              value={sortBy}
              onChange={(e) => setSortBy(e.target.value as any)}
              style={{
                border: "none",
                background: "transparent",
                color: "var(--cm-ink)",
                fontWeight: 600,
                cursor: "pointer",
                outline: "none",
                fontSize: "0.8rem",
              }}
            >
              <option value="price">Sort: Lowest Price</option>
              <option value="rating">Sort: Highest Rating</option>
              <option value="turnaround">Sort: Fastest Reports</option>
            </select>
          </div>
        </div>
      </div>

      {loading ? (
        <div style={{ padding: "40px", textAlign: "center", color: "var(--cm-ink-3)" }}>
          <Activity
            size={28}
            className="animate-spin"
            style={{ margin: "0 auto 10px", color: "var(--cm-active)" }}
          />
          <p style={{ margin: 0, fontSize: "0.9rem", fontWeight: 600 }}>
            Loading diagnostic imaging services &amp; verified center rates...
          </p>
        </div>
      ) : error ? (
        <div
          style={{
            padding: "20px",
            backgroundColor: "var(--cm-urgent-surface)",
            color: "var(--cm-urgent)",
            borderRadius: "8px",
            fontSize: "0.85rem",
          }}
        >
          {error}
        </div>
      ) : (
        <>
          {/* Category Pills Navigation */}
          <div
            style={{
              display: "flex",
              gap: "6px",
              overflowX: "auto",
              paddingBottom: "10px",
              marginBottom: "10px",
              scrollbarWidth: "none",
            }}
          >
            {RADIOLOGY_CATEGORY_TABS.map((cat) => {
              const isCatActive = selectedCategory === cat.key;
              const count = services.filter((s) => {
                if (cat.key === "all") return true;
                if (cat.key === "radiography") {
                  return ["xray", "ecg", "spirometry", "audiometry"].includes(s.sub_category) ||
                    s.name.toLowerCase().includes("x-ray") ||
                    s.name.toLowerCase().includes("ecg");
                }
                return s.sub_category === cat.key;
              }).length;

              return (
                <button
                  key={cat.key}
                  type="button"
                  onClick={() => setSelectedCategory(cat.key)}
                  style={{
                    padding: "5px 14px",
                    borderRadius: "9999px",
                    border: isCatActive
                      ? "1px solid var(--cm-navy)"
                      : "1px solid rgba(226, 232, 240, 0.8)",
                    background: isCatActive ? "var(--cm-navy)" : "rgba(255, 255, 255, 0.7)",
                    backdropFilter: "blur(8px)",
                    WebkitBackdropFilter: "blur(8px)",
                    color: isCatActive ? "#ffffff" : "var(--cm-ink-2)",
                    fontWeight: 700,
                    fontSize: "0.78rem",
                    cursor: "pointer",
                    whiteSpace: "nowrap",
                    display: "flex",
                    alignItems: "center",
                    gap: "6px",
                    transition: "all 0.15s ease",
                  }}
                >
                  <span>{cat.label}</span>
                  <span
                    style={{
                      fontSize: "0.7rem",
                      padding: "1px 6px",
                      borderRadius: "9999px",
                      background: isCatActive ? "rgba(255, 255, 255, 0.25)" : "var(--cm-surface-3)",
                      color: isCatActive ? "#ffffff" : "var(--cm-ink-3)",
                      fontWeight: 800,
                    }}
                  >
                    {count}
                  </span>
                </button>
              );
            })}
          </div>

          {/* Service Tabs Rail */}
          {filteredServices.length === 0 ? (
            <div style={{ padding: "24px", textAlign: "center", color: "var(--cm-ink-3)", fontSize: "0.88rem" }}>
              No diagnostic studies match "{searchQuery}" in this category.
            </div>
          ) : (
            <div
              style={{
                display: "flex",
                gap: "8px",
                overflowX: "auto",
                paddingBottom: "12px",
                marginBottom: "16px",
                scrollbarWidth: "thin",
              }}
            >
              {filteredServices.map((svc) => {
                const isSelected = svc.id === selectedServiceId;
                return (
                  <button
                    key={svc.id}
                    type="button"
                    onClick={() => setSelectedServiceId(svc.id)}
                    style={{
                      padding: "8px 16px",
                      borderRadius: "9999px",
                      border: isSelected
                        ? "1px solid var(--cm-navy)"
                        : "1px solid rgba(226, 232, 240, 0.8)",
                      background: isSelected ? "var(--cm-navy)" : "rgba(255, 255, 255, 0.7)",
                      backdropFilter: "blur(8px)",
                      WebkitBackdropFilter: "blur(8px)",
                      color: isSelected ? "#ffffff" : "var(--cm-ink-2)",
                      fontWeight: 700,
                      fontSize: "0.82rem",
                      cursor: "pointer",
                      whiteSpace: "nowrap",
                      display: "flex",
                      alignItems: "center",
                      gap: "8px",
                      transition: "all 0.15s ease",
                    }}
                  >
                    <span>{svc.name}</span>
                    <span
                      style={{
                        fontSize: "0.75rem",
                        padding: "2px 8px",
                        borderRadius: "9999px",
                        background: isSelected
                          ? "rgba(255, 255, 255, 0.2)"
                          : svc.offers_count > 0
                          ? "var(--cm-done-surface)"
                          : "var(--cm-surface-3)",
                        color: isSelected
                          ? "#ffffff"
                          : svc.offers_count > 0
                          ? "var(--cm-done)"
                          : "var(--cm-ink-3)",
                        fontWeight: 800,
                      }}
                    >
                      {svc.offers_count > 0
                        ? `${svc.offers_count} Center${svc.offers_count > 1 ? "s" : ""} · ₹${svc.min_price}`
                        : "No centre yet"}
                    </span>
                  </button>
                );
              })}
            </div>
          )}

          {/* Active Service Summary Bar */}
          {activeService && (
            <div
              style={{
                backgroundColor: "rgba(255, 255, 255, 0.7)",
                backdropFilter: "blur(8px)",
                WebkitBackdropFilter: "blur(8px)",
                borderRadius: "10px",
                border: "1px solid rgba(226, 232, 240, 0.8)",
                padding: "14px 18px",
                marginBottom: "20px",
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
                flexWrap: "wrap",
                gap: "12px",
              }}
            >
              <div>
                <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
                  <h4
                    style={{
                      margin: 0,
                      fontSize: "1rem",
                      fontWeight: 800,
                      color: "var(--cm-ink)",
                    }}
                  >
                    {activeService.name}
                  </h4>
                  <span
                    style={{
                      fontSize: "0.72rem",
                      padding: "2px 8px",
                      borderRadius: "6px",
                      background: "var(--cm-surface-3)",
                      color: "var(--cm-ink-2)",
                      fontWeight: 600,
                    }}
                  >
                    {activeService.typical_turnaround_hours}h Report Turnaround
                  </span>
                </div>
                <p
                  style={{
                    margin: "4px 0 0 0",
                    fontSize: "0.8rem",
                    color: "var(--cm-ink-3)",
                    maxWidth: "650px",
                  }}
                >
                  {activeService.description}
                </p>
                {activeService.preparation && (
                  <p
                    style={{
                      margin: "4px 0 0 0",
                      fontSize: "0.78rem",
                      color: "var(--cm-active)",
                      fontWeight: 600,
                    }}
                  >
                    Preparation: {activeService.preparation}
                  </p>
                )}
              </div>

              <div style={{ textAlign: "right" }}>
                <div style={{ fontSize: "0.78rem", color: "var(--cm-ink-3)" }}>
                  Indicative market rate: ₹{activeService.benchmark_mrp}
                </div>
                <div
                  style={{
                    fontSize: "0.85rem",
                    color: activeService.offers_count > 0 ? "var(--cm-done)" : "var(--cm-ink-3)",
                    fontWeight: 700,
                  }}
                >
                  {activeService.offers_count > 0
                    ? `Save up to ₹${activeService.max_savings} at Registered Centers`
                    : "Awaiting diagnostic center price publishing"}
                </div>
              </div>
            </div>
          )}

          {/* Diagnostic Centers Comparison Grid */}
          {sortedOffers.length === 0 ? (
            <div
              style={{
                textAlign: "center",
                padding: "48px 24px",
                backgroundColor: "var(--cm-surface-2)",
                borderRadius: "12px",
                border: "1px dashed var(--cm-line)",
              }}
            >
              <div
                style={{
                  display: "inline-flex",
                  alignItems: "center",
                  justifyContent: "center",
                  width: "52px",
                  height: "52px",
                  borderRadius: "50%",
                  backgroundColor: "var(--cm-surface)",
                  color: "var(--cm-ink-3)",
                  marginBottom: "14px",
                  border: "1px solid var(--cm-line)",
                }}
              >
                <Building2 size={26} />
              </div>
              <h4
                style={{
                  margin: "0 0 6px 0",
                  fontSize: "1.05rem",
                  fontWeight: 800,
                  color: "var(--cm-ink)",
                }}
              >
                No registered diagnostic centers offering this test yet
              </h4>
              <p
                style={{
                  margin: "0 auto",
                  fontSize: "0.85rem",
                  color: "var(--cm-ink-3)",
                  maxWidth: "520px",
                  lineHeight: "1.5",
                }}
              >
                Only genuine registered diagnostic centers that have verified their credentials and revealed their prices appear here. Diagnostic partners can register this test and publish pricing from their Organization Dashboard.
              </p>
            </div>
          ) : (
            <div
              style={{
                display: "grid",
                gridTemplateColumns: "repeat(auto-fill, minmax(320px, 1fr))",
                gap: "16px",
              }}
            >
              {sortedOffers.map((offer) => (
                <div
                  key={offer.provider_id}
                  className="cm-card cm-card--interactive"
                  style={{
                    backgroundColor: "rgba(255, 255, 255, 0.8)",
                    backdropFilter: "blur(12px)",
                    WebkitBackdropFilter: "blur(12px)",
                    borderRadius: "12px",
                    border: "1px solid rgba(255, 255, 255, 0.9)",
                    boxShadow: "0 4px 16px rgba(2, 132, 199, 0.06)",
                    padding: "18px",
                    display: "flex",
                    flexDirection: "column",
                    justifyContent: "space-between",
                    transition: "transform 0.15s ease, box-shadow 0.15s ease",
                  }}
                >
                  <div>
                    {/* Top Row: Center Name & Accreditation */}
                    <div
                      style={{
                        display: "flex",
                        justifyContent: "space-between",
                        alignItems: "flex-start",
                        gap: "8px",
                        marginBottom: "10px",
                      }}
                    >
                      <div>
                        <div style={{ display: "flex", alignItems: "center", gap: "6px" }}>
                          <Building2 size={16} style={{ color: "var(--cm-navy)" }} />
                          <h5
                            style={{
                              margin: 0,
                              fontSize: "1rem",
                              fontWeight: 800,
                              color: "var(--cm-ink)",
                            }}
                          >
                            {offer.center_name}
                          </h5>
                        </div>
                        {/* Was `offer.accreditation`, which the API filled
                            with "NABL Accredited Diagnostic Center" for every
                            centre regardless of whether any such accreditation
                            was on record. Only the registration number the
                            centre actually entered is shown now. */}
                        {offer.license_number && (
                          <span
                            style={{
                              display: "inline-block",
                              fontSize: "0.72rem",
                              color: "var(--cm-ink-3)",
                              marginTop: "2px",
                            }}
                          >
                            Reg. {offer.license_number}
                          </span>
                        )}
                      </div>

                      {/* No badge for an unrated centre. The API used to
                          send 4.9 or 4.7 depending only on verification
                          status, which put a near-perfect score on a real
                          business nobody had reviewed. */}
                      {offer.rating !== null && offer.rating !== undefined && (
                        <div
                          style={{
                            display: "flex",
                            alignItems: "center",
                            gap: "3px",
                            backgroundColor: "var(--cm-surface-2)",
                            padding: "3px 8px",
                            borderRadius: "6px",
                            fontSize: "0.78rem",
                            fontWeight: 700,
                            color: "var(--cm-ink)",
                          }}
                        >
                          <Star size={13} style={{ fill: "var(--cm-warn)", color: "var(--cm-warn)" }} />
                          <span>{offer.rating}</span>
                          <span style={{ fontSize: "0.7rem", color: "var(--cm-ink-3)", fontWeight: 400 }}>
                            ({offer.reviews_count})
                          </span>
                        </div>
                      )}
                    </div>

                    {/* Address & Equipment */}
                    <div
                      style={{
                        fontSize: "0.78rem",
                        color: "var(--cm-ink-3)",
                        display: "flex",
                        alignItems: "center",
                        gap: "4px",
                        marginBottom: "6px",
                      }}
                    >
                      <MapPin size={13} style={{ color: "var(--cm-ink-3)" }} />
                      <span>{offer.address}</span>
                    </div>

                    {/* Was `offer.equipment_type`, which named specific
                        hardware ("Schiller 12-Channel ... Electrocardiograph")
                        the platform has no record of any centre owning.
                        Opening hours are something the centre did enter. */}
                    {offer.operating_hours && (
                      <div
                        style={{
                          fontSize: "0.75rem",
                          color: "var(--cm-ink-2)",
                          backgroundColor: "var(--cm-surface-2)",
                          padding: "6px 10px",
                          borderRadius: "6px",
                          marginBottom: "12px",
                          border: "1px solid var(--cm-line)",
                        }}
                      >
                        <strong>Open:</strong> {offer.operating_hours}
                      </div>
                    )}
                  </div>

                  {/* Pricing & Booking Footer */}
                  <div
                    style={{
                      borderTop: "1px dashed var(--cm-line)",
                      paddingTop: "12px",
                      marginTop: "8px",
                    }}
                  >
                    <div
                      style={{
                        display: "flex",
                        justifyContent: "space-between",
                        alignItems: "flex-end",
                        marginBottom: "12px",
                      }}
                    >
                      <div>
                        <div
                          style={{
                            fontSize: "0.75rem",
                            color: "var(--cm-ink-3)",
                            textDecoration: "line-through",
                          }}
                        >
                          MRP ₹{offer.mrp}
                        </div>
                        <div
                          style={{
                            fontSize: "1.25rem",
                            fontWeight: 900,
                            color: "var(--cm-navy)",
                            lineHeight: "1.2",
                          }}
                        >
                          ₹{offer.callmedex_price}
                        </div>
                        <div
                          style={{
                            fontSize: "0.72rem",
                            color: "var(--cm-done)",
                            fontWeight: 600,
                          }}
                        >
                          {offer.savings > 0 ? `Save ₹${offer.savings} with CallMedex` : "Direct Center Price"}
                        </div>
                      </div>

                      <div style={{ textAlign: "right" }}>
                        <div
                          style={{
                            fontSize: "0.72rem",
                            color: "var(--cm-ink-3)",
                            display: "flex",
                            alignItems: "center",
                            gap: "3px",
                            justifyContent: "flex-end",
                            marginBottom: "4px",
                          }}
                        >
                          <Clock size={12} />
                          <span>Report in {offer.turnaround_hours}h</span>
                        </div>
                        <span
                          style={{
                            fontSize: "0.7rem",
                            color: "var(--cm-active)",
                            fontWeight: 600,
                          }}
                        >
                          Verified Walk-In / Slot
                        </span>
                      </div>
                    </div>

                    <button
                      type="button"
                      onClick={() =>
                        setBookingModal({
                          service: activeService,
                          offer,
                        })
                      }
                      style={{
                        width: "100%",
                        padding: "10px",
                        borderRadius: "8px",
                        border: "none",
                        background: "var(--cm-navy)",
                        color: "#ffffff",
                        fontSize: "0.85rem",
                        fontWeight: 700,
                        cursor: "pointer",
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "center",
                        gap: "6px",
                        transition: "opacity 0.15s ease",
                      }}
                      onMouseEnter={(e) => (e.currentTarget.style.opacity = "0.9")}
                      onMouseLeave={(e) => (e.currentTarget.style.opacity = "1")}
                    >
                      <span>Book Center Appointment</span>
                      <ChevronRight size={16} />
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}
        </>
      )}

      {/* Booking Modal */}
      {bookingModal && (
        <div
          style={{
            position: "fixed",
            top: 0,
            left: 0,
            right: 0,
            bottom: 0,
            backgroundColor: "rgba(11, 19, 41, 0.75)",
            backdropFilter: "blur(12px)",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            zIndex: 1000,
            padding: "16px",
          }}
          onClick={() => setBookingModal(null)}
        >
          <div
            onClick={(e) => e.stopPropagation()}
            style={{
              background: "linear-gradient(135deg, #0b1329 0%, #172554 100%)",
              borderRadius: "20px",
              padding: "26px",
              width: "100%",
              maxWidth: "500px",
              boxShadow: "0 25px 60px -12px rgba(0,0,0,0.85), 0 0 35px rgba(56, 189, 248, 0.2)",
              border: "1px solid rgba(56, 189, 248, 0.3)",
              color: "#f8fafc",
            }}
          >
            <div
              style={{
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
                marginBottom: "18px",
              }}
            >
              <div style={{ display: "flex", alignItems: "center", gap: "10px" }}>
                <div
                  style={{
                    width: 36,
                    height: 36,
                    borderRadius: 10,
                    background: "rgba(2, 132, 199, 0.2)",
                    border: "1px solid rgba(56, 189, 248, 0.4)",
                    display: "grid",
                    placeItems: "center",
                    color: "#38bdf8",
                  }}
                >
                  <Activity size={20} />
                </div>
                <h3
                  style={{
                    margin: 0,
                    fontSize: "1.15rem",
                    fontWeight: 800,
                    color: "#ffffff",
                  }}
                >
                  Schedule Center Appointment
                </h3>
              </div>
              <button
                type="button"
                onClick={() => setBookingModal(null)}
                style={{
                  background: "rgba(255, 255, 255, 0.08)",
                  border: "1px solid rgba(255, 255, 255, 0.12)",
                  borderRadius: "50%",
                  width: 30,
                  height: 30,
                  cursor: "pointer",
                  color: "#94a3b8",
                  display: "grid",
                  placeItems: "center",
                }}
              >
                <X size={18} />
              </button>
            </div>

            {/* Selected Service & Center Card */}
            <div
              style={{
                background: "rgba(15, 23, 42, 0.7)",
                borderRadius: "12px",
                padding: "16px",
                marginBottom: "18px",
                border: "1px solid rgba(56, 189, 248, 0.2)",
              }}
            >
              <div
                style={{
                  fontSize: "0.95rem",
                  fontWeight: 800,
                  color: "#ffffff",
                  marginBottom: "4px",
                }}
              >
                {bookingModal.service.name}
              </div>
              <div
                style={{
                  fontSize: "0.85rem",
                  color: "#38bdf8",
                  fontWeight: 700,
                  marginBottom: "4px",
                  display: "flex",
                  alignItems: "center",
                  gap: 6,
                }}
              >
                <Building2 size={14} />
                {bookingModal.offer.center_name}
              </div>
              <div
                style={{
                  fontSize: "0.78rem",
                  color: "#94a3b8",
                  marginBottom: "12px",
                  display: "flex",
                  alignItems: "center",
                  gap: 6,
                }}
              >
                <MapPin size={13} />
                {bookingModal.offer.address}
              </div>
              <div
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                  borderTop: "1px solid rgba(255, 255, 255, 0.1)",
                  paddingTop: "10px",
                }}
              >
                <span style={{ fontSize: "0.82rem", color: "#94a3b8" }}>
                  CallMedex Rate:
                </span>
                <span
                  style={{
                    fontSize: "1.2rem",
                    fontWeight: 900,
                    color: "#4ade80",
                    display: "flex",
                    alignItems: "center",
                    gap: 6,
                  }}
                >
                  ₹{bookingModal.offer.callmedex_price}
                  {bookingModal.offer.mrp > bookingModal.offer.callmedex_price && (
                    <span style={{ fontSize: "0.8rem", color: "#64748b", textDecoration: "line-through", fontWeight: 500 }}>
                      ₹{bookingModal.offer.mrp}
                    </span>
                  )}
                </span>
              </div>
            </div>

            {/* Date Selection */}
            <div style={{ marginBottom: "16px" }}>
              <label
                style={{
                  display: "block",
                  fontSize: "0.82rem",
                  fontWeight: 700,
                  color: "#e2e8f0",
                  marginBottom: "6px",
                }}
              >
                Preferred Date
              </label>
              <input
                type="date"
                min={new Date().toISOString().split("T")[0]}
                value={bookingDate}
                onChange={(e) => setBookingDate(e.target.value)}
                style={{
                  width: "100%",
                  padding: "10px 14px",
                  borderRadius: "10px",
                  border: "1px solid rgba(255, 255, 255, 0.15)",
                  fontSize: "0.9rem",
                  background: "rgba(15, 23, 42, 0.8)",
                  color: "#ffffff",
                  outline: "none",
                  boxSizing: "border-box",
                }}
                required
              />
            </div>

            {/* Slot Selection */}
            <div style={{ marginBottom: "22px" }}>
              <label
                style={{
                  display: "block",
                  fontSize: "0.82rem",
                  fontWeight: 700,
                  color: "#e2e8f0",
                  marginBottom: "8px",
                }}
              >
                Preferred Time Window
              </label>
              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr", gap: "8px" }}>
                {["08:00 - 11:00", "11:00 - 14:00", "15:00 - 18:00"].map((slot) => {
                  const isSlotSelected = bookingSlot === slot;
                  return (
                    <button
                      key={slot}
                      type="button"
                      onClick={() => setBookingSlot(slot)}
                      style={{
                        padding: "10px 6px",
                        borderRadius: "10px",
                        border: isSlotSelected
                          ? "1.5px solid #38bdf8"
                          : "1px solid rgba(255, 255, 255, 0.1)",
                        background: isSlotSelected
                          ? "rgba(2, 132, 199, 0.25)"
                          : "rgba(15, 23, 42, 0.6)",
                        color: isSlotSelected ? "#38bdf8" : "#94a3b8",
                        fontSize: "0.78rem",
                        fontWeight: 700,
                        cursor: "pointer",
                        transition: "all 0.15s ease",
                      }}
                    >
                      {slot}
                    </button>
                  );
                })}
              </div>
            </div>

            {/* Action Buttons */}
            <div style={{ display: "flex", gap: "12px" }}>
              <button
                type="button"
                onClick={() => setBookingModal(null)}
                style={{
                  flex: 1,
                  padding: "12px",
                  borderRadius: "10px",
                  border: "1px solid rgba(255, 255, 255, 0.15)",
                  background: "rgba(255, 255, 255, 0.06)",
                  color: "#cbd5e1",
                  fontWeight: 700,
                  fontSize: "0.85rem",
                  cursor: "pointer",
                }}
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={handleBookAppointment}
                disabled={!bookingDate || submittingBooking}
                style={{
                  flex: 1.6,
                  padding: "12px",
                  borderRadius: "10px",
                  border: "none",
                  background: "linear-gradient(135deg, #0284c7 0%, #2563eb 100%)",
                  boxShadow: "0 4px 15px rgba(2, 132, 199, 0.4)",
                  color: "#ffffff",
                  fontWeight: 800,
                  fontSize: "0.88rem",
                  cursor: !bookingDate || submittingBooking ? "not-allowed" : "pointer",
                  opacity: !bookingDate || submittingBooking ? 0.6 : 1,
                }}
              >
                {submittingBooking ? "Confirming..." : "Confirm Center Slot"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
