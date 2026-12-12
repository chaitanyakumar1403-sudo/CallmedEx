"use client";

import { useEffect, useState, useRef } from "react";
import { usePathname } from "next/navigation";
import Link from "next/link";
import { Bell, CheckCircle2, Clock, MapPin, DollarSign, X, Menu, User as UserIcon, LogOut, LayoutDashboard, Home, Sparkles, Globe } from "lucide-react";
import { api } from "@/lib/api";

interface UserData {
  full_name: string;
  role: string;
}

interface NotificationItem {
  id: string;
  title: string;
  message: string;
  time: string;
  type: "booking" | "dispatch" | "payout";
  read: boolean;
}

/** A row as the notifications table stores it. */
interface RawNotification {
  id: string;
  title: string;
  body: string;
  data?: Record<string, unknown> | null;
  status?: string;
  created_at?: string;
}

function relativeTime(iso?: string): string {
  if (!iso) return "";
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return "";
  const mins = Math.floor((Date.now() - then) / 60_000);
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins}m ago`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) return `${hours}h ago`;
  return `${Math.floor(hours / 24)}d ago`;
}

function toNotificationItem(row: RawNotification): NotificationItem {
  const data = row.data || {};
  // The icon follows what the notification is about. Every dispatch alert
  // carries its dispatch_id; payment receipts carry an amount.
  const type: NotificationItem["type"] = data.dispatch_id
    ? "dispatch"
    : data.amount != null
    ? "payout"
    : "booking";

  return {
    id: row.id,
    title: row.title,
    message: row.body,
    time: relativeTime(row.created_at),
    type,
    read: row.status === "read",
  };
}

export default function SmartNavbar() {
  const [user, setUser] = useState<UserData | null>(null);
  const [showNotifications, setShowNotifications] = useState(false);
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const [notifications, setNotifications] = useState<NotificationItem[]>([]);
  const dropdownRef = useRef<HTMLDivElement>(null);
  const pathname = usePathname();

  useEffect(() => {
    const stored = localStorage.getItem("user");
    if (stored) {
      try {
        setUser(JSON.parse(stored));
      } catch {
        setUser(null);
      }
    }
  }, [pathname]);

  // Close mobile menu on page change
  useEffect(() => {
    setMobileMenuOpen(false);
    setShowNotifications(false);
  }, [pathname]);

  // The bell shows what the backend actually recorded for THIS user. It used
  // to render three invented notifications — a booking by a patient who does
  // not exist, and a settlement that was never paid — while every real alert
  // the platform writes (provider assigned, phlebotomist arrived, no provider
  // available) was displayed nowhere at all.
  useEffect(() => {
    if (!user) {
      setNotifications([]);
      return;
    }

    let cancelled = false;

    async function load() {
      try {
        const res = await api.get<{ notifications: RawNotification[] }>(
          "/communications/notifications?limit=20"
        );
        if (!cancelled) {
          setNotifications((res.notifications || []).map(toNotificationItem));
        }
      } catch {
        // An unreachable notifications endpoint must never break the navbar,
        // which every authenticated page renders. An empty bell is honest.
      }
    }

    load();
    const timer = setInterval(load, 60_000);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [user, pathname]);

  // Click outside to close notification dropdown
  useEffect(() => {
    function handleClickOutside(event: MouseEvent) {
      if (dropdownRef.current && !dropdownRef.current.contains(event.target as Node)) {
        setShowNotifications(false);
      }
    }
    if (showNotifications) {
      document.addEventListener("mousedown", handleClickOutside);
    }
    return () => {
      document.removeEventListener("mousedown", handleClickOutside);
    };
  }, [showNotifications]);

  const handleLogout = () => {
    localStorage.removeItem("token");
    localStorage.removeItem("user");
    window.location.href = "/auth/login";
  };

  const getDashboardLink = () => {
    if (!user) return "/";
    const slug = user.role === "processing_center" ? "processing-center" : user.role;
    return `/dashboard/${slug}`;
  };

  const roleLabel: Record<string, string> = {
    patient: "Patient",
    doctor: "Doctor",
    nurse: "Nurse",
    dietitian: "Dietitian",
    physiotherapist: "Physiotherapist",
    organization: "Organization",
    pharmacy: "Pharmacy",
    phlebotomist: "Phlebotomist",
    admin: "Admin",
    supervisor: "Supervisor",
    staff: "Staff",
    processing_center: "Diagnostic Centre",
  };

  const unreadCount = notifications.filter((n) => !n.read).length;

  const markAllAsRead = async () => {
    const unread = notifications.filter((n) => !n.read);
    setNotifications(notifications.map((n) => ({ ...n, read: true })));
    // Each one is marked server-side too, or the badge comes straight back on
    // the next poll. A failure here is not worth interrupting the user for —
    // the next fetch simply shows it unread again.
    await Promise.allSettled(
      unread.map((n) => api.post(`/communications/notifications/${n.id}/read`))
    );
  };

  return (
    <nav className="navbar" style={{ position: "relative" }}>
      <div className="navbar__wide-container">
        <div className="navbar__brand-nav-group">
          <Link href={getDashboardLink()} className="navbar__logo" style={{ display: "flex", alignItems: "center" }}>
            <img src="/logo-nav.png" alt="CallMedex Logo" width={68} height={55} decoding="async" style={{ height: "55px", width: "auto", objectFit: "contain" }} />
          </Link>
          <ul className="navbar__nav--unified">
            <li><Link href="/about">About</Link></li>
            {/* Patient-facing booking links; providers, organisations and
                admins only get About. */}
            {(!user || user.role === "patient") && (
              <>
                <li><Link href="/packages">Health Packages</Link></li>
                <li><Link href="/diagnostics">Book a Test</Link></li>
                <li><Link href="/consultation">Consultation</Link></li>
                <li><Link href="/pharmacy">Pharmacy</Link></li>
                <li>
                  <Link
                    href="/home-services"
                    style={{
                      display: "inline-flex",
                      alignItems: "center",
                      gap: "5px",
                      color: "inherit",
                      textDecoration: "none",
                    }}
                  >
                    <Sparkles size={13} style={{ color: "#38bdf8" }} />
                    <span>Home Services</span>
                  </Link>
                </li>
                <li>
                  <Link
                    href="/nri-consultation"
                    style={{
                      display: "inline-flex",
                      alignItems: "center",
                      gap: "5px",
                      color: "inherit",
                      textDecoration: "none",
                    }}
                  >
                    <Globe size={13} style={{ color: "#0284c7" }} />
                    <span>NRI Consultation</span>
                  </Link>
                </li>
              </>
            )}
          </ul>
        </div>
        <div className="navbar__actions" style={{ alignItems: "center", gap: 12, marginLeft: "auto" }}>
          {user ? (
            <>
              {/* Notification Bell with Live Unread Badge */}
              <div style={{ position: "relative" }} ref={dropdownRef}>
                <button
                  type="button"
                  onClick={() => setShowNotifications(!showNotifications)}
                  style={{
                    background: "#f8fafc",
                    border: "1px solid #cbd5e1",
                    borderRadius: "10px",
                    padding: "8px",
                    cursor: "pointer",
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "center",
                    color: "#0f172a",
                    position: "relative",
                    minWidth: "40px",
                    minHeight: "40px",
                    boxShadow: "0 1px 3px rgba(0, 0, 0, 0.08)",
                    transition: "all 0.2s ease",
                  }}
                  aria-label="View notifications"
                >
                  <Bell size={19} style={{ color: "#0f172a" }} />
                  {unreadCount > 0 && (
                    <span
                      style={{
                        position: "absolute",
                        top: -4,
                        right: -4,
                        background: "#ef4444",
                        color: "#ffffff",
                        fontSize: "0.68rem",
                        fontWeight: 800,
                        minWidth: "18px",
                        height: "18px",
                        padding: "0 4px",
                        borderRadius: "9999px",
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "center",
                        border: "2px solid #ffffff",
                        boxShadow: "0 2px 6px rgba(239, 68, 68, 0.4)",
                      }}
                    >
                      {unreadCount}
                    </span>
                  )}
                </button>

                {/* Notifications Dropdown Modal */}
                {showNotifications && (
                  <div
                    style={{
                      position: "absolute",
                      right: 0,
                      top: "calc(100% + 10px)",
                      width: "340px",
                      background: "#ffffff",
                      borderRadius: "14px",
                      boxShadow: "0 20px 25px -5px rgba(0, 0, 0, 0.2), 0 10px 10px -5px rgba(0, 0, 0, 0.08)",
                      border: "1px solid var(--cm-line)",
                      zIndex: 100,
                      overflow: "hidden",
                      color: "var(--cm-ink)",
                    }}
                  >
                    <div
                      style={{
                        padding: "14px 16px",
                        background: "var(--cm-navy)",
                        color: "#ffffff",
                        display: "flex",
                        justifyContent: "space-between",
                        alignItems: "center",
                      }}
                    >
                      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                        <span style={{ fontWeight: 700, fontSize: "0.9rem" }}>Notifications</span>
                        {unreadCount > 0 && (
                          <span
                            style={{
                              background: "var(--cm-urgent)",
                              color: "#ffffff",
                              fontSize: "0.68rem",
                              fontWeight: 800,
                              padding: "2px 6px",
                              borderRadius: "999px",
                            }}
                          >
                            {unreadCount} New
                          </span>
                        )}
                      </div>
                      {unreadCount > 0 && (
                        <button
                          type="button"
                          onClick={markAllAsRead}
                          style={{
                            background: "transparent",
                            border: "none",
                            color: "#94a3b8",
                            fontSize: "0.75rem",
                            cursor: "pointer",
                          }}
                        >
                          Mark all as read
                        </button>
                      )}
                    </div>

                    <div style={{ maxHeight: "300px", overflowY: "auto" }}>
                      {notifications.length === 0 && (
                        <div
                          style={{
                            padding: "24px 16px",
                            textAlign: "center",
                            fontSize: "var(--cm-text-xs)",
                            color: "var(--cm-ink-3)",
                          }}
                        >
                          No notifications yet.
                        </div>
                      )}
                      {notifications.map((n) => (
                        <div
                          key={n.id}
                          style={{
                            padding: "12px 16px",
                            borderBottom: "1px solid var(--cm-line)",
                            background: n.read ? "#ffffff" : "var(--cm-surface-2)",
                            display: "flex",
                            gap: 12,
                          }}
                        >
                          <div
                            style={{
                              width: "32px",
                              height: "32px",
                              borderRadius: "8px",
                              background:
                                n.type === "booking"
                                  ? "var(--cm-active-surface)"
                                  : n.type === "dispatch"
                                  ? "var(--cm-done-surface)"
                                  : "var(--cm-waiting-surface)",
                              color:
                                n.type === "booking"
                                  ? "var(--cm-active)"
                                  : n.type === "dispatch"
                                  ? "var(--cm-done)"
                                  : "var(--cm-waiting)",
                              display: "flex",
                              alignItems: "center",
                              justifyContent: "center",
                              flexShrink: 0,
                            }}
                          >
                            {n.type === "booking" ? (
                              <Clock size={16} />
                            ) : n.type === "dispatch" ? (
                              <MapPin size={16} />
                            ) : (
                              <DollarSign size={16} />
                            )}
                          </div>
                          <div style={{ flex: 1 }}>
                            <div style={{ fontWeight: 700, fontSize: "var(--cm-text-xs)", color: "var(--cm-ink)" }}>
                              {n.title}
                            </div>
                            <div style={{ fontSize: "var(--cm-text-xs)", color: "var(--cm-ink-2)", marginTop: 2, lineHeight: 1.4 }}>
                              {n.message}
                            </div>
                            <div style={{ fontSize: "0.7rem", color: "var(--cm-ink-3)", marginTop: 4 }}>
                              {n.time}
                            </div>
                          </div>
                        </div>
                      ))}
                    </div>

                    <div
                      style={{
                        padding: "10px",
                        textAlign: "center",
                        background: "var(--cm-surface-2)",
                        borderTop: "1px solid var(--cm-line)",
                        fontSize: "var(--cm-text-xs)",
                      }}
                    >
                      <Link
                        href={getDashboardLink()}
                        style={{ color: "var(--cm-active)", fontWeight: 700, textDecoration: "none" }}
                      >
                        Go to {roleLabel[user.role] || "User"} Command Center
                      </Link>
                    </div>
                  </div>
                )}
              </div>

              {user.role === "patient" ? (
                <Link
                  href="/dashboard/patient"
                  className="cm-btn cm-btn--sm"
                  style={{
                    display: "flex",
                    alignItems: "center",
                    gap: 7,
                    background: "linear-gradient(135deg, #0284c7 0%, #0369a1 100%)",
                    border: "1px solid rgba(56, 189, 248, 0.5)",
                    borderRadius: 8,
                    color: "#ffffff",
                    fontWeight: 700,
                    fontSize: "0.82rem",
                    padding: "6px 14px",
                    boxShadow: "0 2px 10px rgba(2, 132, 199, 0.35)",
                    textDecoration: "none",
                    cursor: "pointer",
                  }}
                  title="Open My Dashboard"
                >
                  <LayoutDashboard size={15} style={{ color: "#ffffff" }} />
                  <span>My Dashboard</span>
                </Link>
              ) : (
                <Link href={getDashboardLink()} className="cm-btn cm-btn--secondary cm-btn--sm" style={{ display: "flex", alignItems: "center", gap: 6 }}>
                  <span style={{ fontSize: "0.75rem", backgroundColor: "var(--cm-active)", color: "white", padding: "2px 6px", borderRadius: 4, fontWeight: 700 }}>
                    {roleLabel[user.role] || user.role}
                  </span>
                  {user.full_name?.split(" ")[0] || "User"}
                </Link>
              )}
              <button onClick={handleLogout} className="cm-btn cm-btn--primary cm-btn--sm" style={{ backgroundColor: "var(--cm-urgent)", borderColor: "var(--cm-urgent)" }}>
                Logout
              </button>
            </>
          ) : (
            <>
              <Link href="/auth/login" className="cm-btn cm-btn--secondary cm-btn--sm">Login</Link>
              <Link href="/auth/signup" className="cm-btn cm-btn--primary cm-btn--sm">Sign Up</Link>
            </>
          )}
        </div>

        {/* Mobile Hamburger Toggle */}
        <button
          className="navbar__hamburger"
          aria-label={mobileMenuOpen ? "Close menu" : "Open menu"}
          onClick={() => setMobileMenuOpen(!mobileMenuOpen)}
          style={{
            background: "transparent",
            border: "none",
            color: "#0f172a",
            cursor: "pointer",
            padding: "8px",
            minWidth: "44px",
            minHeight: "44px",
            alignItems: "center",
            justifyContent: "center",
          }}
        >
          {mobileMenuOpen ? <X size={24} /> : <Menu size={24} />}
        </button>
      </div>

      {/* Mobile Responsive Navigation Drawer */}
      {mobileMenuOpen && (
        <div
          style={{
            position: "absolute",
            top: "100%",
            left: 0,
            right: 0,
            background: "var(--cm-surface)",
            borderBottom: "2px solid var(--cm-navy)",
            boxShadow: "0 10px 25px -5px rgba(0, 0, 0, 0.15)",
            padding: "20px 24px",
            zIndex: 99,
          }}
        >
          <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
            <Link
              href="/about"
              style={{
                padding: "12px 14px",
                borderRadius: "var(--cm-radius-sm)",
                color: "var(--cm-ink)",
                fontWeight: 700,
                fontSize: "var(--cm-text-sm)",
                textDecoration: "none",
                background: "var(--cm-surface-2)",
                minHeight: "44px",
                display: "flex",
                alignItems: "center",
              }}
            >
              About CallMedex
            </Link>
            {(!user || user.role === "patient") && (
              <>
                <Link
                  href="/packages"
                  style={{
                    padding: "12px 14px",
                    borderRadius: "var(--cm-radius-sm)",
                    color: "var(--cm-ink)",
                    fontWeight: 700,
                    fontSize: "var(--cm-text-sm)",
                    textDecoration: "none",
                    background: "var(--cm-surface-2)",
                    minHeight: "44px",
                    display: "flex",
                    alignItems: "center",
                  }}
                >
                  Health Packages
                </Link>
                <Link
                  href="/diagnostics"
                  style={{
                    padding: "12px 14px",
                    borderRadius: "var(--cm-radius-sm)",
                    color: "var(--cm-ink)",
                    fontWeight: 700,
                    fontSize: "var(--cm-text-sm)",
                    textDecoration: "none",
                    background: "var(--cm-surface-2)",
                    minHeight: "44px",
                    display: "flex",
                    alignItems: "center",
                  }}
                >
                  Book a Test (Diagnostics)
                </Link>
                <Link
                  href="/consultation"
                  style={{
                    padding: "12px 14px",
                    borderRadius: "var(--cm-radius-sm)",
                    color: "var(--cm-ink)",
                    fontWeight: 700,
                    fontSize: "var(--cm-text-sm)",
                    textDecoration: "none",
                    background: "var(--cm-surface-2)",
                    minHeight: "44px",
                    display: "flex",
                    alignItems: "center",
                  }}
                >
                  Video Consultation
                </Link>
                <Link
                  href="/pharmacy"
                  style={{
                    padding: "12px 14px",
                    borderRadius: "var(--cm-radius-sm)",
                    color: "var(--cm-ink)",
                    fontWeight: 700,
                    fontSize: "var(--cm-text-sm)",
                    textDecoration: "none",
                    background: "var(--cm-surface-2)",
                    minHeight: "44px",
                    display: "flex",
                    alignItems: "center",
                  }}
                >
                  Prescription Pharmacy
                </Link>
                <Link
                  href="/home-services"
                  style={{
                    padding: "12px 14px",
                    borderRadius: "var(--cm-radius-sm)",
                    color: "var(--cm-ink)",
                    fontWeight: 700,
                    fontSize: "var(--cm-text-sm)",
                    textDecoration: "none",
                    background: "var(--cm-surface-2)",
                    minHeight: "44px",
                    display: "flex",
                    alignItems: "center",
                    gap: "8px",
                  }}
                >
                  <Sparkles size={16} style={{ color: "var(--cm-active)" }} />
                  Home Services Directory
                </Link>
                <Link
                  href="/nri-consultation"
                  style={{
                    padding: "12px 14px",
                    borderRadius: "var(--cm-radius-sm)",
                    color: "var(--cm-ink)",
                    fontWeight: 700,
                    fontSize: "var(--cm-text-sm)",
                    textDecoration: "none",
                    background: "var(--cm-surface-2)",
                    minHeight: "44px",
                    display: "flex",
                    alignItems: "center",
                    gap: "8px",
                  }}
                >
                  <Globe size={16} style={{ color: "#0284c7" }} />
                  NRI Global Consultation
                </Link>
              </>
            )}

            <div style={{ borderTop: "1px solid var(--cm-line)", paddingTop: 16, marginTop: 4, display: "flex", flexDirection: "column", gap: 10 }}>
              {user ? (
                <>
                  <Link
                    href={getDashboardLink()}
                    className="cm-btn cm-btn--primary cm-btn--lg"
                    style={{ width: "100%", justifyContent: "center" }}
                  >
                    {user.role === "patient" ? "Open My Dashboard" : `Open ${roleLabel[user.role] || "User"} Dashboard`}
                  </Link>
                  <button
                    onClick={handleLogout}
                    className="cm-btn cm-btn--secondary cm-btn--lg"
                    style={{ width: "100%", justifyContent: "center", color: "var(--cm-urgent)", borderColor: "var(--cm-urgent)" }}
                  >
                    <LogOut size={16} /> Logout ({user.full_name?.split(" ")[0]})
                  </button>
                </>
              ) : (
                <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
                  <Link href="/auth/login" className="cm-btn cm-btn--secondary cm-btn--lg" style={{ justifyContent: "center" }}>
                    Login
                  </Link>
                  <Link href="/auth/signup" className="cm-btn cm-btn--primary cm-btn--lg" style={{ justifyContent: "center" }}>
                    Sign Up
                  </Link>
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </nav>
  );
}
