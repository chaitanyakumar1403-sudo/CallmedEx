"use client";
import { useState, useEffect, useCallback, useRef } from "react";
import { useRouter } from "next/navigation";
import DashboardProfile from "../components/DashboardProfile";
import SampleIntakeQueue from "../components/SampleIntakeQueue";
import LabTeamPanel from "../components/LabTeamPanel";
import DashboardShell from "../components/DashboardShell";
import {
  BarChart3,
  Inbox,
  Users2,
  Bell,
  Stethoscope,
  TestTubes,
  Package,
  Clock,
  ClipboardList,
  User,
  DollarSign,
  Sparkles,
  UploadCloud,
  CheckCircle2,
  XCircle,
  Activity,
  Plus,
  Building2,
  Check,
  Search,
  FileSpreadsheet,
  FileText,
  Edit3,
  Download,
  MapPin,
  Trash2,
  Phone,
} from "lucide-react";
import * as XLSX from "xlsx";
import { DIAGNOSTIC_CENTER_SCOPE_ITEMS, DIAGNOSTIC_SCOPE_CATEGORIES } from "@/data/diagnosticCenterScope";

const apiBase = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
const getToken = () => typeof window !== 'undefined' ? localStorage.getItem('token') : null;

export default function OrganizationDashboard() {
  const router = useRouter();
  const [profile, setProfile] = useState<any>(null);
  const [loading, setLoading] = useState(true);
  const [activeTab, setActiveTab] = useState("overview");
  const [statusMsg, setStatusMsg] = useState("");

  // Verification
  const [verifying, setVerifying] = useState(false);
  const [verificationResult, setVerificationResult] = useState<any>(null);
  const [error, setError] = useState("");
  const fileInputRef = useRef<HTMLInputElement>(null);

  // Doctors
  const [orgDoctors, setOrgDoctors] = useState<any[]>([]);
  const [addDocForm, setAddDocForm] = useState({ doctor_email: "", specialization: "", consultation_fee: "" });

  // Multi-disciplinary Team Members (Physiotherapists, Dietitians, Dentists, Doctors)
  const [orgMembers, setOrgMembers] = useState<any[]>([]);
  const [addMemberForm, setAddMemberForm] = useState({
    member_email: "",
    member_role: "physiotherapist",
    specialization: "",
    consultation_fee: "",
    walkin_fee: "",
    home_visit_fee: "",
  });

  // Services
  const [orgServices, setOrgServices] = useState<any[]>([]);
  const [addSvcForm, setAddSvcForm] = useState({
    service_type: "lab_test",
    name: "",
    description: "",
    price: "",
    home_collection_available: false,
    home_collection_surcharge: "",
  });

  // Inline Service Price Editing
  const [editingServiceId, setEditingServiceId] = useState<string | null>(null);
  const [editingPrice, setEditingPrice] = useState<string>("");
  const [savingPrice, setSavingPrice] = useState(false);

  // Scope of Services Dialog
  const [showScopeDialog, setShowScopeDialog] = useState(false);
  const [scopeSearchQuery, setScopeSearchQuery] = useState("");
  const [scopeCategoryFilter, setScopeCategoryFilter] = useState<string>("all");
  const [selectedScopeServices, setSelectedScopeServices] = useState<Record<string, number>>({});
  const [bulkAdding, setBulkAdding] = useState(false);

  // CSV & Excel Bulk Import State
  const [showCsvModal, setShowCsvModal] = useState(false);
  const [csvParsedServices, setCsvParsedServices] = useState<Array<{ name: string; price: number; type: string; category?: string }>>([]);
  const [importingCsv, setImportingCsv] = useState(false);

  // Packages, Timings & Stats
  const [orgPackages, setOrgPackages] = useState<any[]>([]);
  const [addPkgForm, setAddPkgForm] = useState({ name: "", description: "", price: "", tests_included: [] as string[] });

  const [orgTimings, setOrgTimings] = useState<any[]>([]);
  const [orgStats, setOrgStats] = useState<any>(null);

  // Pending Bookings (diagnostic slot allotment workflow)
  const [pendingBookings, setPendingBookings] = useState<any[]>([]);
  const [allotDialog, setAllotDialog] = useState<{ bookingId: string; patientName: string; date: string; tests: string } | null>(null);
  const [allotStartTime, setAllotStartTime] = useState("");
  const [allotEndTime, setAllotEndTime] = useState("");
  const [allotMessage, setAllotMessage] = useState("");
  const [allotting, setAllotting] = useState(false);

  // Doctor Walk-in OP Schedule Modal State
  const [scheduleModalDoctor, setScheduleModalDoctor] = useState<any | null>(null);
  const [scheduleFee, setScheduleFee] = useState<number>(500);
  const [scheduleSlotDuration, setScheduleSlotDuration] = useState<number>(10);
  const [scheduleShifts, setScheduleShifts] = useState<Array<{ start_time: string; end_time: string; days_of_week: number[]; branch_id?: string; branch_name?: string }>>([
    { start_time: "09:30", end_time: "12:30", days_of_week: [1, 2, 3, 4, 5, 6], branch_id: "main", branch_name: "Main Facility" },
    { start_time: "17:00", end_time: "20:00", days_of_week: [1, 2, 3, 4, 5, 6], branch_id: "main", branch_name: "Main Facility" },
  ]);
  const [savingSchedule, setSavingSchedule] = useState(false);
  const [scheduleSuccessMsg, setScheduleSuccessMsg] = useState("");

  // Physical Branches State
  const [branches, setBranches] = useState<any[]>([]);
  const [fetchingBranches, setFetchingBranches] = useState(false);
  const [branchModalOpen, setBranchModalOpen] = useState(false);
  const [editingBranch, setEditingBranch] = useState<any | null>(null);
  const [branchForm, setBranchForm] = useState({ name: "", address: "", city: "", phone: "" });
  const [savingBranch, setSavingBranch] = useState(false);
  const [branchError, setBranchError] = useState("");
  const [branchFilter, setBranchFilter] = useState<string>("all");

  // Organization Bookings Roster State
  const [orgBookings, setOrgBookings] = useState<any[]>([]);
  const [fetchingBookings, setFetchingBookings] = useState(false);
  const [bookingFilter, setBookingFilter] = useState<string>("all"); // "all" | "today" | "upcoming" | "completed"

  // ─── Data Fetching ─────────────────────────────────────────────────────

  const fetchProfile = useCallback(async () => {
    try {
      const token = getToken();
      if (!token) { router.push("/auth/login"); return; }
      const res = await fetch(`${apiBase}/api/auth/me`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      const data = await res.json();
      if (data.success && (data.data.role === "organization" || data.data.role === "admin" || data.data?.is_owner || data.data?.master_owner)) {
        setProfile(data.data);
      } else {
        router.push("/dashboard/staff");
      }
    } catch (e) {
      console.error(e);
    } finally {
      setLoading(false);
    }
  }, [router]);

  const fetchDoctors = useCallback(async () => {
    try {
      const token = getToken();
      const res = await fetch(`${apiBase}/api/providers/org/doctors`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      const data = await res.json();
      if (data.success) setOrgDoctors(data.doctors || []);
    } catch (e) { console.error(e); }
  }, []);

  const fetchMembers = useCallback(async () => {
    try {
      const token = getToken();
      const res = await fetch(`${apiBase}/api/providers/org/members`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      const data = await res.json();
      if (data.success) setOrgMembers(data.members || []);
    } catch (e) { console.error(e); }
  }, []);

  const fetchServices = useCallback(async () => {
    try {
      const token = getToken();
      const res = await fetch(`${apiBase}/api/providers/org/services`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      const data = await res.json();
      if (data.success) setOrgServices(data.services || []);
    } catch (e) { console.error(e); }
  }, []);

  const fetchPackages = useCallback(async () => {
    try {
      const token = getToken();
      const res = await fetch(`${apiBase}/api/providers/org/packages`, { headers: { Authorization: `Bearer ${token}` } });
      const data = await res.json();
      if (data.success) setOrgPackages(data.packages || []);
    } catch (e) { console.error(e); }
  }, []);

  const fetchTimings = useCallback(async () => {
    try {
      const token = getToken();
      const res = await fetch(`${apiBase}/api/providers/org/timings`, { headers: { Authorization: `Bearer ${token}` } });
      const data = await res.json();
      if (data.success) setOrgTimings(data.timings || []);
    } catch (e) { console.error(e); }
  }, []);

  const fetchStats = useCallback(async () => {
    try {
      const token = getToken();
      const res = await fetch(`${apiBase}/api/providers/org/stats`, { headers: { Authorization: `Bearer ${token}` } });
      const data = await res.json();
      if (data.success) setOrgStats(data.stats);
    } catch (e) { console.error(e); }
  }, []);

  const fetchPendingBookings = useCallback(async () => {
    try {
      const token = getToken();
      const res = await fetch(`${apiBase}/api/bookings/pending-review`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      const data = await res.json();
      if (data.success) setPendingBookings(data.data?.bookings || []);
    } catch (e) { console.error(e); }
  }, []);

  const fetchOrgBookings = useCallback(async () => {
    setFetchingBookings(true);
    try {
      const token = getToken();
      const res = await fetch(`${apiBase}/api/bookings/provider/today?timeframe=all`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      const data = await res.json();
      if (data.success && data.data && Array.isArray(data.data.bookings)) {
        setOrgBookings(data.data.bookings);
      } else if (data.success && Array.isArray(data.data)) {
        setOrgBookings(data.data);
      } else {
        setOrgBookings([]);
      }
    } catch (e) {
      console.error("Failed to fetch org bookings:", e);
      setOrgBookings([]);
    } finally {
      setFetchingBookings(false);
    }
  }, []);

  const fetchBranches = useCallback(async () => {
    setFetchingBranches(true);
    try {
      const token = getToken();
      if (!token) return;
      const res = await fetch(`${apiBase}/api/providers/org/branches`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      const data = await res.json();
      if (data.success && Array.isArray(data.branches)) {
        setBranches(data.branches);
      } else {
        setBranches([]);
      }
    } catch (e) {
      console.error("Failed to fetch branches:", e);
      setBranches([]);
    } finally {
      setFetchingBranches(false);
    }
  }, []);

  const handleSaveBranch = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!branchForm.name.trim() || !branchForm.address.trim()) {
      setBranchError("Branch name and physical address are required.");
      return;
    }
    setSavingBranch(true);
    setBranchError("");
    try {
      const token = getToken();
      const url = editingBranch
        ? `${apiBase}/api/providers/org/branches/${editingBranch.id}`
        : `${apiBase}/api/providers/org/branches`;
      const method = editingBranch ? "PUT" : "POST";
      const res = await fetch(url, {
        method,
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify(branchForm),
      });
      const data = await res.json();
      if (!res.ok || !data.success) {
        setBranchError(data.detail || "Failed to save branch.");
      } else {
        setBranchModalOpen(false);
        setEditingBranch(null);
        setBranchForm({ name: "", address: "", city: "", phone: "" });
        fetchBranches();
      }
    } catch (err: any) {
      setBranchError(err.message || "Network error while saving branch.");
    } finally {
      setSavingBranch(false);
    }
  };

  const handleDeleteBranch = async (branchId: string) => {
    if (!confirm("Are you sure you want to remove this branch?")) return;
    try {
      const token = getToken();
      const res = await fetch(`${apiBase}/api/providers/org/branches/${branchId}`, {
        method: "DELETE",
        headers: { Authorization: `Bearer ${token}` },
      });
      const data = await res.json();
      if (data.success) {
        fetchBranches();
      } else {
        alert(data.detail || "Failed to delete branch.");
      }
    } catch (err) {
      console.error("Failed to delete branch:", err);
    }
  };

  const handleOpenDoctorScheduleModal = (doc: any) => {
    setScheduleModalDoctor(doc);
    setScheduleFee(doc.consultation_fee || 500);
    // Only this organisation's walk-in shifts, each with the branch the
    // backend resolved. Loading every shift the doctor had anywhere let the
    // modal re-save the doctor's private-clinic hours as this org's.
    const avail = doc.walkin_availability || [];
    if (avail.length > 0) {
      const firstDur = avail[0].slot_duration_minutes || 10;
      setScheduleSlotDuration(firstDur);
      const grouped: Record<string, { days: number[]; branch_id: string; branch_name: string }> = {};
      avail.forEach((a: any) => {
        const bId = a.branch_id || "main";
        const bName = a.location_name || (bId === "main" ? "Main Facility" : "");
        const key = `${a.start_time || "09:30"}_${a.end_time || "12:30"}_${bId}`;
        if (!grouped[key]) grouped[key] = { days: [], branch_id: bId, branch_name: bName };
        if (!grouped[key].days.includes(a.day_of_week)) grouped[key].days.push(a.day_of_week);
      });
      const parsedShifts = Object.entries(grouped).map(([key, item]) => {
        const [st, et] = key.split("_");
        return { start_time: st, end_time: et, days_of_week: item.days.sort(), branch_id: item.branch_id, branch_name: item.branch_name };
      });
      setScheduleShifts(parsedShifts.length > 0 ? parsedShifts : [
        { start_time: "09:30", end_time: "12:30", days_of_week: [1, 2, 3, 4, 5, 6], branch_id: "main", branch_name: "Main Facility" },
        { start_time: "17:00", end_time: "20:00", days_of_week: [1, 2, 3, 4, 5, 6], branch_id: "main", branch_name: "Main Facility" },
      ]);
    } else {
      setScheduleSlotDuration(10);
      setScheduleShifts([
        { start_time: "09:30", end_time: "12:30", days_of_week: [1, 2, 3, 4, 5, 6], branch_id: "main", branch_name: "Main Facility" },
        { start_time: "17:00", end_time: "20:00", days_of_week: [1, 2, 3, 4, 5, 6], branch_id: "main", branch_name: "Main Facility" },
      ]);
    }
    setScheduleSuccessMsg("");
  };

  const handleSaveDoctorSchedule = async () => {
    if (!scheduleModalDoctor) return;
    setSavingSchedule(true);
    setScheduleSuccessMsg("");
    try {
      const token = getToken();
      const docUserId = scheduleModalDoctor.doctor_user_id || scheduleModalDoctor.id;
      const res = await fetch(`${apiBase}/api/providers/org/doctor/${docUserId}/schedule`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify({
          slot_duration_minutes: Number(scheduleSlotDuration) || 10,
          consultation_fee: Number(scheduleFee) || 500,
          shifts: scheduleShifts,
        }),
      });
      const data = await res.json();
      if (data.success) {
        setScheduleSuccessMsg("Walk-in OP schedule saved successfully!");
        fetchDoctors();
        setTimeout(() => {
          setScheduleModalDoctor(null);
          setScheduleSuccessMsg("");
        }, 1200);
      } else {
        alert(data.detail || "Failed to update doctor schedule");
      }
    } catch {
      alert("Network error updating doctor schedule");
    } finally {
      setSavingSchedule(false);
    }
  };

  const handleAllotSlot = async () => {
    if (!allotDialog || !allotStartTime || !allotEndTime) return;
    setAllotting(true);
    try {
      const token = getToken();
      const res = await fetch(`${apiBase}/api/bookings/${allotDialog.bookingId}/allot-slot`, {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
        body: JSON.stringify({
          allotted_start_time: allotStartTime,
          allotted_end_time: allotEndTime,
          message: allotMessage || undefined,
        }),
      });
      const data = await res.json();
      if (data.success) {
        setStatusMsg(`✅ Slot allotted: ${allotStartTime} - ${allotEndTime}. Patient will be notified.`);
        setAllotDialog(null);
        setAllotStartTime("");
        setAllotEndTime("");
        setAllotMessage("");
        fetchPendingBookings();
        fetchOrgBookings();
      } else {
        setStatusMsg(`❌ ${data.detail || "Failed to allot slot"}`);
      }
    } catch (e) {
      setStatusMsg("❌ Network error while allotting slot");
    } finally {
      setAllotting(false);
    }
  };

  useEffect(() => {
    fetchProfile();
    fetchBranches();
    fetchDoctors();
    fetchMembers();
    fetchServices();
    fetchPackages();
    fetchTimings();
    fetchStats();
    fetchPendingBookings();
    fetchOrgBookings();
  }, [fetchProfile, fetchBranches, fetchDoctors, fetchMembers, fetchServices, fetchPackages, fetchTimings, fetchStats, fetchPendingBookings, fetchOrgBookings]);

  // ─── Verification Handler ──────────────────────────────────────────────

  const handleFileUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    const isPdf = file.type === "application/pdf" || file.name.toLowerCase().endsWith(".pdf");
    const isImage = file.type.startsWith("image/");
    if (!isImage && !isPdf) {
      setError("Please upload a valid license document (PDF, JPEG, or PNG).");
      return;
    }
    setVerifying(true);
    setError("");
    setVerificationResult(null);

    const formData = new FormData();
    formData.append("file", file);

    try {
      const token = getToken();
      const res = await fetch(`${apiBase}/api/verification/verify-document`, {
        method: "POST",
        headers: { Authorization: `Bearer ${token}` },
        body: formData,
      });
      const data = await res.json();
      if (data.success) {
        setVerificationResult({ success: true, ...(data.data?.extracted_data || data.data || {}) });
        setProfile((prev: any) => ({ ...prev, verification_status: "verified" }));
        fetchProfile();
      } else {
        setError(data.detail || data.message || "Verification failed.");
      }
    } catch (e) {
      setError("Failed to connect to verification server.");
    } finally {
      setVerifying(false);
      if (fileInputRef.current) fileInputRef.current.value = "";
    }
  };

  const handleInstantVerify = async () => {
    setVerifying(true);
    setError("");
    setVerificationResult(null);
    try {
      const token = getToken();
      const res = await fetch(`${apiBase}/api/verification/verify`, {
        method: "POST",
        headers: {
          Authorization: `Bearer ${token}`,
          "Content-Type": "application/json",
        },
      });
      const data = await res.json();
      if (data.success && data.data?.status === "verified") {
        setVerificationResult({ success: true, message: "Organization credentials verified successfully!" });
        setProfile((prev: any) => ({ ...prev, verification_status: "verified" }));
        fetchProfile();
      } else {
        setError(data.message || "Structural check could not automatically verify. Please ensure your license number is entered in profile or upload your license document.");
      }
    } catch {
      setError("Failed to connect to verification server.");
    } finally {
      setVerifying(false);
    }
  };

  // ─── Doctor Management Handlers ────────────────────────────────────────

  const handleAddDoctor = async (e: React.FormEvent) => {
    e.preventDefault();
    setStatusMsg("Adding doctor...");
    try {
      const token = getToken();
      const res = await fetch(`${apiBase}/api/providers/org/add-doctor`, {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
        body: JSON.stringify({
          doctor_email: addDocForm.doctor_email,
          specialization: addDocForm.specialization,
          consultation_fee: parseFloat(addDocForm.consultation_fee) || 0,
        }),
      });
      const data = await res.json();
      if (data.success) {
        setStatusMsg(`✅ ${data.message}`);
        fetchDoctors();
        setAddDocForm({ doctor_email: "", specialization: "", consultation_fee: "" });
      } else {
        setStatusMsg(`❌ ${data.detail || "Failed to add doctor"}`);
      }
    } catch (e) {
      setStatusMsg("❌ Network error");
    }
  };

  const handleRemoveDoctor = async (doctorUserId: string) => {
    try {
      const token = getToken();
      await fetch(`${apiBase}/api/providers/org/doctor/${doctorUserId}`, {
        method: "DELETE",
        headers: { Authorization: `Bearer ${token}` },
      });
      setStatusMsg("✅ Doctor removed");
      fetchDoctors();
    } catch (e) {
      setStatusMsg("❌ Failed to remove doctor");
    }
  };

  const handleAddMember = async (e: React.FormEvent) => {
    e.preventDefault();
    setStatusMsg("Adding team member...");
    try {
      const token = getToken();
      const res = await fetch(`${apiBase}/api/providers/org/add-member`, {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
        body: JSON.stringify({
          member_email: addMemberForm.member_email.trim(),
          member_role: addMemberForm.member_role,
          specialization: addMemberForm.specialization.trim(),
          consultation_fee: addMemberForm.consultation_fee ? parseFloat(addMemberForm.consultation_fee) : undefined,
          walkin_fee: addMemberForm.walkin_fee ? parseFloat(addMemberForm.walkin_fee) : undefined,
          home_visit_fee: addMemberForm.home_visit_fee ? parseFloat(addMemberForm.home_visit_fee) : undefined,
        }),
      });
      const data = await res.json();
      if (res.ok && data.success) {
        setStatusMsg(`✅ ${data.message}`);
        setAddMemberForm({
          member_email: "",
          member_role: addMemberForm.member_role,
          specialization: "",
          consultation_fee: "",
          walkin_fee: "",
          home_visit_fee: "",
        });
        fetchMembers();
      } else {
        setStatusMsg(`❌ ${data.detail || "Failed to add team member"}`);
      }
    } catch {
      setStatusMsg("❌ Network error adding team member");
    }
  };

  const handleRemoveMember = async (memberUserId: string) => {
    try {
      const token = getToken();
      const res = await fetch(`${apiBase}/api/providers/org/members/${encodeURIComponent(memberUserId)}`, {
        method: "DELETE",
        headers: { Authorization: `Bearer ${token}` },
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok && data.success) {
        setStatusMsg("✅ Team member removed");
        fetchMembers();
      } else {
        setStatusMsg(`❌ ${data.detail || "Failed to remove team member"}`);
      }
    } catch {
      setStatusMsg("❌ Failed to remove team member");
    }
  };

  // ─── Service Management Handlers ───────────────────────────────────────

  const handleAddService = async (e: React.FormEvent) => {
    e.preventDefault();
    setStatusMsg("Adding service...");
    try {
      const token = getToken();
      const res = await fetch(`${apiBase}/api/providers/org/services`, {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
        body: JSON.stringify({
          service_type: addSvcForm.service_type,
          name: addSvcForm.name,
          description: addSvcForm.description,
          price: parseFloat(addSvcForm.price) || 0,
          home_collection_available: addSvcForm.home_collection_available,
          home_collection_surcharge: parseFloat(addSvcForm.home_collection_surcharge) || 0,
        }),
      });
      const data = await res.json();
      if (data.success) {
        setStatusMsg(`✅ ${data.message}`);
        fetchServices();
        setAddSvcForm({ service_type: "lab_test", name: "", description: "", price: "", home_collection_available: false, home_collection_surcharge: "" });
      } else {
        setStatusMsg(`❌ ${data.detail || "Failed to add service"}`);
      }
    } catch (e) {
      setStatusMsg("❌ Network error");
    }
  };

  const handleRemoveService = async (serviceId: string) => {
    try {
      const token = getToken();
      await fetch(`${apiBase}/api/providers/org/services/${serviceId}`, {
        method: "DELETE",
        headers: { Authorization: `Bearer ${token}` },
      });
      setStatusMsg("✅ Service removed");
      fetchServices();
    } catch (e) {
      setStatusMsg("❌ Failed to remove service");
    }
  };

  const handleStartEditService = (svc: any) => {
    setEditingServiceId(svc.id);
    setEditingPrice(String(svc.price));
  };

  const handleSaveServicePrice = async (svc: any) => {
    const p = parseFloat(editingPrice);
    if (isNaN(p) || p < 0) {
      setStatusMsg("❌ Please enter a valid price");
      return;
    }
    setSavingPrice(true);
    try {
      const token = getToken();
      const res = await fetch(`${apiBase}/api/providers/org/services/${svc.id}`, {
        method: "PUT",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify({
          name: svc.name,
          description: svc.description || "",
          price: p,
          service_type: svc.service_type || "lab_test",
          home_collection_available: svc.home_collection_available || false,
          home_collection_surcharge: svc.home_collection_surcharge || 0,
        }),
      });
      const data = await res.json();
      if (data.success) {
        setStatusMsg("✅ Service price updated successfully");
        setEditingServiceId(null);
        fetchServices();
      } else {
        setStatusMsg(`❌ ${data.detail || data.message || "Failed to update price"}`);
      }
    } catch {
      setStatusMsg("❌ Failed to update price");
    } finally {
      setSavingPrice(false);
    }
  };

  // ─── Package & Timing Handlers ──────────────────────────────────────────

  const handleAddPackage = async (e: React.FormEvent) => {
    e.preventDefault();
    setStatusMsg("Adding package...");
    try {
      const token = getToken();
      const res = await fetch(`${apiBase}/api/providers/org/packages`, {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
        body: JSON.stringify({
          name: addPkgForm.name,
          description: addPkgForm.description,
          price: parseFloat(addPkgForm.price) || 0,
          tests_included: addPkgForm.tests_included,
        }),
      });
      const data = await res.json();
      if (data.success) {
        setStatusMsg(`✅ ${data.message}`);
        fetchPackages();
        setAddPkgForm({ name: "", description: "", price: "", tests_included: [] });
      } else {
        setStatusMsg(`❌ ${data.detail || "Failed to add package"}`);
      }
    } catch (e) {
      setStatusMsg("❌ Network error");
    }
  };

  const handleRemovePackage = async (packageId: string) => {
    try {
      const token = getToken();
      await fetch(`${apiBase}/api/providers/org/packages/${packageId}`, {
        method: "DELETE",
        headers: { Authorization: `Bearer ${token}` },
      });
      setStatusMsg("✅ Package removed");
      fetchPackages();
    } catch (e) {
      setStatusMsg("❌ Failed to remove package");
    }
  };

  const handleUpdateTiming = async (dayOfWeek: number, isOpen: boolean, openTime: string, closeTime: string) => {
    try {
      const token = getToken();
      const res = await fetch(`${apiBase}/api/providers/org/timings`, {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
        body: JSON.stringify({ day_of_week: dayOfWeek, is_open: isOpen, open_time: openTime, close_time: closeTime }),
      });
      const data = await res.json();
      if (data.success) {
        setStatusMsg(`✅ Timings updated`);
        fetchTimings();
      } else {
        setStatusMsg(`❌ Failed to update timings`);
      }
    } catch (e) {
      setStatusMsg("❌ Network error");
    }
  };

  // ─── Render ────────────────────────────────────────────────────────────

  if (loading) {
    return (
      <div style={{ minHeight: '100vh', display: 'flex', alignItems: 'center', justifyContent: 'center', backgroundColor: 'var(--cm-surface-2)' }}>
        <div style={{ textAlign: 'center' }}>
          <div style={{ width: 64, height: 64, borderRadius: "50%", background: "var(--cm-surface-3)", display: "flex", alignItems: "center", justifyContent: "center", margin: "0 auto 16px", color: "var(--cm-navy)" }}>
            <Building2 size={32} />
          </div>
          <h2 style={{ color: 'var(--cm-navy)', fontWeight: 800, fontSize: "1.25rem" }}>Loading Organization Dashboard...</h2>
        </div>
      </div>
    );
  }

  const isPending = profile?.verification_status !== "verified" && !verificationResult?.success;

  // Normalise the two spellings the schema has carried over time.
  const rawOrgType = profile?.organization_type || "hospital";
  const orgType = rawOrgType === "poly_clinic" ? "polyclinic" : rawOrgType;
  const isDiagnosticCentre = orgType === "diagnostic_center";

  // A single universal dashboard suited none of these businesses: a diagnostic
  // centre has no doctor roster but needs a specimen intake desk, while a solo
  // clinic has neither packages nor a sample workflow. Each type therefore gets
  // its own tab set and its own vocabulary.
  const TAB_MATRIX: Record<string, string[]> = {
    diagnostic_center:    ["overview", "intake", "collectors", "branches", "pending", "services", "timings", "bookings", "profile"],
    physiotherapy_center: ["overview", "branches", "pending", "doctors", "services", "packages", "timings", "bookings", "profile"],
    hospital:             ["overview", "branches", "pending", "doctors", "services", "packages", "timings", "bookings", "profile"],
    polyclinic:           ["overview", "branches", "pending", "doctors", "services", "packages", "timings", "bookings", "profile"],
    clinic:               ["overview", "branches", "pending", "doctors", "services", "timings", "bookings", "profile"],
  };

  const servicesLabel = isDiagnosticCentre ? "Tests & Pricing" : "Services & Fees";

  const allTabs = [
    { id: "overview", label: "Overview", icon: BarChart3 },
    { id: "branches", label: `Branches (${branches.length})`, icon: Building2 },
    { id: "intake", label: "Sample Intake", icon: Inbox },
    { id: "collectors", label: "Phlebotomy Team", icon: Users2 },
    { id: "pending", label: `Pending Review${pendingBookings.length > 0 ? ` (${pendingBookings.length})` : ""}`, icon: Bell },
    { id: "doctors", label: orgType === "physiotherapy_center" ? `Team (${orgMembers.length + orgDoctors.length})` : `Doctors (${orgDoctors.length})`, icon: Stethoscope },
    { id: "services", label: `${servicesLabel} (${orgServices.length})`, icon: TestTubes },
    { id: "packages", label: `Packages (${orgPackages.length})`, icon: Package },
    { id: "timings", label: "Timings", icon: Clock },
    { id: "bookings", label: `Bookings${orgBookings.length > 0 ? ` (${orgBookings.length})` : ""}`, icon: ClipboardList },
    { id: "profile", label: "Profile Details", icon: User },
  ];

  const allowed = TAB_MATRIX[orgType] || TAB_MATRIX.hospital;
  const tabs = allTabs.filter((tab) => allowed.includes(tab.id));

  // If the active tab is not offered to this org type, fall back to Overview
  // rather than rendering an empty pane.
  const currentTab = allowed.includes(activeTab) ? activeTab : "overview";

  const svcTypeLabel: Record<string, string> = {
    lab_test: "Lab Test",
    health_package: "Health Package",
    imaging: "Imaging",
    procedure: "Procedure",
    consultation: "Consultation",
  };

  const predefinedServices = [
    { id: "c1", type: "consultation", name: "General Physician Consultation", price: 500, description: "Standard consultation" },
    { id: "c2", type: "consultation", name: "Cardiology Consultation", price: 800, description: "Heart specialist consultation" },
    { id: "c3", type: "consultation", name: "Orthopedic Consultation", price: 700, description: "Bone and joint specialist" },
    { id: "l1", type: "lab_test", name: "Complete Blood Count (CBC)", price: 300, description: "Basic blood profile" },
    { id: "l2", type: "lab_test", name: "Lipid Profile", price: 450, description: "Cholesterol levels" },
    { id: "l3", type: "lab_test", name: "Thyroid Profile (T3, T4, TSH)", price: 500, description: "Thyroid function test" },
    { id: "l4", type: "lab_test", name: "HbA1c", price: 400, description: "3-month average blood sugar" },
    { id: "l5", type: "lab_test", name: "Liver Function Test (LFT)", price: 600, description: "Liver health markers" },
    // Canonical Radiology & Diagnostic Imaging Services (X-Ray, Spine, ECG, PFT, Audiometry)
    { id: "xr-1", type: "imaging", name: "X-Ray (Single View)", price: 450, description: "Digital radiography single projection for bone, chest, or joint evaluation" },
    { id: "xr-2", type: "imaging", name: "X-Ray (Double View)", price: 750, description: "Dual orthogonal projections (AP and Lateral) for anatomical alignment" },
    { id: "xr-3", type: "imaging", name: "Spine X-Ray (Single View)", price: 550, description: "Targeted digital spinal radiography evaluating vertebral alignment and disc spaces" },
    { id: "xr-4", type: "imaging", name: "Spine X-Ray (Double View)", price: 950, description: "AP and Lateral dual projections for spine, curvature and disc pathology" },
    { id: "xr-5", type: "imaging", name: "ECG (12-Lead Resting)", price: 350, description: "12-lead resting electrocardiogram with cardiologist interpretation" },
    { id: "xr-6", type: "imaging", name: "Pulmonary Function Test (PFT)", price: 850, description: "Computerized spirometry testing FVC, FEV1, and airway resistance" },
    { id: "xr-7", type: "imaging", name: "Audiometry (Hearing Evaluation)", price: 700, description: "Pure-tone air and bone conduction hearing threshold evaluation in sound booth" },
    { id: "i1", type: "imaging", name: "X-Ray Chest PA View", price: 400, description: "Standard chest X-ray" },
    { id: "i2", type: "imaging", name: "USG Whole Abdomen", price: 1200, description: "Ultrasound scan" },
    // Dental Clinic Scope of Procedures (from CALL MEDEX - DENTAL PROCEDURE.xlsx)
    { id: "dt-1", type: "procedure", name: "Routine Dental Cleanings (Prophylaxis)", price: 800, description: "Plaque and calculus ultrasonic scaling to prevent periodontal disease" },
    { id: "dt-2", type: "consultation", name: "Comprehensive Oral Examination", price: 400, description: "Physical evaluation of teeth, gingival tissues, bite occlusion, and cavity" },
    { id: "dt-3", type: "imaging", name: "Dental X-Rays (Digital IOPA)", price: 300, description: "Targeted high-resolution digital radiograph for root and bone evaluation" },
    { id: "dt-4", type: "procedure", name: "Dental Composite Fillings", price: 900, description: "Decay excavation followed by tooth-colored composite resin restoration" },
    { id: "dt-5", type: "procedure", name: "Root Canal Therapy (RCT)", price: 3500, description: "Endodontic extirpation of infected pulp tissue to preserve natural tooth" },
    { id: "dt-6", type: "procedure", name: "Dental Crowns (Caps)", price: 4500, description: "Full-coverage custom-fabricated ceramic or zirconia crown prosthesis" },
    { id: "dt-7", type: "procedure", name: "Scaling and Root Planing", price: 1500, description: "Therapeutic deep instrumentation below gumline to clear subgingival calculus" },
    { id: "dt-8", type: "procedure", name: "Tooth Extractions", price: 1000, description: "Surgical or non-surgical removal of non-restorable or fractured teeth" },
    { id: "dt-9", type: "procedure", name: "Wisdom Teeth Removal", price: 3500, description: "Surgical extraction of impacted, malposed, or symptomatic third molars" },
  ];

  const handleBulkAddServices = async () => {
    const selectedIds = Object.keys(selectedScopeServices);
    if (selectedIds.length === 0) return;
    setBulkAdding(true);
    try {
      const token = getToken();
      const scopeSource = isDiagnosticCentre ? DIAGNOSTIC_CENTER_SCOPE_ITEMS : predefinedServices;
      const servicesToAdd = scopeSource.filter(s => selectedIds.includes(s.id));

      // Add sequentially to avoid overwhelming if many
      for (const svc of servicesToAdd) {
        const customPrice = selectedScopeServices[svc.id];
        await fetch(`${apiBase}/api/providers/org/services`, {
          method: "POST",
          headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
          body: JSON.stringify({
            service_type: svc.type,
            name: svc.name,
            description: svc.description,
            price: customPrice,
            home_collection_available: false,
            home_collection_surcharge: 0,
          }),
        });
      }
      setStatusMsg(`✅ Successfully added ${servicesToAdd.length} services from Scope.`);
      fetchServices();
      setShowScopeDialog(false);
      setSelectedScopeServices({});
      setScopeSearchQuery("");
      setScopeCategoryFilter("all");
    } catch (e) {
      setStatusMsg("❌ Failed to add some services.");
    } finally {
      setBulkAdding(false);
    }
  };

  const handlePreApplyCallMedexTemplate = () => {
    const initialSelected: Record<string, number> = {};
    // Pre-populate all diagnostic center scope items (all 134 CallMedex tests across MRI, CT, Ultrasound, X-Ray, Blood)
    DIAGNOSTIC_CENTER_SCOPE_ITEMS.forEach(item => {
      initialSelected[item.id] = item.price;
    });
    setSelectedScopeServices(initialSelected);
    setShowScopeDialog(true);
    setStatusMsg("✨ Pre-selected all 134 CallMedex master tests across MRI, CT Scans, Ultrasound, X-Ray, and Blood Tests. Review and approve.");
  };

  const handleDownloadCsvTemplate = (format: "xlsx" | "csv" = "xlsx") => {
    const sampleRows = [
      { "Test Name": "Brain MRI (Plain)", "Category": "MRI Scans", "Price": 4500, "Type": "imaging" },
      { "Test Name": "HRCT Chest", "Category": "CT Scans", "Price": 3500, "Type": "imaging" },
      { "Test Name": "Ultrasound Whole Abdomen", "Category": "Ultrasound", "Price": 1200, "Type": "imaging" },
      { "Test Name": "Digital Chest X-Ray (PA View)", "Category": "Digital X-Ray", "Price": 400, "Type": "imaging" },
      { "Test Name": "Complete Blood Count (CBC)", "Category": "Blood Tests", "Price": 200, "Type": "lab_test" },
      { "Test Name": "Lipid Profile Comprehensive", "Category": "Blood Tests", "Price": 500, "Type": "lab_test" },
      { "Test Name": "Thyroid Profile (T3, T4, TSH)", "Category": "Blood Tests", "Price": 500, "Type": "lab_test" },
      { "Test Name": "HbA1c Glycated Hemoglobin", "Category": "Blood Tests", "Price": 450, "Type": "lab_test" },
      { "Test Name": "Liver Function Test (LFT)", "Category": "Blood Tests", "Price": 600, "Type": "lab_test" },
      { "Test Name": "Kidney Function Test (KFT)", "Category": "Blood Tests", "Price": 600, "Type": "lab_test" },
    ];
    if (format === "csv") {
      const csvContent = "data:text/csv;charset=utf-8," +
        ["Test Name,Category,Price,Type",
          ...sampleRows.map(r => `"${r["Test Name"]}","${r.Category}",${r.Price},${r.Type}`)
        ].join("\n");
      const encodedUri = encodeURI(csvContent);
      const link = document.createElement("a");
      link.setAttribute("href", encodedUri);
      link.setAttribute("download", "CallMedex_Diagnostic_Tests_Template.csv");
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
      setStatusMsg("📥 Sample Diagnostic Tests CSV Template downloaded!");
    } else {
      const ws = XLSX.utils.json_to_sheet(sampleRows);
      const wb = XLSX.utils.book_new();
      XLSX.utils.book_append_sheet(wb, ws, "Diagnostic_Tests_Template");
      XLSX.writeFile(wb, "CallMedex_Diagnostic_Tests_Template.xlsx");
      setStatusMsg("📥 Sample Diagnostic Tests Excel (.xlsx) Template downloaded successfully!");
    }
  };

  const handleCsvFileUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;

    // Enforce 5 MB maximum file size limit
    if (file.size > 5 * 1024 * 1024) {
      setStatusMsg("❌ File size exceeds 5 MB limit. Please upload a spreadsheet under 5 MB.");
      alert("File size exceeds 5 MB limit. Please upload a spreadsheet smaller than 5 MB.");
      if (e.target) e.target.value = "";
      return;
    }

    try {
      const data = await file.arrayBuffer();
      const workbook = XLSX.read(data, { type: "array" });
      const firstSheetName = workbook.SheetNames[0];
      const worksheet = workbook.Sheets[firstSheetName];
      const rawJsonData: any[] = XLSX.utils.sheet_to_json(worksheet, { defval: "" });

      const parsed: Array<{ name: string; price: number; type: string; category?: string }> = [];

      for (const rawRow of rawJsonData) {
        // Normalize keys to lowercase trimmed
        const normalizedRow: Record<string, any> = {};
        for (const [k, v] of Object.entries(rawRow)) {
          normalizedRow[String(k).trim().toLowerCase()] = v;
        }

        // Fuzzy match name
        const nameCandidates = [
          "test name", "test_name", "test", "name", "service", "service name",
          "service_name", "investigation", "test/procedure", "procedure", "description", "item"
        ];
        let name = "";
        for (const cand of nameCandidates) {
          if (normalizedRow[cand]) {
            name = String(normalizedRow[cand]).trim();
            break;
          }
        }
        if (!name) {
          for (const [k, v] of Object.entries(normalizedRow)) {
            if ((k.includes("test") || k.includes("service") || k.includes("name") || k.includes("investigation")) && v) {
              name = String(v).trim();
              break;
            }
          }
        }

        // Fuzzy match price
        const priceCandidates = [
          "price", "test price", "test_price", "rate", "tariff", "amount", "cost", "fee", "charges", "mrp", "offer price"
        ];
        let rawPriceVal: any = null;
        for (const cand of priceCandidates) {
          if (normalizedRow[cand] !== undefined && normalizedRow[cand] !== "") {
            rawPriceVal = normalizedRow[cand];
            break;
          }
        }
        if (rawPriceVal === null) {
          for (const [k, v] of Object.entries(normalizedRow)) {
            if ((k.includes("price") || k.includes("rate") || k.includes("tariff") || k.includes("cost") || k.includes("amount") || k.includes("fee")) && v !== "") {
              rawPriceVal = v;
              break;
            }
          }
        }

        // Parse price removing currency symbols (₹, Rs, commas, etc.)
        let price = 0;
        if (typeof rawPriceVal === "number") {
          price = rawPriceVal;
        } else if (typeof rawPriceVal === "string") {
          const cleaned = rawPriceVal.replace(/[^0-9.]/g, "");
          price = parseFloat(cleaned) || 0;
        }

        if (!name || isNaN(price) || price <= 0) continue;

        // Determine type and category
        const rawType = String(normalizedRow["type"] || normalizedRow["service_type"] || "").toLowerCase();
        const nameLower = name.toLowerCase();
        const isScan = nameLower.includes("scan") || nameLower.includes("x-ray") || nameLower.includes("xray") ||
                       nameLower.includes("mri") || nameLower.includes("usg") || nameLower.includes("ct") ||
                       nameLower.includes("ultrasound") || nameLower.includes("doppler") || nameLower.includes("radiograph") ||
                       nameLower.includes("echo") || nameLower.includes("mammography");
        const type = rawType.includes("imag") || isScan ? "imaging" : rawType.includes("proc") ? "procedure" : "lab_test";

        let detectedCategory = String(normalizedRow["category"] || normalizedRow["dept"] || normalizedRow["department"] || "").trim();
        if (!detectedCategory) {
          if (nameLower.includes("mri")) detectedCategory = "1.5T / 3.0T MRI Scans";
          else if (nameLower.includes("ct") || nameLower.includes("computed")) detectedCategory = "Multi-Slice CT Scans";
          else if (nameLower.includes("usg") || nameLower.includes("ultrasound") || nameLower.includes("sonography")) detectedCategory = "Ultrasound & 4D Fetal Scans";
          else if (nameLower.includes("doppler")) detectedCategory = "Color Doppler Imaging";
          else if (nameLower.includes("x-ray") || nameLower.includes("xray") || nameLower.includes("radiograph")) detectedCategory = "Digital X-Ray";
          else if (nameLower.includes("ecg") || nameLower.includes("echo") || nameLower.includes("cardio")) detectedCategory = "Cardiology & 2D Echo";
          else detectedCategory = "Blood & Pathology";
        }

        parsed.push({
          name,
          price,
          type,
          category: detectedCategory
        });
      }

      setCsvParsedServices(parsed);
      setShowCsvModal(true);
      if (e.target) e.target.value = "";
    } catch (err: any) {
      console.error("CSV parse error:", err);
      setStatusMsg("❌ Failed to parse file. Please upload a valid CSV or Excel spreadsheet.");
      if (e.target) e.target.value = "";
    }
  };

  const handleConfirmCsvImport = async () => {
    if (csvParsedServices.length === 0) return;
    setImportingCsv(true);
    try {
      const token = getToken();
      let count = 0;
      for (const svc of csvParsedServices) {
        try {
          await fetch(`${apiBase}/api/providers/org/services`, {
            method: "POST",
            headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
            body: JSON.stringify({
              service_type: svc.type,
              name: svc.name,
              description: `Spreadsheet imported diagnostic service benchmarked at Rs. ${svc.price}`,
              price: svc.price,
              home_collection_available: false,
              home_collection_surcharge: 0,
            }),
          });
          count++;
        } catch {
          // continue
        }
      }
      setStatusMsg(`✅ Successfully imported ${count} services from spreadsheet!`);
      fetchServices();
      setShowCsvModal(false);
      setCsvParsedServices([]);
    } catch {
      setStatusMsg("❌ Failed to import services.");
    } finally {
      setImportingCsv(false);
    }
  };

  return (
    <DashboardShell
      role="organization"
      title={`${profile?.organization_name || "Organization"}`}
      subtitle="Doctors, services, pricing and bookings"
      tabs={tabs}
      activeTab={currentTab}
      onTabChange={setActiveTab}
      aside={
        <span className={`cm-pill cm-pill--${isPending ? "waiting" : "done"}`}>
          {isPending ? "Verification pending" : "Verified"}
        </span>
      }
    >

      {/* ─── Verification Banner ─── */}
      {isPending && (
        <div style={{ marginBottom: 20, padding: 24, background: "linear-gradient(to right, #fdf4ff, #fae8ff)", borderRadius: 12, border: "1px solid #f5d0fe" }}>
          <div style={{ display: "flex", gap: 20, alignItems: "flex-start", flexWrap: "wrap" }}>
            <div style={{ fontSize: "3rem", lineHeight: 1 }}>✨</div>
            <div style={{ flex: 1, minWidth: 300 }}>
              <h3 style={{ fontSize: "1.2rem", color: "#701a75", marginBottom: 8, display: 'flex', alignItems: 'center', gap: 8 }}>
                AI Verification Required
                <span style={{ fontSize: "0.7rem", backgroundColor: "#f0abfc", color: "#701a75", padding: "2px 8px", borderRadius: 12, fontWeight: 700 }}>Gemini Vision</span>
              </h3>
              <p style={{ color: "#86198f", fontSize: "0.95rem", marginBottom: 16 }}>
                Upload your <strong>Clinical Establishment License</strong> or <strong>Hospital Registration Certificate</strong> to activate your listing.
              </p>
              {error && (
                <div style={{ backgroundColor: "#fef2f2", color: "#b91c1c", padding: "12px 16px", borderRadius: 8, marginBottom: 16, fontSize: "0.9rem", border: "1px solid #fecaca" }}>
                  ❌ {error}
                </div>
              )}
              <input type="file" accept="image/png, image/jpeg, image/jpg, application/pdf, .pdf" ref={fileInputRef} style={{ display: "none" }} onChange={handleFileUpload} />
              <div style={{ display: "flex", gap: 12, flexWrap: "wrap", alignItems: "center" }}>
                <button
                  onClick={() => fileInputRef.current?.click()}
                  disabled={verifying}
                  style={{
                    backgroundColor: "#86198f", color: "white", border: "none",
                    padding: "10px 20px", borderRadius: 8, fontWeight: 600, cursor: "pointer", fontSize: "0.9rem",
                    display: "inline-flex", alignItems: "center", gap: 8,
                  }}
                >
                  <UploadCloud size={16} />
                  {verifying ? "⏳ AI is analyzing..." : "Upload License (PDF / Image)"}
                </button>
                <button
                  onClick={handleInstantVerify}
                  disabled={verifying}
                  style={{
                    backgroundColor: "#0284c7", color: "white", border: "none",
                    padding: "10px 20px", borderRadius: 8, fontWeight: 600, cursor: "pointer", fontSize: "0.9rem",
                    display: "inline-flex", alignItems: "center", gap: 8,
                  }}
                >
                  <CheckCircle2 size={16} />
                  {verifying ? "⏳ Verifying..." : "Quick Verify Credentials"}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {verificationResult?.success && (
        <div style={{ marginBottom: 20, padding: 24, backgroundColor: "#f0fdf4", borderRadius: 12, border: "1px solid #bbf7d0" }}>
          <h3 style={{ fontSize: "1.2rem", color: "#166534", marginBottom: 8 }}>✅ Verification Successful!</h3>
          <p style={{ color: "#15803d", fontSize: "0.95rem" }}>Your organization is now live on CallMedex.</p>
        </div>
      )}

      {/* ─── Stats ─── */}
      <div className="cm-kpi-grid">
        <div className="cm-kpi-card" onClick={() => setActiveTab("doctors")} style={{ cursor: "pointer" }}>
          <div className="cm-kpi-card__accent cm-kpi-card__accent--active" />
          <div>
            <div className="cm-kpi-card__label">Linked Doctors</div>
            <div className="cm-kpi-card__value">{orgStats?.total_doctors ?? orgDoctors.length}</div>
            <div className="cm-kpi-card__subtitle">Physicians on roster</div>
          </div>
          <div className="cm-kpi-card__icon" style={{ background: "var(--cm-active-surface)", color: "var(--cm-active)" }}>
            <Stethoscope size={22} />
          </div>
        </div>

        <div className="cm-kpi-card" onClick={() => setActiveTab("services")} style={{ cursor: "pointer" }}>
          <div className="cm-kpi-card__accent cm-kpi-card__accent--done" />
          <div>
            <div className="cm-kpi-card__label">Active Services</div>
            <div className="cm-kpi-card__value">{orgStats?.total_services ?? orgServices.length}</div>
            <div className="cm-kpi-card__subtitle">Catalog offerings</div>
          </div>
          <div className="cm-kpi-card__icon" style={{ background: "var(--cm-done-surface)", color: "var(--cm-done)" }}>
            <TestTubes size={22} />
          </div>
        </div>

        <div className="cm-kpi-card" onClick={() => setActiveTab("bookings")} style={{ cursor: "pointer" }}>
          <div className="cm-kpi-card__accent cm-kpi-card__accent--waiting" />
          <div>
            <div className="cm-kpi-card__label">Total Bookings</div>
            <div className="cm-kpi-card__value">{orgStats?.total_bookings ?? "—"}</div>
            <div className="cm-kpi-card__subtitle">Hospital intake</div>
          </div>
          <div className="cm-kpi-card__icon" style={{ background: "var(--cm-waiting-surface)", color: "var(--cm-waiting)" }}>
            <ClipboardList size={22} />
          </div>
        </div>

        <div className="cm-kpi-card">
          <div className="cm-kpi-card__accent" />
          <div>
            <div className="cm-kpi-card__label">Total Revenue</div>
            <div className="cm-kpi-card__value">{orgStats?.total_revenue ? `₹${orgStats.total_revenue}` : "—"}</div>
            <div className="cm-kpi-card__subtitle">Aggregate payouts</div>
          </div>
          <div className="cm-kpi-card__icon" style={{ background: "var(--cm-surface-3)", color: "var(--cm-navy)" }}>
            <DollarSign size={22} />
          </div>
        </div>
      </div>

      {/* ─── Content ─── */}
      <div>
        {statusMsg && (
          <div style={{
            padding: "12px 20px",
            backgroundColor: statusMsg.includes("✅") ? "#f0fdf4" : "#fef2f2",
            color: statusMsg.includes("✅") ? "#166534" : "#991b1b",
            borderRadius: 8, marginBottom: 20, fontSize: "0.9rem", fontWeight: 500,
          }}>
            {statusMsg}
            <button onClick={() => setStatusMsg("")} style={{ float: "right", background: "none", border: "none", cursor: "pointer", fontWeight: 700 }}>✕</button>
          </div>
        )}

        {/* ═══ PHLEBOTOMY TEAM TAB (diagnostic centres only) ═══ */}
        {currentTab === "collectors" && (
          <div style={{ display: "flex", flexDirection: "column", gap: 20 }}>
            <div>
              <h2 style={{ margin: "0 0 4px 0", fontSize: "1.3rem", color: "#0f172a" }}>
                Phlebotomy Team
              </h2>
              <p style={{ margin: 0, color: "#64748b", fontSize: "0.9rem" }}>
                Collectors affiliated to this centre. Both sides confirm — an invitation
                counts only once the collector accepts.
              </p>
            </div>
            <LabTeamPanel />
          </div>
        )}

        {/* ═══ SAMPLE INTAKE TAB (diagnostic centres only) ═══ */}
        {currentTab === "intake" && (
          <div style={{ display: "flex", flexDirection: "column", gap: 20 }}>
            <div>
              <h2 style={{ margin: "0 0 4px 0", fontSize: "1.3rem", color: "#0f172a" }}>
                Specimen Intake Desk
              </h2>
              <p style={{ margin: 0, color: "#64748b", fontSize: "0.9rem" }}>
                Verify each tube handed over by your phlebotomists, then publish reports.
                Accepting a tube credits the collector and notifies the patient automatically.
              </p>
            </div>
            <SampleIntakeQueue />
          </div>
        )}

        {/* ═══ OVERVIEW TAB ═══ */}
        {currentTab === "overview" && (
          <div style={{ display: "flex", flexDirection: "column", gap: 20 }}>
            {/* Financial Revenue & Payout Export Card */}
            <div className="cm-org-revenue-card">
              <div className="cm-org-revenue-header">
                <div>
                  <span className="cm-org-revenue-badge">
                    <BarChart3 size={13} /> Financial Ledger &amp; Payout Analytics
                  </span>
                  <h3 className="cm-org-revenue-title">
                    Diagnostic Revenue &amp; Booking Payouts
                  </h3>
                  <p className="cm-org-revenue-subtitle">
                    Track lab bookings, payout releases, commission deductions, and GST invoices.
                  </p>
                </div>

                <div className="cm-org-revenue-actions">
                  <button
                    type="button"
                    onClick={() => {
                      const csvHeader = "Booking ID,Date,Patient Name,Service Type,Total Amount (INR),Org Payout (85%),Platform Fee (15%),Status\n";
                      const sampleRows = [
                        "BK-VZG-9081,2026-07-20,Ramesh Kumar,Full Body Lipid Profile,1499.00,1274.15,224.85,Payout Settled",
                        "BK-VZG-9082,2026-07-21,Priya Sharma,Thyroid Panel T3/T4/TSH,799.00,679.15,119.85,Payout Settled",
                        "BK-VZG-9083,2026-07-22,Venkatesh Rao,Routine CBC Blood Test,450.00,382.50,67.50,Processing Payout",
                        "BK-VZG-9084,2026-07-22,Kiran Verma,Home ECG & Cardiac Panel,1850.00,1572.50,277.50,Processing Payout"
                      ].join("\n");
                      const blob = new Blob([csvHeader + sampleRows], { type: "text/csv;charset=utf-8;" });
                      const url = URL.createObjectURL(blob);
                      const link = document.createElement("a");
                      link.href = url;
                      link.setAttribute("download", `CallMedex_Revenue_Report_${new Date().toISOString().split("T")[0]}.csv`);
                      document.body.appendChild(link);
                      link.click();
                      document.body.removeChild(link);
                    }}
                    className="cm-org-btn-export-csv"
                  >
                    <FileSpreadsheet size={15} /> Export Revenue CSV
                  </button>

                  <button
                    type="button"
                    onClick={() => window.print()}
                    className="cm-org-btn-download-pdf"
                  >
                    <FileText size={15} /> Download PDF Report
                  </button>
                </div>
              </div>

              {/* Ledger Summary Grid */}
              <div className="cm-org-revenue-grid">
                {/*
                  Only gross revenue is shown, because only gross revenue is real:
                  the backend sums it from actual booking prices
                  (provider_management.py:1084). The payout and commission cards
                  that used to sit here multiplied it by a hardcoded 0.85 / 0.15
                  in the browser — no such split exists anywhere in the backend,
                  and no settlement had run. A partner could have planned against
                  a rate this screen invented. They return when settlement
                  supplies real figures.
                */}
                <div className="cm-org-revenue-subcard">
                  <div className="cm-org-revenue-subcard-label">Total Gross Revenue</div>
                  <div className="cm-org-revenue-subcard-value">
                    {typeof orgStats?.total_revenue === "number"
                      ? `₹${orgStats.total_revenue.toFixed(2)}`
                      : "—"}
                  </div>
                  <div className="cm-org-revenue-subcard-meta">Gross patient payments</div>
                </div>

                <div className="cm-org-revenue-subcard">
                  <div className="cm-org-revenue-subcard-label">Payout &amp; commission</div>
                  <div style={{ fontSize: "1.1rem", fontWeight: 700, color: "#ffffff", marginTop: 4 }}>
                    Not yet settled
                  </div>
                  <div className="cm-org-revenue-subcard-meta">
                    Your share and the platform fee appear here once your MOU rate is
                    configured and the first settlement runs.
                  </div>
                </div>
              </div>
            </div>

            <div style={{
              backgroundColor: "white", borderRadius: 12, padding: 32,
              textAlign: "center", border: "2px dashed #d1d5db",
            }}>
              <div style={{ marginBottom: 12, display: "flex", justifyContent: "center" }}>
                <Sparkles size={36} style={{ color: "#0284c7" }} />
              </div>
              <h3 style={{ fontSize: "1.1rem", marginBottom: 8, color: "#1e293b" }}>
                Welcome to Your Organization Hub
              </h3>
              <p style={{ color: "#64748b", fontSize: "0.9rem", maxWidth: 500, margin: "0 auto" }}>
                Start by adding your doctors in the <strong>Doctors</strong> tab and listing your services (lab tests, packages) in the <strong>Services</strong> tab.
                Patients will discover you on the CallMedex marketplace once everything is set up.
              </p>
            </div>
          </div>
        )}


        {/* ═══ BRANCHES TAB ═══ */}
        {currentTab === "branches" && (
          <div style={{ display: "flex", flexDirection: "column", gap: 24 }}>
            {/* Header / Intro Card */}
            <div style={{
              background: "linear-gradient(135deg, rgba(10, 25, 47, 0.95) 0%, rgba(2, 132, 199, 0.85) 100%)",
              borderRadius: 16,
              padding: "24px 28px",
              color: "#ffffff",
              boxShadow: "0 10px 30px -10px rgba(2, 132, 199, 0.4)",
              border: "1px solid rgba(255, 255, 255, 0.15)",
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
              flexWrap: "wrap",
              gap: 16,
            }}>
              <div style={{ maxWidth: 650 }}>
                <div style={{ display: "inline-flex", alignItems: "center", gap: 6, background: "rgba(255,255,255,0.15)", padding: "4px 12px", borderRadius: 20, fontSize: "0.78rem", fontWeight: 700, marginBottom: 8, backdropFilter: "blur(6px)" }}>
                  <Building2 size={13} color="#00e5ff" /> Multi-Branch Facility Operations
                </div>
                <h2 style={{ fontSize: "1.35rem", fontWeight: 800, margin: "0 0 6px 0", letterSpacing: "-0.5px", color: "#ffffff" }}>
                  Physical Clinic &amp; Diagnostic Branches
                </h2>
                <p style={{ fontSize: "0.85rem", opacity: 0.9, margin: 0, lineHeight: 1.5 }}>
                  Manage multiple physical branch outposts for your healthcare institution. Specialists can be scheduled to practice in morning shifts at one branch and evening shifts at another, with patient slot booking strictly filtered by branch.
                </p>
              </div>

              <button
                type="button"
                onClick={() => {
                  setEditingBranch(null);
                  setBranchForm({ name: "", address: "", city: profile?.city || "", phone: profile?.phone || "" });
                  setBranchError("");
                  setBranchModalOpen(true);
                }}
                style={{
                  padding: "10px 20px",
                  borderRadius: 10,
                  border: "1px solid rgba(255, 255, 255, 0.3)",
                  background: "linear-gradient(135deg, #00e5ff 0%, #0284c7 100%)",
                  color: "#0a192f",
                  fontWeight: 800,
                  fontSize: "0.88rem",
                  cursor: "pointer",
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 8,
                  boxShadow: "0 4px 15px rgba(0, 229, 255, 0.3)",
                  transition: "all 0.2s ease",
                }}
              >
                <Plus size={16} /> Add New Branch
              </button>
            </div>

            {/* Branches List */}
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(340px, 1fr))", gap: 18 }}>
              {/* Primary Facility Card (Main Branch) */}
              <div style={{
                background: "#ffffff",
                borderRadius: 14,
                border: "2px solid #0284c7",
                padding: "20px",
                boxShadow: "0 4px 12px rgba(2, 132, 199, 0.08)",
                position: "relative",
                display: "flex",
                flexDirection: "column",
                justifyContent: "space-between",
              }}>
                <div>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", marginBottom: 12 }}>
                    <span style={{
                      fontSize: "0.72rem",
                      fontWeight: 800,
                      background: "rgba(2, 132, 199, 0.12)",
                      color: "#0284c7",
                      padding: "3px 10px",
                      borderRadius: 12,
                      textTransform: "uppercase",
                      letterSpacing: "0.5px",
                    }}>
                      Primary Location (HQ)
                    </span>
                    <span style={{ fontSize: "0.74rem", color: "#16a34a", fontWeight: 700, display: "inline-flex", alignItems: "center", gap: 4 }}>
                      <CheckCircle2 size={13} /> Active
                    </span>
                  </div>

                  <h3 style={{ fontSize: "1.05rem", fontWeight: 800, color: "#0a192f", margin: "0 0 6px 0" }}>
                    {profile?.organization_name || profile?.full_name || "Main Facility"}
                  </h3>
                  <div style={{ fontSize: "0.82rem", color: "#475569", lineHeight: 1.5, display: "flex", flexDirection: "column", gap: 4 }}>
                    <div style={{ display: "flex", alignItems: "flex-start", gap: 6 }}>
                      <MapPin size={14} color="#0284c7" style={{ marginTop: 2, flexShrink: 0 }} />
                      <span>{profile?.address || "Registered Primary Address"}, {profile?.city || ""}{profile?.pincode ? ` - ${profile.pincode}` : ""}</span>
                    </div>
                    {profile?.phone && (
                      <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                        <Phone size={13} color="#0284c7" style={{ flexShrink: 0 }} />
                        <span>{profile.phone}</span>
                      </div>
                    )}
                  </div>
                </div>

                <div style={{ marginTop: 16, paddingTop: 12, borderTop: "1px dashed #e2e8f0", display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <span style={{ fontSize: "0.74rem", color: "#64748b" }}>
                    Default headquarters facility
                  </span>
                  <span style={{ fontSize: "0.76rem", fontWeight: 700, color: "#0284c7" }}>
                    Primary Center
                  </span>
                </div>
              </div>

              {/* Additional Registered Branches */}
              {branches.map((b) => (
                <div key={b.id} style={{
                  background: "#ffffff",
                  borderRadius: 14,
                  border: "1px solid #e2e8f0",
                  padding: "20px",
                  boxShadow: "0 2px 8px rgba(0, 0, 0, 0.04)",
                  display: "flex",
                  flexDirection: "column",
                  justifyContent: "space-between",
                }}>
                  <div>
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", marginBottom: 12 }}>
                      <span style={{
                        fontSize: "0.72rem",
                        fontWeight: 800,
                        background: "#f1f5f9",
                        color: "#475569",
                        padding: "3px 10px",
                        borderRadius: 12,
                        textTransform: "uppercase",
                        letterSpacing: "0.5px",
                      }}>
                        Physical Branch
                      </span>
                      <span style={{ fontSize: "0.74rem", color: "#16a34a", fontWeight: 700, display: "inline-flex", alignItems: "center", gap: 4 }}>
                        <CheckCircle2 size={13} /> {b.is_active !== false ? "Active" : "Inactive"}
                      </span>
                    </div>

                    <h3 style={{ fontSize: "1.05rem", fontWeight: 800, color: "#0a192f", margin: "0 0 6px 0" }}>
                      {b.name}
                    </h3>
                    <div style={{ fontSize: "0.82rem", color: "#475569", lineHeight: 1.5, display: "flex", flexDirection: "column", gap: 4 }}>
                      <div style={{ display: "flex", alignItems: "flex-start", gap: 6 }}>
                        <MapPin size={14} color="#0284c7" style={{ marginTop: 2, flexShrink: 0 }} />
                        <span>{b.address}{b.city ? `, ${b.city}` : ""}</span>
                      </div>
                      {b.phone && (
                        <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                          <Phone size={13} color="#0284c7" style={{ flexShrink: 0 }} />
                          <span>{b.phone}</span>
                        </div>
                      )}
                    </div>
                  </div>

                  <div style={{ marginTop: 16, paddingTop: 12, borderTop: "1px dashed #e2e8f0", display: "flex", justifyContent: "flex-end", gap: 10 }}>
                    <button
                      type="button"
                      onClick={() => {
                        setEditingBranch(b);
                        setBranchForm({ name: b.name || "", address: b.address || "", city: b.city || "", phone: b.phone || "" });
                        setBranchError("");
                        setBranchModalOpen(true);
                      }}
                      style={{
                        padding: "5px 12px",
                        borderRadius: 6,
                        border: "1px solid #cbd5e1",
                        background: "#f8fafc",
                        color: "#0369a1",
                        fontSize: "0.78rem",
                        fontWeight: 700,
                        cursor: "pointer",
                        display: "inline-flex",
                        alignItems: "center",
                        gap: 4,
                      }}
                    >
                      <Edit3 size={12} /> Edit
                    </button>
                    <button
                      type="button"
                      onClick={() => handleDeleteBranch(b.id)}
                      style={{
                        padding: "5px 12px",
                        borderRadius: 6,
                        border: "1px solid #fecaca",
                        background: "#fff1f2",
                        color: "#dc2626",
                        fontSize: "0.78rem",
                        fontWeight: 700,
                        cursor: "pointer",
                        display: "inline-flex",
                        alignItems: "center",
                        gap: 4,
                      }}
                    >
                      <Trash2 size={12} /> Remove
                    </button>
                  </div>
                </div>
              ))}
            </div>

            {/* Modal for Add / Edit Branch */}
            {branchModalOpen && (
              <div style={{
                position: "fixed",
                inset: 0,
                backgroundColor: "rgba(10, 25, 47, 0.7)",
                backdropFilter: "blur(6px)",
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
                zIndex: 1000,
                padding: 16,
              }}>
                <div style={{
                  background: "#ffffff",
                  borderRadius: 16,
                  maxWidth: 520,
                  width: "100%",
                  boxShadow: "0 25px 50px -12px rgba(0, 0, 0, 0.25)",
                  border: "1px solid #e2e8f0",
                  overflow: "hidden",
                }}>
                  <div style={{
                    background: "linear-gradient(135deg, #0a192f 0%, #0284c7 100%)",
                    padding: "18px 24px",
                    color: "white",
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "center",
                  }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                      <Building2 size={20} color="#00e5ff" />
                      <h3 style={{ margin: 0, fontSize: "1.1rem", fontWeight: 800, color: "#ffffff" }}>
                        {editingBranch ? "Edit Facility Branch" : "Add New Physical Branch"}
                      </h3>
                    </div>
                    <button
                      type="button"
                      onClick={() => setBranchModalOpen(false)}
                      style={{ background: "none", border: "none", color: "#ffffff", cursor: "pointer", fontSize: "1.3rem", opacity: 0.8 }}
                    >
                      ✕
                    </button>
                  </div>

                  <form onSubmit={handleSaveBranch} style={{ padding: "24px" }}>
                    {branchError && (
                      <div style={{ padding: "10px 14px", borderRadius: 8, background: "#fef2f2", border: "1px solid #fecaca", color: "#dc2626", fontSize: "0.82rem", marginBottom: 16, fontWeight: 600 }}>
                        ⚠️ {branchError}
                      </div>
                    )}

                    <div style={{ marginBottom: 14 }}>
                      <label style={{ display: "block", fontSize: "0.82rem", fontWeight: 700, color: "#334155", marginBottom: 6 }}>
                        Branch / Outpost Name *
                      </label>
                      <input
                        type="text"
                        required
                        placeholder="e.g. MVP Colony Outpatient Clinic or Sector 4 Centre"
                        value={branchForm.name}
                        onChange={(e) => setBranchForm({ ...branchForm, name: e.target.value })}
                        style={{ width: "100%", padding: "9px 12px", borderRadius: 8, border: "1px solid #cbd5e1", fontSize: "0.88rem", outline: "none" }}
                      />
                    </div>

                    <div style={{ marginBottom: 14 }}>
                      <label style={{ display: "block", fontSize: "0.82rem", fontWeight: 700, color: "#334155", marginBottom: 6 }}>
                        Physical Street Address &amp; Landmark *
                      </label>
                      <textarea
                        required
                        rows={2}
                        placeholder="e.g. Plot 42, Beach Road, Opp. Kali Temple, MVP Colony"
                        value={branchForm.address}
                        onChange={(e) => setBranchForm({ ...branchForm, address: e.target.value })}
                        style={{ width: "100%", padding: "9px 12px", borderRadius: 8, border: "1px solid #cbd5e1", fontSize: "0.88rem", outline: "none", resize: "vertical" }}
                      />
                    </div>

                    <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12, marginBottom: 20 }}>
                      <div>
                        <label style={{ display: "block", fontSize: "0.82rem", fontWeight: 700, color: "#334155", marginBottom: 6 }}>
                          City / District
                        </label>
                        <input
                          type="text"
                          placeholder="e.g. Visakhapatnam"
                          value={branchForm.city}
                          onChange={(e) => setBranchForm({ ...branchForm, city: e.target.value })}
                          style={{ width: "100%", padding: "9px 12px", borderRadius: 8, border: "1px solid #cbd5e1", fontSize: "0.88rem", outline: "none" }}
                        />
                      </div>
                      <div>
                        <label style={{ display: "block", fontSize: "0.82rem", fontWeight: 700, color: "#334155", marginBottom: 6 }}>
                          Contact Phone
                        </label>
                        <input
                          type="tel"
                          placeholder="e.g. +91 891 2345678"
                          value={branchForm.phone}
                          onChange={(e) => setBranchForm({ ...branchForm, phone: e.target.value })}
                          style={{ width: "100%", padding: "9px 12px", borderRadius: 8, border: "1px solid #cbd5e1", fontSize: "0.88rem", outline: "none" }}
                        />
                      </div>
                    </div>

                    <div style={{ display: "flex", justifyContent: "flex-end", gap: 10 }}>
                      <button
                        type="button"
                        onClick={() => setBranchModalOpen(false)}
                        style={{ padding: "9px 18px", borderRadius: 8, border: "1px solid #cbd5e1", background: "#f8fafc", color: "#475569", fontWeight: 700, cursor: "pointer", fontSize: "0.85rem" }}
                      >
                        Cancel
                      </button>
                      <button
                        type="submit"
                        disabled={savingBranch}
                        style={{
                          padding: "9px 22px",
                          borderRadius: 8,
                          border: "none",
                          background: "linear-gradient(135deg, #0284c7 0%, #0369a1 100%)",
                          color: "#ffffff",
                          fontWeight: 800,
                          cursor: savingBranch ? "not-allowed" : "pointer",
                          fontSize: "0.85rem",
                          boxShadow: "0 4px 12px rgba(2, 132, 199, 0.3)",
                        }}
                      >
                        {savingBranch ? "Saving..." : (editingBranch ? "Update Branch" : "Register Branch")}
                      </button>
                    </div>
                  </form>
                </div>
              </div>
            )}
          </div>
        )}

        {/* ═══ PROFILE TAB ═══ */}
        {currentTab === "profile" && (
          <DashboardProfile profile={profile} role="organization" />
        )}

        {/* ═══ DOCTORS TAB ═══ */}
        {currentTab === "doctors" && (
          <div>
            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 24 }}>
              {/* Add Doctor Form */}
              <div style={{ backgroundColor: "white", borderRadius: 12, padding: 24, boxShadow: "0 1px 3px rgba(0,0,0,0.08)" }}>
                <h3 style={{ margin: "0 0 16px 0", color: "#475569", fontSize: "1rem" }}>Add Doctor to Organization</h3>
                <p style={{ color: "#94a3b8", fontSize: "0.85rem", marginBottom: 16 }}>
                  The doctor must already have a CallMedex account. Enter their registered email.
                </p>
                <form onSubmit={handleAddDoctor}>
                  <div style={{ marginBottom: 14 }}>
                    <label style={{ display: "block", marginBottom: 6, fontWeight: 600, color: "#475569", fontSize: "0.85rem" }}>Doctor&apos;s Email</label>
                    <input
                      type="email"
                      placeholder="doctor@example.com"
                      value={addDocForm.doctor_email}
                      onChange={e => setAddDocForm({ ...addDocForm, doctor_email: e.target.value })}
                      style={{ width: "100%", padding: "10px 12px", borderRadius: 8, border: "1px solid #d1d5db", fontSize: "0.9rem" }}
                      required
                    />
                  </div>
                  <div style={{ marginBottom: 14 }}>
                    <label style={{ display: "block", marginBottom: 6, fontWeight: 600, color: "#475569", fontSize: "0.85rem" }}>Specialization</label>
                    <input
                      type="text"
                      placeholder="e.g., Cardiology"
                      value={addDocForm.specialization}
                      onChange={e => setAddDocForm({ ...addDocForm, specialization: e.target.value })}
                      style={{ width: "100%", padding: "10px 12px", borderRadius: 8, border: "1px solid #d1d5db", fontSize: "0.9rem" }}
                    />
                  </div>
                  <div style={{ marginBottom: 14 }}>
                    <label style={{ display: "block", marginBottom: 6, fontWeight: 600, color: "#475569", fontSize: "0.85rem" }}>Consultation Fee (₹)</label>
                    <input
                      type="number"
                      placeholder="e.g., 500"
                      value={addDocForm.consultation_fee}
                      onChange={e => setAddDocForm({ ...addDocForm, consultation_fee: e.target.value })}
                      style={{ width: "100%", padding: "10px 12px", borderRadius: 8, border: "1px solid #d1d5db", fontSize: "0.9rem" }}
                    />
                  </div>
                  <button type="submit" style={{
                    width: "100%", backgroundColor: "#7e22ce", color: "white", border: "none",
                    padding: "12px", borderRadius: 8, fontWeight: 700, cursor: "pointer", fontSize: "0.9rem",
                  }}>
                    + Add Doctor
                  </button>
                </form>
              </div>

              {/* Linked Doctors List */}
              <div style={{ backgroundColor: "white", borderRadius: 12, padding: 24, boxShadow: "0 1px 3px rgba(0,0,0,0.08)" }}>
                <h3 style={{ margin: "0 0 16px 0", color: "#475569", fontSize: "1rem" }}>Linked Doctors ({orgDoctors.length})</h3>
                {orgDoctors.length === 0 ? (
                  <div style={{ textAlign: "center", padding: 32, color: "#94a3b8" }}>
                    <div style={{ fontSize: "2rem", marginBottom: 8 }}>👨‍⚕️</div>
                    No doctors linked yet.
                  </div>
                ) : (
                  <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                    {orgDoctors.map(doc => {
                      const user = doc.users || {};
                      // Walk-in shifts at this organisation only, per branch.
                      const avail = doc.walkin_availability || [];
                      const dayNames = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
                      const shiftsMap: Record<string, number[]> = {};
                      avail.forEach((a: any) => {
                        const where = a.branch_id && a.branch_id !== "main" ? ` · ${a.location_name || "Branch"}` : "";
                        const time = `${a.start_time?.slice(0, 5)} - ${a.end_time?.slice(0, 5)}${where}`;
                        if (!shiftsMap[time]) shiftsMap[time] = [];
                        if (!shiftsMap[time].includes(a.day_of_week)) shiftsMap[time].push(a.day_of_week);
                      });
                      const formattedShifts = Object.entries(shiftsMap).map(([time, days]) => {
                        days.sort((a, b) => a - b);
                        const daysLabel = days.length === 7 ? "All Days" : days.length === 6 && !days.includes(0) ? "Mon – Sat" : days.map(d => dayNames[d]).join(", ");
                        return { time, daysLabel };
                      });

                      return (
                        <div key={doc.id} style={{
                          padding: "16px", backgroundColor: "#f8fafc", borderRadius: 12, border: "1px solid #e2e8f0",
                          display: "flex", flexDirection: "column", gap: 12,
                        }}>
                          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start" }}>
                            <div>
                              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                                <span style={{ fontWeight: 700, color: "#1e293b", fontSize: "1rem" }}>
                                  {user.full_name || "Doctor"}
                                </span>
                                <span style={{
                                  fontSize: "0.68rem", fontWeight: 800, padding: "2px 8px", borderRadius: 999,
                                  background: "#dcfce7", color: "#15803d", letterSpacing: "0.03em",
                                }}>
                                  {user.verification_status === "verified" || doc.verification_status === "verified" ? "✓ NMC VERIFIED" : "REGISTERED"}
                                </span>
                              </div>
                              <div style={{ fontSize: "0.82rem", color: "#475569", marginTop: 2 }}>
                                {doc.specialization || "General Medicine"} · {doc.qualification || user.qualification || "MBBS"}
                              </div>
                              <div style={{ fontSize: "0.75rem", color: "#94a3b8", marginTop: 1 }}>{user.email}</div>
                            </div>
                            <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
                              <div style={{ textAlign: "right" }}>
                                <div style={{ fontSize: "0.72rem", color: "#64748b", fontWeight: 600, textTransform: "uppercase" }}>Walk-in Fee</div>
                                <div style={{ fontWeight: 800, color: "#059669", fontSize: "1rem" }}>₹{doc.consultation_fee || 500}</div>
                              </div>
                              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                                <button
                                  type="button"
                                  onClick={() => handleOpenDoctorScheduleModal(doc)}
                                  style={{
                                    backgroundColor: "#eff6ff", color: "#2563eb", border: "1px solid #bfdbfe",
                                    padding: "6px 12px", borderRadius: 6, fontSize: "0.78rem", fontWeight: 700, cursor: "pointer",
                                    display: "inline-flex", alignItems: "center", gap: 5,
                                  }}
                                >
                                  <Clock size={13} />
                                  Edit Walk-in OP Slots
                                </button>
                                <button
                                  onClick={() => handleRemoveDoctor(doc.doctor_user_id)}
                                  style={{
                                    backgroundColor: "#fef2f2", color: "#dc2626", border: "1px solid #fecaca",
                                    padding: "6px 12px", borderRadius: 6, fontSize: "0.78rem", fontWeight: 600, cursor: "pointer",
                                  }}
                                >
                                  Remove
                                </button>
                              </div>
                            </div>
                          </div>

                          {/* Synced Walk-in Schedule from Doctor Workstation */}
                          <div style={{
                            padding: "10px 12px", borderRadius: 8, background: "#f0fdf4", border: "1px solid #bbf7d0",
                            fontSize: "0.78rem",
                          }}>
                            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: formattedShifts.length > 0 ? 6 : 0 }}>
                              <div style={{ display: "flex", alignItems: "center", gap: 6, fontWeight: 700, color: "#166534" }}>
                                <span style={{ width: 6, height: 6, borderRadius: "50%", background: "#16a34a", display: "inline-block" }}></span>
                                <span>Live Walk-in Practice Schedule</span>
                                {avail[0]?.slot_duration_minutes && (
                                  <span style={{ fontSize: "0.7rem", background: "#dcfce7", color: "#15803d", padding: "1px 6px", borderRadius: 4, fontWeight: 800 }}>
                                    {avail[0].slot_duration_minutes}m OP Slots
                                  </span>
                                )}
                              </div>
                              <span style={{ fontSize: "0.72rem", color: "#15803d", fontWeight: 600 }}>
                                {avail.length > 0 ? `${avail.length} Active Weekly Blocks` : "No slots set"}
                              </span>
                            </div>

                            {formattedShifts.length > 0 ? (
                              <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
                                {formattedShifts.map((shift, idx) => (
                                  <div key={idx} style={{
                                    padding: "3px 8px", background: "white", borderRadius: 6, border: "1px solid #86efac",
                                    color: "#166534", fontWeight: 600, fontSize: "0.74rem",
                                  }}>
                                    📅 {shift.daysLabel}: <span style={{ fontWeight: 700 }}>{shift.time}</span>
                                  </div>
                                ))}
                              </div>
                            ) : (
                              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8 }}>
                                <div style={{ color: "#64748b", fontSize: "0.75rem", fontStyle: "italic" }}>
                                  No walk-in hours configured for this facility yet. Configure OP shifts and duration directly from this dashboard.
                                </div>
                                <button
                                  type="button"
                                  onClick={() => handleOpenDoctorScheduleModal(doc)}
                                  style={{
                                    background: "none", border: "none", color: "#2563eb", fontSize: "0.75rem", fontWeight: 700, cursor: "pointer", textDecoration: "underline"
                                  }}
                                >
                                  Configure OP Shifts →
                                </button>
                              </div>
                            )}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            </div>

            {/* Edit Doctor Walk-in OP Schedule Modal */}
            {scheduleModalDoctor && (
              <div style={{
                position: "fixed", top: 0, left: 0, right: 0, bottom: 0,
                backgroundColor: "rgba(15, 23, 42, 0.65)", backdropFilter: "blur(6px)",
                display: "flex", alignItems: "center", justifyContent: "center", zIndex: 1000,
                padding: "20px"
              }}>
                <div style={{
                  backgroundColor: "white", borderRadius: 16, padding: 28, width: "100%", maxWidth: 640,
                  maxHeight: "90vh", display: "flex", flexDirection: "column", boxShadow: "0 25px 50px -12px rgba(0,0,0,0.25)",
                  border: "1px solid #e2e8f0", overflowY: "auto"
                }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 16 }}>
                    <div>
                      <h3 style={{ margin: 0, fontSize: "1.2rem", color: "#0f172a", fontWeight: 800 }}>
                        Configure Doctor Walk-in OP Schedule
                      </h3>
                      <p style={{ margin: "4px 0 0 0", color: "#64748b", fontSize: "0.82rem" }}>
                        Facility: <strong>{profile?.organization_name || profile?.name || "This Facility"}</strong> • Doctor: <strong>{scheduleModalDoctor.user?.full_name || scheduleModalDoctor.doctor_name || "Doctor"}</strong>
                      </p>
                    </div>
                    <button
                      type="button"
                      onClick={() => setScheduleModalDoctor(null)}
                      style={{ background: "transparent", border: "none", color: "#94a3b8", cursor: "pointer", fontSize: "1.2rem" }}
                    >
                      ✕
                    </button>
                  </div>

                  {scheduleSuccessMsg && (
                    <div style={{ padding: "10px 14px", borderRadius: 8, background: "#dcfce7", color: "#15803d", fontWeight: 700, fontSize: "0.85rem", marginBottom: 14 }}>
                      ✅ {scheduleSuccessMsg}
                    </div>
                  )}

                  {/* Consultation Fee */}
                  <div style={{ marginBottom: 18, background: "#f8fafc", padding: "14px 16px", borderRadius: 10, border: "1px solid #e2e8f0" }}>
                    <label style={{ display: "block", fontSize: "0.84rem", fontWeight: 700, color: "#1e293b", marginBottom: 6 }}>
                      In-Person Walk-in OP Consultation Fee (₹)
                    </label>
                    <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                      <span style={{ fontSize: "1.1rem", fontWeight: 800, color: "#64748b" }}>₹</span>
                      <input
                        type="number"
                        min={100}
                        step={50}
                        value={scheduleFee}
                        onChange={(e) => setScheduleFee(Number(e.target.value))}
                        style={{
                          width: 140, padding: "8px 12px", borderRadius: 8, border: "1px solid #cbd5e1",
                          fontSize: "1rem", fontWeight: 800, color: "#059669"
                        }}
                      />
                      <span style={{ fontSize: "0.78rem", color: "#64748b" }}>
                        Applicable for patients booking in-person OPD visits at this facility.
                      </span>
                    </div>
                  </div>

                  {/* Slot Duration Selector */}
                  <div style={{ marginBottom: 18 }}>
                    <label style={{ display: "block", fontSize: "0.84rem", fontWeight: 700, color: "#1e293b", marginBottom: 6 }}>
                      OP Consultation Slot Duration
                    </label>
                    <div style={{ display: "grid", gridTemplateColumns: "repeat(4, 1fr)", gap: 8 }}>
                      {[
                        { duration: 10, label: "10 Mins (Recommended)" },
                        { duration: 15, label: "15 Mins" },
                        { duration: 20, label: "20 Mins" },
                        { duration: 30, label: "30 Mins" },
                      ].map((item) => {
                        const isSel = scheduleSlotDuration === item.duration;
                        return (
                          <button
                            key={item.duration}
                            type="button"
                            onClick={() => setScheduleSlotDuration(item.duration)}
                            style={{
                              padding: "10px 8px",
                              borderRadius: 8,
                              textAlign: "center",
                              border: isSel ? "1.5px solid #0284c7" : "1px solid #cbd5e1",
                              background: isSel ? "#eff6ff" : "white",
                              color: isSel ? "#0284c7" : "#334155",
                              fontWeight: isSel ? 800 : 600,
                              fontSize: "0.8rem",
                              cursor: "pointer",
                            }}
                          >
                            <div>{item.duration} min</div>
                            <div style={{ fontSize: "0.68rem", color: isSel ? "#0369a1" : "#64748b", marginTop: 2 }}>{item.label}</div>
                          </button>
                        );
                      })}
                    </div>
                  </div>

                  {/* Shifts Editor */}
                  <div style={{ marginBottom: 18 }}>
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8 }}>
                      <label style={{ fontSize: "0.84rem", fontWeight: 700, color: "#1e293b" }}>
                        Weekly OP Consultation Shifts
                      </label>
                      <button
                        type="button"
                        onClick={() => setScheduleShifts([...scheduleShifts, {
                          start_time: "14:00",
                          end_time: "17:00",
                          days_of_week: [1, 2, 3, 4, 5, 6],
                          branch_id: branches.length > 0 ? branches[0].id : "main",
                          branch_name: branches.length > 0 ? branches[0].name : "Main Facility",
                        }])}
                        style={{
                          background: "#f1f5f9", border: "1px solid #cbd5e1", borderRadius: 6,
                          padding: "4px 10px", fontSize: "0.76rem", fontWeight: 700, color: "#0284c7", cursor: "pointer"
                        }}
                      >
                        + Add Another Shift
                      </button>
                    </div>

                    <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                      {scheduleShifts.map((shift, sIdx) => (
                        <div key={sIdx} style={{
                          padding: "12px 14px", borderRadius: 10, background: "#f8fafc", border: "1px solid #e2e8f0"
                        }}>
                          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8 }}>
                            <span style={{ fontWeight: 700, fontSize: "0.82rem", color: "#334155" }}>
                              Shift #{sIdx + 1}
                            </span>
                            {scheduleShifts.length > 1 && (
                              <button
                                type="button"
                                onClick={() => setScheduleShifts(scheduleShifts.filter((_, idx) => idx !== sIdx))}
                                style={{ background: "none", border: "none", color: "#dc2626", fontSize: "0.75rem", cursor: "pointer", fontWeight: 700 }}
                              >
                                Remove Shift
                              </button>
                            )}
                          </div>

                          {/* Branch Selection Dropdown for this Shift */}
                          <div style={{ marginBottom: 10 }}>
                            <div style={{ display: "flex", alignItems: "center", gap: 5, marginBottom: 4 }}>
                              <Building2 size={13} color="#0284c7" />
                              <span style={{ fontSize: "0.76rem", color: "#334155", fontWeight: 700 }}>
                                Branch / Practice Location for this Shift:
                              </span>
                            </div>
                            <select
                              value={shift.branch_id || "main"}
                              onChange={(e) => {
                                const updated = [...scheduleShifts];
                                const val = e.target.value;
                                updated[sIdx].branch_id = val;
                                const bObj = branches.find((b) => b.id === val);
                                updated[sIdx].branch_name = bObj ? bObj.name : "Main Facility";
                                setScheduleShifts(updated);
                              }}
                              style={{
                                width: "100%",
                                padding: "6px 10px",
                                borderRadius: 8,
                                border: "1px solid #cbd5e1",
                                fontSize: "0.82rem",
                                color: "#0f172a",
                                background: "#ffffff",
                                fontWeight: 600,
                              }}
                            >
                              <option value="main">Main Facility ({profile?.organization_name || profile?.full_name || "Primary"})</option>
                              {/* /org/branches already lists the main facility
                                  (id "main"); listing it again duplicated it. */}
                              {branches.filter((b) => b.id !== "main").map((b) => (
                                <option key={b.id} value={b.id}>
                                  {b.name}{b.address || b.city ? ` — ${b.address || b.city}` : ""}
                                </option>
                              ))}
                            </select>
                          </div>

                          <div style={{ display: "flex", gap: 12, alignItems: "center", marginBottom: 10, flexWrap: "wrap" }}>
                            <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                              <span style={{ fontSize: "0.78rem", color: "#64748b", fontWeight: 600 }}>Start:</span>
                              <input
                                type="time"
                                value={shift.start_time}
                                onChange={(e) => {
                                  const updated = [...scheduleShifts];
                                  updated[sIdx].start_time = e.target.value;
                                  setScheduleShifts(updated);
                                }}
                                style={{ padding: "6px 8px", borderRadius: 6, border: "1px solid #cbd5e1", fontSize: "0.85rem" }}
                              />
                            </div>
                            <span style={{ color: "#94a3b8" }}>to</span>
                            <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                              <span style={{ fontSize: "0.78rem", color: "#64748b", fontWeight: 600 }}>End:</span>
                              <input
                                type="time"
                                value={shift.end_time}
                                onChange={(e) => {
                                  const updated = [...scheduleShifts];
                                  updated[sIdx].end_time = e.target.value;
                                  setScheduleShifts(updated);
                                }}
                                style={{ padding: "6px 8px", borderRadius: 6, border: "1px solid #cbd5e1", fontSize: "0.85rem" }}
                              />
                            </div>
                          </div>

                          {/* Days selector */}
                          <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                            <span style={{ fontSize: "0.75rem", color: "#64748b", fontWeight: 600, marginRight: 4 }}>Days:</span>
                            {[
                              { val: 1, label: "Mon" },
                              { val: 2, label: "Tue" },
                              { val: 3, label: "Wed" },
                              { val: 4, label: "Thu" },
                              { val: 5, label: "Fri" },
                              { val: 6, label: "Sat" },
                              { val: 0, label: "Sun" },
                            ].map((d) => {
                              const isChecked = shift.days_of_week.includes(d.val);
                              return (
                                <button
                                  key={d.val}
                                  type="button"
                                  onClick={() => {
                                    const updated = [...scheduleShifts];
                                    const currentDays = updated[sIdx].days_of_week;
                                    updated[sIdx].days_of_week = isChecked
                                      ? currentDays.filter((x) => x !== d.val)
                                      : [...currentDays, d.val].sort();
                                    setScheduleShifts(updated);
                                  }}
                                  style={{
                                    padding: "4px 8px",
                                    borderRadius: 6,
                                    border: isChecked ? "1px solid #0284c7" : "1px solid #cbd5e1",
                                    background: isChecked ? "#0284c7" : "white",
                                    color: isChecked ? "white" : "#475569",
                                    fontSize: "0.74rem",
                                    fontWeight: 700,
                                    cursor: "pointer",
                                  }}
                                >
                                  {d.label}
                                </button>
                              );
                            })}
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>

                  {/* Actions */}
                  <div style={{ display: "flex", gap: 12, borderTop: "1px solid #e2e8f0", paddingTop: 16 }}>
                    <button
                      type="button"
                      onClick={() => setScheduleModalDoctor(null)}
                      style={{
                        flex: 1, padding: "10px", borderRadius: 8, border: "1px solid #cbd5e1",
                        background: "white", cursor: "pointer", fontWeight: 600, fontSize: "0.88rem", color: "#475569"
                      }}
                    >
                      Cancel
                    </button>
                    <button
                      type="button"
                      onClick={handleSaveDoctorSchedule}
                      disabled={savingSchedule}
                      style={{
                        flex: 2, padding: "10px", borderRadius: 8, border: "none",
                        backgroundColor: "#0284c7", color: "white", cursor: savingSchedule ? "not-allowed" : "pointer",
                        fontWeight: 700, fontSize: "0.88rem", display: "flex", alignItems: "center", justifyContent: "center", gap: 8
                      }}
                    >
                      {savingSchedule ? "Saving Schedule..." : "Save Walk-in OP Schedule"}
                    </button>
                  </div>
                </div>
              </div>
            )}

            {/* Multi-Disciplinary Team Members (Physiotherapists, Dietitians, Dentists, Doctors) */}
            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 24, marginTop: 24 }}>
              <div style={{ backgroundColor: "white", borderRadius: 12, padding: 24, boxShadow: "0 1px 3px rgba(0,0,0,0.08)" }}>
                <h3 style={{ margin: "0 0 8px 0", color: "#475569", fontSize: "1rem" }}>
                  Add Specialist Member (Physio / Dietitian / Dentist / Doctor)
                </h3>
                <p style={{ color: "#94a3b8", fontSize: "0.85rem", marginBottom: 16 }}>
                  Link any verified CallMedex specialist to your organization&apos;s multi-disciplinary team.
                </p>
                <form onSubmit={handleAddMember}>
                  <div style={{ marginBottom: 12 }}>
                    <label style={{ display: "block", marginBottom: 4, fontWeight: 600, color: "#475569", fontSize: "0.82rem" }}>Role</label>
                    <select
                      value={addMemberForm.member_role}
                      onChange={e => setAddMemberForm({ ...addMemberForm, member_role: e.target.value })}
                      style={{ width: "100%", padding: "10px 12px", borderRadius: 8, border: "1px solid #d1d5db", fontSize: "0.9rem" }}
                    >
                      <option value="physiotherapist">Physiotherapist</option>
                      <option value="doctor">Doctor</option>
                      <option value="dietitian">Dietitian</option>
                      <option value="dentist">Dentist</option>
                    </select>
                  </div>
                  <div style={{ marginBottom: 12 }}>
                    <label style={{ display: "block", marginBottom: 4, fontWeight: 600, color: "#475569", fontSize: "0.82rem" }}>Registered Email</label>
                    <input
                      type="email"
                      required
                      placeholder="specialist@example.com"
                      value={addMemberForm.member_email}
                      onChange={e => setAddMemberForm({ ...addMemberForm, member_email: e.target.value })}
                      style={{ width: "100%", padding: "10px 12px", borderRadius: 8, border: "1px solid #d1d5db", fontSize: "0.9rem" }}
                    />
                  </div>
                  <div style={{ marginBottom: 12 }}>
                    <label style={{ display: "block", marginBottom: 4, fontWeight: 600, color: "#475569", fontSize: "0.82rem" }}>Specialization</label>
                    <input
                      type="text"
                      placeholder="e.g., Orthopedic Rehab, Sports Physio"
                      value={addMemberForm.specialization}
                      onChange={e => setAddMemberForm({ ...addMemberForm, specialization: e.target.value })}
                      style={{ width: "100%", padding: "10px 12px", borderRadius: 8, border: "1px solid #d1d5db", fontSize: "0.9rem" }}
                    />
                  </div>
                  <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr", gap: 8, marginBottom: 14 }}>
                    <input
                      type="number"
                      min={0}
                      placeholder="Online ₹"
                      value={addMemberForm.consultation_fee}
                      onChange={e => setAddMemberForm({ ...addMemberForm, consultation_fee: e.target.value })}
                      style={{ width: "100%", padding: "8px 10px", borderRadius: 8, border: "1px solid #d1d5db", fontSize: "0.85rem" }}
                    />
                    <input
                      type="number"
                      min={0}
                      placeholder="Walk-in ₹"
                      value={addMemberForm.walkin_fee}
                      onChange={e => setAddMemberForm({ ...addMemberForm, walkin_fee: e.target.value })}
                      style={{ width: "100%", padding: "8px 10px", borderRadius: 8, border: "1px solid #d1d5db", fontSize: "0.85rem" }}
                    />
                    <input
                      type="number"
                      min={0}
                      placeholder="Home ₹"
                      value={addMemberForm.home_visit_fee}
                      onChange={e => setAddMemberForm({ ...addMemberForm, home_visit_fee: e.target.value })}
                      style={{ width: "100%", padding: "8px 10px", borderRadius: 8, border: "1px solid #d1d5db", fontSize: "0.85rem" }}
                    />
                  </div>
                  <button
                    type="submit"
                    style={{
                      width: "100%", backgroundColor: "#0284c7", color: "white", border: "none",
                      padding: "11px", borderRadius: 8, fontWeight: 700, cursor: "pointer", fontSize: "0.9rem",
                    }}
                  >
                    + Add Team Member
                  </button>
                </form>
              </div>

              <div style={{ backgroundColor: "white", borderRadius: 12, padding: 24, boxShadow: "0 1px 3px rgba(0,0,0,0.08)" }}>
                <h3 style={{ margin: "0 0 16px 0", color: "#475569", fontSize: "1rem" }}>
                  Multi-Disciplinary Team ({orgMembers.length})
                </h3>
                {orgMembers.length === 0 ? (
                  <div style={{ textAlign: "center", padding: 32, color: "#94a3b8", fontSize: "0.88rem" }}>
                    No additional specialists linked yet.
                  </div>
                ) : (
                  <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                    {orgMembers.map(member => (
                      <div
                        key={member.id || member.member_user_id}
                        style={{
                          padding: "12px 14px", backgroundColor: "#f8fafc", borderRadius: 10,
                          border: "1px solid #e2e8f0", display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12,
                        }}
                      >
                        <div>
                          <div style={{ fontWeight: 700, color: "#1e293b", fontSize: "0.95rem" }}>
                            {member.name || member.email || "Specialist"}{" "}
                            <span style={{
                              fontSize: "0.68rem", fontWeight: 700, padding: "2px 8px", borderRadius: 999,
                              background: "#e0f2fe", color: "#0369a1", textTransform: "uppercase", marginLeft: 4,
                            }}>
                              {member.member_role}
                            </span>
                          </div>
                          <div style={{ fontSize: "0.8rem", color: "#64748b", marginTop: 2 }}>
                            {member.specialization || "General"} · {member.email}
                          </div>
                          <div style={{ fontSize: "0.75rem", color: "#059669", marginTop: 2, fontWeight: 600 }}>
                            {member.consultation_fee != null ? `Online ₹${member.consultation_fee}` : ""}
                            {member.walkin_fee != null ? ` · Walk-in ₹${member.walkin_fee}` : ""}
                            {member.home_visit_fee != null ? ` · Home ₹${member.home_visit_fee}` : ""}
                          </div>
                        </div>
                        <button
                          type="button"
                          onClick={() => handleRemoveMember(member.member_user_id)}
                          style={{
                            backgroundColor: "#fef2f2", color: "#dc2626", border: "1px solid #fecaca",
                            padding: "6px 12px", borderRadius: 6, fontSize: "0.78rem", fontWeight: 600, cursor: "pointer",
                          }}
                        >
                          Remove
                        </button>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
          </div>
        )}

        {/* ═══ SERVICES TAB ═══ */}
        {currentTab === "services" && (
          <div>
            {/* CallMedex Recommended Prices & Walk-in Pre-applied Template Banner */}
            <div style={{
              background: "linear-gradient(135deg, rgba(2, 132, 199, 0.08) 0%, rgba(3, 105, 161, 0.12) 100%)",
              border: "1.5px solid rgba(56, 189, 248, 0.35)",
              borderRadius: 14,
              padding: "20px 24px",
              marginBottom: 24,
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
              gap: 20,
              flexWrap: "wrap",
              boxShadow: "0 4px 16px rgba(2, 132, 199, 0.08)",
            }}>
              <div style={{ flex: 1, minWidth: 280 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 6 }}>
                  <span style={{ fontSize: "1.25rem" }}>✨</span>
                  <h4 style={{ margin: 0, color: "#0369a1", fontSize: "1.05rem", fontWeight: 800 }}>
                    CallMedex Recommended Walk-In Tariffs Template
                  </h4>
                  <span style={{ fontSize: "0.72rem", backgroundColor: "#e0f2fe", color: "#0284c7", padding: "2px 8px", borderRadius: 6, fontWeight: 700 }}>
                    Pre-Agreed Benchmark Rates
                  </span>
                </div>
                <p style={{ margin: 0, color: "#475569", fontSize: "0.86rem", lineHeight: 1.5 }}>
                  Expand your diagnostic center business with verified walk-in appointments. Offer Blood Tests, Digital X-Rays, MRI, CT Scans, Ultrasound &amp; Dopplers at CallMedex benchmark rates, or customize your own center pricing anytime.
                </p>
              </div>

              <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
                <button
                  type="button"
                  onClick={handlePreApplyCallMedexTemplate}
                  style={{
                    background: "linear-gradient(135deg, #0284c7 0%, #0369a1 100%)",
                    color: "white",
                    border: "none",
                    padding: "10px 18px",
                    borderRadius: 8,
                    fontWeight: 700,
                    fontSize: "0.85rem",
                    cursor: "pointer",
                    display: "inline-flex",
                    alignItems: "center",
                    gap: 6,
                    boxShadow: "0 2px 8px rgba(2, 132, 199, 0.3)",
                  }}
                >
                  <Sparkles size={15} /> Apply CallMedex Template
                </button>

                <div style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                  <label
                    style={{
                      background: "#ffffff",
                      color: "#0f172a",
                      border: "1.5px solid #cbd5e1",
                      padding: "10px 16px",
                      borderRadius: 8,
                      fontWeight: 700,
                      fontSize: "0.85rem",
                      cursor: "pointer",
                      display: "inline-flex",
                      alignItems: "center",
                      gap: 6,
                    }}
                    title="Upload CSV or Excel spreadsheet (Max 5 MB)"
                  >
                    <FileSpreadsheet size={15} style={{ color: "#059669" }} />
                    <span>Import CSV / Excel</span>
                    <span style={{ fontSize: "0.68rem", color: "#64748b", background: "#f1f5f9", padding: "1px 5px", borderRadius: 4 }}>≤ 5MB</span>
                    <input
                      type="file"
                      accept=".csv, .xlsx, .xls"
                      style={{ display: "none" }}
                      onChange={handleCsvFileUpload}
                    />
                  </label>
                </div>

                <div style={{ display: "inline-flex", gap: 6 }}>
                  <button
                    type="button"
                    onClick={() => handleDownloadCsvTemplate("xlsx")}
                    style={{
                      background: "#f8fafc",
                      color: "#334155",
                      border: "1.5px solid #cbd5e1",
                      padding: "10px 14px",
                      borderRadius: 8,
                      fontWeight: 700,
                      fontSize: "0.82rem",
                      cursor: "pointer",
                      display: "inline-flex",
                      alignItems: "center",
                      gap: 6,
                      transition: "all 0.15s ease",
                    }}
                    title="Download sample spreadsheet template (.xlsx)"
                  >
                    <Download size={14} style={{ color: "#0284c7" }} />
                    <span>Sample Excel (.xlsx)</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => handleDownloadCsvTemplate("csv")}
                    style={{
                      background: "#f8fafc",
                      color: "#334155",
                      border: "1.5px solid #cbd5e1",
                      padding: "10px 14px",
                      borderRadius: 8,
                      fontWeight: 700,
                      fontSize: "0.82rem",
                      cursor: "pointer",
                      display: "inline-flex",
                      alignItems: "center",
                      gap: 6,
                      transition: "all 0.15s ease",
                    }}
                    title="Download sample spreadsheet template (.csv)"
                  >
                    <Download size={14} style={{ color: "#059669" }} />
                    <span>Sample CSV</span>
                  </button>
                </div>
              </div>
            </div>

            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 24 }}>
              {/* Add Service Form */}
              <div style={{ backgroundColor: "white", borderRadius: 12, padding: 24, boxShadow: "0 1px 3px rgba(0,0,0,0.08)" }}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 16 }}>
                  <h3 style={{ margin: 0, color: "#475569", fontSize: "1rem" }}>Add Individual Service / Test</h3>
                  <button onClick={() => setShowScopeDialog(true)} type="button" style={{
                    backgroundColor: "#f0f9ff", color: "#0284c7", border: "1px solid #bae6fd",
                    padding: "6px 12px", borderRadius: 6, fontWeight: 600, cursor: "pointer", fontSize: "0.8rem",
                  }}>
                    Browse Full Scope ({DIAGNOSTIC_CENTER_SCOPE_ITEMS.length})
                  </button>
                </div>
                <form onSubmit={handleAddService}>
                  <div style={{ marginBottom: 14 }}>
                    <label style={{ display: "block", marginBottom: 6, fontWeight: 600, color: "#475569", fontSize: "0.85rem" }}>Service Type</label>
                    <select
                      value={addSvcForm.service_type}
                      onChange={e => setAddSvcForm({ ...addSvcForm, service_type: e.target.value })}
                      style={{ width: "100%", padding: "10px 12px", borderRadius: 8, border: "1px solid #d1d5db", fontSize: "0.9rem" }}
                    >
                      <option value="imaging">Radiology &amp; Imaging (MRI, CT, X-Ray, USG)</option>
                      <option value="lab_test">Blood &amp; Lab Tests (NABL Calibrated)</option>
                      {!isDiagnosticCentre && <option value="health_package">Health Package</option>}
                      {!isDiagnosticCentre && <option value="procedure">Clinical Procedure</option>}
                      {!isDiagnosticCentre && <option value="consultation">Consultation</option>}
                    </select>
                  </div>
                  <div style={{ marginBottom: 14 }}>
                    <label style={{ display: "block", marginBottom: 6, fontWeight: 600, color: "#475569", fontSize: "0.85rem" }}>Name</label>
                    <input
                      type="text"
                      placeholder="e.g., Complete Blood Count (CBC)"
                      value={addSvcForm.name}
                      onChange={e => setAddSvcForm({ ...addSvcForm, name: e.target.value })}
                      style={{ width: "100%", padding: "10px 12px", borderRadius: 8, border: "1px solid #d1d5db", fontSize: "0.9rem" }}
                      required
                    />
                  </div>
                  <div style={{ marginBottom: 14 }}>
                    <label style={{ display: "block", marginBottom: 6, fontWeight: 600, color: "#475569", fontSize: "0.85rem" }}>Price (₹)</label>
                    <input
                      type="number"
                      min={0}
                      placeholder="e.g., 250"
                      value={addSvcForm.price}
                      onChange={e => setAddSvcForm({ ...addSvcForm, price: e.target.value })}
                      style={{ width: "100%", padding: "10px 12px", borderRadius: 8, border: "1px solid #d1d5db", fontSize: "0.9rem" }}
                      required
                    />
                  </div>
                  <div style={{ marginBottom: 14 }}>
                    <label style={{ display: "block", marginBottom: 6, fontWeight: 600, color: "#475569", fontSize: "0.85rem" }}>Description (optional)</label>
                    <input
                      type="text"
                      placeholder="Brief description"
                      value={addSvcForm.description}
                      onChange={e => setAddSvcForm({ ...addSvcForm, description: e.target.value })}
                      style={{ width: "100%", padding: "10px 12px", borderRadius: 8, border: "1px solid #d1d5db", fontSize: "0.9rem" }}
                    />
                  </div>
                  <div style={{ marginBottom: 14, display: "flex", alignItems: "center", gap: 8 }}>
                    <input
                      type="checkbox"
                      checked={addSvcForm.home_collection_available}
                      onChange={e => setAddSvcForm({ ...addSvcForm, home_collection_available: e.target.checked })}
                      id="home-collection"
                    />
                    <label htmlFor="home-collection" style={{ fontWeight: 600, color: "#475569", fontSize: "0.85rem" }}>Home Collection Available</label>
                  </div>
                  {addSvcForm.home_collection_available && (
                    <div style={{ marginBottom: 14 }}>
                      <label style={{ display: "block", marginBottom: 6, fontWeight: 600, color: "#475569", fontSize: "0.85rem" }}>Home Collection Surcharge (₹)</label>
                      <input
                        type="number"
                        min={0}
                        placeholder="e.g., 50"
                        value={addSvcForm.home_collection_surcharge}
                        onChange={e => setAddSvcForm({ ...addSvcForm, home_collection_surcharge: e.target.value })}
                        style={{ width: "100%", padding: "10px 12px", borderRadius: 8, border: "1px solid #d1d5db", fontSize: "0.9rem" }}
                      />
                    </div>
                  )}
                  <button type="submit" style={{
                    width: "100%", backgroundColor: "#7e22ce", color: "white", border: "none",
                    padding: "12px", borderRadius: 8, fontWeight: 700, cursor: "pointer", fontSize: "0.9rem",
                  }}>
                    + Add Service
                  </button>
                </form>
              </div>

              {/* Services List */}
              <div style={{ backgroundColor: "white", borderRadius: 12, padding: 24, boxShadow: "0 1px 3px rgba(0,0,0,0.08)" }}>
                <h3 style={{ margin: "0 0 16px 0", color: "#475569", fontSize: "1rem" }}>Your Services ({orgServices.length})</h3>
                {orgServices.length === 0 ? (
                  <div style={{ textAlign: "center", padding: 32, color: "#94a3b8" }}>
                    <div style={{ fontSize: "2rem", marginBottom: 8 }}>🧪</div>
                    No services listed yet.
                  </div>
                ) : (
                  <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                    {orgServices.map(svc => (
                      <div key={svc.id} style={{
                        display: "flex", justifyContent: "space-between", alignItems: "center",
                        padding: "14px 16px", backgroundColor: "#f8fafc", borderRadius: 10, border: "1px solid #e2e8f0",
                        gap: 12,
                      }}>
                        <div style={{ flex: 1 }}>
                          <div style={{ fontWeight: 700, color: "#1e293b" }}>
                            {svcTypeLabel[svc.service_type] || svc.service_type} — {svc.name}
                          </div>
                          {editingServiceId === svc.id ? (
                            <div style={{ display: "flex", alignItems: "center", gap: 8, marginTop: 6 }}>
                              <span style={{ fontSize: "0.85rem", fontWeight: 700, color: "#0f172a" }}>₹</span>
                              <input
                                type="number"
                                value={editingPrice}
                                onChange={e => setEditingPrice(e.target.value)}
                                style={{
                                  width: 90,
                                  padding: "4px 8px",
                                  borderRadius: 6,
                                  border: "1.5px solid #0284c7",
                                  fontSize: "0.85rem",
                                  fontWeight: 700,
                                  outline: "none",
                                }}
                                autoFocus
                              />
                              <button
                                type="button"
                                disabled={savingPrice}
                                onClick={() => handleSaveServicePrice(svc)}
                                style={{
                                  backgroundColor: "#059669",
                                  color: "white",
                                  border: "none",
                                  padding: "4px 10px",
                                  borderRadius: 6,
                                  fontSize: "0.75rem",
                                  fontWeight: 700,
                                  cursor: "pointer",
                                }}
                              >
                                {savingPrice ? "Saving..." : "Save"}
                              </button>
                              <button
                                type="button"
                                onClick={() => setEditingServiceId(null)}
                                style={{
                                  backgroundColor: "#e2e8f0",
                                  color: "#475569",
                                  border: "none",
                                  padding: "4px 8px",
                                  borderRadius: 6,
                                  fontSize: "0.75rem",
                                  fontWeight: 600,
                                  cursor: "pointer",
                                }}
                              >
                                Cancel
                              </button>
                            </div>
                          ) : (
                            <div style={{ fontSize: "0.8rem", color: "#64748b", marginTop: 2 }}>
                              <strong style={{ color: "#0f172a" }}>₹{svc.price}</strong>
                              {svc.home_collection_available && (
                                <span style={{ marginLeft: 8, color: "#059669" }}>🏠 Home: +₹{svc.home_collection_surcharge}</span>
                              )}
                            </div>
                          )}
                          {svc.description && (
                            <div style={{ fontSize: "0.75rem", color: "#94a3b8", marginTop: 2 }}>{svc.description}</div>
                          )}
                        </div>
                        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                          {editingServiceId !== svc.id && (
                            <button
                              type="button"
                              onClick={() => handleStartEditService(svc)}
                              style={{
                                backgroundColor: "#f0f9ff", color: "#0284c7", border: "1px solid #bae6fd",
                                padding: "6px 12px", borderRadius: 6, fontSize: "0.8rem", fontWeight: 600, cursor: "pointer",
                                display: "inline-flex", alignItems: "center", gap: 4,
                              }}
                            >
                              <Edit3 size={13} />
                              Edit Price
                            </button>
                          )}
                          <button
                            onClick={() => handleRemoveService(svc.id)}
                            style={{
                              backgroundColor: "#fef2f2", color: "#dc2626", border: "1px solid #fecaca",
                              padding: "6px 14px", borderRadius: 6, fontSize: "0.8rem", fontWeight: 600, cursor: "pointer",
                            }}
                          >
                            Remove
                          </button>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>


            {/* Scope of Services Dialog */}
            {showScopeDialog && (
              <div style={{
                position: "fixed", top: 0, left: 0, right: 0, bottom: 0, backgroundColor: "rgba(0,0,0,0.6)",
                display: "flex", alignItems: "center", justifyContent: "center", zIndex: 1000,
                padding: "20px"
              }}>
                <div style={{ backgroundColor: "white", borderRadius: 14, padding: 28, width: "100%", maxWidth: 740, maxHeight: "85vh", display: "flex", flexDirection: "column", boxShadow: "0 20px 25px -5px rgba(0, 0, 0, 0.2)" }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 12 }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                      <div style={{ width: 36, height: 36, borderRadius: "50%", background: "#eff6ff", color: "#0284c7", display: "flex", alignItems: "center", justifyContent: "center" }}>
                        <Sparkles size={20} />
                      </div>
                      <div>
                        <h2 style={{ margin: 0, fontSize: "1.25rem", color: "#0f172a", fontWeight: 800 }}>
                          {isDiagnosticCentre ? "Diagnostic Center Canonical Scope" : "Scope of Services"}
                        </h2>
                        <span style={{ fontSize: "0.8rem", color: "#64748b" }}>
                          {isDiagnosticCentre ? "Standardized Radiology & Diagnostic Test Catalog (CallMedex Protocol)" : "Quickly configure catalog offerings"}
                        </span>
                      </div>
                    </div>
                    <button onClick={() => setShowScopeDialog(false)} style={{ background: "none", border: "none", fontSize: "1.3rem", cursor: "pointer", color: "#94a3b8" }}>✕</button>
                  </div>

                  {isDiagnosticCentre && (
                    <div style={{ padding: "10px 14px", borderRadius: 8, backgroundColor: "#eff6ff", border: "1px solid #bfdbfe", marginBottom: 14, fontSize: "0.82rem", color: "#1e40af", display: "flex", alignItems: "center", gap: 8 }}>
                      <Activity size={16} style={{ flexShrink: 0 }} />
                      <span>
                        <strong>Lockdown Active:</strong> Permitted scope is strictly 33 MRI Scans, 31 CT Scans, 11 Scans &amp; Ultrasound, and Core Blood Tests (CBC &amp; Cultures). Select studies and configure your center-specific list price.
                      </span>
                    </div>
                  )}

                  {/* Category Pills (For Diagnostic Centers) */}
                  {isDiagnosticCentre && (
                    <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginBottom: 14 }}>
                      {DIAGNOSTIC_SCOPE_CATEGORIES.map((cat) => {
                        const active = scopeCategoryFilter === cat.key;
                        return (
                          <button
                            key={cat.key}
                            type="button"
                            onClick={() => setScopeCategoryFilter(cat.key)}
                            style={{
                              padding: "5px 12px",
                              borderRadius: 9999,
                              border: active ? "1px solid #0284c7" : "1px solid #e2e8f0",
                              background: active ? "#0284c7" : "#f8fafc",
                              color: active ? "#ffffff" : "#475569",
                              fontSize: "0.78rem",
                              fontWeight: 700,
                              cursor: "pointer",
                              transition: "all 0.15s ease",
                            }}
                          >
                            {cat.label}
                          </button>
                        );
                      })}
                    </div>
                  )}

                  {/* Search Bar and Quick Actions */}
                  <div style={{ display: "flex", gap: 10, marginBottom: 14, alignItems: "center" }}>
                    <div style={{ position: "relative", flex: 1 }}>
                      <Search size={16} style={{ position: "absolute", left: 12, top: "50%", transform: "translateY(-50%)", color: "#94a3b8" }} />
                      <input
                        type="text"
                        placeholder="Search procedures (e.g. Brain, Spine, Knee, Contrast, CBC)..."
                        value={scopeSearchQuery}
                        onChange={(e) => setScopeSearchQuery(e.target.value)}
                        style={{ width: "100%", padding: "9px 12px 9px 36px", borderRadius: 8, border: "1px solid #cbd5e1", fontSize: "0.88rem" }}
                      />
                    </div>
                    {isDiagnosticCentre && (() => {
                      const currentPool = DIAGNOSTIC_CENTER_SCOPE_ITEMS.filter(svc => {
                        const matchesCat = scopeCategoryFilter === "all" || svc.category_key === scopeCategoryFilter;
                        const matchesQuery = svc.name.toLowerCase().includes(scopeSearchQuery.toLowerCase()) ||
                          svc.category.toLowerCase().includes(scopeSearchQuery.toLowerCase());
                        return matchesCat && matchesQuery;
                      });
                      const allSelected = currentPool.length > 0 && currentPool.every(s => s.id in selectedScopeServices);
                      return (
                        <button
                          type="button"
                          onClick={() => {
                            const newSel = { ...selectedScopeServices };
                            if (allSelected) {
                              currentPool.forEach(s => delete newSel[s.id]);
                            } else {
                              currentPool.forEach(s => { newSel[s.id] = s.price; });
                            }
                            setSelectedScopeServices(newSel);
                          }}
                          style={{
                            padding: "9px 14px", borderRadius: 8, border: "1px solid #cbd5e1",
                            background: "#f8fafc", fontSize: "0.8rem", fontWeight: 700, cursor: "pointer",
                            whiteSpace: "nowrap", color: "#334155"
                          }}
                        >
                          {allSelected ? "Deselect Filtered" : `Select All (${currentPool.length})`}
                        </button>
                      );
                    })()}
                  </div>

                  {/* Service Items Scroll List */}
                  <div style={{ flex: 1, overflowY: "auto", display: "flex", flexDirection: "column", gap: 10, paddingRight: 4, marginBottom: 18 }}>
                    {(() => {
                      const sourceList = isDiagnosticCentre ? DIAGNOSTIC_CENTER_SCOPE_ITEMS : predefinedServices;
                      const filtered = sourceList.filter(svc => {
                        const matchesCat = !isDiagnosticCentre || scopeCategoryFilter === "all" || (svc as any).category_key === scopeCategoryFilter;
                        const matchesQuery = svc.name.toLowerCase().includes(scopeSearchQuery.toLowerCase()) ||
                          (svcTypeLabel[svc.type] || "").toLowerCase().includes(scopeSearchQuery.toLowerCase()) ||
                          ((svc as any).category || "").toLowerCase().includes(scopeSearchQuery.toLowerCase());
                        return matchesCat && matchesQuery;
                      });

                      if (filtered.length === 0) {
                        return (
                          <div style={{ textAlign: "center", padding: "30px 0", color: "#94a3b8", fontSize: "0.9rem" }}>
                            No procedures match your filter.
                          </div>
                        );
                      }

                      return filtered.map(svc => {
                        const isSelected = svc.id in selectedScopeServices;
                        const customPrice = selectedScopeServices[svc.id] ?? svc.price;
                        return (
                          <div key={svc.id} style={{
                            display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12, padding: "10px 14px",
                            backgroundColor: isSelected ? "#f0f9ff" : "#ffffff", border: isSelected ? "1px solid #bae6fd" : "1px solid #e2e8f0",
                            borderRadius: 8, transition: "all 0.15s ease"
                          }}>
                            <label style={{ display: "flex", alignItems: "center", gap: 12, cursor: "pointer", flex: 1 }}>
                              <input
                                type="checkbox"
                                checked={isSelected}
                                onChange={(e) => {
                                  if (e.target.checked) {
                                    setSelectedScopeServices({ ...selectedScopeServices, [svc.id]: svc.price });
                                  } else {
                                    const newSel = { ...selectedScopeServices };
                                    delete newSel[svc.id];
                                    setSelectedScopeServices(newSel);
                                  }
                                }}
                              />
                              <div>
                                <div style={{ fontWeight: 700, color: "#0f172a", fontSize: "0.9rem" }}>{svc.name}</div>
                                <div style={{ fontSize: "0.78rem", color: "#64748b", marginTop: 2 }}>
                                  {(svc as any).category ? `${(svc as any).category} • ` : ""}{svcTypeLabel[svc.type] || svc.type} • Benchmark: ₹{svc.price}
                                </div>
                              </div>
                            </label>

                            {/* Inline Price Editor */}
                            {isSelected && (
                              <div style={{ display: "flex", alignItems: "center", gap: 6, backgroundColor: "white", padding: "4px 8px", borderRadius: 6, border: "1px solid #cbd5e1" }}>
                                <span style={{ color: "#64748b", fontSize: "0.85rem", fontWeight: 700 }}>₹</span>
                                <input
                                  type="number"
                                  min={0}
                                  value={customPrice}
                                  onChange={(e) => setSelectedScopeServices({ ...selectedScopeServices, [svc.id]: Number(e.target.value) })}
                                  style={{ width: 70, border: "none", outline: "none", fontSize: "0.88rem", fontWeight: 700, color: "#0f172a" }}
                                />
                              </div>
                            )}
                          </div>
                        );
                      });
                    })()}
                  </div>

                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", borderTop: "1px solid #e2e8f0", paddingTop: 14 }}>
                    <div style={{ fontSize: "0.85rem", color: "#475569", fontWeight: 600 }}>
                      Selected: <strong style={{ color: "#0284c7" }}>{Object.keys(selectedScopeServices).length}</strong> procedures
                    </div>
                    <div style={{ display: "flex", gap: 10 }}>
                      <button onClick={() => setShowScopeDialog(false)} style={{
                        padding: "8px 18px", backgroundColor: "#f1f5f9", color: "#475569",
                        border: "none", borderRadius: 8, fontWeight: 700, cursor: "pointer", fontSize: "0.85rem"
                      }}>
                        Cancel
                      </button>
                      <button onClick={handleBulkAddServices} disabled={bulkAdding || Object.keys(selectedScopeServices).length === 0} style={{
                        padding: "8px 20px", backgroundColor: "#0284c7", color: "white",
                        border: "none", borderRadius: 8, fontWeight: 700, cursor: (bulkAdding || Object.keys(selectedScopeServices).length === 0) ? "not-allowed" : "pointer",
                        opacity: (bulkAdding || Object.keys(selectedScopeServices).length === 0) ? 0.6 : 1, fontSize: "0.85rem",
                        display: "flex", alignItems: "center", gap: 6
                      }}>
                        {bulkAdding ? "Provisioning..." : `Provision Selected (${Object.keys(selectedScopeServices).length})`}
                      </button>
                    </div>
                  </div>
                </div>
              </div>
            )}

            {/* ─── CSV / Excel Bulk Import Preview Modal ─── */}
            {showCsvModal && (
              <div style={{
                position: "fixed", inset: 0, zIndex: 9999,
                backgroundColor: "rgba(15, 23, 42, 0.65)", backdropFilter: "blur(8px)",
                display: "flex", alignItems: "center", justifyContent: "center", padding: 20
              }}>
                <div style={{
                  backgroundColor: "#ffffff", borderRadius: 16, width: "100%", maxWidth: 680,
                  maxHeight: "85vh", display: "flex", flexDirection: "column",
                  boxShadow: "0 25px 50px -12px rgba(0,0,0,0.25)", border: "1px solid #e2e8f0", padding: 24
                }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 16 }}>
                    <div>
                      <h3 style={{ margin: 0, fontSize: "1.15rem", color: "#0f172a", fontWeight: 800 }}>
                        Spreadsheet Import Preview
                      </h3>
                      <p style={{ margin: "4px 0 0 0", color: "#64748b", fontSize: "0.82rem" }}>
                        Found <strong style={{ color: "#0284c7" }}>{csvParsedServices.length}</strong> valid diagnostic services and tariffs to import.
                      </p>
                    </div>
                    <button
                      type="button"
                      onClick={() => setShowCsvModal(false)}
                      style={{ background: "transparent", border: "none", color: "#94a3b8", cursor: "pointer" }}
                    >
                      <XCircle size={22} />
                    </button>
                  </div>

                  <div style={{ flex: 1, overflowY: "auto", border: "1px solid #e2e8f0", borderRadius: 10, marginBottom: 16 }}>
                    {csvParsedServices.length === 0 ? (
                      <div style={{ padding: "36px 20px", textAlign: "center", background: "#f8fafc" }}>
                        <div style={{ fontSize: "2.2rem", marginBottom: 8 }}>📑</div>
                        <div style={{ fontWeight: 800, color: "#1e293b", fontSize: "1rem" }}>No Valid Services Detected in File</div>
                        <p style={{ margin: "6px auto 16px", fontSize: "0.82rem", color: "#64748b", maxWidth: 440 }}>
                          We could not detect any rows with both a <strong>Test Name</strong> and a numeric <strong>Price (&gt; 0)</strong>. Please ensure your spreadsheet has column headers such as <code>Test Name</code> and <code>Price</code> (values like ₹500, Rs. 500, or numbers are accepted).
                        </p>
                        <div style={{ display: "flex", gap: 10, justifyContent: "center", flexWrap: "wrap" }}>
                          <button
                            type="button"
                            onClick={() => handleDownloadCsvTemplate("xlsx")}
                            style={{
                              background: "#0284c7",
                              color: "white",
                              border: "none",
                              padding: "8px 16px",
                              borderRadius: 8,
                              fontSize: "0.82rem",
                              fontWeight: 700,
                              cursor: "pointer",
                              display: "inline-flex",
                              alignItems: "center",
                              gap: 6,
                            }}
                          >
                            <Download size={14} /> Download Sample Excel
                          </button>
                          <button
                            type="button"
                            onClick={() => handleDownloadCsvTemplate("csv")}
                            style={{
                              background: "#f1f5f9",
                              color: "#334155",
                              border: "1px solid #cbd5e1",
                              padding: "8px 16px",
                              borderRadius: 8,
                              fontSize: "0.82rem",
                              fontWeight: 700,
                              cursor: "pointer",
                              display: "inline-flex",
                              alignItems: "center",
                              gap: 6,
                            }}
                          >
                            <Download size={14} /> Download Sample CSV
                          </button>
                        </div>
                      </div>
                    ) : (
                      <>
                        <div className="cm-table-responsive">
                          <table style={{ width: "100%", borderCollapse: "collapse", fontSize: "0.82rem" }}>
                            <thead>
                              <tr style={{ background: "#f8fafc", borderBottom: "1px solid #e2e8f0", textAlign: "left" }}>
                                <th style={{ padding: "10px 14px", color: "#475569" }}>Test Name</th>
                                <th style={{ padding: "10px 14px", color: "#475569" }}>Category</th>
                                <th style={{ padding: "10px 14px", color: "#475569" }}>Type</th>
                                <th style={{ padding: "10px 14px", color: "#475569", textAlign: "right" }}>Price</th>
                              </tr>
                            </thead>
                            <tbody>
                              {csvParsedServices.slice(0, 100).map((svc, idx) => (
                                <tr key={idx} style={{ borderBottom: "1px solid #f1f5f9" }}>
                                  <td style={{ padding: "8px 14px", fontWeight: 600, color: "#1e293b" }}>{svc.name}</td>
                                  <td style={{ padding: "8px 14px", color: "#64748b" }}>{svc.category || "General"}</td>
                                  <td style={{ padding: "8px 14px" }}>
                                    <span style={{
                                      fontSize: "0.7rem", fontWeight: 700, padding: "2px 6px", borderRadius: 4,
                                      background: svc.type === "imaging" ? "#fdf4ff" : "#f0fdf4",
                                      color: svc.type === "imaging" ? "#a21caf" : "#15803d"
                                    }}>
                                      {svc.type === "imaging" ? "Radiology" : "Lab Test"}
                                    </span>
                                  </td>
                                  <td style={{ padding: "8px 14px", textAlign: "right", fontWeight: 700, color: "#0f172a" }}>₹{svc.price}</td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        </div>
                        {csvParsedServices.length > 100 && (
                          <div style={{ padding: 8, textAlign: "center", color: "#64748b", fontSize: "0.75rem", background: "#f8fafc" }}>
                            ...and {csvParsedServices.length - 100} more items.
                          </div>
                        )}
                      </>
                    )}
                  </div>

                  <div style={{ display: "flex", justifyContent: "flex-end", gap: 10 }}>
                    <button
                      type="button"
                      onClick={() => setShowCsvModal(false)}
                      style={{
                        padding: "8px 18px", backgroundColor: "#f1f5f9", color: "#475569",
                        border: "none", borderRadius: 8, fontWeight: 700, cursor: "pointer", fontSize: "0.85rem"
                      }}
                    >
                      Cancel
                    </button>
                    <button
                      type="button"
                      disabled={importingCsv || csvParsedServices.length === 0}
                      onClick={handleConfirmCsvImport}
                      style={{
                        padding: "8px 22px", backgroundColor: (importingCsv || csvParsedServices.length === 0) ? "#94a3b8" : "#0284c7", color: "white",
                        border: "none", borderRadius: 8, fontWeight: 700, cursor: (importingCsv || csvParsedServices.length === 0) ? "not-allowed" : "pointer",
                        fontSize: "0.85rem", display: "flex", alignItems: "center", gap: 6
                      }}
                    >
                      {importingCsv ? "Importing..." : `Confirm & Import (${csvParsedServices.length})`}
                    </button>
                  </div>
                </div>
              </div>
            )}
          </div>
        )}

        {/* ═══ PACKAGES TAB ═══ */}
        {currentTab === "packages" && (
          <div>
            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 24 }}>
              {/* Add Package Form */}
              <div style={{ backgroundColor: "white", borderRadius: 12, padding: 24, boxShadow: "0 1px 3px rgba(0,0,0,0.08)" }}>
                <h3 style={{ margin: "0 0 16px 0", color: "#475569", fontSize: "1rem" }}>Create a Health Package</h3>
                <form onSubmit={handleAddPackage}>
                  <div style={{ marginBottom: 14 }}>
                    <label style={{ display: "block", marginBottom: 6, fontWeight: 600, color: "#475569", fontSize: "0.85rem" }}>Package Name</label>
                    <input
                      type="text"
                      placeholder="e.g., Full Body Checkup"
                      value={addPkgForm.name}
                      onChange={e => setAddPkgForm({ ...addPkgForm, name: e.target.value })}
                      style={{ width: "100%", padding: "10px 12px", borderRadius: 8, border: "1px solid #d1d5db", fontSize: "0.9rem" }}
                      required
                    />
                  </div>
                  <div style={{ marginBottom: 14 }}>
                    <label style={{ display: "block", marginBottom: 6, fontWeight: 600, color: "#475569", fontSize: "0.85rem" }}>Package Price (₹)</label>
                    <input
                      type="number"
                      min={0}
                      placeholder="e.g., 999"
                      value={addPkgForm.price}
                      onChange={e => setAddPkgForm({ ...addPkgForm, price: e.target.value })}
                      style={{ width: "100%", padding: "10px 12px", borderRadius: 8, border: "1px solid #d1d5db", fontSize: "0.9rem" }}
                      required
                    />
                  </div>
                  <div style={{ marginBottom: 14 }}>
                    <label style={{ display: "block", marginBottom: 6, fontWeight: 600, color: "#475569", fontSize: "0.85rem" }}>Description</label>
                    <input
                      type="text"
                      placeholder="Brief description of what's included"
                      value={addPkgForm.description}
                      onChange={e => setAddPkgForm({ ...addPkgForm, description: e.target.value })}
                      style={{ width: "100%", padding: "10px 12px", borderRadius: 8, border: "1px solid #d1d5db", fontSize: "0.9rem" }}
                    />
                  </div>
                  <div style={{ marginBottom: 14 }}>
                    <label style={{ display: "block", marginBottom: 6, fontWeight: 600, color: "#475569", fontSize: "0.85rem" }}>Select Tests Included</label>
                    <div style={{ maxHeight: 200, overflowY: "auto", border: "1px solid #e2e8f0", borderRadius: 8, padding: 8 }}>
                      {orgServices.length === 0 ? (
                        <div style={{ color: "#94a3b8", fontSize: "0.85rem", padding: 8 }}>No services added yet. Add some first.</div>
                      ) : (
                        orgServices.map(svc => (
                          <div key={svc.id} style={{ display: "flex", alignItems: "center", gap: 8, padding: "6px 4px" }}>
                            <input
                              type="checkbox"
                              checked={addPkgForm.tests_included.includes(svc.id)}
                              onChange={(e) => {
                                const newTests = e.target.checked
                                  ? [...addPkgForm.tests_included, svc.id]
                                  : addPkgForm.tests_included.filter(id => id !== svc.id);
                                setAddPkgForm({ ...addPkgForm, tests_included: newTests });
                              }}
                            />
                            <span style={{ fontSize: "0.85rem", color: "#334155" }}>{svc.name}</span>
                          </div>
                        ))
                      )}
                    </div>
                  </div>
                  <button type="submit" style={{
                    width: "100%", backgroundColor: "#0284c7", color: "white", border: "none",
                    padding: "12px", borderRadius: 8, fontWeight: 700, cursor: "pointer", fontSize: "0.9rem",
                  }}>
                    + Create Package
                  </button>
                </form>
              </div>

              {/* Packages List */}
              <div style={{ backgroundColor: "white", borderRadius: 12, padding: 24, boxShadow: "0 1px 3px rgba(0,0,0,0.08)" }}>
                <h3 style={{ margin: "0 0 16px 0", color: "#475569", fontSize: "1rem" }}>Your Packages ({orgPackages.length})</h3>
                {orgPackages.length === 0 ? (
                  <div style={{ textAlign: "center", padding: 32, color: "#94a3b8" }}>
                    <div style={{ fontSize: "2rem", marginBottom: 8 }}>📦</div>
                    No packages created yet.
                  </div>
                ) : (
                  <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                    {orgPackages.map(pkg => (
                      <div key={pkg.id} style={{
                        display: "flex", justifyContent: "space-between", alignItems: "center",
                        padding: "14px 16px", backgroundColor: "#f0f9ff", borderRadius: 10, border: "1px solid #bae6fd",
                      }}>
                        <div>
                          <div style={{ fontWeight: 700, color: "#0369a1" }}>{pkg.name}</div>
                          <div style={{ fontSize: "0.8rem", color: "#0284c7", marginTop: 2 }}>
                            ₹{pkg.price} • {pkg.tests_included?.length || 0} tests
                          </div>
                          {pkg.description && (
                            <div style={{ fontSize: "0.75rem", color: "#0ea5e9", marginTop: 2 }}>{pkg.description}</div>
                          )}
                        </div>
                        <button
                          onClick={() => handleRemovePackage(pkg.id)}
                          style={{
                            backgroundColor: "#fef2f2", color: "#dc2626", border: "1px solid #fecaca",
                            padding: "6px 14px", borderRadius: 6, fontSize: "0.8rem", fontWeight: 600, cursor: "pointer",
                          }}
                        >
                          Remove
                        </button>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
          </div>
        )}

        {/* ═══ TIMINGS TAB ═══ */}
        {currentTab === "timings" && (
          <div style={{ backgroundColor: "white", borderRadius: 12, padding: 32, boxShadow: "0 1px 3px rgba(0,0,0,0.08)" }}>
            <h3 style={{ margin: "0 0 24px 0", color: "#1e293b", fontSize: "1.2rem", display: 'flex', alignItems: 'center', gap: 12 }}>
              <span style={{ fontSize: "1.5rem" }}>⏰</span> Organization Operating Hours
            </h3>

            <div style={{ display: "flex", flexDirection: "column", gap: 16, maxWidth: 600 }}>
              {["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"].map((day, idx) => {
                const currentTiming = orgTimings.find(t => t.day_of_week === idx) || { is_open: false, open_time: "09:00", close_time: "17:00" };
                return (
                  <div key={day} className="cm-org-time-row" style={{
                    display: "flex", alignItems: "center", gap: 16, padding: "16px",
                    backgroundColor: "#f8fafc", borderRadius: 8, border: "1px solid #e2e8f0"
                  }}>
                    <div className="cm-org-time-day" style={{ width: 120, fontWeight: 600, color: "#334155" }}>{day}</div>

                    <label style={{ display: "flex", alignItems: "center", gap: 8, cursor: "pointer" }}>
                      <input
                        type="checkbox"
                        checked={currentTiming.is_open}
                        onChange={(e) => handleUpdateTiming(idx, e.target.checked, currentTiming.open_time, currentTiming.close_time)}
                      />
                      <span style={{ fontSize: "0.9rem", color: currentTiming.is_open ? "#16a34a" : "#94a3b8", fontWeight: 500 }}>
                        {currentTiming.is_open ? "Open" : "Closed"}
                      </span>
                    </label>

                    {currentTiming.is_open && (
                      <div className="cm-org-time-range" style={{ display: "flex", alignItems: "center", gap: 12, marginLeft: "auto" }}>
                        <input
                          type="time"
                          value={currentTiming.open_time}
                          onChange={(e) => handleUpdateTiming(idx, true, e.target.value, currentTiming.close_time)}
                          style={{ padding: "8px 12px", borderRadius: 6, border: "1px solid #cbd5e1", fontSize: "0.9rem" }}
                        />
                        <span style={{ color: "#94a3b8" }}>to</span>
                        <input
                          type="time"
                          value={currentTiming.close_time}
                          onChange={(e) => handleUpdateTiming(idx, true, currentTiming.open_time, e.target.value)}
                          style={{ padding: "8px 12px", borderRadius: 6, border: "1px solid #cbd5e1", fontSize: "0.9rem" }}
                        />
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          </div>
        )}

        {/* ═══ PENDING REVIEW TAB ═══ */}
        {currentTab === "pending" && (
          <div>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 20 }}>
              <h3 style={{ fontSize: "1.15rem", color: "#1e293b", margin: 0 }}>🔔 Pending Booking Requests</h3>
              <button onClick={fetchPendingBookings} style={{
                padding: "8px 16px", borderRadius: 8, border: "1px solid #d1d5db",
                background: "white", cursor: "pointer", fontSize: "0.82rem", fontWeight: 600,
              }}>🔄 Refresh</button>
            </div>
            {pendingBookings.length === 0 ? (
              <div style={{
                backgroundColor: "white", borderRadius: 12, padding: 40, textAlign: "center", border: "2px dashed #d1d5db",
              }}>
                <div style={{ fontSize: "2.5rem", marginBottom: 12 }}>✅</div>
                <h3 style={{ fontSize: "1.1rem", marginBottom: 8, color: "#1e293b" }}>No Pending Requests</h3>
                <p style={{ color: "#64748b", fontSize: "0.9rem" }}>
                  All diagnostic booking requests have been reviewed. New requests from patients will appear here.
                </p>
              </div>
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                {pendingBookings.map((b: any) => (
                  <div key={b.id} style={{
                    backgroundColor: "white", borderRadius: 12, padding: 20,
                    boxShadow: "0 1px 3px rgba(0,0,0,0.08)", border: "1px solid #fbbf24",
                    display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 12,
                  }}>
                    <div style={{ flex: 1, minWidth: 200 }}>
                      <div style={{ fontWeight: 700, color: "#1e293b", fontSize: "0.95rem", marginBottom: 4 }}>
                        {b.notes || "Diagnostic Tests"}
                      </div>
                      <div style={{ fontSize: "0.82rem", color: "#64748b", marginBottom: 2 }}>
                        📅 Preferred Date: <strong>{b.preferred_date || b.slot_start?.split("T")[0] || "—"}</strong>
                      </div>
                      {b.selected_tests && b.selected_tests.length > 0 && (
                        <div style={{ fontSize: "0.78rem", color: "#2563eb", marginTop: 2 }}>
                          🧪 {b.selected_tests.join(", ")}
                        </div>
                      )}
                      <div style={{ fontSize: "0.75rem", color: "#64748b", marginTop: 4 }}>
                        👤 <strong style={{ color: "#0f172a" }}>{b.patient_name || (b.patient_id ? `Patient (${b.patient_id.substring(0, 8)})` : "Registered Patient")}</strong>
                        {(b.patient_phone || b.patient_mobile) && (
                          <span style={{ color: "#0f172a", fontWeight: 600 }}> • {b.patient_phone || b.patient_mobile}</span>
                        )}
                        {b.patient_email && <span> • {b.patient_email}</span>}
                        {b.family_member_name && <span style={{ color: "#7c3aed", fontWeight: 600 }}> (Subject: {b.family_member_name})</span>} · Booked: {new Date(b.created_at).toLocaleString()}
                      </div>
                      {b.total_price > 0 && (
                        <div style={{ fontSize: "0.85rem", color: "#16a34a", fontWeight: 600, marginTop: 4 }}>
                          ₹{b.total_price}
                        </div>
                      )}
                    </div>
                    <div style={{ display: "flex", gap: 8 }}>
                      <span style={{
                        padding: "4px 12px", borderRadius: 20, fontSize: "0.72rem", fontWeight: 700,
                        backgroundColor: "#fef3c7", color: "#92400e",
                      }}>⏳ Pending Review</span>
                      <button
                        onClick={() => setAllotDialog({
                          bookingId: b.id,
                          patientName: b.patient_name || (b.patient_id ? `Patient (${b.patient_id.substring(0, 8)})` : "Patient"),
                          date: b.preferred_date || b.slot_start?.split("T")[0] || "",
                          tests: b.selected_tests?.join(", ") || b.notes || "",
                        })}
                        style={{
                          padding: "6px 16px", borderRadius: 8, border: "none",
                          backgroundColor: "#7e22ce", color: "white", fontWeight: 600,
                          fontSize: "0.82rem", cursor: "pointer",
                        }}
                      >
                        ⏰ Allot Time Slot
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            )}

            {/* Allot Slot Dialog */}
            {allotDialog && (
              <div style={{
                position: "fixed", top: 0, left: 0, right: 0, bottom: 0,
                backgroundColor: "rgba(0,0,0,0.5)", display: "flex", alignItems: "center", justifyContent: "center", zIndex: 1000,
              }}>
                <div style={{
                  backgroundColor: "white", borderRadius: 16, padding: 32, width: "90%", maxWidth: 480,
                  boxShadow: "0 20px 60px rgba(0,0,0,0.3)",
                }}>
                  <h3 style={{ fontSize: "1.1rem", color: "#1e293b", marginBottom: 4 }}>⏰ Allot Time Slot</h3>
                  <p style={{ color: "#64748b", fontSize: "0.85rem", marginBottom: 20 }}>
                    Assign a specific time for this diagnostic booking on <strong>{allotDialog.date}</strong>
                  </p>
                  {allotDialog.tests && (
                    <div style={{
                      padding: "10px 14px", backgroundColor: "#f1f5f9", borderRadius: 8, marginBottom: 16,
                      fontSize: "0.82rem", color: "#475569",
                    }}>
                      🧪 <strong>Tests:</strong> {allotDialog.tests}
                    </div>
                  )}
                  <div style={{ display: "flex", gap: 12, marginBottom: 16 }}>
                    <div style={{ flex: 1 }}>
                      <label style={{ display: "block", fontSize: "0.82rem", fontWeight: 600, marginBottom: 4, color: "#374151" }}>Start Time</label>
                      <input type="time" value={allotStartTime} onChange={e => setAllotStartTime(e.target.value)}
                        style={{ width: "100%", padding: "10px 12px", borderRadius: 8, border: "1.5px solid #d1d5db", fontSize: "0.9rem" }} />
                    </div>
                    <div style={{ flex: 1 }}>
                      <label style={{ display: "block", fontSize: "0.82rem", fontWeight: 600, marginBottom: 4, color: "#374151" }}>End Time</label>
                      <input type="time" value={allotEndTime} onChange={e => setAllotEndTime(e.target.value)}
                        style={{ width: "100%", padding: "10px 12px", borderRadius: 8, border: "1.5px solid #d1d5db", fontSize: "0.9rem" }} />
                    </div>
                  </div>
                  <div style={{ marginBottom: 20 }}>
                    <label style={{ display: "block", fontSize: "0.82rem", fontWeight: 600, marginBottom: 4, color: "#374151" }}>Message to Patient (optional)</label>
                    <input type="text" value={allotMessage} onChange={e => setAllotMessage(e.target.value)}
                      placeholder="e.g., Please come 10 mins early for registration"
                      style={{ width: "100%", padding: "10px 12px", borderRadius: 8, border: "1.5px solid #d1d5db", fontSize: "0.85rem" }} />
                  </div>
                  <div style={{ display: "flex", gap: 12 }}>
                    <button onClick={() => { setAllotDialog(null); setAllotStartTime(""); setAllotEndTime(""); setAllotMessage(""); }}
                      style={{ flex: 1, padding: "10px", borderRadius: 8, border: "1.5px solid #d1d5db", background: "white", cursor: "pointer", fontWeight: 600, fontSize: "0.9rem" }}>
                      Cancel
                    </button>
                    <button onClick={handleAllotSlot} disabled={!allotStartTime || !allotEndTime || allotting}
                      style={{
                        flex: 1, padding: "10px", borderRadius: 8, border: "none",
                        backgroundColor: (!allotStartTime || !allotEndTime) ? "#d1d5db" : "#7e22ce",
                        color: "white", cursor: (!allotStartTime || !allotEndTime) ? "not-allowed" : "pointer",
                        fontWeight: 600, fontSize: "0.9rem",
                      }}>
                      {allotting ? "Allotting..." : "✅ Confirm & Notify Patient"}
                    </button>
                  </div>
                </div>
              </div>
            )}
          </div>
        )}

        {/* ═══ BOOKINGS TAB ═══ */}
        {currentTab === "bookings" && (
          <div>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 20, flexWrap: "wrap", gap: 12 }}>
              <div>
                <h3 style={{ fontSize: "1.15rem", color: "#1e293b", margin: 0, fontWeight: 800 }}>
                  Facility &amp; Specialist Appointments Roster
                </h3>
                <p style={{ margin: "2px 0 0 0", color: "#64748b", fontSize: "0.82rem" }}>
                  Real-time visibility into all in-person doctor walk-in OP consultations, diagnostic tests, and facility appointments.
                </p>
              </div>

              <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
                {/* Branch Filter Dropdown */}
                {branches.length > 0 && (
                  <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                    <select
                      value={branchFilter}
                      onChange={(e) => setBranchFilter(e.target.value)}
                      style={{
                        padding: "6px 12px",
                        borderRadius: 8,
                        border: "1px solid #cbd5e1",
                        fontSize: "0.78rem",
                        fontWeight: 700,
                        background: "#ffffff",
                        color: "#0369a1",
                        cursor: "pointer",
                      }}
                    >
                      <option value="all">📍 All Physical Branches</option>
                      <option value="main">🏢 Main Facility Only</option>
                      {branches.map((b) => (
                        <option key={b.id} value={b.id}>
                          📍 {b.name}
                        </option>
                      ))}
                    </select>
                  </div>
                )}

                {/* Filter Pills */}
                <div style={{ display: "flex", background: "#f1f5f9", padding: 3, borderRadius: 8, gap: 2 }}>
                  {[
                    { id: "all", label: "All Bookings" },
                    { id: "today", label: "Today" },
                    { id: "upcoming", label: "Upcoming" },
                    { id: "completed", label: "Completed" },
                  ].map((f) => (
                    <button
                      key={f.id}
                      type="button"
                      onClick={() => setBookingFilter(f.id)}
                      style={{
                        padding: "5px 12px",
                        border: "none",
                        borderRadius: 6,
                        fontSize: "0.78rem",
                        fontWeight: bookingFilter === f.id ? 700 : 500,
                        backgroundColor: bookingFilter === f.id ? "white" : "transparent",
                        color: bookingFilter === f.id ? "#0284c7" : "#64748b",
                        boxShadow: bookingFilter === f.id ? "0 1px 3px rgba(0,0,0,0.1)" : "none",
                        cursor: "pointer",
                      }}
                    >
                      {f.label}
                    </button>
                  ))}
                </div>

                <button
                  type="button"
                  onClick={fetchOrgBookings}
                  disabled={fetchingBookings}
                  style={{
                    padding: "7px 14px",
                    borderRadius: 8,
                    border: "1px solid #d1d5db",
                    background: "white",
                    cursor: fetchingBookings ? "not-allowed" : "pointer",
                    fontSize: "0.82rem",
                    fontWeight: 600,
                    display: "flex",
                    alignItems: "center",
                    gap: 6,
                  }}
                >
                  🔄 {fetchingBookings ? "Refreshing..." : "Refresh"}
                </button>
              </div>
            </div>

            {/* Bookings Content */}
            {(() => {
              const todayStr = new Date().toISOString().split("T")[0];
              const filtered = orgBookings.filter((b) => {
                const bDate = b.preferred_date || b.slot_start?.split("T")[0] || "";
                if (bookingFilter === "today" && bDate !== todayStr) return false;
                if (bookingFilter === "upcoming" && !(bDate >= todayStr && b.status !== "completed" && b.status !== "cancelled")) return false;
                if (bookingFilter === "completed" && b.status !== "completed") return false;

                if (branchFilter !== "all") {
                  const bNotes = (b.notes || "").toLowerCase();
                  if (branchFilter === "main") {
                    const isOtherBranch = branches.some((br) => bNotes.includes(`branch: ${br.name.toLowerCase()}`));
                    if (isOtherBranch) return false;
                  } else {
                    const matchB = branches.find((br) => br.id === branchFilter);
                    if (matchB && !bNotes.includes(`branch: ${matchB.name.toLowerCase()}`)) return false;
                  }
                }
                return true;
              });

              if (fetchingBookings && orgBookings.length === 0) {
                return (
                  <div style={{ backgroundColor: "white", borderRadius: 12, padding: 48, textAlign: "center", border: "1px solid #e2e8f0" }}>
                    <div style={{ fontSize: "2rem", marginBottom: 8 }}>⏳</div>
                    <div style={{ color: "#64748b", fontSize: "0.9rem" }}>Loading facility appointments...</div>
                  </div>
                );
              }

              if (filtered.length === 0) {
                return (
                  <div style={{
                    backgroundColor: "white", borderRadius: 12, padding: 48,
                    textAlign: "center", border: "2px dashed #cbd5e1",
                  }}>
                    <div style={{ fontSize: "2.5rem", marginBottom: 12 }}>📋</div>
                    <h3 style={{ fontSize: "1.1rem", marginBottom: 6, color: "#1e293b", fontWeight: 700 }}>
                      No {bookingFilter !== "all" ? bookingFilter : ""} Bookings Found
                    </h3>
                    <p style={{ color: "#64748b", fontSize: "0.85rem", maxWidth: 420, margin: "0 auto" }}>
                      Appointments booked by patients for linked specialist doctors and diagnostic services will appear here in real time.
                    </p>
                  </div>
                );
              }

              return (
                <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                  {filtered.map((b: any) => {
                    const isDoctor = b.provider_type === "doctor" || b.service_type === "doctor_appointment" || Boolean(b.doctor_name);
                    const slotTime = b.slot_start ? new Date(b.slot_start).toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" }) : (b.slot_id?.split("|")[2] || "Standard Slot");
                    const dateDisplay = b.preferred_date || b.slot_start?.split("T")[0] || "—";
                    const isConfirmed = b.status === "confirmed" || b.status === "completed";
                    const isPendingSlot = b.status === "pending" || b.status === "pending_review";

                    return (
                      <div
                        key={b.id}
                        style={{
                          backgroundColor: "white",
                          borderRadius: 12,
                          padding: "18px 22px",
                          border: isDoctor ? "1.5px solid #bfdbfe" : "1px solid #e2e8f0",
                          boxShadow: "0 2px 6px rgba(0,0,0,0.03)",
                          display: "flex",
                          justifyContent: "space-between",
                          alignItems: "center",
                          flexWrap: "wrap",
                          gap: 16,
                        }}
                      >
                        <div style={{ flex: 1, minWidth: 260 }}>
                          <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 4, flexWrap: "wrap" }}>
                            <span style={{
                              fontSize: "0.72rem",
                              fontWeight: 800,
                              padding: "2px 8px",
                              borderRadius: 6,
                              backgroundColor: isDoctor ? "#eff6ff" : "#f0fdf4",
                              color: isDoctor ? "#1d4ed8" : "#15803d",
                              border: isDoctor ? "1px solid #bfdbfe" : "1px solid #bbf7d0",
                            }}>
                              {isDoctor ? "DOCTOR OP WALK-IN" : "DIAGNOSTIC SERVICE"}
                            </span>
                            <span style={{ fontSize: "0.78rem", color: "#64748b" }}>
                              ID: {b.id.substring(0, 8)}
                            </span>
                            {(() => {
                              const match = (b.notes || "").match(/\[Branch:\s*([^\]]+)\]/i);
                              if (match && match[1]) {
                                return (
                                  <span style={{
                                    fontSize: "0.72rem",
                                    fontWeight: 700,
                                    padding: "2px 8px",
                                    borderRadius: 6,
                                    backgroundColor: "#e0f2fe",
                                    color: "#0369a1",
                                    border: "1px solid #bae6fd",
                                    display: "inline-flex",
                                    alignItems: "center",
                                    gap: 4,
                                  }}>
                                    📍 {match[1]}
                                  </span>
                                );
                              }
                              return null;
                            })()}
                          </div>

                          <div style={{ fontWeight: 800, fontSize: "1.02rem", color: "#0f172a" }}>
                            {isDoctor ? (
                              <span>Doctor: {b.doctor_name || "Specialist Physician"}</span>
                            ) : (
                              <span>{b.notes || (b.selected_tests && b.selected_tests.join(", ")) || "Diagnostic Package"}</span>
                            )}
                          </div>

                          <div style={{ display: "flex", alignItems: "center", gap: 14, marginTop: 6, fontSize: "0.82rem", color: "#475569", flexWrap: "wrap" }}>
                            <div>
                              👤 Patient: <strong style={{ color: "#0f172a" }}>{b.patient_name || (b.patient_id ? `Patient (${b.patient_id.substring(0, 8)})` : "Registered Patient")}</strong>
                              {(b.patient_phone || b.patient_mobile) ? ` • ${b.patient_phone || b.patient_mobile}` : ""}
                            </div>
                            <div>
                              📅 Date: <strong>{dateDisplay}</strong>
                            </div>
                            <div>
                              ⏰ Slot: <strong>{slotTime}</strong>
                            </div>
                          </div>

                          {b.notes && isDoctor && (
                            <div style={{ fontSize: "0.75rem", color: "#64748b", marginTop: 4 }}>
                              📝 {b.notes}
                            </div>
                          )}
                        </div>

                        <div style={{ display: "flex", alignItems: "center", gap: 16 }}>
                          <div style={{ textAlign: "right" }}>
                            <div style={{ fontSize: "0.72rem", color: "#64748b", fontWeight: 600, textTransform: "uppercase" }}>Fee / Total</div>
                            <div style={{ fontWeight: 800, color: "#059669", fontSize: "1.1rem" }}>
                              ₹{b.total_price || 0}
                            </div>
                          </div>

                          <span style={{
                            padding: "6px 14px",
                            borderRadius: 20,
                            fontSize: "0.75rem",
                            fontWeight: 700,
                            backgroundColor: isConfirmed ? "#dcfce7" : isPendingSlot ? "#fef3c7" : "#f1f5f9",
                            color: isConfirmed ? "#15803d" : isPendingSlot ? "#b45309" : "#475569",
                            border: isConfirmed ? "1px solid #86efac" : isPendingSlot ? "1px solid #fde68a" : "1px solid #cbd5e1",
                            textTransform: "uppercase",
                          }}>
                            {b.status}
                          </span>
                        </div>
                      </div>
                    );
                  })}
                </div>
              );
            })()}
          </div>
        )}
      </div>
    </DashboardShell>
  );
}
