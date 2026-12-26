"use client";

import { useState, useEffect, useCallback } from 'react';
import { useRouter } from 'next/navigation';
import DashboardShell from '../components/DashboardShell';
import AccountsSettlementsConsole from '../components/AccountsSettlementsConsole';
import LOCATIONS from '@/data/india-locations.json';
import { toast } from 'sonner';
import { customConfirm } from '@/lib/customConfirm';
import {
  BarChart3,
  TrendingUp,
  Zap,
  Stethoscope,
  Users,
  Factory,
  ShieldCheck,
  User,
  HeartHandshake,
  Syringe,
  Building2,
  Pill,
  ClipboardList,
  Calendar,
  Clock,
  FileCheck,
  FileText,
  Activity,
  CheckCircle2,
  XCircle,
  AlertTriangle,
  Sparkles,
  Info,
  Layers,
  Plus,
  X,
  Play,
  Pause,
  Trash2,
  UserPlus,
  Link2,
  MapPin,
  Pencil,
  Check,
  KeyRound,
  Copy,
  CreditCard,
  Wallet,
} from 'lucide-react';
import Clinical3DIcon, { Clinical3DIconName } from '@/components/ui/Clinical3DIcon';

const LOCATION_MAP = LOCATIONS as Record<string, string[]>;
const INDIAN_STATES = Object.keys(LOCATION_MAP).sort();

// ─── Types ───────────────────────────────────────────────────────────────

interface Metrics {
  total_users: number;
  total_patients: number;
  total_doctors: number;
  total_nurses: number;
  total_phlebotomists: number;
  total_organizations: number;
  total_pharmacys: number;
  total_staffs: number;
  total_bookings: number;
  bookings_today: number;
  active_dispatches: number;
  pending_kyc: number;
  pending_mou: number;
  active_users_30d: number;
}

interface LiveOps {
  online_providers: Record<string, number>;
  total_online: number;
  active_dispatches: any[];
  recent_bookings: any[];
}

// ─── KPI Card Component ─────────────────────────────────────────────────

function KPICard({ icon, label, value, color, subtitle, onClick }: {
  icon: React.ReactNode; label: string; value: number | string; color: string; subtitle?: string; onClick?: () => void;
}) {
  const clickable = !!onClick;
  return (
    <div
      className="cm-kpi-card"
      style={{
        cursor: clickable ? 'pointer' : 'default',
      }}
      onClick={onClick}
    >
      <div style={{ position: "absolute", top: 0, left: 0, right: 0, height: 3, background: color }} />
      <div style={{ flex: 1, minWidth: 0 }}>
        <div className="cm-kpi-card__label">{label}</div>
        <div className="cm-kpi-card__value">{typeof value === 'number' ? value.toLocaleString() : value}</div>
        {subtitle && <div className="cm-kpi-card__subtitle">{subtitle}</div>}
      </div>
      <div className="cm-kpi-card__icon" style={{ background: `${color}15`, color }}>
        {icon}
      </div>
    </div>
  );
}

// ─── Status Badge ────────────────────────────────────────────────────────

function StatusBadge({ status }: { status: string }) {
  const colors: Record<string, { bg: string; text: string }> = {
    searching: { bg: '#fef3c7', text: '#92400e' },
    provider_accepted: { bg: '#d1fae5', text: '#065f46' },
    en_route: { bg: '#dbeafe', text: '#1e40af' },
    arrived: { bg: '#e0e7ff', text: '#3730a3' },
    in_progress: { bg: '#fce7f3', text: '#9d174d' },
    completed: { bg: '#d1fae5', text: '#065f46' },
    confirmed: { bg: '#d1fae5', text: '#065f46' },
    cancelled: { bg: '#fee2e2', text: '#991b1b' },
    pending: { bg: '#fef3c7', text: '#92400e' },
    verified: { bg: '#d1fae5', text: '#065f46' },
  };
  const c = colors[status] || { bg: '#f3f4f6', text: '#374151' };
  return (
    <span style={{
      padding: '3px 10px',
      borderRadius: 20,
      fontSize: '0.7rem',
      fontWeight: 600,
      backgroundColor: c.bg,
      color: c.text,
      textTransform: 'uppercase',
    }}>
      {status.replace(/_/g, ' ')}
    </span>
  );
}

// ─── Main Dashboard Component ────────────────────────────────────────────

export default function AdminDashboard() {
  const router = useRouter();
  const [activeTab, setActiveTab] = useState('overview');
  const [metrics, setMetrics] = useState<Metrics | null>(null);
  const [liveOps, setLiveOps] = useState<LiveOps | null>(null);
  const [users, setUsers] = useState<any[]>([]);
  const [bookingAnalytics, setBookingAnalytics] = useState<any>(null);
  const [providers, setProviders] = useState<any[]>([]);
  const [registrationTrends, setRegistrationTrends] = useState<any[]>([]);
  const [loading, setLoading] = useState(true);
  const [paymentControls, setPaymentControls] = useState<{
    payments_enabled: boolean;
    testing_bypass_enabled: boolean;
    online_razorpay_enabled: boolean;
    cashfree_enabled: boolean;
    phonepe_enabled: boolean;
    merchant_qr_enabled: boolean;
    merchant_qr_merchant_name: string;
    merchant_qr_upi_id: string;
    merchant_qr_image_url: string;
    merchant_qr_allow_immediate_access: boolean;
    merchant_qr_instructions: string;
    cash_on_visit_enabled: boolean;
    show_payment_options: boolean;
    show_price_breakdown: boolean;
    platform_fee_percent: number;
    razorpay_configured?: boolean;
    cashfree_configured?: boolean;
    phonepe_configured?: boolean;
    app_env?: string;
    require_upfront_payment: {
      nurse_visit: boolean;
      lab_test: boolean;
      consultation: boolean;
      therapy: boolean;
      pharmacy: boolean;
    };
  }>({
    payments_enabled: true,
    testing_bypass_enabled: true,
    online_razorpay_enabled: true,
    cashfree_enabled: false,
    phonepe_enabled: false,
    merchant_qr_enabled: false,
    merchant_qr_merchant_name: '',
    merchant_qr_upi_id: '',
    merchant_qr_image_url: '',
    merchant_qr_allow_immediate_access: true,
    merchant_qr_instructions: '',
    cash_on_visit_enabled: true,
    show_payment_options: true,
    show_price_breakdown: true,
    platform_fee_percent: 20,
    require_upfront_payment: {
      nurse_visit: false,
      lab_test: false,
      consultation: false,
      therapy: false,
      pharmacy: false,
    },
  });
  const [paymentSaving, setPaymentSaving] = useState(false);
  const [commissionDraft, setCommissionDraft] = useState('20');
  const [merchantQrDraft, setMerchantQrDraft] = useState({
    merchant_qr_merchant_name: '',
    merchant_qr_upi_id: '',
    merchant_qr_image_url: '',
    merchant_qr_instructions: '',
    merchant_qr_allow_immediate_access: true,
  });
  const [qrUploading, setQrUploading] = useState(false);
  const [qrFormError, setQrFormError] = useState('');
  const [showCreateSupervisor, setShowCreateSupervisor] = useState(false);
  const [supervisorForm, setSupervisorForm] = useState({ full_name: '', email: '', mobile: '', password: '', managed_city: '' });
  const [formMsg, setFormMsg] = useState('');
  const [showCreateAccounts, setShowCreateAccounts] = useState(false);
  const [accountsForm, setAccountsForm] = useState({ full_name: '', email: '', mobile: '', password: '' });
  const [accountsMsg, setAccountsMsg] = useState('');
  const [accountsCreating, setAccountsCreating] = useState(false);

  // User Management: role filter + bulk selection
  const [userRoleFilter, setUserRoleFilter] = useState<string>('all');
  const [selectedUserIds, setSelectedUserIds] = useState<Set<string>>(new Set());
  const [bulkActionLoading, setBulkActionLoading] = useState(false);
  const [userSearchQuery, setUserSearchQuery] = useState('');

  // Weekly Report State
  const [showWeeklyReportModal, setShowWeeklyReportModal] = useState(false);
  const [weeklyReportData, setWeeklyReportData] = useState<any>(null);
  const [reportLoading, setReportLoading] = useState(false);

  // Processing Centres State
  const [centres, setCentres] = useState<any[]>([]);
  const [pcLoading, setPcLoading] = useState(false);
  const [showPcForm, setShowPcForm] = useState(false);
  const [pcForm, setPcForm] = useState({ code: '', name: '', city: '', state: '', address: '', pincode: '', daily_capacity: 0, lab_connector_type: 'mocdoc' });
  const [pcFormMsg, setPcFormMsg] = useState('');
  const [selectedCentre, setSelectedCentre] = useState<any>(null);
  const [staffEmail, setStaffEmail] = useState('');
  const [staffRole, setStaffRole] = useState('technician');
  const [staffPassword, setStaffPassword] = useState('');
  const [staffMsg, setStaffMsg] = useState('');
  const [credentialModal, setCredentialModal] = useState<{
    isOpen: boolean;
    email: string;
    password: string;
    role: string;
    centerName: string;
    centerCode: string;
    isReset?: boolean;
  }>({
    isOpen: false,
    email: '',
    password: '',
    role: '',
    centerName: '',
    centerCode: '',
  });
  const [resetModal, setResetModal] = useState<{
    isOpen: boolean;
    centreId: string;
    userId: string;
    email: string;
    role: string;
    centerCode: string;
    centerName: string;
    password: string;
  }>({
    isOpen: false,
    centreId: '',
    userId: '',
    email: '',
    role: '',
    centerCode: '',
    centerName: '',
    password: 'CallMedex@2026',
  });
  const [phleboEmail, setPhleboEmail] = useState('');
  const [phleboMsg, setPhleboMsg] = useState('');
  const [areaForm, setAreaForm] = useState({ city: '', pincode: '', radius_km: '', priority: 100 });
  const [areaMsg, setAreaMsg] = useState('');
  const [editingAreaId, setEditingAreaId] = useState<string | null>(null);
  const [editAreaForm, setEditAreaForm] = useState({ city: '', pincode: '', radius_km: '', priority: 100 });

  const getToken = () => typeof window !== 'undefined' ? localStorage.getItem('token') : null;

  const apiBase = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

  const fetchData = useCallback(async () => {
    const token = getToken();
    if (!token) return;
    const headers = { 'Authorization': `Bearer ${token}` };

    try {
      const [metricsRes, liveRes, usersRes, bookingsRes, providersRes, trendsRes, payRes] = await Promise.allSettled([
        fetch(`${apiBase}/api/admin/analytics/executive`, { headers }),
        fetch(`${apiBase}/api/admin/analytics/live`, { headers }),
        fetch(`${apiBase}/api/admin/users`, { headers }),
        fetch(`${apiBase}/api/admin/analytics/appointments`, { headers }),
        fetch(`${apiBase}/api/admin/analytics/providers`, { headers }),
        fetch(`${apiBase}/api/admin/analytics/registrations?days=14`, { headers }),
        fetch(`${apiBase}/api/admin/payment-settings`, { headers }),
      ]);

      if (metricsRes.status === 'fulfilled' && metricsRes.value.ok) {
        const d = await metricsRes.value.json();
        setMetrics(d.metrics);
      }
      if (liveRes.status === 'fulfilled' && liveRes.value.ok) {
        const d = await liveRes.value.json();
        setLiveOps(d.live);
      }
      if (usersRes.status === 'fulfilled' && usersRes.value.ok) {
        const d = await usersRes.value.json();
        setUsers(d.users || []);
      }
      if (bookingsRes.status === 'fulfilled' && bookingsRes.value.ok) {
        const d = await bookingsRes.value.json();
        setBookingAnalytics(d.analytics);
      }
      if (providersRes.status === 'fulfilled' && providersRes.value.ok) {
        const d = await providersRes.value.json();
        setProviders(d.providers || []);
      }
      if (trendsRes.status === 'fulfilled' && trendsRes.value.ok) {
        const d = await trendsRes.value.json();
        setRegistrationTrends(d.trends || []);
      }
      if (payRes.status === 'fulfilled' && payRes.value.ok) {
        const d = await payRes.value.json();
        if (d.success) {
          setPaymentControls((prev) => ({
            ...prev,
            payments_enabled: d.payments_enabled ?? prev.payments_enabled,
            testing_bypass_enabled: d.testing_bypass_enabled ?? prev.testing_bypass_enabled,
            online_razorpay_enabled: d.online_razorpay_enabled ?? prev.online_razorpay_enabled,
            cashfree_enabled: d.cashfree_enabled ?? prev.cashfree_enabled,
            phonepe_enabled: d.phonepe_enabled ?? prev.phonepe_enabled,
            merchant_qr_enabled: d.merchant_qr_enabled ?? prev.merchant_qr_enabled,
            merchant_qr_merchant_name: d.merchant_qr_merchant_name ?? prev.merchant_qr_merchant_name,
            merchant_qr_upi_id: d.merchant_qr_upi_id ?? prev.merchant_qr_upi_id,
            merchant_qr_image_url: d.merchant_qr_image_url ?? prev.merchant_qr_image_url,
            merchant_qr_allow_immediate_access: d.merchant_qr_allow_immediate_access ?? prev.merchant_qr_allow_immediate_access,
            merchant_qr_instructions: d.merchant_qr_instructions ?? prev.merchant_qr_instructions,
            cash_on_visit_enabled: d.cash_on_visit_enabled ?? prev.cash_on_visit_enabled,
            show_payment_options: d.show_payment_options ?? prev.show_payment_options,
            show_price_breakdown: d.show_price_breakdown ?? prev.show_price_breakdown,
            platform_fee_percent: d.platform_fee_percent ?? prev.platform_fee_percent,
            razorpay_configured: d.razorpay_configured,
            cashfree_configured: d.cashfree_configured,
            phonepe_configured: d.phonepe_configured,
            app_env: d.app_env,
            require_upfront_payment: d.require_upfront_payment || prev.require_upfront_payment,
          }));
          if (d.platform_fee_percent !== undefined) {
            setCommissionDraft(String(d.platform_fee_percent));
          }
          setMerchantQrDraft({
            merchant_qr_merchant_name: d.merchant_qr_merchant_name ?? '',
            merchant_qr_upi_id: d.merchant_qr_upi_id ?? '',
            merchant_qr_image_url: d.merchant_qr_image_url ?? '',
            merchant_qr_instructions: d.merchant_qr_instructions ?? '',
            merchant_qr_allow_immediate_access: d.merchant_qr_allow_immediate_access ?? true,
          });
        }
      }
    } catch (err) {
      console.error('Dashboard fetch error:', err);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    const token = getToken();
    const userStr = typeof window !== 'undefined' ? localStorage.getItem('user') : null;
    if (!token || !userStr) { router.push('/auth/login'); return; }
    const user = JSON.parse(userStr);
    if (user.role !== 'admin') { router.push('/'); return; }
    fetchData();
    // Auto-refresh every 30 seconds
    const interval = setInterval(fetchData, 30000);
    return () => clearInterval(interval);
  }, [router, fetchData]);

  // ─── Processing Centre: fetch on tab switch ───────────────────────────

  const fetchCentres = useCallback(async () => {
    const token = getToken();
    if (!token) return;
    setPcLoading(true);
    try {
      const res = await fetch(`${apiBase}/api/admin/processing-centers`, {
        headers: { 'Authorization': `Bearer ${token}` },
      });
      if (res.ok) {
        const data = await res.json();
        setCentres(data.centers || []);
      }
    } catch { /* silent */ } finally {
      setPcLoading(false);
    }
  }, [apiBase]);

  // Fetch centres when the Processing Centres tab becomes active
  useEffect(() => {
    if (activeTab === 'processing-centres') {
      fetchCentres();
    }
  }, [activeTab, fetchCentres]);

  const handleCreateSupervisor = async (e: React.FormEvent) => {
    e.preventDefault();
    setFormMsg('Creating...');
    try {
      const token = getToken();
      const res = await fetch(`${apiBase}/api/admin/supervisors`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${token}` },
        body: JSON.stringify(supervisorForm),
      });
      const data = await res.json();
      if (res.ok) {
        setFormMsg(`✅ ${data.message}`);
        setSupervisorForm({ full_name: '', email: '', mobile: '', password: '', managed_city: '' });
      } else {
        setFormMsg(`❌ ${data.detail || 'Failed'}`);
      }
    } catch { setFormMsg('❌ Error creating supervisor'); }
  };

  const handleCreateAccountsStaff = async (e: React.FormEvent) => {
    e.preventDefault();
    setAccountsCreating(true);
    setAccountsMsg('Creating...');
    try {
      const token = getToken();
      const res = await fetch(`${apiBase}/api/admin/create-accounts-staff`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${token}` },
        body: JSON.stringify(accountsForm),
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok) {
        setAccountsMsg(`✅ ${data.message || 'Accounts staff created.'}`);
        toast.success(data.message || 'Accounts staff created.');
        setAccountsForm({ full_name: '', email: '', mobile: '', password: '' });
        fetchData();
      } else {
        const msg = data.detail || 'Failed to create accounts staff';
        setAccountsMsg(`❌ ${msg}`);
        toast.error(msg);
      }
    } catch {
      setAccountsMsg('❌ Error creating accounts staff');
    } finally {
      setAccountsCreating(false);
    }
  };

  const handleUpdateUser = async (userId: string, updateData: any) => {
    try {
      const token = getToken();
      const res = await fetch(`${apiBase}/api/admin/users/${userId}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${token}` },
        body: JSON.stringify(updateData),
      });
      if (res.ok) setUsers(users.map((u: any) => u.id === userId ? { ...u, ...updateData } : u));
    } catch { /* silent */ }
  };

  const handleDeleteUser = async (userId: string) => {
    if (!(await customConfirm("Are you sure you want to completely delete this user? This action cannot be undone."))) return;
    try {
      const token = getToken();
      const res = await fetch(`${apiBase}/api/admin/users/${userId}`, {
        method: 'DELETE',
        headers: { 'Authorization': `Bearer ${token}` },
      });
      if (res.ok) {
        setUsers(users.filter((u: any) => u.id !== userId));
      } else {
        const data = await res.json();
        toast.error(data.detail || "Failed to delete user");
      }
    } catch {
      toast.error("Network error");
    }
  };

  const handleGenerateWeeklyReport = async () => {

    setReportLoading(true);
    const token = getToken();
    try {
      const res = await fetch(`${apiBase}/api/admin/analytics/weekly-summary-report`, {
        method: "POST",
        headers: { "Authorization": `Bearer ${token}` }
      });
      const data = await res.json();
      if (data.success) {
        setWeeklyReportData(data.report);
        setShowWeeklyReportModal(true);
      } else {
        toast.error(data.detail || "Failed to generate weekly report");
      }
    } catch (e) {
      toast.error("Error contacting server for weekly report.");
    } finally {
      setReportLoading(false);
    }
  };

  // ─── Processing Centre handlers ────────────────────────────────────────

  const handleCreateCentre = async (e: React.FormEvent) => {
    e.preventDefault();
    setPcFormMsg('Creating...');
    const token = getToken();
    if (!token) return;
    try {
      const res = await fetch(`${apiBase}/api/admin/processing-centers`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${token}` },
        body: JSON.stringify(pcForm),
      });
      const data = await res.json();
      if (res.ok) {
        setPcFormMsg(`✅ Created ${pcForm.code}`);
        setPcForm({ code: '', name: '', city: '', state: '', address: '', pincode: '', daily_capacity: 0, lab_connector_type: 'mocdoc' });
        setShowPcForm(false);
        fetchCentres();
      } else {
        setPcFormMsg(`❌ ${data.detail || 'Failed'}`);
      }
    } catch { setPcFormMsg('❌ Error creating centre'); }
  };

  const handleUpdateCentreStatus = async (centreId: string, status: string) => {
    const token = getToken();
    if (!token) return;
    try {
      const res = await fetch(`${apiBase}/api/admin/processing-centers/${centreId}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${token}` },
        body: JSON.stringify({ status }),
      });
      if (res.ok) fetchCentres();
    } catch { /* silent */ }
  };

  const handleUpdateCentreConnector = async (centreId: string, lab_connector_type: string) => {
    const token = getToken();
    if (!token) return;
    try {
      const res = await fetch(`${apiBase}/api/admin/processing-centers/${centreId}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${token}` },
        body: JSON.stringify({ lab_connector_type }),
      });
      if (res.ok) fetchCentres();
    } catch { /* silent */ }
  };

  const handleAddStaff = async (centreId: string) => {
    if (!staffEmail.trim()) return;
    setStaffMsg('Assigning staff...');
    const token = getToken();
    if (!token) return;
    const chosenPassword = staffPassword.trim() || 'CallMedex@2026';
    try {
      const addRes = await fetch(`${apiBase}/api/admin/processing-centers/${centreId}/staff`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${token}` },
        body: JSON.stringify({
          email: staffEmail.trim(),
          pc_role: staffRole,
          password: staffPassword.trim() || undefined,
        }),
      });
      const d = await addRes.json();
      if (addRes.ok) {
        const targetCenter = (centres || []).find((c: any) => c.id === centreId);
        const resolvedPass = d.temporary_password || chosenPassword;
        const roleLabel = d.pc_role === 'admin' ? 'Admin' : 'Technician';
        setStaffMsg(`✅ ${d.full_name || d.email} assigned as ${d.pc_role}. Initial password: ${resolvedPass}`);
        toast.success(`Assigned ${d.email} as ${roleLabel}! Initial password: ${resolvedPass}`, { duration: 7000 });
        setCredentialModal({
          isOpen: true,
          email: d.email || staffEmail.trim(),
          password: resolvedPass,
          role: roleLabel,
          centerName: targetCenter?.name || 'Processing Centre',
          centerCode: targetCenter?.code || '',
        });
        setStaffEmail('');
        setStaffPassword('');
        fetchCentres();
      } else {
        setStaffMsg(`❌ ${d.detail || 'Failed'}`);
      }
    } catch { setStaffMsg('❌ Error adding staff'); }
  };

  const handleOpenResetStaffPassword = (centreId: string, centerCode: string, centerName: string, userId: string, email: string, role: string) => {
    setResetModal({
      isOpen: true,
      centreId,
      userId,
      email,
      role: role === 'admin' ? 'Admin' : 'Technician',
      centerCode,
      centerName,
      password: 'CallMedex@2026',
    });
  };

  const handleExecuteResetPassword = async () => {
    const token = getToken();
    if (!token || !resetModal.userId) return;
    const newPass = resetModal.password.trim() || 'CallMedex@2026';
    try {
      const res = await fetch(`${apiBase}/api/admin/processing-centers/${resetModal.centreId}/staff/${resetModal.userId}/reset-password`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${token}` },
        body: JSON.stringify({ password: newPass }),
      });
      const d = await res.json();
      if (res.ok) {
        toast.success(`Password successfully reset for ${resetModal.email}!`);
        const finalPass = d.temporary_password || newPass;
        setResetModal(prev => ({ ...prev, isOpen: false }));
        setCredentialModal({
          isOpen: true,
          email: resetModal.email,
          password: finalPass,
          role: resetModal.role,
          centerName: resetModal.centerName,
          centerCode: resetModal.centerCode,
          isReset: true,
        });
      } else {
        toast.error(d.detail || 'Failed to reset password');
      }
    } catch {
      toast.error('Network error resetting staff password');
    }
  };

  const handleAddPhlebo = async (centreId: string) => {
    if (!phleboEmail.trim()) return;
    setPhleboMsg('Looking up user...');
    const token = getToken();
    if (!token) return;
    try {
      const userRes = await fetch(`${apiBase}/api/admin/users?q=${encodeURIComponent(phleboEmail.trim())}`, {
        headers: { 'Authorization': `Bearer ${token}` },
      });
      if (!userRes.ok) { setPhleboMsg('❌ Failed to search users'); return; }
      const userData = await userRes.json();
      const matched = (userData.users || []).filter((u: any) => u.email.toLowerCase() === phleboEmail.trim().toLowerCase());
      if (matched.length === 0) { setPhleboMsg('❌ No user found with that email'); return; }
      if (matched[0].role !== 'phlebotomist') { setPhleboMsg('❌ That user is not registered as a phlebotomist'); return; }
      const userId = matched[0].id;

      const addRes = await fetch(`${apiBase}/api/admin/processing-centers/${centreId}/phlebotomists`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${token}` },
        body: JSON.stringify({ user_id: userId }),
      });
      if (addRes.ok) {
        setPhleboMsg(`✅ ${matched[0].full_name} bound to this centre`);
        setPhleboEmail('');
        fetchCentres();
      } else {
        const d = await addRes.json();
        setPhleboMsg(`❌ ${d.detail || 'Failed'}`);
      }
    } catch { setPhleboMsg('❌ Error binding phlebotomist'); }
  };

  const handleRemovePhlebo = async (centreId: string, userId: string) => {
    if (!(await customConfirm('Unbind this phlebotomist from the centre? They will stop receiving this centre\'s dispatch offers.'))) return;
    const token = getToken();
    if (!token) return;
    try {
      await fetch(`${apiBase}/api/admin/processing-centers/${centreId}/phlebotomists/${userId}`, {
        method: 'DELETE',
        headers: { 'Authorization': `Bearer ${token}` },
      });
      fetchCentres();
    } catch { /* silent */ }
  };

  const handleRemoveStaff = async (centreId: string, userId: string) => {
    if (!(await customConfirm('Remove this staff member from the centre?'))) return;
    const token = getToken();
    if (!token) return;
    try {
      await fetch(`${apiBase}/api/admin/processing-centers/${centreId}/staff/${userId}`, {
        method: 'DELETE',
        headers: { 'Authorization': `Bearer ${token}` },
      });
      fetchCentres();
    } catch { /* silent */ }
  };

  const handleAddArea = async (centreId: string) => {
    setAreaMsg('Adding area...');
    const token = getToken();
    if (!token) return;
    try {
      const body: any = {};
      if (areaForm.city.trim()) body.city = areaForm.city.trim();
      if (areaForm.pincode.trim()) body.pincode = areaForm.pincode.trim();
      if (areaForm.radius_km) body.radius_km = parseFloat(areaForm.radius_km);
      if (areaForm.priority !== 100) body.priority = areaForm.priority;

      const res = await fetch(`${apiBase}/api/admin/processing-centers/${centreId}/areas`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${token}` },
        body: JSON.stringify(body),
      });
      if (res.ok) {
        setAreaMsg('✅ Area added');
        setAreaForm({ city: '', pincode: '', radius_km: '', priority: 100 });
        fetchCentres();
      } else {
        const d = await res.json();
        setAreaMsg(`❌ ${d.detail || 'Failed'}`);
      }
    } catch { setAreaMsg('❌ Error adding area'); }
  };

  const handleStartEditArea = (area: any) => {
    setEditingAreaId(area.id);
    setEditAreaForm({
      city: area.city || '',
      pincode: area.pincode || '',
      radius_km: area.radius_km !== null && area.radius_km !== undefined ? String(area.radius_km) : '',
      priority: area.priority ?? 100,
    });
  };

  const handleSaveEditArea = async (centreId: string, areaId: string) => {
    const token = getToken();
    if (!token) return;
    try {
      const body: any = {};
      if (editAreaForm.city.trim()) body.city = editAreaForm.city.trim();
      if (editAreaForm.pincode.trim()) body.pincode = editAreaForm.pincode.trim();
      if (editAreaForm.radius_km) body.radius_km = parseFloat(editAreaForm.radius_km);
      if (editAreaForm.priority !== undefined) body.priority = Number(editAreaForm.priority);

      const res = await fetch(`${apiBase}/api/admin/processing-centers/${centreId}/areas/${areaId}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${token}` },
        body: JSON.stringify(body),
      });
      if (res.ok) {
        toast.success('Service area updated successfully');
        setEditingAreaId(null);
        fetchCentres();
      } else {
        const d = await res.json().catch(() => ({}));
        toast.error(d.detail || 'Failed to update service area');
      }
    } catch {
      toast.error('Error updating service area');
    }
  };

  const handleDeleteArea = async (centreId: string, areaId: string) => {
    if (!(await customConfirm('Are you sure you want to remove this service area?'))) return;
    const token = getToken();
    if (!token) return;
    try {
      const res = await fetch(`${apiBase}/api/admin/processing-centers/${centreId}/areas/${areaId}`, {
        method: 'DELETE',
        headers: { 'Authorization': `Bearer ${token}` },
      });
      if (res.ok) {
        toast.success('Service area deleted');
        fetchCentres();
      } else {
        const d = await res.json().catch(() => ({}));
        toast.error(d.detail || 'Failed to delete service area');
      }
    } catch {
      toast.error('Error deleting service area');
    }
  };

  const handleDeleteCentre = async (centreId: string, code: string) => {
    if (!(await customConfirm(`Are you sure you want to delete Processing Centre "${code}"?`))) return;
    const token = getToken();
    if (!token) return;
    try {
      const res = await fetch(`${apiBase}/api/admin/processing-centers/${centreId}`, {
        method: 'DELETE',
        headers: { 'Authorization': `Bearer ${token}` },
      });
      if (res.ok) fetchCentres();
    } catch { /* silent */ }
  };

  const handleDeduplicateCentres = async () => {
    if (!(await customConfirm('Scan and remove duplicate processing centres?'))) return;
    const token = getToken();
    if (!token) return;
    try {
      const res = await fetch(`${apiBase}/api/admin/processing-centers/deduplicate`, {
        method: 'DELETE',
        headers: { 'Authorization': `Bearer ${token}` },
      });
      if (res.ok) {
        const data = await res.json();
        toast.success(`Successfully cleaned up ${data.removed} duplicate centre(s).`);
        fetchCentres();
      }
    } catch { /* silent */ }
  };

  const handleTeleport = async (targetRole: string, targetSlug: string) => {
    try {
      const token = getToken();
      const res = await fetch(`${apiBase}/api/auth/master-switch`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify({ target_role: targetRole }),
      });

      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || `Failed to switch to ${targetRole}`);
      }

      const data = await res.json();
      localStorage.setItem("token", data.access_token);
      if (data.refresh_token) {
        localStorage.setItem("refreshToken", data.refresh_token);
      }
      localStorage.setItem("user", JSON.stringify(data.user));

      toast.success(`Teleported to ${targetRole} console`, {
        description: `Now inspecting as ${data.user.full_name}`,
      });

      router.push(`/dashboard/${targetSlug}`);
      setTimeout(() => {
        window.location.href = `/dashboard/${targetSlug}`;
      }, 150);
    } catch (err: any) {
      toast.error("Teleport Failed", { description: err.message });
    }
  };

  const MASTER_PERSONAS_LIST: { role: string; slug: string; label: string; name: string; badge: string; icon: Clinical3DIconName }[] = [
    { role: 'doctor', slug: 'doctor', label: 'Doctor Workstation', name: 'Dr. Latchireddi SA Naidu', badge: 'MBBS, PGDCCP (NI)', icon: 'stethoscope' },
    { role: 'dentist', slug: 'dentist', label: 'Dental Clinic Console', name: 'Dr. Anita Rao', badge: 'BDS, MDS Oral Surgery', icon: 'dental' },
    { role: 'physiotherapist', slug: 'physiotherapist', label: 'Physiotherapy Console', name: 'Dr. Vikram Reddy (Preview)', badge: 'Owner-only preview persona (Hidden from live)', icon: 'physio' },
    { role: 'patient', slug: 'patient', label: 'Patient Portal', name: 'Rahul Sharma', badge: 'Active Patient (ABHA Linked)', icon: 'patient' },
    { role: 'organization', slug: 'organization', label: 'Organization Command', name: 'Visakha Multispeciality Clinics', badge: 'Verified Polyclinic', icon: 'hospital' },
    { role: 'phlebotomist', slug: 'phlebotomist', label: 'Phlebotomist Mobile', name: 'Rajesh Verma', badge: 'Full-time (25km Salaried)', icon: 'phlebo' },
    { role: 'pharmacy', slug: 'pharmacy', label: 'Pharmacy Fulfillment', name: 'CallMedex Prime Pharmacy', badge: '24x7 Retail Pharmacy', icon: 'pharmacy' },
    { role: 'dietitian', slug: 'dietitian', label: 'Clinical Dietitian', name: 'Dr. Sneha Patel', badge: 'M.Sc Clinical Nutrition', icon: 'dietitian' },
    { role: 'nurse', slug: 'nurse', label: 'Nurse Care Hub', name: 'Sister Priya Sharma', badge: 'B.Sc Critical Care Nursing', icon: 'nurse' },
    { role: 'staff', slug: 'staff', label: 'Clinical Ops Desk', name: 'Kavitha Rao', badge: 'Admissions & Front Desk', icon: 'staff' },
    { role: 'processing_center', slug: 'processing-center', label: 'Processing Center', name: 'Central Diagnostic Hub', badge: 'NABL Reference Lab', icon: 'diagnostics' },
    { role: 'admin', slug: 'admin', label: 'Super Admin Console', name: 'Chaitanya Kumar', badge: 'Master Owner', icon: 'shield' },
  ];

  if (loading) {
    return (
      <div style={{ minHeight: '100vh', display: 'flex', alignItems: 'center', justifyContent: 'center', backgroundColor: '#f8fafc' }}>
        <div style={{ textAlign: 'center' }}>
          <div style={{ fontSize: '3rem', marginBottom: 16 }}>⚡</div>
          <h2 style={{ color: '#1a2b4a' }}>Loading Command Center...</h2>
        </div>
      </div>
    );
  }

  const m = metrics || {} as Metrics;

  const updatePaymentControl = async (patch: Record<string, any>, label: string) => {
    const token = getToken();
    if (!token) return;
    setPaymentSaving(true);
    try {
      const res = await fetch(`${apiBase}/api/admin/payment-settings`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
        body: JSON.stringify(patch),
      });
      const d = await res.json();
      if (res.ok && d.success) {
        setPaymentControls((prev) => ({
          ...prev,
          payments_enabled: d.payments_enabled ?? prev.payments_enabled,
          testing_bypass_enabled: d.testing_bypass_enabled ?? prev.testing_bypass_enabled,
          online_razorpay_enabled: d.online_razorpay_enabled ?? prev.online_razorpay_enabled,
          cashfree_enabled: d.cashfree_enabled ?? prev.cashfree_enabled,
          phonepe_enabled: d.phonepe_enabled ?? prev.phonepe_enabled,
          merchant_qr_enabled: d.merchant_qr_enabled ?? prev.merchant_qr_enabled,
          merchant_qr_merchant_name: d.merchant_qr_merchant_name ?? prev.merchant_qr_merchant_name,
          merchant_qr_upi_id: d.merchant_qr_upi_id ?? prev.merchant_qr_upi_id,
          merchant_qr_image_url: d.merchant_qr_image_url ?? prev.merchant_qr_image_url,
          merchant_qr_allow_immediate_access: d.merchant_qr_allow_immediate_access ?? prev.merchant_qr_allow_immediate_access,
          merchant_qr_instructions: d.merchant_qr_instructions ?? prev.merchant_qr_instructions,
          cash_on_visit_enabled: d.cash_on_visit_enabled ?? prev.cash_on_visit_enabled,
          show_payment_options: d.show_payment_options ?? prev.show_payment_options,
          show_price_breakdown: d.show_price_breakdown ?? prev.show_price_breakdown,
          platform_fee_percent: d.platform_fee_percent ?? prev.platform_fee_percent,
          razorpay_configured: d.razorpay_configured,
          cashfree_configured: d.cashfree_configured,
          phonepe_configured: d.phonepe_configured,
          app_env: d.app_env,
          require_upfront_payment: d.require_upfront_payment || prev.require_upfront_payment,
        }));
        toast.success(`Updated: ${label}`);
      } else {
        toast.error(d.detail || 'Could not update payment control');
      }
    } catch {
      toast.error('Network error updating payment settings');
    } finally {
      setPaymentSaving(false);
    }
  };

  const tabs = [
    { id: 'overview', label: 'Executive Overview', icon: BarChart3 },
    { id: 'operations', label: 'Live Operations', icon: Zap },
    { id: 'analytics', label: 'Analytics', icon: TrendingUp },
    { id: 'providers', label: 'Providers', icon: Stethoscope },
    { id: 'users', label: 'User Management', icon: Users },
    { id: 'processing-centres', label: 'Processing Centres', icon: Factory },
    { id: 'payments', label: 'Payments & Testing', icon: CreditCard },
    { id: 'accounts', label: 'Accounts & Settlements', icon: Wallet },
    { id: 'delegation', label: 'Delegation', icon: ShieldCheck },
  ];

  return (
    <DashboardShell
      role="admin"
      title="Operations Center"
      subtitle="Real-time platform oversight"
      tabs={tabs}
      activeTab={activeTab}
      onTabChange={setActiveTab}
      aside={
        <button
          type="button"
          onClick={handleGenerateWeeklyReport}
          style={{
            padding: "8px 18px", borderRadius: 999, cursor: "pointer",
            border: "1px solid rgba(255,255,255,0.35)",
            background: "rgba(255,255,255,0.12)", color: "#fff",
            fontWeight: 700, fontSize: "0.85rem", display: "inline-flex",
            alignItems: "center", gap: 8, transition: "background 0.15s ease"
          }}
        >
          <FileText size={16} /> Weekly report
        </button>
      }
    >
      {/* ─── Content Area ─── */}
      <div>

        {/* ════════════════════════════════════════════════════════════ */}
        {/* EXECUTIVE OVERVIEW TAB */}
        {/* ════════════════════════════════════════════════════════════ */}
        {activeTab === 'overview' && (
          <>
            {/* 👑 Master Platform Inspector & Direct Launcher */}
            <div
              style={{
                background: "linear-gradient(135deg, #0f1d33 0%, #1e3a8a 60%, #0369a1 100%)",
                borderRadius: "var(--cm-radius)",
                padding: "24px",
                color: "white",
                marginBottom: 24,
                boxShadow: "0 10px 30px -5px rgba(15, 29, 51, 0.3)",
                border: "1.5px solid rgba(56, 189, 248, 0.3)",
              }}
            >
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", flexWrap: "wrap", gap: 12, marginBottom: 16 }}>
                <div>
                  <div style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: "0.72rem", fontWeight: 800, textTransform: "uppercase", letterSpacing: "0.06em", color: "#38bdf8", background: "rgba(56, 189, 248, 0.15)", padding: "4px 10px", borderRadius: 20, marginBottom: 8 }}>
                    <span>👑</span> Platform Creator &amp; Master Owner Hub
                  </div>
                  <h2 style={{ fontSize: "1.35rem", fontWeight: 850, color: "white", margin: "0 0 4px" }}>
                    Universal Developer Role Teleporter
                  </h2>
                  <p style={{ margin: 0, fontSize: "0.85rem", color: "rgba(255, 255, 255, 0.8)" }}>
                    Master Account: <strong style={{ color: "#ffffff" }}>chaitanyakumarf11@gmail.com</strong> · 12 of 12 Dashboards Verified &amp; Verification-Bypassed
                  </p>
                </div>
                <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <button
                    type="button"
                    onClick={() => setActiveTab('payments')}
                    style={{
                      fontSize: "0.75rem",
                      background: paymentControls.testing_bypass_enabled || !paymentControls.payments_enabled ? "#f59e0b" : "#0284c7",
                      color: "white",
                      padding: "4px 12px",
                      borderRadius: 20,
                      fontWeight: 700,
                      border: "none",
                      cursor: "pointer",
                      display: "inline-flex",
                      alignItems: "center",
                      gap: 5,
                    }}
                  >
                    <CreditCard size={13} />
                    {!paymentControls.payments_enabled
                      ? "Payments Waived (Testing)"
                      : paymentControls.testing_bypass_enabled
                      ? "Payment Testing Bypass ON"
                      : "Live Payments Enforced"}
                  </button>
                  <span style={{ fontSize: "0.75rem", background: "#10b981", color: "white", padding: "4px 12px", borderRadius: 20, fontWeight: 700, display: "inline-flex", alignItems: "center", gap: 5 }}>
                    <CheckCircle2 size={13} /> Bypass Active
                  </span>
                </div>
              </div>

              <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))", gap: 10 }}>
                {MASTER_PERSONAS_LIST.map((item) => (
                  <button
                    key={item.role}
                    type="button"
                    onClick={() => handleTeleport(item.role, item.slug)}
                    style={{
                      display: "flex",
                      alignItems: "center",
                      gap: 12,
                      padding: "10px 14px",
                      borderRadius: 12,
                      background: "rgba(255, 255, 255, 0.08)",
                      border: "1px solid rgba(255, 255, 255, 0.15)",
                      color: "white",
                      cursor: "pointer",
                      textAlign: "left",
                      backdropFilter: "blur(8px)",
                      transition: "all 0.15s ease",
                    }}
                    onMouseEnter={(e) => e.currentTarget.style.background = "rgba(255, 255, 255, 0.18)"}
                    onMouseLeave={(e) => e.currentTarget.style.background = "rgba(255, 255, 255, 0.08)"}
                  >
                    <div style={{ width: 32, height: 32, borderRadius: 8, background: "rgba(255, 255, 255, 0.12)", display: "grid", placeItems: "center", flexShrink: 0 }}>
                      <Clinical3DIcon name={item.icon} size={18} />
                    </div>
                    <div style={{ minWidth: 0, flex: 1 }}>
                      <div style={{ fontSize: "0.85rem", fontWeight: 750, color: "white" }}>{item.label}</div>
                      <div style={{ fontSize: "0.72rem", color: "#93c5fd", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>
                        {item.name}
                      </div>
                    </div>
                  </button>
                ))}
              </div>
            </div>

            {/* KPI Grid */}
            <div className="cm-kpi-grid">
              <KPICard icon={<Users size={22} />} label="Total Users" value={m.total_users || 0} color="#2563eb" onClick={() => { setActiveTab('users'); setUserRoleFilter('all'); }} />
              <KPICard icon={<User size={22} />} label="Patients" value={m.total_patients || 0} color="#059669" onClick={() => { setActiveTab('users'); setUserRoleFilter('patient'); }} />
              <KPICard icon={<Stethoscope size={22} />} label="Doctors" value={m.total_doctors || 0} color="#7c3aed" onClick={() => { setActiveTab('users'); setUserRoleFilter('doctor'); }} />
              <KPICard icon={<HeartHandshake size={22} />} label="Nurses" value={m.total_nurses || 0} color="#db2777" onClick={() => { setActiveTab('users'); setUserRoleFilter('nurse'); }} />
              <KPICard icon={<Syringe size={22} />} label="Phlebotomists" value={m.total_phlebotomists || 0} color="#ea580c" onClick={() => { setActiveTab('users'); setUserRoleFilter('phlebotomist'); }} />
              <KPICard icon={<Building2 size={22} />} label="Organizations" value={m.total_organizations || 0} color="#0891b2" onClick={() => { setActiveTab('users'); setUserRoleFilter('organization'); }} />
              <KPICard icon={<Pill size={22} />} label="Pharmacies" value={m.total_pharmacys || 0} color="#65a30d" onClick={() => { setActiveTab('users'); setUserRoleFilter('pharmacy'); }} />
              <KPICard icon={<ClipboardList size={22} />} label="Total Bookings" value={m.total_bookings || 0} color="#1d4ed8" onClick={() => { setActiveTab('analytics'); }} />
              <KPICard icon={<Calendar size={22} />} label="Bookings Today" value={m.bookings_today || 0} color="#059669" subtitle="Last 24 hours" onClick={() => { setActiveTab('analytics'); }} />
              <KPICard icon={<Zap size={22} />} label="Active Dispatches" value={m.active_dispatches || 0} color="#dc2626" subtitle="In progress" onClick={() => { setActiveTab('operations'); }} />
              <KPICard icon={<Clock size={22} />} label="Pending KYC" value={m.pending_kyc || 0} color="#d97706" subtitle="Awaiting verification" onClick={() => { setActiveTab('users'); setUserRoleFilter('all'); }} />
              <KPICard icon={<FileCheck size={22} />} label="Pending MOU" value={m.pending_mou || 0} color="#9333ea" subtitle="Awaiting acceptance" onClick={() => { setActiveTab('users'); setUserRoleFilter('all'); }} />
            </div>

            {/* Registration Trends (simple bar visualization) */}
            {registrationTrends.length > 0 && (
              <div style={{ backgroundColor: 'var(--cm-surface)', borderRadius: 'var(--cm-radius)', padding: 24, border: '1px solid var(--cm-line)', boxShadow: '0 1px 3px rgba(0,0,0,0.06)' }}>
                <h3 style={{ margin: '0 0 16px 0', color: 'var(--cm-ink)', fontSize: '1rem', fontWeight: 800, display: 'flex', alignItems: 'center', gap: 8 }}>
                  <TrendingUp size={18} style={{ color: 'var(--cm-active)' }} /> Registration Trends (Last 14 Days)
                </h3>
                <div style={{ display: 'flex', gap: 4, alignItems: 'flex-end', height: 120 }}>
                  {registrationTrends.map((day, i) => {
                    const total = (day.patient || 0) + (day.doctor || 0) + (day.nurse || 0) + (day.organization || 0) + (day.pharmacy || 0);
                    const maxHeight = 100;
                    const maxTotal = Math.max(...registrationTrends.map(d => (d.patient || 0) + (d.doctor || 0) + (d.nurse || 0) + (d.organization || 0) + (d.pharmacy || 0)), 1);
                    const height = (total / maxTotal) * maxHeight;
                    return (
                      <div key={i} style={{ flex: 1, display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
                        <div style={{ fontSize: '0.65rem', color: '#9ca3af', marginBottom: 4 }}>{total}</div>
                        <div style={{
                          width: '100%',
                          height: `${height}px`,
                          background: 'linear-gradient(180deg, #3b82f6, #1d4ed8)',
                          borderRadius: '4px 4px 0 0',
                          minHeight: 4,
                        }} />
                        <div style={{ fontSize: '0.55rem', color: '#9ca3af', marginTop: 4, transform: 'rotate(-45deg)', whiteSpace: 'nowrap' }}>
                          {day.date?.slice(5)}
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            )}
          </>
        )}

        {/* ════════════════════════════════════════════════════════════ */}
        {/* LIVE OPERATIONS TAB */}
        {/* ════════════════════════════════════════════════════════════ */}
        {activeTab === 'operations' && (
          <>
            {/* Online Providers */}
            <div className="cm-stats-grid">
              {Object.entries(liveOps?.online_providers || {}).map(([type, count]) => (
                <div key={type} className="cm-stat-card" style={{ cursor: 'default' }}>
                  <div style={{ width: 10, height: 10, borderRadius: '50%', backgroundColor: '#22c55e', boxShadow: '0 0 8px #22c55e', flexShrink: 0 }} />
                  <div>
                    <div className="cm-stat-card__value">{count as number}</div>
                    <div className="cm-stat-card__label" style={{ textTransform: 'capitalize' }}>{type.replace('_', ' ')}s Online</div>
                  </div>
                </div>
              ))}
            </div>

            {/* Active Dispatches Table */}
            <div style={{ backgroundColor: 'white', borderRadius: 12, padding: 24, boxShadow: '0 1px 3px rgba(0,0,0,0.06)', marginBottom: 24 }}>
              <h3 style={{ margin: '0 0 16px 0', color: '#1a2b4a' }}>🚀 Active Dispatches</h3>
              {(liveOps?.active_dispatches || []).length === 0 ? (
                <p style={{ color: '#9ca3af', textAlign: 'center', padding: 20 }}>No active dispatches at the moment.</p>
              ) : (
                <div className="cm-table-responsive">
                  <table style={{ width: '100%', borderCollapse: 'collapse' }}>
                    <thead>
                      <tr style={{ borderBottom: '2px solid #e5e7eb' }}>
                        <th style={{ padding: 10, textAlign: 'left', color: '#6b7280', fontSize: '0.75rem', textTransform: 'uppercase' }}>ID</th>
                        <th style={{ padding: 10, textAlign: 'left', color: '#6b7280', fontSize: '0.75rem', textTransform: 'uppercase' }}>Patient</th>
                        <th style={{ padding: 10, textAlign: 'left', color: '#6b7280', fontSize: '0.75rem', textTransform: 'uppercase' }}>Type</th>
                        <th style={{ padding: 10, textAlign: 'left', color: '#6b7280', fontSize: '0.75rem', textTransform: 'uppercase' }}>Status</th>
                        <th style={{ padding: 10, textAlign: 'left', color: '#6b7280', fontSize: '0.75rem', textTransform: 'uppercase' }}>Address</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(liveOps?.active_dispatches || []).map((d: any, i: number) => (
                        <tr key={i} style={{ borderBottom: '1px solid #f3f4f6' }}>
                          <td style={{ padding: 10, fontSize: '0.85rem', fontFamily: 'monospace' }}>{(d.id || d.dispatch_id || '').slice(0, 8)}...</td>
                          <td style={{ padding: 10, fontSize: '0.85rem', fontWeight: 600, color: '#1e293b' }}>{d.patient_name || 'N/A'}</td>
                          <td style={{ padding: 10, fontSize: '0.85rem', textTransform: 'capitalize' }}>{(d.provider_type || '').replace('_', ' ')}</td>
                          <td style={{ padding: 10 }}><StatusBadge status={d.status} /></td>
                          <td style={{ padding: 10, fontSize: '0.85rem', color: '#4b5563' }}>{d.patient_address || 'N/A'}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>

            {/* Recent Bookings */}
            <div style={{ backgroundColor: 'white', borderRadius: 12, padding: 24, boxShadow: '0 1px 3px rgba(0,0,0,0.06)' }}>
              <h3 style={{ margin: '0 0 16px 0', color: '#1a2b4a' }}>📋 Recent Bookings (Last Hour)</h3>
              {(liveOps?.recent_bookings || []).length === 0 ? (
                <p style={{ color: '#9ca3af', textAlign: 'center', padding: 20 }}>No bookings in the last hour.</p>
              ) : (
                <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap' }}>
                  {(liveOps?.recent_bookings || []).map((b: any, i: number) => (
                    <div key={i} style={{
                      padding: '10px 16px', borderRadius: 8, border: '1px solid #e5e7eb',
                      display: 'flex', alignItems: 'center', gap: 10, fontSize: '0.85rem',
                    }}>
                      <span style={{ textTransform: 'capitalize' }}>{(b.service_type || '').replace('_', ' ')}</span>
                      <StatusBadge status={b.status} />
                    </div>
                  ))}
                </div>
              )}
            </div>
          </>
        )}

        {/* ════════════════════════════════════════════════════════════ */}
        {/* ANALYTICS TAB */}
        {/* ════════════════════════════════════════════════════════════ */}
        {activeTab === 'analytics' && bookingAnalytics && (
          <>
            {/* Summary Cards */}
            <div className="cm-stats-grid">
              <KPICard icon="📊" label="Total Bookings" value={bookingAnalytics.total} color="#2563eb" />
              <KPICard icon="✅" label="Completion Rate" value={`${bookingAnalytics.completion_rate}%`} color="#059669" />
              <KPICard icon="❌" label="Cancellation Rate" value={`${bookingAnalytics.cancellation_rate}%`} color="#dc2626" />
              <KPICard icon="📈" label="Active Period" value="30 days" color="#7c3aed" />
            </div>

            {/* By Service Type */}
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 24 }}>
              <div style={{ backgroundColor: 'white', borderRadius: 12, padding: 24, boxShadow: '0 1px 3px rgba(0,0,0,0.06)' }}>
                <h3 style={{ margin: '0 0 16px 0', color: '#1a2b4a', fontSize: '1rem' }}>By Service Type</h3>
                {Object.entries(bookingAnalytics.by_service_type || {}).sort((a: any, b: any) => b[1] - a[1]).map(([service, count]: [string, any]) => {
                  const max = Math.max(...Object.values(bookingAnalytics.by_service_type || {}).map(Number));
                  const pct = max > 0 ? (count / max) * 100 : 0;
                  return (
                    <div key={service} style={{ marginBottom: 12 }}>
                      <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 4, fontSize: '0.8rem' }}>
                        <span style={{ textTransform: 'capitalize', color: '#374151' }}>{service.replace(/_/g, ' ')}</span>
                        <span style={{ fontWeight: 600, color: '#111827' }}>{count}</span>
                      </div>
                      <div style={{ height: 6, backgroundColor: '#f3f4f6', borderRadius: 3 }}>
                        <div style={{ height: '100%', width: `${pct}%`, backgroundColor: '#3b82f6', borderRadius: 3, transition: 'width 0.5s' }} />
                      </div>
                    </div>
                  );
                })}
              </div>

              <div style={{ backgroundColor: 'white', borderRadius: 12, padding: 24, boxShadow: '0 1px 3px rgba(0,0,0,0.06)' }}>
                <h3 style={{ margin: '0 0 16px 0', color: '#1a2b4a', fontSize: '1rem' }}>By Status</h3>
                {Object.entries(bookingAnalytics.by_status || {}).map(([status, count]: [string, any]) => (
                  <div key={status} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '8px 0', borderBottom: '1px solid #f3f4f6' }}>
                    <StatusBadge status={status} />
                    <span style={{ fontWeight: 600, fontSize: '0.9rem' }}>{count}</span>
                  </div>
                ))}
              </div>
            </div>
          </>
        )}

        {/* ════════════════════════════════════════════════════════════ */}
        {/* PROVIDERS TAB */}
        {/* ════════════════════════════════════════════════════════════ */}
        {activeTab === 'providers' && (
          <div style={{ backgroundColor: 'white', borderRadius: 12, padding: 24, boxShadow: '0 1px 3px rgba(0,0,0,0.06)' }}>
            <h3 style={{ margin: '0 0 16px 0', color: '#1a2b4a' }}>Provider Directory</h3>
            <div className="cm-table-responsive">
              <table style={{ width: '100%', borderCollapse: 'collapse' }}>
              <thead>
                <tr style={{ borderBottom: '2px solid #e5e7eb' }}>
                  {['Type', 'Name', 'City', 'Specialization', 'Rating', 'Completed', 'Status'].map(h => (
                    <th key={h} style={{ padding: 10, textAlign: 'left', color: '#6b7280', fontSize: '0.75rem', textTransform: 'uppercase' }}>{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {providers.map((p: any, i: number) => (
                  <tr key={i} style={{ borderBottom: '1px solid #f3f4f6' }}>
                    <td style={{ padding: 10 }}>
                      <span style={{ 
                        padding: '3px 10px', borderRadius: 20, fontSize: '0.7rem', fontWeight: 600,
                        backgroundColor: p.type === 'doctor' ? '#ede9fe' : p.type === 'nurse' ? '#fce7f3' : '#dbeafe',
                        color: p.type === 'doctor' ? '#5b21b6' : p.type === 'nurse' ? '#9d174d' : '#1e40af',
                        textTransform: 'capitalize',
                      }}>{p.type}</span>
                    </td>
                    <td style={{ padding: 10, fontWeight: 600, fontSize: '0.85rem' }}>{p.name}</td>
                    <td style={{ padding: 10, fontSize: '0.85rem', color: '#6b7280' }}>{p.city || 'N/A'}</td>
                    <td style={{ padding: 10, fontSize: '0.85rem' }}>{p.specialization || '-'}</td>
                    <td style={{ padding: 10, fontSize: '0.85rem' }}>{p.rating ? `⭐ ${p.rating}` : '-'}</td>
                    <td style={{ padding: 10, fontSize: '0.85rem' }}>{p.total_completed || '-'}</td>
                    <td style={{ padding: 10 }}><StatusBadge status={p.verification_status || 'pending'} /></td>
                  </tr>
                ))}
                {providers.length === 0 && (
                  <tr><td colSpan={7} style={{ padding: 20, textAlign: 'center', color: '#9ca3af' }}>No providers found.</td></tr>
                )}
              </tbody>
            </table>
            </div>
          </div>
        )}

        {/* ════════════════════════════════════════════════════════════ */}
        {/* USER MANAGEMENT TAB */}
        {/* ════════════════════════════════════════════════════════════ */}
        {activeTab === 'users' && (() => {
          // Compute role counts
          const roleCounts: Record<string, number> = {};
          users.forEach((u: any) => {
            roleCounts[u.role] = (roleCounts[u.role] || 0) + 1;
          });

          const ROLE_CARDS = [
            { role: 'all', label: 'All Users', icon: '👥', color: '#2563eb', count: users.length },
            { role: 'doctor', label: 'Doctors', icon: '👨‍⚕️', color: '#7c3aed', count: roleCounts['doctor'] || 0 },
            { role: 'nurse', label: 'Nurses', icon: '👩‍⚕️', color: '#db2777', count: roleCounts['nurse'] || 0 },
            { role: 'patient', label: 'Patients', icon: '🧑‍🦱', color: '#059669', count: roleCounts['patient'] || 0 },
            { role: 'phlebotomist', label: 'Phlebotomists', icon: '💉', color: '#ea580c', count: roleCounts['phlebotomist'] || 0 },
            { role: 'pharmacy', label: 'Pharmacies', icon: '💊', color: '#65a30d', count: roleCounts['pharmacy'] || 0 },
            { role: 'organization', label: 'Organizations', icon: '🏥', color: '#0891b2', count: roleCounts['organization'] || 0 },
            { role: 'staff', label: 'Staff', icon: '📋', color: '#6366f1', count: roleCounts['staff'] || 0 },
            { role: 'accounts', label: 'Accounts', icon: '💼', color: '#0f766e', count: roleCounts['accounts'] || 0 },
            { role: 'admin', label: 'Admins', icon: '🛡️', color: '#dc2626', count: roleCounts['admin'] || 0 },
          ].filter(rc => rc.role === 'all' || rc.count > 0);

          // Filter users by selected role and search
          let displayedUsers = userRoleFilter === 'all' ? users : users.filter((u: any) => u.role === userRoleFilter);
          if (userSearchQuery.trim()) {
            const q = userSearchQuery.toLowerCase();
            displayedUsers = displayedUsers.filter((u: any) =>
              (u.full_name || '').toLowerCase().includes(q) ||
              (u.email || '').toLowerCase().includes(q) ||
              (u.city || '').toLowerCase().includes(q)
            );
          }

          const allVisibleIds = displayedUsers.map((u: any) => u.id);
          const allSelected = allVisibleIds.length > 0 && allVisibleIds.every((id: string) => selectedUserIds.has(id));

          const toggleSelectAll = () => {
            if (allSelected) {
              setSelectedUserIds(new Set());
            } else {
              setSelectedUserIds(new Set(allVisibleIds));
            }
          };

          const toggleSelectUser = (userId: string) => {
            setSelectedUserIds(prev => {
              const next = new Set(prev);
              if (next.has(userId)) next.delete(userId);
              else next.add(userId);
              return next;
            });
          };

          const handleBulkAction = async (action: 'suspend' | 'activate' | 'delete' | 'verify') => {
            const ids = Array.from(selectedUserIds);
            if (ids.length === 0) return;
            if (action === 'delete' && !(await customConfirm(`Are you sure you want to DELETE ${ids.length} user(s)? This action cannot be undone.`))) return;
            if (action === 'suspend' && !(await customConfirm(`Suspend ${ids.length} user(s)?`))) return;

            setBulkActionLoading(true);
            const token = getToken();
            const headers = { 'Content-Type': 'application/json', 'Authorization': `Bearer ${token}` };

            try {
              if (action === 'delete') {
                await Promise.allSettled(
                  ids.map(id => fetch(`${apiBase}/api/admin/users/${id}`, { method: 'DELETE', headers: { 'Authorization': `Bearer ${token}` } }))
                );
                setUsers(users.filter((u: any) => !selectedUserIds.has(u.id)));
              } else if (action === 'verify') {
                await Promise.allSettled(
                  ids.map(id => fetch(`${apiBase}/api/admin/users/${id}`, {
                    method: 'PATCH', headers, body: JSON.stringify({ verification_status: 'verified' })
                  }))
                );
                setUsers(users.map((u: any) => selectedUserIds.has(u.id) ? { ...u, verification_status: 'verified' } : u));
              } else {
                const isActive = action === 'activate';
                await Promise.allSettled(
                  ids.map(id => fetch(`${apiBase}/api/admin/users/${id}`, {
                    method: 'PATCH', headers, body: JSON.stringify({ is_active: isActive })
                  }))
                );
                setUsers(users.map((u: any) => selectedUserIds.has(u.id) ? { ...u, is_active: isActive } : u));
              }
              setSelectedUserIds(new Set());
            } catch { /* silent */ } finally {
              setBulkActionLoading(false);
            }
          };

          return (
            <div>
              {/* ── Role Summary Cards ───────────────────────────────── */}
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(140px, 1fr))', gap: 10, marginBottom: 20 }}>
                {ROLE_CARDS.map(rc => {
                  const active = userRoleFilter === rc.role;
                  return (
                    <button
                      key={rc.role}
                      onClick={() => { setUserRoleFilter(rc.role); setSelectedUserIds(new Set()); }}
                      style={{
                        padding: '14px 12px', borderRadius: 12, cursor: 'pointer',
                        border: active ? `2px solid ${rc.color}` : '1px solid #e5e7eb',
                        backgroundColor: active ? `${rc.color}10` : 'white',
                        textAlign: 'center', transition: 'all 0.2s ease',
                        boxShadow: active ? `0 4px 12px ${rc.color}25` : '0 1px 3px rgba(0,0,0,0.04)',
                      }}
                    >
                      <div style={{ fontSize: '1.5rem', marginBottom: 4 }}>{rc.icon}</div>
                      <div style={{ fontSize: '1.3rem', fontWeight: 800, color: rc.color }}>{rc.count}</div>
                      <div style={{ fontSize: '0.7rem', color: '#6b7280', fontWeight: 600, textTransform: 'uppercase', marginTop: 2 }}>{rc.label}</div>
                    </button>
                  );
                })}
              </div>

              {/* ── Search within role ────────────────────────────────── */}
              <div style={{ marginBottom: 16 }}>
                <input
                  type="text"
                  placeholder={`🔍 Search ${userRoleFilter === 'all' ? 'all users' : ROLE_CARDS.find(r => r.role === userRoleFilter)?.label || 'users'}...`}
                  value={userSearchQuery}
                  onChange={(e) => setUserSearchQuery(e.target.value)}
                  style={{
                    width: '100%', padding: '10px 16px', borderRadius: 10,
                    border: '1px solid #e5e7eb', fontSize: '0.85rem',
                  }}
                />
              </div>

              {/* ── Bulk Action Bar ──────────────────────────────────── */}
              {selectedUserIds.size > 0 && (
                <div style={{
                  display: 'flex', gap: 10, alignItems: 'center', justifyContent: 'space-between',
                  padding: '12px 18px', borderRadius: 12, marginBottom: 16,
                  background: 'linear-gradient(135deg, #1e293b 0%, #334155 100%)',
                  color: 'white', flexWrap: 'wrap',
                  boxShadow: '0 4px 16px rgba(15,23,42,0.3)',
                }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                    <span style={{
                      background: 'rgba(255,255,255,0.2)', padding: '3px 10px',
                      borderRadius: 20, fontSize: '0.78rem', fontWeight: 700,
                    }}>
                      {selectedUserIds.size} selected
                    </span>
                    <button
                      onClick={() => setSelectedUserIds(new Set())}
                      style={{ background: 'none', border: 'none', color: '#94a3b8', cursor: 'pointer', fontSize: '0.8rem' }}
                    >
                      Clear
                    </button>
                  </div>
                  <div style={{ display: 'flex', gap: 8 }}>
                    <button
                      onClick={() => handleBulkAction('suspend')}
                      disabled={bulkActionLoading}
                      style={{
                        padding: '6px 14px', borderRadius: 8, border: '1px solid rgba(255,255,255,0.3)',
                        background: 'rgba(255,255,255,0.1)', color: '#fbbf24',
                        fontWeight: 700, fontSize: '0.78rem', cursor: 'pointer',
                      }}
                    >
                      ⏸ Suspend ({selectedUserIds.size})
                    </button>
                    <button
                      onClick={() => handleBulkAction('activate')}
                      disabled={bulkActionLoading}
                      style={{
                        padding: '6px 14px', borderRadius: 8, border: '1px solid rgba(255,255,255,0.3)',
                        background: 'rgba(255,255,255,0.1)', color: '#4ade80',
                        fontWeight: 700, fontSize: '0.78rem', cursor: 'pointer',
                      }}
                    >
                      ✅ Activate ({selectedUserIds.size})
                    </button>
                    <button
                      onClick={() => handleBulkAction('verify')}
                      disabled={bulkActionLoading}
                      style={{
                        padding: '6px 14px', borderRadius: 8, border: '1px solid rgba(52, 211, 153, 0.4)',
                        background: 'rgba(52, 211, 153, 0.2)', color: '#34d399',
                        fontWeight: 700, fontSize: '0.78rem', cursor: 'pointer',
                      }}
                    >
                      🛡 Verify ({selectedUserIds.size})
                    </button>
                    <button
                      onClick={() => handleBulkAction('delete')}
                      disabled={bulkActionLoading}
                      style={{
                        padding: '6px 14px', borderRadius: 8, border: '1px solid #fca5a5',
                        background: '#dc2626', color: 'white',
                        fontWeight: 700, fontSize: '0.78rem', cursor: 'pointer',
                      }}
                    >
                      🗑 Delete ({selectedUserIds.size})
                    </button>
                  </div>
                </div>
              )}

              {/* ── User Table ───────────────────────────────────────── */}
              <div style={{ backgroundColor: 'white', borderRadius: 12, padding: 24, boxShadow: '0 1px 3px rgba(0,0,0,0.06)' }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 16 }}>
                  <h3 style={{ margin: 0, color: '#1a2b4a' }}>
                    {userRoleFilter === 'all' ? 'All Users' : ROLE_CARDS.find(r => r.role === userRoleFilter)?.label || 'Users'}
                    <span style={{ color: '#94a3b8', fontWeight: 400, fontSize: '0.85rem', marginLeft: 8 }}>({displayedUsers.length})</span>
                  </h3>
                </div>
                <div className="cm-table-responsive">
                  <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.85rem' }}>
                  <thead>
                    <tr style={{ borderBottom: '2px solid #e5e7eb' }}>
                      <th style={{ padding: 10, textAlign: 'left', width: 40 }}>
                        <input
                          type="checkbox"
                          checked={allSelected}
                          onChange={toggleSelectAll}
                          style={{ cursor: 'pointer', width: 16, height: 16 }}
                        />
                      </th>
                      {['Name', 'Email', 'Role', 'City', 'Status', 'Verification', 'Actions'].map(h => (
                        <th key={h} style={{ padding: 10, textAlign: 'left', color: '#6b7280', fontSize: '0.7rem', textTransform: 'uppercase' }}>{h}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {displayedUsers.map((u: any) => {
                      const isChecked = selectedUserIds.has(u.id);
                      const isProvider = ['doctor', 'phlebotomist', 'nurse', 'pharmacy', 'organization', 'dentist', 'dietitian', 'physiotherapist'].includes(u.role);
                      const vStatus = (u.verification_status || 'pending').toLowerCase();
                      const isVerified = vStatus === 'verified';
                      const isInternalPersona =
                        Boolean(u.is_test_persona) ||
                        Boolean(u.owner_email) ||
                        String(u.email || '').toLowerCase().endsWith('@callmedex.internal');
                      const licenseNo = u.physio_license_number || u.license_number || '';
                      const aadhaarStatus = String(u.aadhaar_status || '').toLowerCase();
                      const selfieStatus = String(u.selfie_status || '').toLowerCase();
                      const roleBadgeColors: Record<string, { bg: string; text: string }> = {
                        admin: { bg: '#ede9fe', text: '#5b21b6' },
                        doctor: { bg: '#f3e8ff', text: '#7c3aed' },
                        nurse: { bg: '#fce7f3', text: '#db2777' },
                        patient: { bg: '#f0fdf4', text: '#166534' },
                        phlebotomist: { bg: '#fff7ed', text: '#ea580c' },
                        pharmacy: { bg: '#ecfdf5', text: '#065f46' },
                        organization: { bg: '#ecfeff', text: '#0891b2' },
                        staff: { bg: '#eef2ff', text: '#4f46e5' },
                      };
                      const badge = roleBadgeColors[u.role] || { bg: '#f3f4f6', text: '#374151' };
                      return (
                        <tr key={u.id} style={{
                          borderBottom: '1px solid #f3f4f6',
                          backgroundColor: isChecked ? '#f0f9ff' : 'transparent',
                          transition: 'background-color 0.15s',
                        }}>
                          <td style={{ padding: 8 }}>
                            <input
                              type="checkbox"
                              checked={isChecked}
                              onChange={() => toggleSelectUser(u.id)}
                              style={{ cursor: 'pointer', width: 16, height: 16 }}
                            />
                          </td>
                          <td style={{ padding: 8, fontWeight: 600 }}>
                            <div>{u.full_name}</div>
                            {isInternalPersona && (
                              <span style={{
                                display: 'inline-block',
                                marginTop: 4,
                                padding: '2px 7px',
                                borderRadius: 999,
                                fontSize: '0.62rem',
                                fontWeight: 700,
                                backgroundColor: '#f1f5f9',
                                color: '#334155',
                                border: '1px solid #cbd5e1',
                              }}>
                                INTERNAL TEST PERSONA (Hidden from live)
                              </span>
                            )}
                          </td>
                          <td style={{ padding: 8, color: '#6b7280' }}>{u.email}</td>
                          <td style={{ padding: 8 }}>
                            <span style={{
                              padding: '3px 10px', borderRadius: 20, fontSize: '0.65rem', fontWeight: 600,
                              backgroundColor: badge.bg, color: badge.text, textTransform: 'uppercase',
                            }}>{u.role}</span>
                          </td>
                          <td style={{ padding: 8, color: '#6b7280' }}>{u.city || 'N/A'}</td>
                          <td style={{ padding: 8, color: u.is_active ? '#059669' : '#dc2626', fontWeight: 600 }}>
                            {u.is_active ? '● Active' : '● Suspended'}
                          </td>
                          <td style={{ padding: 8 }}>
                            {isProvider ? (
                              <div style={{ display: 'flex', flexDirection: 'column', gap: 4, alignItems: 'flex-start' }}>
                                <span style={{
                                  display: 'inline-flex',
                                  alignItems: 'center',
                                  gap: 4,
                                  padding: '3px 8px',
                                  borderRadius: 12,
                                  fontSize: '0.65rem',
                                  fontWeight: 600,
                                  backgroundColor: isVerified ? '#ecfdf5' : vStatus === 'rejected' ? '#fef2f2' : '#fffbeb',
                                  color: isVerified ? '#065f46' : vStatus === 'rejected' ? '#991b1b' : '#92400e',
                                  border: `1px solid ${isVerified ? '#a7f3d0' : vStatus === 'rejected' ? '#fecaca' : '#fde68a'}`
                                }}>
                                  {isVerified ? '✓ Verified' : vStatus === 'rejected' ? '✕ Rejected' : '⏳ Pending'}
                                </span>
                                {(u.role === 'physiotherapist' || licenseNo) && (
                                  <span style={{ fontSize: '0.66rem', color: licenseNo ? '#334155' : '#92400e' }}>
                                    Lic: {licenseNo || 'Missing'}
                                  </span>
                                )}
                                {u.role === 'physiotherapist' && (
                                  <span style={{ fontSize: '0.64rem', color: '#475569' }}>
                                    Aadhaar: {aadhaarStatus ? aadhaarStatus.replace(/_/g, ' ') : 'not uploaded'} · Selfie: {selfieStatus ? selfieStatus.replace(/_/g, ' ') : 'not uploaded'}
                                  </span>
                                )}
                              </div>
                            ) : (
                              <span style={{ color: '#9ca3af', fontSize: '0.75rem' }}>-</span>
                            )}
                          </td>
                          <td style={{ padding: 8 }}>
                            <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
                              {isProvider && (
                                <button
                                  onClick={() => handleUpdateUser(u.id, { verification_status: isVerified ? 'pending' : 'verified' })}
                                  title={isVerified ? "Revoke Verification" : "Mark as Verified"}
                                  style={{
                                    fontSize: '0.7rem', padding: '4px 8px', cursor: 'pointer',
                                    border: `1px solid ${isVerified ? '#fcd34d' : '#86efac'}`,
                                    borderRadius: 6,
                                    backgroundColor: isVerified ? '#fffbeb' : '#f0fdf4',
                                    color: isVerified ? '#b45309' : '#15803d',
                                    fontWeight: 600
                                  }}
                                >
                                  {isVerified ? 'Revoke' : 'Verify'}
                                </button>
                              )}
                              <button
                                onClick={() => handleUpdateUser(u.id, { is_active: !u.is_active })}
                                style={{
                                  fontSize: '0.7rem', padding: '4px 10px', cursor: 'pointer',
                                  border: '1px solid #e5e7eb', borderRadius: 6, backgroundColor: 'white',
                                }}
                              >{u.is_active ? 'Suspend' : 'Activate'}</button>
                              <button
                                onClick={() => handleDeleteUser(u.id)}
                                style={{
                                  fontSize: '0.7rem', padding: '4px 10px', cursor: 'pointer',
                                  border: '1px solid #fecaca', borderRadius: 6, backgroundColor: '#fef2f2',
                                  color: '#dc2626', fontWeight: 600
                                }}
                              >Delete</button>
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
                </div>
                {displayedUsers.length === 0 && <p style={{ textAlign: 'center', color: '#9ca3af', marginTop: 20 }}>No users found{userRoleFilter !== 'all' ? ` with role "${userRoleFilter}"` : ''}.</p>}
              </div>
            </div>
          );
        })()}

        {/* ════════════════════════════════════════════════════════════ */}
        {/* ACCOUNTS & SETTLEMENTS TAB */}
        {/* ════════════════════════════════════════════════════════════ */}
        {activeTab === 'accounts' && (
          <AccountsSettlementsConsole />
        )}

        {/* ════════════════════════════════════════════════════════════ */}
        {/* DELEGATION TAB */}
        {/* ════════════════════════════════════════════════════════════ */}
        {activeTab === 'delegation' && (
          <div style={{ display: 'grid', gap: 20 }}>
          <div style={{ backgroundColor: 'white', borderRadius: 12, padding: 24, boxShadow: '0 1px 3px rgba(0,0,0,0.06)' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 20, flexWrap: 'wrap', gap: 12 }}>
              <div>
                <h3 style={{ margin: 0, color: '#1a2b4a' }}>💼 Accounts &amp; Finance Staff Management</h3>
                <p style={{ margin: '4px 0 0', color: '#6b7280', fontSize: '0.85rem' }}>
                  Dedicated <code>accounts</code> role — strictly scoped to UPI QR verification, wallet settlements, cash commissions &amp; manual refunds. Clinic <code>staff</code> never gets finance access.
                </p>
              </div>
              <button
                type="button"
                onClick={() => setShowCreateAccounts(!showCreateAccounts)}
                style={{
                  backgroundColor: '#0f4c5c', color: 'white', border: 'none',
                  padding: '10px 20px', borderRadius: 8, cursor: 'pointer', fontWeight: 600,
                }}
              >{showCreateAccounts ? 'Close' : '+ Create Accounts Staff'}</button>
            </div>

            {showCreateAccounts && (
              <form onSubmit={handleCreateAccountsStaff} style={{
                display: 'grid', gap: 12, backgroundColor: '#f8fafc',
                padding: 20, borderRadius: 8, marginBottom: 16,
              }}>
                <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
                  {[
                    { key: 'full_name', placeholder: 'Full Name', type: 'text' },
                    { key: 'email', placeholder: 'Work Email', type: 'email' },
                    { key: 'mobile', placeholder: 'Mobile Number', type: 'text' },
                    { key: 'password', placeholder: 'Strong Password (8+ chars, upper/lower/digit/symbol)', type: 'password' },
                  ].map(f => (
                    <input
                      key={f.key}
                      required
                      type={f.type}
                      placeholder={f.placeholder}
                      value={(accountsForm as any)[f.key]}
                      onChange={e => setAccountsForm({ ...accountsForm, [f.key]: e.target.value })}
                      style={{ padding: 10, borderRadius: 6, border: '1px solid #d1d5db', fontSize: '0.85rem' }}
                    />
                  ))}
                </div>
                <button
                  type="submit"
                  disabled={accountsCreating}
                  style={{
                    backgroundColor: '#059669', color: 'white', border: 'none',
                    padding: '10px 20px', borderRadius: 8, cursor: accountsCreating ? 'not-allowed' : 'pointer', fontWeight: 700,
                  }}
                >{accountsCreating ? 'Creating...' : 'Create Accounts Staff Account'}</button>
                {accountsMsg && <p style={{ color: accountsMsg.startsWith('✅') ? '#059669' : '#dc2626', fontWeight: 600, margin: 0 }}>{accountsMsg}</p>}
              </form>
            )}

            <div style={{ color: '#6b7280', fontSize: '0.85rem', lineHeight: 1.7 }}>
              Accounts staff sign in at <code>/auth/login</code> and are routed straight to <code>/dashboard/accounts</code>. They cannot delete users, toggle payment gateways/testing bypass, or edit clinical records.
            </div>
          </div>

          <div style={{ backgroundColor: 'white', borderRadius: 12, padding: 24, boxShadow: '0 1px 3px rgba(0,0,0,0.06)' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 20 }}>
              <h3 style={{ margin: 0, color: '#1a2b4a' }}>🏛️ City Supervisor Management</h3>
              <button
                onClick={() => setShowCreateSupervisor(!showCreateSupervisor)}
                style={{
                  backgroundColor: '#1a2b4a', color: 'white', border: 'none',
                  padding: '10px 20px', borderRadius: 8, cursor: 'pointer', fontWeight: 600,
                }}
              >{showCreateSupervisor ? 'Close' : '+ Create Supervisor'}</button>
            </div>

            {showCreateSupervisor && (
              <form onSubmit={handleCreateSupervisor} style={{
                display: 'grid', gap: 12, backgroundColor: '#f8fafc',
                padding: 20, borderRadius: 8, marginBottom: 24,
              }}>
                <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
                  {[
                    { key: 'full_name', placeholder: 'Full Name', type: 'text' },
                    { key: 'email', placeholder: 'Email', type: 'email' },
                    { key: 'mobile', placeholder: 'Mobile Number', type: 'text' },
                    { key: 'password', placeholder: 'Password', type: 'password' },
                  ].map(f => (
                    <input
                      key={f.key}
                      required
                      type={f.type}
                      placeholder={f.placeholder}
                      value={(supervisorForm as any)[f.key]}
                      onChange={e => setSupervisorForm({ ...supervisorForm, [f.key]: e.target.value })}
                      style={{ padding: 10, borderRadius: 6, border: '1px solid #d1d5db', fontSize: '0.85rem' }}
                    />
                  ))}
                  <input
                    required
                    placeholder="Target City (e.g. Hyderabad)"
                    value={supervisorForm.managed_city}
                    onChange={e => setSupervisorForm({ ...supervisorForm, managed_city: e.target.value })}
                    style={{ padding: 10, borderRadius: 6, border: '1px solid #d1d5db', gridColumn: 'span 2', fontSize: '0.85rem' }}
                  />
                </div>
                <button
                  type="submit"
                  style={{
                    backgroundColor: '#059669', color: 'white', border: 'none',
                    padding: '10px 20px', borderRadius: 8, cursor: 'pointer', fontWeight: 700,
                  }}
                >Create Supervisor Account</button>
                {formMsg && <p style={{ color: formMsg.startsWith('✅') ? '#059669' : '#dc2626', fontWeight: 600, margin: 0 }}>{formMsg}</p>}
              </form>
            )}

            <div style={{ color: '#6b7280', fontSize: '0.9rem', lineHeight: 1.8 }}>
              <p><strong>How it works:</strong></p>
              <ul>
                <li>City Supervisors can only see users, bookings, and verifications within their assigned city.</li>
                <li>They cannot create other admins, delete users, or access global analytics.</li>
                <li>Super Admins have full access across all regions.</li>
              </ul>
            </div>
          </div>
          </div>
        )}

        {/* ════════════════════════════════════════════════════════════ */}
        {/* PROCESSING CENTRES TAB */}
        {/* ════════════════════════════════════════════════════════════ */}
        {activeTab === 'processing-centres' && (
          <div className="cm-pc">
            {/* ── Explainer ───────────────────────────────────────────── */}
            <div className="cm-pc-note">
              <Info size={16} />
              <p>
                <strong>How it works.</strong> Centres are created by CallMedex (no self-signup).
                Create, activate, add staff, then add areas. Active centres receive bookings
                automatically by pincode, city, district or radius.
              </p>
            </div>

            {/* ── Header + Actions ──────────────────────────────── */}
            <div className="cm-pc-head">
              <div>
                <p className="cm-pc-eyebrow">Lab network</p>
                <h3 className="cm-pc-title">
                  Processing Centres <span className="cm-pc-title__count">{centres.length}</span>
                </h3>
              </div>
              <div className="cm-pc-head__actions">
                <button
                  onClick={handleDeduplicateCentres}
                  className="cm-pc-btn cm-pc-btn--ghost"
                  title="Remove duplicate processing centres if any exist"
                >
                  <Layers size={15} /> Remove Duplicates
                </button>
                <button
                  onClick={() => { setShowPcForm(!showPcForm); setPcFormMsg(''); }}
                  className="cm-pc-btn cm-pc-btn--primary"
                >
                  {showPcForm ? <><X size={15} /> Close</> : <><Plus size={15} /> New Centre</>}
                </button>
              </div>
            </div>

            {/* ── New Centre Form with State/City Dropdowns ─────────────────────────── */}
            {showPcForm && (
              <form onSubmit={handleCreateCentre} className="cm-pc-form">
                <div className="cm-pc-form__title"><Plus size={16} /> Create Processing Centre</div>

                <div className="cm-pc-form__grid cm-pc-form__grid--2">
                  <label className="cm-pc-field">
                    <span>State *</span>
                    <select
                      required
                      value={pcForm.state}
                      onChange={e => {
                        const st = e.target.value;
                        const cities = LOCATION_MAP[st] || [];
                        setPcForm({ ...pcForm, state: st, city: cities[0] || '' });
                      }}
                      className="cm-pc-input"
                    >
                      <option value="">-- Select State --</option>
                      {INDIAN_STATES.map(s => <option key={s} value={s}>{s}</option>)}
                    </select>
                  </label>

                  <label className="cm-pc-field">
                    <span>City / District *</span>
                    <select
                      required
                      value={pcForm.city}
                      onChange={e => setPcForm({ ...pcForm, city: e.target.value })}
                      className="cm-pc-input"
                    >
                      <option value="">-- Select City / District --</option>
                      {(LOCATION_MAP[pcForm.state] || []).map(c => <option key={c} value={c}>{c}</option>)}
                    </select>
                  </label>
                </div>

                <div className="cm-pc-form__grid cm-pc-form__grid--3">
                  <label className="cm-pc-field">
                    <span>Centre Code *</span>
                    <input required placeholder="Code (e.g. VSPK-02)" value={pcForm.code}
                      onChange={e => setPcForm({ ...pcForm, code: e.target.value })}
                      className="cm-pc-input" />
                  </label>

                  <label className="cm-pc-field">
                    <span>Centre Name *</span>
                    <input required placeholder="Name (e.g. Visakhapatnam Centre 02)" value={pcForm.name}
                      onChange={e => setPcForm({ ...pcForm, name: e.target.value })}
                      className="cm-pc-input" />
                  </label>

                  <label className="cm-pc-field">
                    <span>Pincode</span>
                    <input placeholder="Pincode" value={pcForm.pincode}
                      onChange={e => setPcForm({ ...pcForm, pincode: e.target.value })}
                      className="cm-pc-input" />
                  </label>
                </div>

                <div className="cm-pc-form__grid cm-pc-form__grid--21">
                  <label className="cm-pc-field">
                    <span>Full Address</span>
                    <input placeholder="Full Address" value={pcForm.address}
                      onChange={e => setPcForm({ ...pcForm, address: e.target.value })}
                      className="cm-pc-input" />
                  </label>

                  <label className="cm-pc-field">
                    <span>Daily Capacity</span>
                    <input type="number" placeholder="Capacity (e.g. 500)" value={pcForm.daily_capacity || ''}
                      onChange={e => setPcForm({ ...pcForm, daily_capacity: parseInt(e.target.value) || 0 })}
                      className="cm-pc-input" />
                  </label>
                </div>

                <label className="cm-pc-field">
                  <span>Lab Software (Connector) *</span>
                  <select required value={pcForm.lab_connector_type}
                    onChange={e => setPcForm({ ...pcForm, lab_connector_type: e.target.value })}
                    className="cm-pc-input">
                    <option value="mocdoc">MocDoc</option>
                    <option value="crelio">CrelioHealth</option>
                    <option value="cloudlims">CloudLIMS</option>
                    <option value="manual">Manual / No connector</option>
                  </select>
                </label>

                <div className="cm-pc-form__foot">
                  {pcFormMsg && (
                    <p className={pcFormMsg.startsWith('✅') ? 'cm-pc-msg cm-pc-msg--ok' : 'cm-pc-msg cm-pc-msg--err'}>{pcFormMsg}</p>
                  )}
                  <button type="submit" className="cm-pc-btn cm-pc-btn--primary">
                    <CheckCircle2 size={15} /> Create Processing Centre
                  </button>
                </div>
              </form>
            )}

            {/* ── Centres ───────────────────────────────────────── */}
            {pcLoading ? (
              <p className="cm-pc-empty">Loading centres...</p>
            ) : centres.length === 0 ? (
              <p className="cm-pc-empty">No processing centres yet. Create one to get started.</p>
            ) : (
              <div className="cm-pc-list">
                {centres.map((c: any) => {
                  const staffList = c.staff || [];
                  const areaList = c.areas || [];
                  const phleboList = c.phlebotomists || [];
                  const statusTone = c.status === 'active' ? 'active' : c.status === 'paused' ? 'paused' : 'idle';
                  return (
                    <article key={c.id} className="cm-pc-card">
                      {/* ── Centre header row ─────────────────────────── */}
                      <header className="cm-pc-card__head">
                        <div className="cm-pc-card__id">
                          <div className="cm-pc-card__badge"><Factory size={20} /></div>
                          <div>
                            <div className="cm-pc-card__code-row">
                              <strong className="cm-pc-card__code">{c.code}</strong>
                              <span className={`cm-pc-status cm-pc-status--${statusTone}`}>
                                <span className="cm-pc-status__dot" /> {c.status}
                              </span>
                            </div>
                            <div className="cm-pc-card__name">
                              {c.name} &middot; {c.city}{c.state ? `, ${c.state}` : ''}
                            </div>
                          </div>
                        </div>
                        <div className="cm-pc-card__actions">
                          <label className="cm-pc-connector">
                            <span>Lab software</span>
                            <select value={c.lab_connector_type || 'mocdoc'}
                              onChange={e => handleUpdateCentreConnector(c.id, e.target.value)}
                              className="cm-pc-input cm-pc-input--sm">
                              <option value="mocdoc">MocDoc</option>
                              <option value="crelio">CrelioHealth</option>
                              <option value="cloudlims">CloudLIMS</option>
                              <option value="manual">Manual / No connector</option>
                            </select>
                          </label>
                          {c.status === 'onboarding' && (
                            <button onClick={() => handleUpdateCentreStatus(c.id, 'active')}
                              className="cm-pc-btn cm-pc-btn--primary cm-pc-btn--sm"><Play size={14} /> Activate</button>
                          )}
                          {c.status === 'active' && (
                            <button onClick={() => handleUpdateCentreStatus(c.id, 'paused')}
                              className="cm-pc-btn cm-pc-btn--ghost cm-pc-btn--sm"><Pause size={14} /> Pause</button>
                          )}
                          {c.status === 'paused' && (
                            <button onClick={() => handleUpdateCentreStatus(c.id, 'active')}
                              className="cm-pc-btn cm-pc-btn--primary cm-pc-btn--sm"><Play size={14} /> Reactivate</button>
                          )}
                          <button onClick={() => handleDeleteCentre(c.id, c.code)}
                            className="cm-pc-btn cm-pc-btn--danger cm-pc-btn--sm"
                            aria-label={`Delete centre ${c.code}`}><Trash2 size={14} /> Delete</button>
                        </div>
                      </header>

                      <div className="cm-pc-card__sections">
                        {/* ── Staff section ─────────────────────────────── */}
                        <section className="cm-pc-sec">
                          <div className="cm-pc-sec__head">
                            <Users size={15} /> Staff <span className="cm-pc-sec__count">{staffList.length}</span>
                          </div>
                          {staffList.length > 0 ? (
                            <div className="cm-pc-chips">
                              {staffList.map((s: any) => (
                                <span key={s.id || s.user_id} className="cm-pc-chip">
                                  {s.users?.full_name || s.full_name || s.email || `${s.user_id?.slice(0, 8)}…`}
                                  {s.role && <span className="cm-pc-chip__sub">{s.role}</span>}
                                  <button
                                    type="button"
                                    onClick={() => handleOpenResetStaffPassword(c.id, c.code, c.name, s.user_id, s.users?.email || s.email || s.full_name || s.user_id, s.role || 'admin')}
                                    className="cm-pc-chip__key"
                                    aria-label="Reset staff password"
                                    title="Reset staff login password"
                                  >
                                    <KeyRound size={12} />
                                  </button>
                                  <button onClick={() => handleRemoveStaff(c.id, s.user_id)}
                                    className="cm-pc-chip__x"
                                    aria-label="Remove staff" title="Remove staff"><X size={12} /></button>
                                </span>
                              ))}
                            </div>
                          ) : (
                            <p className="cm-pc-sec__empty">No staff yet.</p>
                          )}
                          <div className="cm-pc-add" style={{ display: 'flex', gap: '8px', flexWrap: 'wrap', alignItems: 'center' }}>
                            <input
                              placeholder="Staff email"
                              value={selectedCentre === c.id ? staffEmail : ''}
                              onChange={e => { setSelectedCentre(c.id); setStaffEmail(e.target.value); setStaffMsg(''); }}
                              onFocus={() => setSelectedCentre(c.id)}
                              className="cm-pc-input cm-pc-add__grow"
                            />
                            <div style={{ position: 'relative', display: 'flex', alignItems: 'center' }}>
                              <input
                                placeholder="Password (default: CallMedex@2026)"
                                value={selectedCentre === c.id ? staffPassword : ''}
                                onChange={e => { setSelectedCentre(c.id); setStaffPassword(e.target.value); }}
                                onFocus={() => setSelectedCentre(c.id)}
                                className="cm-pc-input"
                                style={{ width: '230px', paddingRight: '72px', fontSize: '13px' }}
                              />
                              <button
                                type="button"
                                onClick={() => {
                                  setSelectedCentre(c.id);
                                  const rnd = Math.floor(1000 + Math.random() * 9000);
                                  setStaffPassword(`CallMedex@${rnd}`);
                                }}
                                title="Generate secure random password"
                                style={{
                                  position: 'absolute',
                                  right: '6px',
                                  fontSize: '11px',
                                  fontWeight: 700,
                                  background: '#e0f2fe',
                                  color: '#0284c7',
                                  border: '1px solid #bae6fd',
                                  borderRadius: '4px',
                                  padding: '2px 6px',
                                  cursor: 'pointer',
                                }}
                              >
                                ⚡ Random
                              </button>
                            </div>
                            <select
                              value={selectedCentre === c.id ? staffRole : 'technician'}
                              onChange={e => { setSelectedCentre(c.id); setStaffRole(e.target.value); }}
                              className="cm-pc-input"
                            >
                              <option value="technician">Technician</option>
                              <option value="admin">Admin</option>
                            </select>
                            <button onClick={() => { setSelectedCentre(c.id); handleAddStaff(c.id); }}
                              className="cm-pc-btn cm-pc-btn--soft"><UserPlus size={14} /> Add Staff</button>
                          </div>
                          {selectedCentre === c.id && staffMsg && (
                            <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap', marginTop: '6px' }}>
                              <p style={{ margin: 0 }} className={staffMsg.startsWith('✅') ? 'cm-pc-msg cm-pc-msg--ok' : 'cm-pc-msg cm-pc-msg--err'}>{staffMsg}</p>
                              {staffMsg.startsWith('✅') && (
                                <button
                                  type="button"
                                  onClick={() => setCredentialModal(prev => ({ ...prev, isOpen: true }))}
                                  style={{
                                    fontSize: '11px',
                                    fontWeight: 700,
                                    color: '#0284c7',
                                    background: '#e0f2fe',
                                    border: '1px solid #bae6fd',
                                    borderRadius: '4px',
                                    padding: '2px 8px',
                                    cursor: 'pointer',
                                    display: 'inline-flex',
                                    alignItems: 'center',
                                    gap: '4px',
                                  }}
                                >
                                  <Copy size={11} /> View / Copy Credentials
                                </button>
                              )}
                            </div>
                          )}
                        </section>

                        {/* ── Phlebotomists section ─────────────────────── */}
                        {/* Home-collection dispatch only offers this centre's
                            bookings to phlebos bound here — an unbound phlebo
                            never gets a request or email for it. */}
                        <section className="cm-pc-sec">
                          <div className="cm-pc-sec__head">
                            <Syringe size={15} /> Phlebotomists <span className="cm-pc-sec__count">{phleboList.length}</span>
                          </div>
                          {phleboList.length > 0 ? (
                            <div className="cm-pc-chips">
                              {phleboList.map((p: any) => (
                                <span key={p.user_id} className={p.on_duty ? 'cm-pc-chip cm-pc-chip--live' : 'cm-pc-chip'}>
                                  {p.on_duty && <span className="cm-pc-chip__dot" aria-label="On duty" />}
                                  {p.users?.full_name || p.user_id?.slice(0, 8)}
                                  {p.verification_status !== 'verified' && <span className="cm-pc-chip__warn">Unverified</span>}
                                  <button onClick={() => handleRemovePhlebo(c.id, p.user_id)}
                                    className="cm-pc-chip__x"
                                    aria-label="Unbind phlebotomist" title="Unbind phlebotomist"><X size={12} /></button>
                                </span>
                              ))}
                            </div>
                          ) : (
                            <p className="cm-pc-sec__empty">No phlebotomists bound.</p>
                          )}
                          <div className="cm-pc-add">
                            <input
                              placeholder="Phlebotomist email"
                              value={selectedCentre === c.id ? phleboEmail : ''}
                              onChange={e => { setSelectedCentre(c.id); setPhleboEmail(e.target.value); setPhleboMsg(''); }}
                              onFocus={() => setSelectedCentre(c.id)}
                              className="cm-pc-input cm-pc-add__grow"
                            />
                            <button onClick={() => { setSelectedCentre(c.id); handleAddPhlebo(c.id); }}
                              className="cm-pc-btn cm-pc-btn--soft"><Link2 size={14} /> Bind Phlebotomist</button>
                          </div>
                          {selectedCentre === c.id && phleboMsg && (
                            <p className={phleboMsg.startsWith('✅') ? 'cm-pc-msg cm-pc-msg--ok' : 'cm-pc-msg cm-pc-msg--err'}>{phleboMsg}</p>
                          )}
                        </section>

                        {/* ── Areas section ─────────────────────────────── */}
                        <section className="cm-pc-sec cm-pc-sec--wide">
                          <div className="cm-pc-sec__head">
                            <MapPin size={15} /> Service Areas <span className="cm-pc-sec__count">{areaList.length}</span>
                          </div>
                          {areaList.length > 0 ? (
                            <div className="cm-pc-chips" style={{ display: 'flex', flexWrap: 'wrap', gap: '8px' }}>
                              {areaList.map((a: any) => {
                                const isEditing = editingAreaId === a.id;
                                if (isEditing) {
                                  return (
                                    <div key={a.id} style={{ display: 'inline-flex', alignItems: 'center', gap: '6px', background: '#f8fafc', border: '1px solid #cbd5e1', padding: '4px 8px', borderRadius: '8px' }}>
                                      <input
                                        placeholder="City"
                                        value={editAreaForm.city}
                                        onChange={e => setEditAreaForm({ ...editAreaForm, city: e.target.value })}
                                        className="cm-pc-input cm-pc-input--sm"
                                        style={{ width: '130px' }}
                                      />
                                      <input
                                        placeholder="Pincode"
                                        value={editAreaForm.pincode}
                                        onChange={e => setEditAreaForm({ ...editAreaForm, pincode: e.target.value })}
                                        className="cm-pc-input cm-pc-input--sm"
                                        style={{ width: '85px' }}
                                      />
                                      <input
                                        type="number"
                                        placeholder="Radius km"
                                        value={editAreaForm.radius_km}
                                        onChange={e => setEditAreaForm({ ...editAreaForm, radius_km: e.target.value })}
                                        className="cm-pc-input cm-pc-input--sm"
                                        style={{ width: '85px' }}
                                      />
                                      <input
                                        type="number"
                                        placeholder="Priority"
                                        value={editAreaForm.priority}
                                        onChange={e => setEditAreaForm({ ...editAreaForm, priority: parseInt(e.target.value) || 100 })}
                                        className="cm-pc-input cm-pc-input--sm"
                                        style={{ width: '65px' }}
                                      />
                                      <button
                                        type="button"
                                        onClick={() => handleSaveEditArea(c.id, a.id)}
                                        className="cm-pc-btn cm-pc-btn--primary cm-pc-btn--sm"
                                        title="Save Area Changes"
                                      >
                                        <Check size={13} /> Save
                                      </button>
                                      <button
                                        type="button"
                                        onClick={() => setEditingAreaId(null)}
                                        className="cm-pc-btn cm-pc-btn--ghost cm-pc-btn--sm"
                                        title="Cancel"
                                      >
                                        <X size={13} />
                                      </button>
                                    </div>
                                  );
                                }
                                return (
                                  <span key={a.id} className="cm-pc-chip cm-pc-chip--area" style={{ display: 'inline-flex', alignItems: 'center', gap: '8px' }}>
                                    <span>
                                      {a.city ? `${a.city} ` : ''}
                                      {a.pincode ? `[${a.pincode}] ` : ''}
                                      {a.radius_km !== null && a.radius_km !== undefined ? `${a.radius_km}km` : ''}
                                      {a.priority !== 100 ? ` (p${a.priority})` : ''}
                                    </span>
                                    <button
                                      type="button"
                                      onClick={() => handleStartEditArea(a)}
                                      className="cm-pc-chip__edit"
                                      title="Edit service area"
                                      style={{ background: 'none', border: 'none', cursor: 'pointer', padding: '2px', display: 'inline-flex', alignItems: 'center', color: '#64748b' }}
                                    >
                                      <Pencil size={12} />
                                    </button>
                                    <button
                                      type="button"
                                      onClick={() => handleDeleteArea(c.id, a.id)}
                                      className="cm-pc-chip__x"
                                      title="Delete service area"
                                      style={{ background: 'none', border: 'none', cursor: 'pointer', padding: '2px', display: 'inline-flex', alignItems: 'center', color: '#ef4444' }}
                                    >
                                      <X size={12} />
                                    </button>
                                  </span>
                                );
                              })}
                            </div>
                          ) : (
                            <p className="cm-pc-sec__empty">No service areas yet.</p>
                          )}
                          <div className="cm-pc-add">
                            <select
                              value={selectedCentre === c.id ? areaForm.city : ''}
                              onChange={e => { setSelectedCentre(c.id); setAreaForm({ ...areaForm, city: e.target.value }); setAreaMsg(''); }}
                              onFocus={() => setSelectedCentre(c.id)}
                              className="cm-pc-input cm-pc-add__grow"
                              aria-label="City or district"
                            >
                              <option value="">-- City / District --</option>
                              {INDIAN_STATES.flatMap(st => LOCATION_MAP[st] || []).sort().map(city => (
                                <option key={city} value={city}>{city}</option>
                              ))}
                            </select>
                            <input placeholder="Pincode" value={selectedCentre === c.id ? areaForm.pincode : ''}
                              onChange={e => { setSelectedCentre(c.id); setAreaForm({ ...areaForm, pincode: e.target.value }); }}
                              className="cm-pc-input cm-pc-input--num" aria-label="Pincode" />
                            <input placeholder="Radius (km)" value={selectedCentre === c.id ? areaForm.radius_km : ''}
                              onChange={e => { setSelectedCentre(c.id); setAreaForm({ ...areaForm, radius_km: e.target.value }); }}
                              type="number" className="cm-pc-input cm-pc-input--num" aria-label="Radius in km" />
                            <input placeholder="Priority" value={selectedCentre === c.id ? areaForm.priority : 100}
                              onChange={e => { setSelectedCentre(c.id); setAreaForm({ ...areaForm, priority: parseInt(e.target.value) || 100 }); }}
                              type="number" className="cm-pc-input cm-pc-input--num" aria-label="Priority" />
                            <button onClick={() => { setSelectedCentre(c.id); handleAddArea(c.id); }}
                              className="cm-pc-btn cm-pc-btn--soft"><Plus size={14} /> Add Area</button>
                          </div>
                          {selectedCentre === c.id && areaMsg && (
                            <p className={areaMsg.startsWith('✅') ? 'cm-pc-msg cm-pc-msg--ok' : 'cm-pc-msg cm-pc-msg--err'}>{areaMsg}</p>
                          )}
                        </section>
                      </div>
                    </article>
                  );
                })}
              </div>
            )}
          </div>
        )}

        {/* ════════════════════════════════════════════════════════════ */}
        {/* PAYMENTS & TESTING CONTROLS TAB */}
        {/* ════════════════════════════════════════════════════════════ */}
        {activeTab === 'payments' && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 20 }}>
            {/* Status Header Banner */}
            <div className="cm-card" style={{ padding: 24, display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 16 }}>
              <div>
                <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 6 }}>
                  <CreditCard size={20} color="#0f4c5c" />
                  <h2 style={{ margin: 0, fontSize: '1.25rem', fontWeight: 800, color: '#0f172a' }}>
                    Platform Payment &amp; Testing Switchboard
                  </h2>
                </div>
                <p style={{ margin: 0, fontSize: '0.86rem', color: '#64748b' }}>
                  Control live Razorpay checkout, Pay After Visit (Cash/UPI), Testing Bypass Mode, and pricing display across all CallMedex booking flows without deploying code.
                </p>
              </div>
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
                <span style={{
                  padding: '6px 12px',
                  borderRadius: 999,
                  fontSize: '0.76rem',
                  fontWeight: 800,
                  background: paymentControls.razorpay_configured ? '#dcfce7' : '#fef3c7',
                  color: paymentControls.razorpay_configured ? '#166534' : '#92400e',
                }}>
                  {paymentControls.razorpay_configured ? 'Razorpay Keys Configured' : 'Razorpay Keys Missing on Server'}
                </span>
                <span style={{
                  padding: '6px 12px',
                  borderRadius: 999,
                  fontSize: '0.76rem',
                  fontWeight: 800,
                  background: !paymentControls.payments_enabled || paymentControls.testing_bypass_enabled ? '#e0f2fe' : '#dcfce7',
                  color: !paymentControls.payments_enabled || paymentControls.testing_bypass_enabled ? '#0369a1' : '#166534',
                }}>
                  {!paymentControls.payments_enabled
                    ? 'MODE: PAYMENTS WAIVED'
                    : paymentControls.testing_bypass_enabled
                    ? 'MODE: TESTING BYPASS ACTIVE'
                    : 'MODE: LIVE PAYMENTS ENFORCED'}
                </span>
              </div>
            </div>

            {/* Primary Switches Grid */}
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(300px, 1fr))', gap: 16 }}>
              {[
                {
                  key: 'payments_enabled' as const,
                  title: 'Master Payment Collection',
                  desc: 'When OFF, all bookings confirm & dispatch immediately without charging users (Testing / Pilot free mode).',
                  onLabel: 'Enabled',
                  offLabel: 'Waived',
                },
                {
                  key: 'testing_bypass_enabled' as const,
                  title: 'Testing Mode (Gateway Bypass)',
                  desc: 'Shows all payment options AND adds 1-click "Complete Test Booking (No Real Charge)". Turn OFF before real-money launch.',
                  onLabel: 'Testing Bypass ON',
                  offLabel: 'Strict Gateway Only',
                },
                {
                  key: 'online_razorpay_enabled' as const,
                  title: 'Online Checkout (Razorpay UPI / Cards)',
                  desc: 'Displays and allows Razorpay online checkout across Home Nursing and supported booking screens.',
                  onLabel: 'Visible & Active',
                  offLabel: 'Disabled',
                },
                {
                  key: 'cashfree_enabled' as const,
                  title: `Online Checkout (Cashfree)${paymentControls.cashfree_configured ? '' : ' — keys missing'}`,
                  desc: 'Cashfree UPI / Cards / NetBanking / Wallets. Shown to patients only when ON and server keys are set. Keep OFF during testing.',
                  onLabel: 'Visible & Active',
                  offLabel: 'Disabled',
                },
                {
                  key: 'phonepe_enabled' as const,
                  title: `Online Checkout (PhonePe)${paymentControls.phonepe_configured ? '' : ' — keys missing'}`,
                  desc: 'PhonePe Standard Checkout (redirect). Shown to patients only when ON and server keys are set. Keep OFF during testing.',
                  onLabel: 'Visible & Active',
                  offLabel: 'Disabled',
                },
                {
                  key: 'merchant_qr_enabled' as const,
                  title: 'Static Bank Merchant UPI QR (UTR Verified)',
                  desc: 'Shows "Pay via UPI QR" across all bookings even when Razorpay/Cashfree/PhonePe are OFF. Requires a valid Merchant UPI ID below.',
                  onLabel: 'Live & Visible',
                  offLabel: 'Disabled',
                },
                {
                  key: 'cash_on_visit_enabled' as const,
                  title: 'Pay After Visit (Cash / Doorstep UPI)',
                  desc: 'Allows patients to pay directly at the doorstep after home nursing, lab collection, or therapy.',
                  onLabel: 'Allowed',
                  offLabel: 'Disabled',
                },
                {
                  key: 'show_payment_options' as const,
                  title: 'Display Payment Selector UI',
                  desc: 'Controls whether payment selection cards render during patient checkout (keep ON during testing to inspect UI).',
                  onLabel: 'Shown',
                  offLabel: 'Hidden',
                },
                {
                  key: 'show_price_breakdown' as const,
                  title: 'Display ₹ Tariff & Series Breakdown',
                  desc: 'Shows unit prices, multi-day totals, and Care Plan Summary amounts across booking pages.',
                  onLabel: 'Shown',
                  offLabel: 'Hidden',
                },
              ].map((item) => {
                const isOn = Boolean(paymentControls[item.key]);
                return (
                  <div
                    key={item.key}
                    className="cm-card"
                    style={{
                      padding: 18,
                      display: 'flex',
                      flexDirection: 'column',
                      justifyContent: 'space-between',
                      gap: 12,
                      border: isOn ? '1.5px solid #cbd5e1' : '1.5px dashed #cbd5e1',
                    }}
                  >
                    <div>
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
                        <strong style={{ fontSize: '0.96rem', color: '#0f172a' }}>{item.title}</strong>
                        <span style={{
                          fontSize: '0.72rem',
                          fontWeight: 800,
                          padding: '3px 10px',
                          borderRadius: 999,
                          background: isOn ? '#dcfce7' : '#f1f5f9',
                          color: isOn ? '#166534' : '#475569',
                        }}>
                          {isOn ? item.onLabel : item.offLabel}
                        </span>
                      </div>
                      <p style={{ margin: '6px 0 0', fontSize: '0.8rem', color: '#64748b', lineHeight: 1.45 }}>
                        {item.desc}
                      </p>
                    </div>
                    <button
                      type="button"
                      disabled={paymentSaving}
                      onClick={() => updatePaymentControl({ [item.key]: !isOn }, `${item.title} ${!isOn ? 'enabled' : 'disabled'}`)}
                      style={{
                        alignSelf: 'flex-start',
                        padding: '8px 14px',
                        borderRadius: 8,
                        border: 'none',
                        background: isOn ? '#0f172a' : '#0284c7',
                        color: '#ffffff',
                        fontWeight: 700,
                        fontSize: '0.8rem',
                        cursor: paymentSaving ? 'not-allowed' : 'pointer',
                      }}
                    >
                      {isOn ? 'Disable Control' : 'Enable Control'}
                    </button>
                  </div>
                );
              })}
            </div>

            {/* Static Bank Merchant UPI QR Configuration */}
            <div className="cm-card" style={{ padding: 20, border: '1.5px solid #cbd5e1' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10, marginBottom: 8 }}>
                <div>
                  <h3 style={{ margin: 0, fontSize: '1rem', fontWeight: 800, color: '#0f172a' }}>
                    Static Bank Merchant UPI QR Settings
                  </h3>
                  <p style={{ margin: '4px 0 0', fontSize: '0.8rem', color: '#64748b' }}>
                    Stored dynamically in platform_settings. Patients scan the exact-amount UPI QR and submit a 12-digit UTR for manual bank statement verification.
                  </p>
                </div>
                <span style={{
                  padding: '4px 10px',
                  borderRadius: 999,
                  fontSize: '0.72rem',
                  fontWeight: 800,
                  background: paymentControls.merchant_qr_enabled ? '#dcfce7' : '#f1f5f9',
                  color: paymentControls.merchant_qr_enabled ? '#166534' : '#475569',
                }}>
                  {paymentControls.merchant_qr_enabled ? 'QR RAIL ON' : 'QR RAIL OFF'}
                </span>
              </div>

              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))', gap: 12, marginTop: 12 }}>
                <div>
                  <label style={{ display: 'block', fontSize: '0.78rem', fontWeight: 700, color: '#0f172a', marginBottom: 4 }}>
                    Merchant Display Name
                  </label>
                  <input
                    type="text"
                    value={merchantQrDraft.merchant_qr_merchant_name}
                    onChange={(e) => setMerchantQrDraft((p) => ({ ...p, merchant_qr_merchant_name: e.target.value }))}
                    placeholder="Legal merchant name shown in UPI app"
                    maxLength={150}
                    style={{ width: '100%', padding: '8px 10px', borderRadius: 8, border: '1px solid #cbd5e1', fontSize: '0.85rem', boxSizing: 'border-box' }}
                  />
                </div>
                <div>
                  <label style={{ display: 'block', fontSize: '0.78rem', fontWeight: 700, color: '#0f172a', marginBottom: 4 }}>
                    Merchant UPI ID (VPA) *
                  </label>
                  <input
                    type="text"
                    value={merchantQrDraft.merchant_qr_upi_id}
                    onChange={(e) => setMerchantQrDraft((p) => ({ ...p, merchant_qr_upi_id: e.target.value }))}
                    placeholder="e.g. merchant@bank"
                    maxLength={100}
                    style={{ width: '100%', padding: '8px 10px', borderRadius: 8, border: '1px solid #cbd5e1', fontSize: '0.85rem', boxSizing: 'border-box' }}
                  />
                </div>
                <div>
                  <label style={{ display: 'block', fontSize: '0.78rem', fontWeight: 700, color: '#0f172a', marginBottom: 4 }}>
                    Optional Static QR Image URL (fallback)
                  </label>
                  <div style={{ display: 'flex', gap: 6 }}>
                    <input
                      type="text"
                      value={merchantQrDraft.merchant_qr_image_url}
                      onChange={(e) => setMerchantQrDraft((p) => ({ ...p, merchant_qr_image_url: e.target.value }))}
                      placeholder="https://... or upload image"
                      maxLength={1000}
                      style={{ flex: 1, padding: '8px 10px', borderRadius: 8, border: '1px solid #cbd5e1', fontSize: '0.82rem', boxSizing: 'border-box' }}
                    />
                    <label style={{
                      padding: '8px 10px',
                      borderRadius: 8,
                      border: '1px solid #cbd5e1',
                      background: '#f8fafc',
                      fontSize: '0.78rem',
                      fontWeight: 700,
                      color: '#0f172a',
                      cursor: qrUploading ? 'wait' : 'pointer',
                      whiteSpace: 'nowrap',
                    }}>
                      {qrUploading ? 'Uploading...' : 'Upload'}
                      <input
                        type="file"
                        accept="image/jpeg,image/png,image/webp"
                        style={{ display: 'none' }}
                        disabled={qrUploading}
                        onChange={async (e) => {
                          const file = e.target.files?.[0];
                          if (!file) return;
                          const token = getToken();
                          if (!token) return;
                          setQrUploading(true);
                          setQrFormError('');
                          try {
                            const form = new FormData();
                            form.append('file', file);
                            const r = await fetch(`${apiBase}/api/admin/payment-settings/upload-qr-image`, {
                              method: 'POST',
                              headers: { Authorization: `Bearer ${token}` },
                              body: form,
                            });
                            const j = await r.json().catch(() => ({}));
                            if (!r.ok || !j?.url) {
                              setQrFormError(j?.detail || 'Could not upload QR image.');
                              toast.error(j?.detail || 'Could not upload QR image.');
                              return;
                            }
                            setMerchantQrDraft((p) => ({ ...p, merchant_qr_image_url: j.url }));
                            toast.success('Static QR image uploaded. Click Save UPI QR Settings to apply.');
                          } catch {
                            setQrFormError('Network error uploading QR image.');
                          } finally {
                            setQrUploading(false);
                          }
                        }}
                      />
                    </label>
                  </div>
                </div>
              </div>

              <div style={{ marginTop: 12 }}>
                <label style={{ display: 'block', fontSize: '0.78rem', fontWeight: 700, color: '#0f172a', marginBottom: 4 }}>
                  Patient Checkout Instructions (optional)
                </label>
                <textarea
                  rows={2}
                  value={merchantQrDraft.merchant_qr_instructions}
                  onChange={(e) => setMerchantQrDraft((p) => ({ ...p, merchant_qr_instructions: e.target.value }))}
                  placeholder="Optional guidance shown below the QR code (e.g., bank account reference instructions)."
                  maxLength={500}
                  style={{ width: '100%', padding: '8px 10px', borderRadius: 8, border: '1px solid #cbd5e1', fontSize: '0.84rem', boxSizing: 'border-box' }}
                />
              </div>

              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 12, marginTop: 12, padding: '10px 12px', background: '#f8fafc', borderRadius: 10, border: '1px solid #e2e8f0' }}>
                <div>
                  <div style={{ fontSize: '0.85rem', fontWeight: 700, color: '#0f172a' }}>
                    Allow immediate consultation / booking after UTR submission
                  </div>
                  <div style={{ fontSize: '0.75rem', color: '#64748b' }}>
                    <strong>Risk trade-off:</strong> When <strong>ON</strong>, patients get instant consultation/booking access after entering a UTR (higher fake-UTR risk; provider wallet still waits for bank verification). When <strong>OFF</strong> (strict mode), zero fake-UTR risk — all bookings, dispatches, OTP starts, and consultations stay locked until Accounts Staff verifies the UTR on the bank statement.
                  </div>
                </div>
                <button
                  type="button"
                  disabled={paymentSaving}
                  onClick={() => setMerchantQrDraft((p) => ({ ...p, merchant_qr_allow_immediate_access: !p.merchant_qr_allow_immediate_access }))}
                  style={{
                    padding: '6px 14px',
                    borderRadius: 999,
                    border: 'none',
                    fontWeight: 700,
                    fontSize: '0.76rem',
                    cursor: paymentSaving ? 'not-allowed' : 'pointer',
                    background: merchantQrDraft.merchant_qr_allow_immediate_access ? '#0f4c5c' : '#e2e8f0',
                    color: merchantQrDraft.merchant_qr_allow_immediate_access ? '#ffffff' : '#334155',
                    whiteSpace: 'nowrap',
                  }}
                >
                  {merchantQrDraft.merchant_qr_allow_immediate_access ? 'Immediate Access ON' : 'Gate Until Verified'}
                </button>
              </div>

              {qrFormError && (
                <div role="alert" style={{ marginTop: 10, padding: '8px 10px', borderRadius: 8, background: '#fef2f2', border: '1px solid #fecaca', color: '#b91c1c', fontSize: '0.8rem', fontWeight: 600 }}>
                  {qrFormError}
                </div>
              )}

              <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginTop: 12, flexWrap: 'wrap' }}>
                <button
                  type="button"
                  disabled={paymentSaving}
                  onClick={async () => {
                    setQrFormError('');
                    const token = getToken();
                    if (!token) return;
                    setPaymentSaving(true);
                    try {
                      const res = await fetch(`${apiBase}/api/admin/payment-settings`, {
                        method: 'PUT',
                        headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
                        body: JSON.stringify(merchantQrDraft),
                      });
                      const d = await res.json().catch(() => ({}));
                      if (!res.ok || !d.success) {
                        const msg = d?.detail || 'Could not save Merchant UPI QR settings.';
                        setQrFormError(msg);
                        toast.error(msg);
                        return;
                      }
                      setPaymentControls((prev) => ({
                        ...prev,
                        merchant_qr_enabled: d.merchant_qr_enabled ?? prev.merchant_qr_enabled,
                        merchant_qr_merchant_name: d.merchant_qr_merchant_name ?? prev.merchant_qr_merchant_name,
                        merchant_qr_upi_id: d.merchant_qr_upi_id ?? prev.merchant_qr_upi_id,
                        merchant_qr_image_url: d.merchant_qr_image_url ?? prev.merchant_qr_image_url,
                        merchant_qr_allow_immediate_access: d.merchant_qr_allow_immediate_access ?? prev.merchant_qr_allow_immediate_access,
                        merchant_qr_instructions: d.merchant_qr_instructions ?? prev.merchant_qr_instructions,
                      }));
                      toast.success('Merchant UPI QR settings saved.');
                    } catch {
                      setQrFormError('Network error saving Merchant UPI QR settings.');
                    } finally {
                      setPaymentSaving(false);
                    }
                  }}
                  style={{
                    padding: '9px 16px',
                    borderRadius: 8,
                    border: 'none',
                    background: '#0f4c5c',
                    color: '#ffffff',
                    fontWeight: 700,
                    fontSize: '0.82rem',
                    cursor: paymentSaving ? 'not-allowed' : 'pointer',
                  }}
                >
                  Save UPI QR Settings
                </button>
                <button
                  type="button"
                  disabled={paymentSaving}
                  onClick={async () => {
                    setQrFormError('');
                    const nextEnabled = !paymentControls.merchant_qr_enabled;
                    const token = getToken();
                    if (!token) return;
                    setPaymentSaving(true);
                    try {
                      const res = await fetch(`${apiBase}/api/admin/payment-settings`, {
                        method: 'PUT',
                        headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
                        body: JSON.stringify({
                          ...merchantQrDraft,
                          merchant_qr_enabled: nextEnabled,
                        }),
                      });
                      const d = await res.json().catch(() => ({}));
                      if (!res.ok || !d.success) {
                        const msg = d?.detail || 'Could not toggle Merchant UPI QR.';
                        setQrFormError(msg);
                        toast.error(msg);
                        return;
                      }
                      setPaymentControls((prev) => ({
                        ...prev,
                        merchant_qr_enabled: d.merchant_qr_enabled ?? nextEnabled,
                        merchant_qr_merchant_name: d.merchant_qr_merchant_name ?? prev.merchant_qr_merchant_name,
                        merchant_qr_upi_id: d.merchant_qr_upi_id ?? prev.merchant_qr_upi_id,
                        merchant_qr_image_url: d.merchant_qr_image_url ?? prev.merchant_qr_image_url,
                        merchant_qr_allow_immediate_access: d.merchant_qr_allow_immediate_access ?? prev.merchant_qr_allow_immediate_access,
                        merchant_qr_instructions: d.merchant_qr_instructions ?? prev.merchant_qr_instructions,
                      }));
                      toast.success(`Merchant UPI QR ${nextEnabled ? 'enabled' : 'disabled'}`);
                    } catch {
                      setQrFormError('Network error toggling Merchant UPI QR.');
                    } finally {
                      setPaymentSaving(false);
                    }
                  }}
                  style={{
                    padding: '9px 16px',
                    borderRadius: 8,
                    border: '1px solid #cbd5e1',
                    background: paymentControls.merchant_qr_enabled ? '#0f172a' : '#0284c7',
                    color: '#ffffff',
                    fontWeight: 700,
                    fontSize: '0.82rem',
                    cursor: paymentSaving ? 'not-allowed' : 'pointer',
                  }}
                >
                  {paymentControls.merchant_qr_enabled ? 'Disable UPI QR' : 'Save & Enable UPI QR'}
                </button>
              </div>
            </div>

            {/* Per-Service Upfront Enforcement & Platform Commission */}
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(320px, 1fr))', gap: 16 }}>
              <div className="cm-card" style={{ padding: 20 }}>
                <h3 style={{ margin: '0 0 6px', fontSize: '1rem', fontWeight: 800, color: '#0f172a' }}>
                  Upfront Online Payment Requirement by Service
                </h3>
                <p style={{ margin: '0 0 14px', fontSize: '0.8rem', color: '#64748b' }}>
                  Enforced whenever Testing Bypass Mode is turned OFF for live production.
                </p>
                <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                  {(
                    [
                      { k: 'nurse_visit', label: 'Home Nursing & Multi-Day Care' },
                      { k: 'lab_test', label: 'Lab Diagnostics & Home Collection' },
                      { k: 'consultation', label: 'Doctor & Dental Consultations' },
                      { k: 'therapy', label: 'Physiotherapy & Dietetics' },
                      { k: 'pharmacy', label: 'Pharmacy Orders' },
                    ] as const
                  ).map(({ k, label }) => {
                    const req = Boolean(paymentControls.require_upfront_payment?.[k]);
                    return (
                      <div key={k} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '8px 12px', background: '#f8fafc', borderRadius: 10, border: '1px solid #e2e8f0' }}>
                        <span style={{ fontSize: '0.85rem', fontWeight: 600, color: '#0f172a' }}>{label}</span>
                        <button
                          type="button"
                          disabled={paymentSaving}
                          onClick={() => updatePaymentControl({ require_upfront_payment: { [k]: !req } }, `${label} upfront payment`)}
                          style={{
                            padding: '5px 12px',
                            borderRadius: 999,
                            border: 'none',
                            background: req ? '#0284c7' : '#e2e8f0',
                            color: req ? '#ffffff' : '#334155',
                            fontWeight: 700,
                            fontSize: '0.75rem',
                            cursor: 'pointer',
                          }}
                        >
                          {req ? 'Upfront Required' : 'Flexible / Cash OK'}
                        </button>
                      </div>
                    );
                  })}
                </div>
              </div>

              <div className="cm-card" style={{ padding: 20, display: 'flex', flexDirection: 'column', justifyContent: 'space-between', gap: 14 }}>
                <div>
                  <h3 style={{ margin: '0 0 6px', fontSize: '1rem', fontWeight: 800, color: '#0f172a', display: 'flex', alignItems: 'center', gap: 6 }}>
                    <Wallet size={18} color="#059669" /> Platform Fee &amp; Partner Commission Split
                  </h3>
                  <p style={{ margin: '0 0 14px', fontSize: '0.8rem', color: '#64748b' }}>
                    Persists to platform settings (standard MOU split: 20% platform / 80% partner).
                  </p>
                  <div style={{ display: 'flex', gap: 10, alignItems: 'center' }}>
                    <input
                      type="number"
                      min={0}
                      max={50}
                      value={commissionDraft}
                      onChange={(e) => setCommissionDraft(e.target.value)}
                      style={{ width: 95, padding: '8px 12px', borderRadius: 8, border: '1px solid #cbd5e1', fontWeight: 700, fontSize: '0.95rem' }}
                    />
                    <span style={{ fontSize: '0.88rem', fontWeight: 700, color: '#334155' }}>
                      % Platform Fee ({Math.max(0, 100 - (parseFloat(commissionDraft) || 0))}% to Provider)
                    </span>
                  </div>
                </div>
                <button
                  type="button"
                  disabled={paymentSaving}
                  onClick={() => updatePaymentControl({ platform_fee_percent: parseFloat(commissionDraft) || 20 }, 'Platform Commission %')}
                  style={{
                    alignSelf: 'flex-start',
                    padding: '10px 18px',
                    borderRadius: 10,
                    border: 'none',
                    background: '#0f4c5c',
                    color: '#ffffff',
                    fontWeight: 700,
                    cursor: 'pointer',
                  }}
                >
                  Save Commission Split
                </button>
              </div>
            </div>
          </div>
        )}

        {/* ─── WEEKLY EXECUTIVE SUMMARY REPORT MODAL ─── */}
        {showWeeklyReportModal && weeklyReportData && (
          <div style={{
            position: "fixed", top: 0, left: 0, right: 0, bottom: 0,
            backgroundColor: "rgba(0,0,0,0.7)", zIndex: 1000,
            display: "flex", justifyContent: "center", alignItems: "center", padding: 20
          }}>
            <div style={{
              backgroundColor: "white", borderRadius: 16, padding: 30,
              width: "100%", maxWidth: 550, color: "#1e293b",
              boxShadow: "0 25px 50px -12px rgba(0, 0, 0, 0.4)", maxHeight: "90vh", overflowY: "auto"
            }}>
              <div style={{ borderBottom: "2px solid #e2e8f0", paddingBottom: 16, marginBottom: 16 }}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start" }}>
                  <div>
                    <span style={{ backgroundColor: "#dbeafe", color: "#1e40af", fontSize: "0.7rem", fontWeight: 800, padding: "2px 8px", borderRadius: 12, textTransform: "uppercase" }}>
                      📊 Executive Platform Summary Report
                    </span>
                    <h3 style={{ margin: "6px 0 2px", color: "#0f172a", fontSize: "1.3rem" }}>
                      Weekly CallMedex Health & Growth Digest
                    </h3>
                    <div style={{ fontSize: "0.8rem", color: "#64748b" }}>
                      Period: {weeklyReportData.report_period}
                    </div>
                  </div>
                  <button onClick={() => setShowWeeklyReportModal(false)} style={{ background: "none", border: "none", fontSize: "1.2rem", cursor: "pointer" }}>✕</button>
                </div>
              </div>

              {/* KPI Matrix */}
              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12, marginBottom: 20 }}>
                <div style={{ backgroundColor: "#f8fafc", padding: 14, borderRadius: 10, border: "1px solid #e2e8f0" }}>
                  <div style={{ fontSize: "0.75rem", color: "#64748b" }}>New Registrations</div>
                  <div style={{ fontSize: "1.4rem", fontWeight: 800, color: "#2563eb" }}>{weeklyReportData.kpis?.new_registrations}</div>
                </div>
                <div style={{ backgroundColor: "#f8fafc", padding: 14, borderRadius: 10, border: "1px solid #e2e8f0" }}>
                  <div style={{ fontSize: "0.75rem", color: "#64748b" }}>Active Providers Online</div>
                  <div style={{ fontSize: "1.4rem", fontWeight: 800, color: "#16a34a" }}>{weeklyReportData.kpis?.active_providers_online}</div>
                </div>
                <div style={{ backgroundColor: "#f8fafc", padding: 14, borderRadius: 10, border: "1px solid #e2e8f0" }}>
                  <div style={{ fontSize: "0.75rem", color: "#64748b" }}>Completed Dispatches</div>
                  <div style={{ fontSize: "1.4rem", fontWeight: 800, color: "#7c3aed" }}>{weeklyReportData.kpis?.completed_home_dispatches}</div>
                </div>
                <div style={{ backgroundColor: "#f8fafc", padding: 14, borderRadius: 10, border: "1px solid #e2e8f0" }}>
                  <div style={{ fontSize: "0.75rem", color: "#64748b" }}>Gross Platform Volume</div>
                  <div style={{ fontSize: "1.4rem", fontWeight: 800, color: "#059669" }}>₹{weeklyReportData.kpis?.total_platform_volume_inr?.toLocaleString()}</div>
                </div>
              </div>

              {/* Highlights */}
              <div style={{ marginBottom: 20 }}>
                <h4 style={{ margin: "0 0 10px", fontSize: "0.9rem", color: "#0f172a" }}>🌟 Platform Security & Operational Highlights</h4>
                <ul style={{ margin: 0, paddingLeft: 20, fontSize: "0.82rem", color: "#475569", lineHeight: 1.6 }}>
                  {weeklyReportData.highlights?.map((h: string, idx: number) => (
                    <li key={idx}>{h}</li>
                  ))}
                </ul>
              </div>

              <div style={{ backgroundColor: "#f0fdf4", padding: 12, borderRadius: 8, border: "1px solid #bbf7d0", fontSize: "0.8rem", color: "#166534", marginBottom: 20 }}>
                ✅ Email summary report dispatched to administrator inbox ({weeklyReportData.email_dispatched_to?.join(", ")})
              </div>

              <div style={{ display: "flex", gap: 10 }}>
                <button
                  onClick={() => setShowWeeklyReportModal(false)}
                  style={{ flex: 1, padding: "10px", borderRadius: 8, border: "1px solid #cbd5e1", background: "#f1f5f9", cursor: "pointer", fontWeight: 700 }}
                >
                  Close
                </button>
                <button
                  onClick={() => window.print()}
                  style={{ flex: 1, padding: "10px", borderRadius: 8, border: "none", background: "#4f46e5", color: "white", fontWeight: 800, cursor: "pointer" }}
                >
                  🖨️ Print Executive Report
                </button>
              </div>
            </div>
          </div>
        )}

        {/* ─── Staff Credentials Modal ─────────────────────────────── */}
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
                maxWidth: "520px",
                width: "100%",
                padding: "28px",
                boxShadow: "0 25px 50px -12px rgba(0, 0, 0, 0.25)",
                border: "1px solid #e2e8f0",
              }}
            >
              <div style={{ display: "flex", alignItems: "center", gap: "12px", marginBottom: "16px" }}>
                <div
                  style={{
                    width: 44,
                    height: 44,
                    borderRadius: "50%",
                    background: "#ecfdf5",
                    border: "1px solid #a7f3d0",
                    display: "grid",
                    placeItems: "center",
                    color: "#059669",
                  }}
                >
                  <ShieldCheck size={24} />
                </div>
                <div>
                  <h3 style={{ margin: 0, fontSize: "1.15rem", fontWeight: 800, color: "#0f172a" }}>
                    {credentialModal.isReset ? "Password Reset Successful" : "Processing Centre Access Credentials"}
                  </h3>
                  <p style={{ margin: "2px 0 0", fontSize: "0.82rem", color: "#64748b" }}>
                    Share these login credentials with the user to access the command platform.
                  </p>
                </div>
              </div>

              <div
                style={{
                  background: "#f8fafc",
                  border: "1px solid #e2e8f0",
                  borderRadius: "12px",
                  padding: "16px",
                  marginBottom: "20px",
                  display: "flex",
                  flexDirection: "column",
                  gap: "10px",
                }}
              >
                {credentialModal.centerCode && (
                  <div style={{ display: "flex", justifyContent: "space-between", fontSize: "0.82rem", paddingBottom: "8px", borderBottom: "1px solid #e2e8f0" }}>
                    <span style={{ color: "#64748b", fontWeight: 600 }}>Centre</span>
                    <span style={{ color: "#0f172a", fontWeight: 700 }}>
                      {credentialModal.centerCode} {credentialModal.centerName ? `· ${credentialModal.centerName}` : ""}
                    </span>
                  </div>
                )}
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
                      textTransform: "uppercase",
                      letterSpacing: "0.03em",
                    }}
                  >
                    {credentialModal.role}
                  </span>
                </div>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", fontSize: "0.84rem" }}>
                  <span style={{ color: "#64748b", fontWeight: 600 }}>Email</span>
                  <strong style={{ color: "#0f172a", fontFamily: "monospace", fontSize: "0.9rem" }}>{credentialModal.email}</strong>
                </div>

                {/* Password Box */}
                <div
                  style={{
                    marginTop: "6px",
                    background: "#ffffff",
                    border: "1px solid #cbd5e1",
                    padding: "10px 14px",
                    borderRadius: "10px",
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "center",
                  }}
                >
                  <div>
                    <div style={{ fontSize: "0.72rem", color: "#64748b", fontWeight: 700, textTransform: "uppercase" }}>
                      Temporary Password
                    </div>
                    <div style={{ fontSize: "1.1rem", fontWeight: 800, fontFamily: "monospace", color: "#0f172a", letterSpacing: "0.05em" }}>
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
                      padding: "6px 10px",
                      fontSize: "0.75rem",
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
                    <Copy size={13} /> Copy Password
                  </button>
                </div>

                <div style={{ fontSize: "0.76rem", color: "#64748b", marginTop: "4px" }}>
                  🌐 Login URL:{" "}
                  <strong style={{ color: "#0284c7" }}>
                    {typeof window !== "undefined" ? window.location.origin : ""}/auth/login
                  </strong>
                </div>
              </div>

              <div style={{ display: "flex", flexDirection: "column", gap: "10px" }}>
                <button
                  type="button"
                  onClick={() => {
                    const loginUrl = `${window.location.origin}/auth/login`;
                    const text = `🏥 CallMedex — Processing Centre Access Credentials
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
📍 Centre: ${credentialModal.centerCode} (${credentialModal.centerName})
👤 Role: ${credentialModal.role}
📧 Login Email: ${credentialModal.email}
🔑 Temporary Password: ${credentialModal.password}
🌐 Login URL: ${loginUrl}
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
ℹ️ Instructions: Log in at the URL above. You can change your password anytime in your dashboard under Account Settings.`;
                    navigator.clipboard.writeText(text);
                    toast.success("All credentials copied to clipboard (ready to send)!");
                  }}
                  style={{
                    width: "100%",
                    padding: "12px",
                    borderRadius: "10px",
                    border: "none",
                    background: "linear-gradient(135deg, #0284c7 0%, #0369a1 100%)",
                    color: "#ffffff",
                    fontWeight: 800,
                    fontSize: "0.88rem",
                    cursor: "pointer",
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "center",
                    gap: "8px",
                    boxShadow: "0 4px 12px rgba(2, 132, 199, 0.25)",
                  }}
                >
                  <Copy size={16} /> Copy All Credentials (Ready to Send)
                </button>
                <button
                  type="button"
                  onClick={() => setCredentialModal((prev) => ({ ...prev, isOpen: false }))}
                  style={{
                    width: "100%",
                    padding: "10px",
                    borderRadius: "8px",
                    border: "1px solid #cbd5e1",
                    background: "#f1f5f9",
                    color: "#334155",
                    fontWeight: 700,
                    fontSize: "0.85rem",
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
                maxWidth: "460px",
                width: "100%",
                padding: "24px",
                boxShadow: "0 25px 50px -12px rgba(0, 0, 0, 0.25)",
                border: "1px solid #e2e8f0",
              }}
            >
              <div style={{ display: "flex", alignItems: "center", gap: "10px", marginBottom: "14px" }}>
                <div
                  style={{
                    width: 40,
                    height: 40,
                    borderRadius: "50%",
                    background: "#e0f2fe",
                    border: "1px solid #bae6fd",
                    display: "grid",
                    placeItems: "center",
                    color: "#0284c7",
                  }}
                >
                  <KeyRound size={20} />
                </div>
                <div>
                  <h3 style={{ margin: 0, fontSize: "1.1rem", fontWeight: 800, color: "#0f172a" }}>
                    Reset Staff Password
                  </h3>
                  <p style={{ margin: "2px 0 0", fontSize: "0.8rem", color: "#64748b" }}>
                    Set a new temporary password for this staff member.
                  </p>
                </div>
              </div>

              <div style={{ background: "#f8fafc", padding: "12px", borderRadius: "10px", border: "1px solid #e2e8f0", marginBottom: "16px" }}>
                <div style={{ fontSize: "0.82rem", color: "#475569" }}>
                  User: <strong style={{ color: "#0f172a" }}>{resetModal.email}</strong>
                </div>
                <div style={{ fontSize: "0.78rem", color: "#64748b", marginTop: "2px" }}>
                  Role: <strong style={{ color: "#0369a1" }}>{resetModal.role}</strong> · Centre: {resetModal.centerCode}
                </div>
              </div>

              <div style={{ marginBottom: "20px" }}>
                <label style={{ display: "block", fontSize: "0.8rem", fontWeight: 700, color: "#334155", marginBottom: "6px" }}>
                  New Password
                </label>
                <div style={{ position: "relative", display: "flex", alignItems: "center" }}>
                  <input
                    value={resetModal.password}
                    onChange={(e) => setResetModal((prev) => ({ ...prev, password: e.target.value }))}
                    placeholder="Enter password or generate random"
                    style={{
                      width: "100%",
                      padding: "10px 80px 10px 12px",
                      borderRadius: "8px",
                      border: "1px solid #cbd5e1",
                      fontSize: "0.88rem",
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
                    padding: "10px",
                    borderRadius: "8px",
                    border: "1px solid #cbd5e1",
                    background: "#f1f5f9",
                    color: "#475569",
                    fontWeight: 700,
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
                    padding: "10px",
                    borderRadius: "8px",
                    border: "none",
                    background: "#0284c7",
                    color: "#ffffff",
                    fontWeight: 800,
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
    </DashboardShell>
  );
}

