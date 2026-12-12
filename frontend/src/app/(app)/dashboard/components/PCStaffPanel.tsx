"use client";

import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { customConfirm } from "@/lib/customConfirm";
import { pcAPI } from "@/lib/api";
import {
  Users,
  UserPlus,
  ShieldCheck,
  FlaskConical,
  Mail,
  Phone,
  CheckCircle2,
  XCircle,
  KeyRound,
  Trash2,
  RefreshCw,
  Plus,
  X,
  Shield,
  Copy,
} from "lucide-react";

interface PCStaffPanelProps {
  pcRole?: string;
}

export default function PCStaffPanel({ pcRole = "technician" }: PCStaffPanelProps) {
  const isAdmin = pcRole === "admin";
  const [activeTab, setActiveTab] = useState<"staff" | "phlebotomists">("staff");
  const [staff, setStaff] = useState<any[]>([]);
  const [phlebotomists, setPhlebotomists] = useState<any[]>([]);
  const [phleboBusy, setPhleboBusy] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [showAddModal, setShowAddModal] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [form, setForm] = useState({
    email: "",
    full_name: "",
    mobile: "",
    password: "",
    pc_role: "technician",
  });
  const [newAccountMsg, setNewAccountMsg] = useState<string | null>(null);
  const [credentialModal, setCredentialModal] = useState<{
    isOpen: boolean;
    email: string;
    password: string;
    role: string;
    isReset?: boolean;
  }>({
    isOpen: false,
    email: "",
    password: "",
    role: "",
  });
  const [resetModal, setResetModal] = useState<{
    isOpen: boolean;
    userId: string;
    email: string;
    name: string;
    password: string;
  }>({
    isOpen: false,
    userId: "",
    email: "",
    name: "",
    password: "CallMedex@2026",
  });

  const fetchStaff = useCallback(async () => {
    setLoading(true);
    try {
      const res = await pcAPI.getStaff();
      setStaff(res.staff || []);
      setPhlebotomists(res.phlebotomists || []);
    } catch (e: any) {
      toast.error(e.message || "Failed to load processing center team");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    fetchStaff();
  }, [fetchStaff]);

  const handleAddStaff = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!form.email.trim()) {
      toast.error("Please provide an email address");
      return;
    }

    setSubmitting(true);
    setNewAccountMsg(null);
    try {
      const payload: any = {
        email: form.email.trim().toLowerCase(),
        pc_role: form.pc_role,
      };
      if (form.full_name.trim()) payload.full_name = form.full_name.trim();
      if (form.mobile.trim()) payload.mobile = form.mobile.trim();
      if (form.password.trim()) payload.password = form.password.trim();

      const res = await pcAPI.addStaff(payload);
      const assignedPass = res.temporary_password || form.password || "CallMedex@2026";
      const roleLabel = res.pc_role === "admin" ? "Center Admin" : "Lab Technician";

      toast.success(`Assigned ${res.full_name || res.email} as ${roleLabel}! Initial password: ${assignedPass}`, { duration: 7000 });
      setNewAccountMsg(
        `Staff account ready! Login: ${res.email} | Temporary Password: ${assignedPass}`
      );
      setCredentialModal({
        isOpen: true,
        email: res.email,
        password: assignedPass,
        role: roleLabel,
      });

      setForm({
        email: "",
        full_name: "",
        mobile: "",
        password: "",
        pc_role: "technician",
      });
      setShowAddModal(false);
      fetchStaff();
    } catch (e: any) {
      toast.error(e.message || "Failed to add staff member");
    } finally {
      setSubmitting(false);
    }
  };

  const handleOpenResetPassword = (userId: string, email: string, name: string) => {
    setResetModal({
      isOpen: true,
      userId,
      email,
      name,
      password: "CallMedex@2026",
    });
  };

  const handleExecuteResetPassword = async () => {
    if (!resetModal.userId) return;
    const passToSet = resetModal.password.trim() || "CallMedex@2026";
    try {
      const res = await pcAPI.resetStaffPassword(resetModal.userId, passToSet);
      const finalPass = res.temporary_password || passToSet;
      toast.success(`Password reset for ${resetModal.email}! Temporary password: ${finalPass}`);
      setResetModal((prev) => ({ ...prev, isOpen: false }));
      setCredentialModal({
        isOpen: true,
        email: resetModal.email,
        password: finalPass,
        role: "Staff Member",
        isReset: true,
      });
    } catch (e: any) {
      toast.error(e.message || "Failed to reset staff password");
    }
  };

  const handleRoleToggle = async (userId: string, currentRole: string) => {
    const newRole = currentRole === "admin" ? "technician" : "admin";
    if (
      !(await customConfirm(
        `Switch this staff member's role to ${newRole.toUpperCase()}?`
      ))
    )
      return;

    try {
      await pcAPI.updateStaff(userId, { pc_role: newRole });
      toast.success(`Role updated to ${newRole}`);
      fetchStaff();
    } catch (e: any) {
      toast.error(e.message || "Failed to update staff role");
    }
  };

  const handlePhleboStatus = async (
    userId: string,
    name: string,
    status: "active" | "paused" | "suspended",
  ) => {
    if (
      status !== "active" &&
      !(await customConfirm(
        `${status === "paused" ? "Pause" : "Suspend"} ${name || "this phlebotomist"}? They stop receiving collections, go off duty, and their upcoming unstarted jobs return to your assignment queue.`
      ))
    )
      return;
    setPhleboBusy(userId);
    try {
      const res = await pcAPI.setPhlebotomistStatus(userId, status);
      const moved = res?.jobs_released ? ` ${res.jobs_released} job(s) returned to the queue.` : "";
      toast.success(`${name || "Phlebotomist"} is now ${status}.${moved}`);
      fetchStaff();
    } catch (e: any) {
      toast.error(e.message || "Failed to update phlebotomist");
    } finally {
      setPhleboBusy(null);
    }
  };

  const handleRemovePhlebo = async (userId: string, name: string) => {
    if (
      !(await customConfirm(
        `Remove ${name || "this phlebotomist"} from this centre? Their account and history are kept, but they will no longer receive this centre's collections.`
      ))
    )
      return;
    setPhleboBusy(userId);
    try {
      const res = await pcAPI.removePhlebotomist(userId);
      const moved = res?.jobs_released ? ` ${res.jobs_released} job(s) returned to the queue.` : "";
      toast.success(`${name || "Phlebotomist"} removed from this centre.${moved}`);
      fetchStaff();
    } catch (e: any) {
      toast.error(e.message || "Failed to remove phlebotomist");
    } finally {
      setPhleboBusy(null);
    }
  };

  const handleDeactivateStaff = async (userId: string, name: string) => {
    if (
      !(await customConfirm(
        `Are you sure you want to deactivate ${name || "this staff member"} from this Processing Center?`
      ))
    )
      return;

    try {
      await pcAPI.deleteStaff(userId, false);
      toast.success("Staff member removed from active duty");
      fetchStaff();
    } catch (e: any) {
      toast.error(e.message || "Failed to deactivate staff");
    }
  };

  const handlePermanentRemoveStaff = async (userId: string, name: string, isPhlebo: boolean) => {
    const confirmPrompt = isPhlebo
      ? `Permanently remove phlebotomist ${name || "this member"} from the internal processing center staff directory? Their phlebotomist fleet account will remain intact.`
      : `Permanently delete ${name || "this staff member"} from the processing center roster? This cannot be undone.`;

    if (!(await customConfirm(confirmPrompt))) return;

    try {
      await pcAPI.deleteStaff(userId, true);
      toast.success("Staff record permanently removed");
      fetchStaff();
    } catch (e: any) {
      toast.error(e.message || "Failed to remove staff record");
    }
  };

  // Dedicated counting excluding miscategorized external phlebotomists
  const activeLabStaff = staff.filter((s) => s.is_active && !s.is_phlebotomist);
  const techniciansCount = activeLabStaff.filter((s) => s.pc_role === "technician").length;
  const adminsCount = activeLabStaff.filter((s) => s.pc_role === "admin").length;
  const phleboCount = phlebotomists.length + staff.filter((s) => s.is_phlebotomist).length;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "20px" }}>
      {/* Top Banner & Actions */}
      <div
        style={{
          background: "linear-gradient(135deg, #f8fafc 0%, #f1f5f9 100%)",
          border: "1px solid #e2e8f0",
          borderRadius: "14px",
          padding: "20px 24px",
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          flexWrap: "wrap",
          gap: "16px",
        }}
      >
        <div>
          <div style={{ display: "flex", alignItems: "center", gap: "8px", marginBottom: "4px" }}>
            <Users size={20} color="#0284c7" />
            <h3 style={{ margin: 0, fontSize: "1.1rem", fontWeight: 800, color: "#0f172a" }}>
              Processing Centre Team &amp; Workforce
            </h3>
            <span
              style={{
                fontSize: "0.75rem",
                padding: "2px 8px",
                borderRadius: "999px",
                background: "#e0f2fe",
                color: "#0369a1",
                fontWeight: 700,
              }}
            >
              {staff.length + phlebotomists.length} Total Workforce
            </span>
          </div>
          <p style={{ margin: 0, fontSize: "0.84rem", color: "#64748b" }}>
            Manage internal laboratory technicians and monitor field phlebotomist fleet conducting doorstep specimen collections.
            {!isAdmin && " (Admin permissions required to modify staff roles)"}
          </p>
        </div>

        <div className="cm-pc-actions cm-pc-actions--inline" style={{ display: "flex", alignItems: "center", gap: "10px", flexWrap: "wrap" }}>
          <button
            type="button"
            onClick={fetchStaff}
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: "6px",
              padding: "8px 14px",
              borderRadius: "8px",
              border: "1px solid #cbd5e1",
              background: "#ffffff",
              color: "#475569",
              fontSize: "0.82rem",
              fontWeight: 600,
              cursor: "pointer",
            }}
          >
            <RefreshCw size={13} /> Refresh
          </button>

          {isAdmin && (
            <button
              type="button"
              onClick={() => {
                setShowAddModal(true);
                setNewAccountMsg(null);
              }}
              style={{
                display: "inline-flex",
                alignItems: "center",
                gap: "6px",
                padding: "8px 16px",
                borderRadius: "8px",
                border: "none",
                background: "#0284c7",
                color: "#ffffff",
                fontSize: "0.84rem",
                fontWeight: 700,
                cursor: "pointer",
                boxShadow: "0 2px 6px rgba(2, 132, 199, 0.25)",
              }}
            >
              <UserPlus size={15} /> Add Staff / Technician
            </button>
          )}
        </div>
      </div>

      {/* Metrics Row (4 Cards) */}
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))", gap: "14px" }}>
        <div
          style={{
            background: "#ffffff",
            border: "1px solid #e2e8f0",
            borderRadius: "12px",
            padding: "16px 20px",
          }}
        >
          <div style={{ fontSize: "0.78rem", color: "#64748b", fontWeight: 600, marginBottom: "4px" }}>
            Total Active Staff
          </div>
          <div style={{ fontSize: "1.4rem", fontWeight: 800, color: "#0f172a" }}>
            {activeLabStaff.length}
          </div>
        </div>

        <div
          style={{
            background: "#ffffff",
            border: "1px solid #e2e8f0",
            borderRadius: "12px",
            padding: "16px 20px",
          }}
        >
          <div style={{ fontSize: "0.78rem", color: "#64748b", fontWeight: 600, marginBottom: "4px" }}>
            Lab Technicians
          </div>
          <div style={{ fontSize: "1.4rem", fontWeight: 800, color: "#059669" }}>
            {techniciansCount}
          </div>
        </div>

        <div
          style={{
            background: "#ffffff",
            border: "1px solid #e2e8f0",
            borderRadius: "12px",
            padding: "16px 20px",
          }}
        >
          <div style={{ fontSize: "0.78rem", color: "#64748b", fontWeight: 600, marginBottom: "4px" }}>
            Center Admins
          </div>
          <div style={{ fontSize: "1.4rem", fontWeight: 800, color: "#6366f1" }}>
            {adminsCount}
          </div>
        </div>

        <div
          style={{
            background: "#ffffff",
            border: "1px solid #e2e8f0",
            borderRadius: "12px",
            padding: "16px 20px",
          }}
        >
          <div style={{ fontSize: "0.78rem", color: "#64748b", fontWeight: 600, marginBottom: "4px" }}>
            Field Phlebotomists
          </div>
          <div style={{ fontSize: "1.4rem", fontWeight: 800, color: "#d97706" }}>
            {phleboCount}
          </div>
        </div>
      </div>

      {/* Segmented View Switcher */}
      <div className="cm-pc-seg" style={{ display: "flex", gap: "8px", borderBottom: "1px solid #e2e8f0", paddingBottom: "12px" }}>
        <button
          type="button"
          onClick={() => setActiveTab("staff")}
          style={{
            display: "inline-flex",
            alignItems: "center",
            gap: "8px",
            padding: "8px 18px",
            borderRadius: "999px",
            border: "1px solid",
            borderColor: activeTab === "staff" ? "#0284c7" : "#e2e8f0",
            background: activeTab === "staff" ? "#0284c7" : "#ffffff",
            color: activeTab === "staff" ? "#ffffff" : "#475569",
            fontWeight: 700,
            fontSize: "0.85rem",
            cursor: "pointer",
            transition: "all 0.15s ease",
          }}
        >
          <FlaskConical size={14} /> Laboratory Team ({staff.length})
        </button>

        <button
          type="button"
          onClick={() => setActiveTab("phlebotomists")}
          style={{
            display: "inline-flex",
            alignItems: "center",
            gap: "8px",
            padding: "8px 18px",
            borderRadius: "999px",
            border: "1px solid",
            borderColor: activeTab === "phlebotomists" ? "#d97706" : "#e2e8f0",
            background: activeTab === "phlebotomists" ? "#d97706" : "#ffffff",
            color: activeTab === "phlebotomists" ? "#ffffff" : "#475569",
            fontWeight: 700,
            fontSize: "0.85rem",
            cursor: "pointer",
            transition: "all 0.15s ease",
          }}
        >
          <Users size={14} /> Field Phlebotomists ({phleboCount})
        </button>
      </div>

      {/* Tab 1: Laboratory Staff Directory */}
      {activeTab === "staff" && (
        <div
          style={{
            background: "#ffffff",
            border: "1px solid #e2e8f0",
            borderRadius: "14px",
            overflow: "hidden",
          }}
        >
          <div
            style={{
              padding: "16px 20px",
              borderBottom: "1px solid #f1f5f9",
              fontWeight: 700,
              fontSize: "0.92rem",
              color: "#1e293b",
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
            }}
          >
            <span>Internal Laboratory Directory</span>
            <span style={{ fontSize: "0.78rem", color: "#64748b" }}>
              Role-Based Access: Admin (Full Operations) / Technician (Testing &amp; Intake)
            </span>
          </div>

          {loading ? (
            <div style={{ padding: "40px", textAlign: "center", color: "#64748b" }}>
              Loading team members...
            </div>
          ) : staff.length === 0 ? (
            <div style={{ padding: "40px", textAlign: "center", color: "#64748b" }}>
              <Users size={32} style={{ margin: "0 auto 10px", opacity: 0.4 }} />
              <p style={{ margin: 0, fontWeight: 600 }}>No internal staff members configured yet.</p>
              {isAdmin && (
                <p style={{ fontSize: "0.82rem", marginTop: 4 }}>
                  Click &quot;Add Staff / Technician&quot; above to create or bind a team member.
                </p>
              )}
            </div>
          ) : (
            <div style={{ overflowX: "auto" }}>
              <table className="cm-stack-table" style={{ width: "100%", borderCollapse: "collapse", textAlign: "left", fontSize: "0.85rem" }}>
                <thead>
                  <tr style={{ background: "#f8fafc", color: "#475569", borderBottom: "1px solid #e2e8f0" }}>
                    <th style={{ padding: "12px 18px", fontWeight: 700 }}>Team Member</th>
                    <th style={{ padding: "12px 18px", fontWeight: 700 }}>Email &amp; Contact</th>
                    <th style={{ padding: "12px 18px", fontWeight: 700 }}>Role</th>
                    <th style={{ padding: "12px 18px", fontWeight: 700 }}>Status</th>
                    {isAdmin && <th style={{ padding: "12px 18px", fontWeight: 700, textAlign: "right" }}>Actions</th>}
                  </tr>
                </thead>
                <tbody>
                  {staff.map((s) => {
                    const isPhlebo = Boolean(s.is_phlebotomist || s.system_role === "phlebotomist");
                    const roleTone = isPhlebo
                      ? "#b45309"
                      : s.pc_role === "admin"
                      ? "#6366f1"
                      : "#059669";
                    const roleBg = isPhlebo
                      ? "#fef3c7"
                      : s.pc_role === "admin"
                      ? "#e0e7ff"
                      : "#d1fae5";

                    return (
                      <tr
                        key={s.id || s.user_id}
                        style={{
                          borderBottom: "1px solid #f1f5f9",
                          opacity: s.is_active ? 1 : 0.75,
                          background: isPhlebo ? "#fffbeb" : "transparent",
                        }}
                      >
                        <td style={{ padding: "14px 18px" }}>
                          <div style={{ display: "flex", alignItems: "center", gap: "10px" }}>
                            <div
                              style={{
                                width: 34,
                                height: 34,
                                borderRadius: "50%",
                                background: roleBg,
                                color: roleTone,
                                display: "grid",
                                placeItems: "center",
                                fontWeight: 800,
                                fontSize: "0.85rem",
                              }}
                            >
                              {(s.full_name || s.email || "S").charAt(0).toUpperCase()}
                            </div>
                            <div>
                              <div style={{ fontWeight: 700, color: "#0f172a", display: "flex", alignItems: "center", gap: 6 }}>
                                <span>{s.full_name || "Staff Member"}</span>
                                {isPhlebo && (
                                  <span
                                    style={{
                                      fontSize: "0.68rem",
                                      padding: "1px 6px",
                                      borderRadius: "4px",
                                      background: "#fde68a",
                                      color: "#92400e",
                                      fontWeight: 700,
                                    }}
                                  >
                                    Phlebotomist
                                  </span>
                                )}
                              </div>
                              <div style={{ fontSize: "0.72rem", color: "#94a3b8" }}>
                                ID: {s.user_id?.slice(0, 8)}...
                              </div>
                            </div>
                          </div>
                        </td>

                        <td data-label="Contact" style={{ padding: "14px 18px" }}>
                          <div style={{ display: "flex", alignItems: "center", gap: 6, color: "#334155" }}>
                            <Mail size={13} color="#94a3b8" />
                            <span>{s.email}</span>
                          </div>
                          {s.mobile && (
                            <div style={{ display: "flex", alignItems: "center", gap: 6, color: "#64748b", fontSize: "0.78rem", marginTop: 2 }}>
                              <Phone size={12} color="#94a3b8" />
                              <span>{s.mobile}</span>
                            </div>
                          )}
                        </td>

                        <td data-label="Role" style={{ padding: "14px 18px" }}>
                          <span
                            style={{
                              padding: "3px 10px",
                              borderRadius: "999px",
                              background: roleBg,
                              color: roleTone,
                              fontWeight: 700,
                              fontSize: "0.75rem",
                              display: "inline-flex",
                              alignItems: "center",
                              gap: 4,
                            }}
                          >
                            {isPhlebo ? (
                              <Users size={11} />
                            ) : s.pc_role === "admin" ? (
                              <Shield size={11} />
                            ) : (
                              <FlaskConical size={11} />
                            )}
                            {isPhlebo
                              ? "Phlebotomist (Field Collector)"
                              : s.pc_role === "admin"
                              ? "Center Admin"
                              : "Lab Technician"}
                          </span>
                        </td>

                        <td data-label="Status" style={{ padding: "14px 18px" }}>
                          {s.is_active ? (
                            <span
                              style={{
                                color: "#16a34a",
                                fontWeight: 700,
                                fontSize: "0.75rem",
                                display: "inline-flex",
                                alignItems: "center",
                                gap: 4,
                              }}
                            >
                              <CheckCircle2 size={13} /> Active
                            </span>
                          ) : (
                            <span
                              style={{
                                color: isPhlebo ? "#b45309" : "#94a3b8",
                                fontWeight: 600,
                                fontSize: "0.75rem",
                                display: "inline-flex",
                                alignItems: "center",
                                gap: 4,
                              }}
                            >
                              <XCircle size={13} /> {isPhlebo ? "Inactive (Misassigned)" : "Inactive"}
                            </span>
                          )}
                        </td>

                        {isAdmin && (
                          <td data-label="Actions" style={{ padding: "14px 18px", textAlign: "right" }}>
                            <div style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
                              {!isPhlebo && (
                                <button
                                  type="button"
                                  onClick={() => handleRoleToggle(s.user_id, s.pc_role)}
                                  title={`Switch to ${s.pc_role === "admin" ? "Technician" : "Admin"}`}
                                  style={{
                                    padding: "4px 8px",
                                    borderRadius: 6,
                                    border: "1px solid #cbd5e1",
                                    background: "#ffffff",
                                    color: "#334155",
                                    fontSize: "0.72rem",
                                    fontWeight: 600,
                                    cursor: "pointer",
                                  }}
                                >
                                  Make {s.pc_role === "admin" ? "Technician" : "Admin"}
                                </button>
                              )}

                              {!isPhlebo && s.is_active && (
                                <button
                                  type="button"
                                  onClick={() => handleOpenResetPassword(s.user_id, s.email, s.full_name)}
                                  title="Reset staff login password"
                                  style={{
                                    padding: "4px 8px",
                                    borderRadius: 6,
                                    border: "1px solid #bae6fd",
                                    background: "#f0f9ff",
                                    color: "#0284c7",
                                    fontSize: "0.72rem",
                                    fontWeight: 600,
                                    cursor: "pointer",
                                    display: "inline-flex",
                                    alignItems: "center",
                                    gap: 4,
                                  }}
                                >
                                  <KeyRound size={12} /> Reset Password
                                </button>
                              )}

                              {s.is_active && !isPhlebo && (
                                <button
                                  type="button"
                                  onClick={() => handleDeactivateStaff(s.user_id, s.full_name)}
                                  title="Deactivate staff member"
                                  style={{
                                    padding: "4px 8px",
                                    borderRadius: 6,
                                    border: "1px solid #fecaca",
                                    background: "#fef2f2",
                                    color: "#dc2626",
                                    fontSize: "0.72rem",
                                    fontWeight: 600,
                                    cursor: "pointer",
                                    display: "inline-flex",
                                    alignItems: "center",
                                    gap: 4,
                                  }}
                                >
                                  <Trash2 size={12} /> Deactivate
                                </button>
                              )}

                              {/* Hard purge option for misassigned phlebotomists or inactive ghost entries */}
                              {(isPhlebo || !s.is_active) && (
                                <button
                                  type="button"
                                  onClick={() => handlePermanentRemoveStaff(s.user_id, s.full_name, isPhlebo)}
                                  title={isPhlebo ? "Permanently remove from lab technician list" : "Delete staff record"}
                                  style={{
                                    padding: "4px 10px",
                                    borderRadius: 6,
                                    border: "1px solid #fecaca",
                                    background: "#fef2f2",
                                    color: "#dc2626",
                                    fontSize: "0.72rem",
                                    fontWeight: 700,
                                    cursor: "pointer",
                                    display: "inline-flex",
                                    alignItems: "center",
                                    gap: 4,
                                  }}
                                >
                                  <Trash2 size={12} /> {isPhlebo ? "Purge Misassigned" : "Permanently Delete"}
                                </button>
                              )}
                            </div>
                          </td>
                        )}
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {/* Tab 2: Field Phlebotomists Fleet */}
      {activeTab === "phlebotomists" && (
        <div
          style={{
            background: "#ffffff",
            border: "1px solid #e2e8f0",
            borderRadius: "14px",
            overflow: "hidden",
          }}
        >
          <div
            style={{
              padding: "16px 20px",
              borderBottom: "1px solid #f1f5f9",
              fontWeight: 700,
              fontSize: "0.92rem",
              color: "#1e293b",
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
            }}
          >
            <div>
              <span>Sample Collection Fleet (Field Phlebotomists)</span>
              <p style={{ margin: "4px 0 0 0", fontSize: "0.78rem", color: "#64748b", fontWeight: 400 }}>
                Doorstep collectors operating in this processing centre&apos;s city sector. Specimens collected by them arrive at your intake desk for scanning.
              </p>
            </div>
            <span
              style={{
                fontSize: "0.75rem",
                padding: "3px 10px",
                borderRadius: "999px",
                background: "#fef3c7",
                color: "#b45309",
                fontWeight: 700,
              }}
            >
              {phleboCount} Bound Collectors
            </span>
          </div>

          {loading ? (
            <div style={{ padding: "40px", textAlign: "center", color: "#64748b" }}>
              Loading phlebotomist fleet...
            </div>
          ) : phleboCount === 0 ? (
            <div style={{ padding: "40px", textAlign: "center", color: "#64748b" }}>
              <Users size={32} style={{ margin: "0 auto 10px", opacity: 0.4 }} />
              <p style={{ margin: 0, fontWeight: 600 }}>No active field phlebotomists currently assigned to this centre.</p>
              <p style={{ fontSize: "0.82rem", marginTop: 4 }}>
                When patients book home sample collections in your city, certified phlebotomists are dispatched and their specimens routed to your intake desk.
              </p>
            </div>
          ) : (
            <div style={{ overflowX: "auto" }}>
              <table className="cm-stack-table" style={{ width: "100%", borderCollapse: "collapse", textAlign: "left", fontSize: "0.85rem" }}>
                <thead>
                  <tr style={{ background: "#f8fafc", color: "#475569", borderBottom: "1px solid #e2e8f0" }}>
                    <th style={{ padding: "12px 18px", fontWeight: 700 }}>Collector Name</th>
                    <th style={{ padding: "12px 18px", fontWeight: 700 }}>Email &amp; Contact</th>
                    <th style={{ padding: "12px 18px", fontWeight: 700 }}>Role</th>
                    <th style={{ padding: "12px 18px", fontWeight: 700 }}>Field Duty Status</th>
                    <th style={{ padding: "12px 18px", fontWeight: 700 }}>Verification</th>
                  </tr>
                </thead>
                <tbody>
                  {/* Render bound phlebotomists */}
                  {phlebotomists.map((p) => (
                    <tr key={p.user_id} style={{ borderBottom: "1px solid #f1f5f9" }}>
                      <td style={{ padding: "14px 18px" }}>
                        <div style={{ display: "flex", alignItems: "center", gap: "10px" }}>
                          <div
                            style={{
                              width: 34,
                              height: 34,
                              borderRadius: "50%",
                              background: "#fef3c7",
                              color: "#b45309",
                              display: "grid",
                              placeItems: "center",
                              fontWeight: 800,
                              fontSize: "0.85rem",
                            }}
                          >
                            {(p.full_name || p.email || "P").charAt(0).toUpperCase()}
                          </div>
                          <div>
                            <div style={{ fontWeight: 700, color: "#0f172a" }}>
                              {p.full_name || "Field Phlebotomist"}
                            </div>
                            <div style={{ fontSize: "0.72rem", color: "#94a3b8" }}>
                              ID: {p.user_id?.slice(0, 8)}...
                            </div>
                          </div>
                        </div>
                      </td>

                      <td data-label="Contact" style={{ padding: "14px 18px" }}>
                        <div style={{ display: "flex", alignItems: "center", gap: 6, color: "#334155" }}>
                          <Mail size={13} color="#94a3b8" />
                          <span>{p.email}</span>
                        </div>
                        {p.mobile && (
                          <div style={{ display: "flex", alignItems: "center", gap: 6, color: "#64748b", fontSize: "0.78rem", marginTop: 2 }}>
                            <Phone size={12} color="#94a3b8" />
                            <span>{p.mobile}</span>
                          </div>
                        )}
                      </td>

                      <td data-label="Role" style={{ padding: "14px 18px" }}>
                        <span
                          style={{
                            padding: "3px 10px",
                            borderRadius: "999px",
                            background: "#fef3c7",
                            color: "#b45309",
                            fontWeight: 700,
                            fontSize: "0.75rem",
                            display: "inline-flex",
                            alignItems: "center",
                            gap: 4,
                          }}
                        >
                          <Users size={11} /> Field Phlebotomist
                        </span>
                      </td>

                      <td data-label="Field duty" style={{ padding: "14px 18px" }}>
                        {p.on_duty ? (
                          <span
                            style={{
                              color: "#16a34a",
                              fontWeight: 700,
                              fontSize: "0.75rem",
                              display: "inline-flex",
                              alignItems: "center",
                              gap: 4,
                            }}
                          >
                            <CheckCircle2 size={13} /> On Duty / In Field
                          </span>
                        ) : (
                          <span
                            style={{
                              color: "#64748b",
                              fontWeight: 600,
                              fontSize: "0.75rem",
                              display: "inline-flex",
                              alignItems: "center",
                              gap: 4,
                            }}
                          >
                            <XCircle size={13} /> Off Duty
                          </span>
                        )}
                      </td>

                      <td data-label="Verification" style={{ padding: "14px 18px" }}>
                        <span
                          style={{
                            padding: "2px 8px",
                            borderRadius: "999px",
                            background: "#dcfce7",
                            color: "#166534",
                            fontSize: "0.72rem",
                            fontWeight: 700,
                          }}
                        >
                          {p.verification_status || "Verified"}
                        </span>
                        {p.pc_status && p.pc_status !== "active" && (
                          <span
                            style={{
                              marginLeft: 6,
                              padding: "2px 8px",
                              borderRadius: "999px",
                              background: p.pc_status === "suspended" ? "#fee2e2" : "#fef3c7",
                              color: p.pc_status === "suspended" ? "#b91c1c" : "#b45309",
                              fontSize: "0.72rem",
                              fontWeight: 700,
                              textTransform: "capitalize",
                            }}
                          >
                            {p.pc_status}
                          </span>
                        )}
                        {isAdmin && (
                          <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginTop: 8 }}>
                            {(p.pc_status || "active") === "active" ? (
                              <>
                                <button type="button" disabled={phleboBusy === p.user_id}
                                  onClick={() => handlePhleboStatus(p.user_id, p.full_name, "paused")}
                                  style={{ minHeight: 36, padding: "6px 12px", borderRadius: 8, border: "1px solid #fcd34d", background: "#fffbeb", color: "#b45309", fontWeight: 700, fontSize: "0.75rem", cursor: "pointer" }}>
                                  Pause
                                </button>
                                <button type="button" disabled={phleboBusy === p.user_id}
                                  onClick={() => handlePhleboStatus(p.user_id, p.full_name, "suspended")}
                                  style={{ minHeight: 36, padding: "6px 12px", borderRadius: 8, border: "1px solid #fca5a5", background: "#fef2f2", color: "#b91c1c", fontWeight: 700, fontSize: "0.75rem", cursor: "pointer" }}>
                                  Suspend
                                </button>
                              </>
                            ) : (
                              <button type="button" disabled={phleboBusy === p.user_id}
                                onClick={() => handlePhleboStatus(p.user_id, p.full_name, "active")}
                                style={{ minHeight: 36, padding: "6px 12px", borderRadius: 8, border: "1px solid #86efac", background: "#f0fdf4", color: "#166534", fontWeight: 700, fontSize: "0.75rem", cursor: "pointer" }}>
                                Resume
                              </button>
                            )}
                            <button type="button" disabled={phleboBusy === p.user_id}
                              onClick={() => handleRemovePhlebo(p.user_id, p.full_name)}
                              style={{ minHeight: 36, padding: "6px 12px", borderRadius: 8, border: "1px solid #cbd5e1", background: "#ffffff", color: "#475569", fontWeight: 700, fontSize: "0.75rem", cursor: "pointer" }}>
                              Remove
                            </button>
                          </div>
                        )}
                      </td>
                    </tr>
                  ))}

                  {/* Render any misassigned phlebo from staff list in the fleet view as well */}
                  {staff
                    .filter((s) => s.is_phlebotomist || s.system_role === "phlebotomist")
                    .filter((s) => !phlebotomists.some((p) => p.user_id === s.user_id))
                    .map((s) => (
                      <tr key={`extra-${s.user_id}`} style={{ borderBottom: "1px solid #f1f5f9" }}>
                        <td style={{ padding: "14px 18px" }}>
                          <div style={{ display: "flex", alignItems: "center", gap: "10px" }}>
                            <div
                              style={{
                                width: 34,
                                height: 34,
                                borderRadius: "50%",
                                background: "#fef3c7",
                                color: "#b45309",
                                display: "grid",
                                placeItems: "center",
                                fontWeight: 800,
                                fontSize: "0.85rem",
                              }}
                            >
                              {(s.full_name || s.email || "P").charAt(0).toUpperCase()}
                            </div>
                            <div>
                              <div style={{ fontWeight: 700, color: "#0f172a" }}>
                                {s.full_name || "Field Phlebotomist"}
                              </div>
                              <div style={{ fontSize: "0.72rem", color: "#94a3b8" }}>
                                ID: {s.user_id?.slice(0, 8)}...
                              </div>
                            </div>
                          </div>
                        </td>

                        <td data-label="Contact" style={{ padding: "14px 18px" }}>
                          <div style={{ display: "flex", alignItems: "center", gap: 6, color: "#334155" }}>
                            <Mail size={13} color="#94a3b8" />
                            <span>{s.email}</span>
                          </div>
                          {s.mobile && (
                            <div style={{ display: "flex", alignItems: "center", gap: 6, color: "#64748b", fontSize: "0.78rem", marginTop: 2 }}>
                              <Phone size={12} color="#94a3b8" />
                              <span>{s.mobile}</span>
                            </div>
                          )}
                        </td>

                        <td data-label="Role" style={{ padding: "14px 18px" }}>
                          <span
                            style={{
                              padding: "3px 10px",
                              borderRadius: "999px",
                              background: "#fef3c7",
                              color: "#b45309",
                              fontWeight: 700,
                              fontSize: "0.75rem",
                              display: "inline-flex",
                              alignItems: "center",
                              gap: 4,
                            }}
                          >
                            <Users size={11} /> Field Phlebotomist
                          </span>
                        </td>

                        <td data-label="Field duty" style={{ padding: "14px 18px" }}>
                          <span
                            style={{
                              color: "#16a34a",
                              fontWeight: 700,
                              fontSize: "0.75rem",
                              display: "inline-flex",
                              alignItems: "center",
                              gap: 4,
                            }}
                          >
                            <CheckCircle2 size={13} /> Active Fleet
                          </span>
                        </td>

                        <td data-label="Verification" style={{ padding: "14px 18px" }}>
                          <span
                            style={{
                              padding: "2px 8px",
                              borderRadius: "999px",
                              background: "#dcfce7",
                              color: "#166534",
                              fontSize: "0.72rem",
                              fontWeight: 700,
                            }}
                          >
                            Verified
                          </span>
                        </td>
                      </tr>
                    ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {/* Add Staff Modal */}
      {showAddModal && (
        <div
          style={{
            position: "fixed",
            inset: 0,
            background: "rgba(15, 23, 42, 0.6)",
            backdropFilter: "blur(4px)",
            display: "grid",
            placeItems: "center",
            zIndex: 9999,
            padding: "20px",
          }}
        >
          <div
            style={{
              background: "#ffffff",
              borderRadius: "16px",
              padding: "24px",
              width: "100%",
              maxWidth: "500px",
              boxShadow: "0 20px 25px -5px rgba(0, 0, 0, 0.1), 0 10px 10px -5px rgba(0, 0, 0, 0.04)",
            }}
          >
            <div
              style={{
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
                marginBottom: "16px",
              }}
            >
              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <div
                  style={{
                    padding: "6px",
                    borderRadius: "8px",
                    background: "#e0f2fe",
                    color: "#0284c7",
                  }}
                >
                  <UserPlus size={18} />
                </div>
                <h4 style={{ margin: 0, fontSize: "1.05rem", fontWeight: 800, color: "#0f172a" }}>
                  Provision Staff / Technician
                </h4>
              </div>
              <button
                type="button"
                onClick={() => setShowAddModal(false)}
                style={{
                  background: "none",
                  border: "none",
                  cursor: "pointer",
                  color: "#64748b",
                }}
              >
                <X size={18} />
              </button>
            </div>

            <p style={{ margin: "0 0 16px 0", fontSize: "0.82rem", color: "#64748b", lineHeight: 1.5 }}>
              Staff accounts are created with role <strong>processing_center</strong> and activated instantly without MOU requirement.
            </p>

            {newAccountMsg && (
              <div
                style={{
                  background: "#f0fdf4",
                  border: "1px solid #bbf7d0",
                  borderRadius: "8px",
                  padding: "10px 14px",
                  marginBottom: "16px",
                  fontSize: "0.82rem",
                  color: "#166534",
                  fontWeight: 600,
                }}
              >
                {newAccountMsg}
              </div>
            )}

            <form onSubmit={handleAddStaff} style={{ display: "flex", flexDirection: "column", gap: "12px" }}>
              <div>
                <label style={{ display: "block", fontSize: "0.78rem", fontWeight: 700, color: "#334155", marginBottom: 4 }}>
                  Email Address *
                </label>
                <input
                  type="email"
                  required
                  placeholder="technician@callmedex.com"
                  value={form.email}
                  onChange={(e) => setForm({ ...form, email: e.target.value })}
                  style={{
                    width: "100%",
                    padding: "8px 12px",
                    borderRadius: "8px",
                    border: "1px solid #cbd5e1",
                    fontSize: "0.85rem",
                  }}
                />
              </div>

              <div>
                <label style={{ display: "block", fontSize: "0.78rem", fontWeight: 700, color: "#334155", marginBottom: 4 }}>
                  Full Name
                </label>
                <input
                  type="text"
                  placeholder="e.g. Ramesh Varma"
                  value={form.full_name}
                  onChange={(e) => setForm({ ...form, full_name: e.target.value })}
                  style={{
                    width: "100%",
                    padding: "8px 12px",
                    borderRadius: "8px",
                    border: "1px solid #cbd5e1",
                    fontSize: "0.85rem",
                  }}
                />
              </div>

              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "12px" }}>
                <div>
                  <label style={{ display: "block", fontSize: "0.78rem", fontWeight: 700, color: "#334155", marginBottom: 4 }}>
                    Role *
                  </label>
                  <select
                    value={form.pc_role}
                    onChange={(e) => setForm({ ...form, pc_role: e.target.value })}
                    style={{
                      width: "100%",
                      padding: "8px 12px",
                      borderRadius: "8px",
                      border: "1px solid #cbd5e1",
                      fontSize: "0.85rem",
                    }}
                  >
                    <option value="technician">Lab Technician</option>
                    <option value="admin">Center Admin</option>
                  </select>
                </div>

                <div>
                  <label style={{ display: "block", fontSize: "0.78rem", fontWeight: 700, color: "#334155", marginBottom: 4 }}>
                    Mobile Number
                  </label>
                  <input
                    type="tel"
                    placeholder="10-digit mobile"
                    value={form.mobile}
                    onChange={(e) => setForm({ ...form, mobile: e.target.value })}
                    style={{
                      width: "100%",
                      padding: "8px 12px",
                      borderRadius: "8px",
                      border: "1px solid #cbd5e1",
                      fontSize: "0.85rem",
                    }}
                  />
                </div>
              </div>

              <div>
                <label style={{ display: "block", fontSize: "0.78rem", fontWeight: 700, color: "#334155", marginBottom: 4 }}>
                  Initial Password (Optional)
                </label>
                <div style={{ position: "relative", display: "flex", alignItems: "center" }}>
                  <input
                    type="text"
                    placeholder="Default: CallMedex@2026"
                    value={form.password}
                    onChange={(e) => setForm({ ...form, password: e.target.value })}
                    style={{
                      width: "100%",
                      padding: "8px 80px 8px 12px",
                      borderRadius: "8px",
                      border: "1px solid #cbd5e1",
                      fontSize: "0.85rem",
                      fontFamily: "monospace",
                    }}
                  />
                  <button
                    type="button"
                    onClick={() => {
                      const rnd = Math.floor(1000 + Math.random() * 9000);
                      setForm({ ...form, password: `CallMedex@${rnd}` });
                    }}
                    style={{
                      position: "absolute",
                      right: "6px",
                      fontSize: "11px",
                      fontWeight: 700,
                      background: "#e0f2fe",
                      color: "#0284c7",
                      border: "1px solid #bae6fd",
                      borderRadius: "4px",
                      padding: "3px 6px",
                      cursor: "pointer",
                    }}
                  >
                    ⚡ Random
                  </button>
                </div>
                <span style={{ fontSize: "0.72rem", color: "#94a3b8" }}>
                  If left blank, CallMedex@2026 will be assigned as initial password.
                </span>
              </div>

              <div className="cm-pc-actions" style={{ display: "flex", justifyContent: "flex-end", gap: "10px", marginTop: "12px" }}>
                <button
                  type="button"
                  onClick={() => setShowAddModal(false)}
                  style={{
                    padding: "8px 16px",
                    borderRadius: "8px",
                    border: "1px solid #cbd5e1",
                    background: "#ffffff",
                    color: "#475569",
                    fontSize: "0.85rem",
                    fontWeight: 600,
                    cursor: "pointer",
                  }}
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={submitting}
                  style={{
                    padding: "8px 18px",
                    borderRadius: "8px",
                    border: "none",
                    background: "#0284c7",
                    color: "#ffffff",
                    fontSize: "0.85rem",
                    fontWeight: 700,
                    cursor: submitting ? "not-allowed" : "pointer",
                  }}
                >
                  {submitting ? "Provisioning..." : "Provision Staff Account"}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* ─── Credentials Modal ─────────────────────────────── */}
      {credentialModal.isOpen && (
        <div
          style={{
            position: "fixed",
            inset: 0,
            background: "rgba(15, 23, 42, 0.75)",
            backdropFilter: "blur(5px)",
            display: "grid",
            placeItems: "center",
            zIndex: 9999,
            padding: "16px",
          }}
        >
          <div
            style={{
              background: "#ffffff",
              borderRadius: "16px",
              maxWidth: "500px",
              width: "100%",
              padding: "26px",
              boxShadow: "0 25px 50px -12px rgba(0, 0, 0, 0.25)",
              border: "1px solid #e2e8f0",
            }}
          >
            <div style={{ display: "flex", alignItems: "center", gap: "12px", marginBottom: "16px" }}>
              <div
                style={{
                  width: 42,
                  height: 42,
                  borderRadius: "50%",
                  background: "#ecfdf5",
                  border: "1px solid #a7f3d0",
                  display: "grid",
                  placeItems: "center",
                  color: "#059669",
                }}
              >
                <ShieldCheck size={22} />
              </div>
              <div>
                <h3 style={{ margin: 0, fontSize: "1.1rem", fontWeight: 800, color: "#0f172a" }}>
                  {credentialModal.isReset ? "Password Reset Successful" : "Staff Credentials Created"}
                </h3>
                <p style={{ margin: "2px 0 0", fontSize: "0.8rem", color: "#64748b" }}>
                  Share these credentials with the team member to log in to CallMedex.
                </p>
              </div>
            </div>

            <div
              style={{
                background: "#f8fafc",
                border: "1px solid #e2e8f0",
                borderRadius: "12px",
                padding: "14px",
                marginBottom: "18px",
                display: "flex",
                flexDirection: "column",
                gap: "10px",
              }}
            >
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", fontSize: "0.82rem" }}>
                <span style={{ color: "#64748b", fontWeight: 600 }}>Role</span>
                <span
                  style={{
                    background: "#e0f2fe",
                    color: "#0369a1",
                    padding: "2px 8px",
                    borderRadius: "999px",
                    fontSize: "0.75rem",
                    fontWeight: 800,
                  }}
                >
                  {credentialModal.role}
                </span>
              </div>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", fontSize: "0.84rem" }}>
                <span style={{ color: "#64748b", fontWeight: 600 }}>Email</span>
                <strong style={{ color: "#0f172a", fontFamily: "monospace", fontSize: "0.88rem" }}>{credentialModal.email}</strong>
              </div>

              {/* Password Display */}
              <div
                style={{
                  marginTop: "4px",
                  background: "#ffffff",
                  border: "1px solid #cbd5e1",
                  padding: "10px 12px",
                  borderRadius: "8px",
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                }}
              >
                <div>
                  <div style={{ fontSize: "0.7rem", color: "#64748b", fontWeight: 700, textTransform: "uppercase" }}>
                    Temporary Password
                  </div>
                  <div style={{ fontSize: "1.05rem", fontWeight: 800, fontFamily: "monospace", color: "#0f172a", letterSpacing: "0.05em" }}>
                    {credentialModal.password}
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => {
                    navigator.clipboard.writeText(credentialModal.password);
                    toast.success("Password copied to clipboard!");
                  }}
                  style={{
                    padding: "5px 9px",
                    fontSize: "0.74rem",
                    fontWeight: 700,
                    borderRadius: "6px",
                    border: "1px solid #0284c7",
                    background: "#e0f2fe",
                    color: "#0284c7",
                    cursor: "pointer",
                    display: "inline-flex",
                    alignItems: "center",
                    gap: "4px",
                  }}
                >
                  <Copy size={12} /> Copy Password
                </button>
              </div>

              <div style={{ fontSize: "0.74rem", color: "#64748b", marginTop: "2px" }}>
                🌐 Login URL:{" "}
                <strong style={{ color: "#0284c7" }}>
                  {typeof window !== "undefined" ? window.location.origin : ""}/auth/login
                </strong>
              </div>
            </div>

            <div style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
              <button
                type="button"
                onClick={() => {
                  const loginUrl = `${window.location.origin}/auth/login`;
                  const text = `🏥 CallMedex — Processing Centre Access Credentials
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
👤 Role: ${credentialModal.role}
📧 Login Email: ${credentialModal.email}
🔑 Temporary Password: ${credentialModal.password}
🌐 Login URL: ${loginUrl}
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
ℹ️ Instructions: Log in at the URL above. You can change your password anytime in the dashboard under Account Settings.`;
                  navigator.clipboard.writeText(text);
                  toast.success("All credentials copied to clipboard!");
                }}
                style={{
                  width: "100%",
                  padding: "11px",
                  borderRadius: "10px",
                  border: "none",
                  background: "linear-gradient(135deg, #0284c7 0%, #0369a1 100%)",
                  color: "#ffffff",
                  fontWeight: 800,
                  fontSize: "0.85rem",
                  cursor: "pointer",
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "center",
                  gap: "8px",
                }}
              >
                <Copy size={15} /> Copy All Credentials (Ready to Send)
              </button>
              <button
                type="button"
                onClick={() => setCredentialModal((prev) => ({ ...prev, isOpen: false }))}
                style={{
                  width: "100%",
                  padding: "9px",
                  borderRadius: "8px",
                  border: "1px solid #cbd5e1",
                  background: "#f1f5f9",
                  color: "#334155",
                  fontWeight: 700,
                  fontSize: "0.82rem",
                  cursor: "pointer",
                }}
              >
                Done
              </button>
            </div>
          </div>
        </div>
      )}

      {/* ─── Reset Password Modal ─────────────────────────────── */}
      {resetModal.isOpen && (
        <div
          style={{
            position: "fixed",
            inset: 0,
            background: "rgba(15, 23, 42, 0.75)",
            backdropFilter: "blur(5px)",
            display: "grid",
            placeItems: "center",
            zIndex: 9999,
            padding: "16px",
          }}
        >
          <div
            style={{
              background: "#ffffff",
              borderRadius: "16px",
              maxWidth: "440px",
              width: "100%",
              padding: "24px",
              boxShadow: "0 25px 50px -12px rgba(0, 0, 0, 0.25)",
              border: "1px solid #e2e8f0",
            }}
          >
            <div style={{ display: "flex", alignItems: "center", gap: "10px", marginBottom: "14px" }}>
              <div
                style={{
                  width: 38,
                  height: 38,
                  borderRadius: "50%",
                  background: "#e0f2fe",
                  border: "1px solid #bae6fd",
                  display: "grid",
                  placeItems: "center",
                  color: "#0284c7",
                }}
              >
                <KeyRound size={18} />
              </div>
              <div>
                <h3 style={{ margin: 0, fontSize: "1.05rem", fontWeight: 800, color: "#0f172a" }}>
                  Reset Staff Password
                </h3>
                <p style={{ margin: "2px 0 0", fontSize: "0.78rem", color: "#64748b" }}>
                  Set a new password for {resetModal.name || resetModal.email}.
                </p>
              </div>
            </div>

            <div style={{ background: "#f8fafc", padding: "10px 12px", borderRadius: "8px", border: "1px solid #e2e8f0", marginBottom: "16px" }}>
              <div style={{ fontSize: "0.8rem", color: "#475569" }}>
                Staff Email: <strong style={{ color: "#0f172a" }}>{resetModal.email}</strong>
              </div>
            </div>

            <div style={{ marginBottom: "18px" }}>
              <label style={{ display: "block", fontSize: "0.78rem", fontWeight: 700, color: "#334155", marginBottom: "6px" }}>
                New Temporary Password
              </label>
              <div style={{ position: "relative", display: "flex", alignItems: "center" }}>
                <input
                  value={resetModal.password}
                  onChange={(e) => setResetModal((prev) => ({ ...prev, password: e.target.value }))}
                  placeholder="Enter password or generate random"
                  style={{
                    width: "100%",
                    padding: "9px 80px 9px 12px",
                    borderRadius: "8px",
                    border: "1px solid #cbd5e1",
                    fontSize: "0.85rem",
                    fontFamily: "monospace",
                  }}
                />
                <button
                  type="button"
                  onClick={() => {
                    const rnd = Math.floor(1000 + Math.random() * 9000);
                    setResetModal((prev) => ({ ...prev, password: `CallMedex@${rnd}` }));
                  }}
                  style={{
                    position: "absolute",
                    right: "6px",
                    fontSize: "11px",
                    fontWeight: 700,
                    background: "#e0f2fe",
                    color: "#0284c7",
                    border: "1px solid #bae6fd",
                    borderRadius: "4px",
                    padding: "4px 8px",
                    cursor: "pointer",
                  }}
                >
                  ⚡ Random
                </button>
              </div>
            </div>

            <div style={{ display: "flex", gap: "10px" }}>
              <button
                type="button"
                onClick={() => setResetModal((prev) => ({ ...prev, isOpen: false }))}
                style={{
                  flex: 1,
                  padding: "9px",
                  borderRadius: "8px",
                  border: "1px solid #cbd5e1",
                  background: "#f1f5f9",
                  color: "#475569",
                  fontWeight: 700,
                  fontSize: "0.82rem",
                  cursor: "pointer",
                }}
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={handleExecuteResetPassword}
                style={{
                  flex: 1,
                  padding: "9px",
                  borderRadius: "8px",
                  border: "none",
                  background: "#0284c7",
                  color: "#ffffff",
                  fontWeight: 800,
                  fontSize: "0.82rem",
                  cursor: "pointer",
                }}
              >
                Confirm Reset
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
