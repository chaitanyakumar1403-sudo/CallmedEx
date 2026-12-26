'use client';

/**
 * Physiotherapy & Dietitian Booking Flow — Nurse-Parity End-to-End UX
 *
 * Physiotherapist flow (/booking/therapy?role=physiotherapist&mode=...&provider=...&service=...):
 *   1. Delivery Mode (Online Video Tele-Rehab | Home Visit | Walk-In Clinic)
 *   2. Who is this for? (Self or saved Family Member — auto-fills home address/coords)
 *   3. Procedure / Rehab Service Picker (live /api/physio/services or provider scope + multi-session package)
 *   4. Provider Selection (named verified physiotherapist OR auto-assign nearest for Home Visit)
 *   5. IST Date & Slot Picker (14-day /api/physio/coverage radar, urgent NOW home visit, radius enforcement)
 *   6. Notes, Payment & Confirmation (pending_payment hold retry/cancel, series list, video/tracking/guardian link)
 *
 * Dietitian flow (/booking/therapy?role=dietitian): preserved cleanly for Online & Walk-In Clinic.
 * Zero fake data, zero invented prices, zero UTC date bugs.
 */

import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useRouter, useSearchParams } from 'next/navigation';
import Link from 'next/link';
import { toast } from 'sonner';
import {
  Activity,
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  Building2,
  Calendar,
  CheckCircle2,
  Clock,
  Copy,
  Home,
  MapPin,
  RefreshCw,
  Repeat,
  Share2,
  ShieldCheck,
  Star,
  User,
  Users,
  Video,
  Zap,
} from 'lucide-react';
import LocationPicker from '@/components/LocationPicker';
import StateDistrictPicker from '@/components/StateDistrictPicker';
import {
  PaymentModeSelector,
  defaultLiveMethod,
  type SelectedPaymentMethod,
  settleBookingPayment,
  usePaymentConfig,
} from '@/components/PaymentModeSelector';
import {
  APIError,
  discoveryAPI,
  dispatchAPI,
  physioAPI,
  providerScopeAPI,
  type PhysioBookingCreateResponse,
  type PhysioCoverageResponse,
  type PhysioCoverageSlot,
  type PhysioMode,
  type PhysioProviderPreview,
  type PhysioRepeatFrequency,
  type PhysioServiceItem,
  type ProviderScopeItem,
  type ScopedProviderSearchResult,
} from '@/lib/api';

const API_BASE = process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8000';
const getToken = (): string | null =>
  typeof window !== 'undefined' ? localStorage.getItem('token') : null;

interface FamilyMember {
  id: string;
  full_name: string;
  relationship?: string;
  is_self?: boolean;
  address?: string;
  city?: string;
  district?: string;
  state?: string;
  pincode?: string;
  lat?: number | null;
  lng?: number | null;
}

interface PhysioCenterOrg {
  id: string;
  name: string;
  address: string;
  city: string;
  district: string;
  state: string;
  min_price: number | null;
}

interface DietitianSlot {
  time: string;
  end_time?: string;
  display: string;
  is_available: boolean;
  location?: string;
  location_address?: string;
}

interface UnpaidHold {
  bookingId: string;
  totalAmount: number;
  holdExpiresAt: string | null;
  description: string;
  error: string;
}

const SESSION_COUNTS = [1, 5, 7, 10, 14] as const;

const REPEAT_FREQUENCIES: Array<{ value: PhysioRepeatFrequency; label: string }> = [
  { value: 'daily', label: 'Daily' },
  { value: 'alternate_days', label: 'Alternate days' },
  { value: 'weekdays', label: 'Weekdays (Mon–Fri)' },
  { value: 'twice_weekly', label: 'Twice weekly' },
  { value: 'weekly', label: 'Weekly' },
];

const MODE_OPTIONS: Array<{
  value: PhysioMode;
  label: string;
  blurb: string;
}> = [
  { value: 'online', label: 'Online Video Tele-Rehab', blurb: 'Live HD video session — no travel' },
  { value: 'home_visit', label: 'Home Visit', blurb: 'Verified therapist visits your doorstep' },
  { value: 'in_person', label: 'Walk-In Clinic', blurb: 'Visit a physiotherapy clinic or centre' },
];

function getISTDateString(offsetDays = 0): string {
  const istMs = Date.now() + 5.5 * 3600000 + offsetDays * 86400000;
  return new Date(istMs).toISOString().slice(0, 10);
}

function formatDateLabel(dateStr: string): string {
  const today = getISTDateString(0);
  const tomorrow = getISTDateString(1);
  if (dateStr === today) return 'Today';
  if (dateStr === tomorrow) return 'Tomorrow';
  const d = new Date(`${dateStr}T00:00:00+05:30`);
  if (Number.isNaN(d.getTime())) return dateStr;
  return d.toLocaleDateString('en-IN', { weekday: 'short', day: 'numeric', month: 'short' });
}

function parseModeParam(raw: string | null): PhysioMode {
  const norm = (raw || '').trim().toLowerCase();
  if (norm === 'home' || norm === 'home_visit' || norm === 'home-visit') return 'home_visit';
  if (norm === 'clinic' || norm === 'walkin' || norm === 'walk-in' || norm === 'in_person' || norm === 'in-person') {
    return 'in_person';
  }
  return 'online';
}

function modalityMatchesMode(modality: string | undefined, mode: PhysioMode): boolean {
  const m = (modality || 'hybrid').trim().toLowerCase();
  if (m === 'hybrid' || m === 'both' || m === 'all') return true;
  if (mode === 'home_visit') return m === 'home' || m === 'home_visit';
  if (mode === 'in_person') return m === 'clinic' || m === 'in_person';
  return m === 'online' || m === 'video' || m === 'teleconsultation';
}

function initialsOf(name: string): string {
  return (
    name
      .split(/\s+/)
      .filter(Boolean)
      .map((part) => part[0])
      .join('')
      .slice(0, 2)
      .toUpperCase() || 'PT'
  );
}

function resolveServicePriceForProvider(
  service: PhysioServiceItem,
  provider: ScopedProviderSearchResult | null,
  autoAssign: boolean,
  mode: PhysioMode
): number | null {
  if (autoAssign || !provider) {
    return service.price > 0 ? service.price : null;
  }
  const scope = Array.isArray(provider.scope_of_services) ? provider.scope_of_services : [];
  if (scope.length > 0) {
    const match = scope.find(
      (s: ProviderScopeItem) =>
        s.is_active !== false &&
        s.enabled !== false &&
        (String(s.id || '').toLowerCase() === service.id.toLowerCase() ||
          String(s.service_name || '').toLowerCase() === service.service_name.toLowerCase())
    );
    if (match) {
      const candidate = match.custom_price ?? match.price ?? match.benchmark_price;
      if (typeof candidate === 'number' && candidate > 0) return candidate;
    }
    return null;
  }
  if (mode === 'home_visit') {
    return provider.home_visit_fee != null && provider.home_visit_fee > 0
      ? provider.home_visit_fee
      : service.price > 0
      ? service.price
      : null;
  }
  return provider.consultation_fee != null && provider.consultation_fee > 0
    ? provider.consultation_fee
    : service.price > 0
    ? service.price
    : null;
}

function ModeIcon({ mode }: { mode: PhysioMode }) {
  if (mode === 'home_visit') return <Home size={18} />;
  if (mode === 'in_person') return <Building2 size={18} />;
  return <Video size={18} />;
}

function TherapyBookingInner() {
  const router = useRouter();
  const searchParams = useSearchParams();

  const initialRole = searchParams.get('role') === 'dietitian' ? 'dietitian' : 'physiotherapist';
  const initialMode = parseModeParam(searchParams.get('mode'));
  const initialProviderId = searchParams.get('provider') || searchParams.get('doctor') || '';
  const initialServiceId = searchParams.get('service') || '';

  const [role, setRole] = useState<'physiotherapist' | 'dietitian'>(initialRole);
  const [step, setStep] = useState<number>(1);
  const [mode, setMode] = useState<PhysioMode>(
    initialRole === 'dietitian' && initialMode === 'home_visit' ? 'online' : initialMode
  );

  // Patient / family member
  const [familyMembers, setFamilyMembers] = useState<FamilyMember[]>([]);
  const [familyLoading, setFamilyLoading] = useState(false);
  const [selectedMemberId, setSelectedMemberId] = useState<string>('');

  // Location (home visit & walk-in filtering)
  const [loc, setLoc] = useState({ state: '', district: '', detected: false });
  const [address, setAddress] = useState('');
  const [coords, setCoords] = useState<{ lat: number; lng: number } | null>(null);
  const [city, setCity] = useState('');

  // Catalog & package
  const [catalog, setCatalog] = useState<PhysioServiceItem[]>([]);
  const [catalogLoading, setCatalogLoading] = useState(false);
  const [catalogError, setCatalogError] = useState('');
  const [selectedServiceId, setSelectedServiceId] = useState<string>(initialServiceId);
  const [repeatSessions, setRepeatSessions] = useState<number>(1);
  const [repeatFrequency, setRepeatFrequency] = useState<PhysioRepeatFrequency>('daily');

  // Providers (physio & dietitian)
  const [autoAssign, setAutoAssign] = useState<boolean>(
    initialMode === 'home_visit' && !initialProviderId
  );
  const [providers, setProviders] = useState<ScopedProviderSearchResult[]>([]);
  const [physioCenters, setPhysioCenters] = useState<PhysioCenterOrg[]>([]);
  const [loadingProviders, setLoadingProviders] = useState(false);
  const [providersError, setProvidersError] = useState('');
  const [selectedProvider, setSelectedProvider] = useState<ScopedProviderSearchResult | null>(null);

  // Date & coverage / slots (IST)
  const istToday = useMemo(() => getISTDateString(0), []);
  const [date, setDate] = useState<string>(istToday);
  const [coverage, setCoverage] = useState<PhysioCoverageResponse | null>(null);
  const [coverageLoading, setCoverageLoading] = useState(false);
  const [coverageError, setCoverageError] = useState('');
  const [selectedSlot, setSelectedSlot] = useState<PhysioCoverageSlot | null>(null);
  const [urgentNow, setUrgentNow] = useState<boolean>(false);

  // Dietitian slots
  const [dietSlots, setDietSlots] = useState<DietitianSlot[]>([]);
  const [dietSlotsLoading, setDietSlotsLoading] = useState(false);
  const [dietSlotsError, setDietSlotsError] = useState('');
  const [selectedDietSlot, setSelectedDietSlot] = useState<DietitianSlot | null>(null);

  // Notes, safety preferences, payment, submission & confirmation
  const [notes, setNotes] = useState('');
  const [genderPreference, setGenderPreference] = useState<'any' | 'female' | 'male'>('any');
  const [consentAccepted, setConsentAccepted] = useState(false);
  const payConfig = usePaymentConfig();
  const [paymentMethod, setPaymentMethod] = useState<SelectedPaymentMethod>('razorpay');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');
  const [unpaidHold, setUnpaidHold] = useState<UnpaidHold | null>(null);
  const [bookingResult, setBookingResult] = useState<PhysioBookingCreateResponse | null>(null);
  const [dietResult, setDietResult] = useState<{
    bookingId: string;
    providerName: string;
    date: string;
    slotDisplay: string;
    mode: PhysioMode;
    location: string;
    locationAddress: string;
    paymentStatus?: string;
    utrNumber?: string;
    allowImmediateAccess?: boolean;
  } | null>(null);
  const [guardianLink, setGuardianLink] = useState<string>('');
  const [guardianLoading, setGuardianLoading] = useState(false);

  const errorRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (error) errorRef.current?.scrollIntoView({ behavior: 'smooth', block: 'center' });
  }, [error]);

  useEffect(() => {
    if (payConfig.payments_enabled && !payConfig.testing_bypass_enabled) {
      setPaymentMethod(defaultLiveMethod(payConfig));
    } else if (payConfig.testing_bypass_enabled && !payConfig.razorpay_configured) {
      setPaymentMethod('test_bypass');
    }
  }, [payConfig]);

  // Load family members once when authenticated
  useEffect(() => {
    const token = getToken();
    if (!token) return;
    setFamilyLoading(true);
    fetch(`${API_BASE}/api/family-members`, {
      headers: { Authorization: `Bearer ${token}` },
    })
      .then((r) => (r.ok ? r.json() : null))
      .then((data: { members?: FamilyMember[] } | null) => {
        const list = Array.isArray(data?.members) ? data.members : [];
        setFamilyMembers(list);
        if (list.length > 0) {
          const selfRow = list.find((m) => m.is_self) || list[0];
          setSelectedMemberId(selfRow.id);
        }
      })
      .catch(() => setFamilyMembers([]))
      .finally(() => setFamilyLoading(false));
  }, []);

  // Load canonical physiotherapy services catalog
  const loadCatalog = useCallback(async () => {
    setCatalogLoading(true);
    setCatalogError('');
    try {
      const res = await physioAPI.getServices();
      if (res.success && Array.isArray(res.services)) {
        setCatalog(res.services);
      } else {
        setCatalogError('Could not load physiotherapy service catalog.');
      }
    } catch (err) {
      setCatalogError(err instanceof Error ? err.message : 'Network error loading physiotherapy services.');
    } finally {
      setCatalogLoading(false);
    }
  }, []);

  useEffect(() => {
    if (role === 'physiotherapist') {
      loadCatalog();
    }
  }, [role, loadCatalog]);

  // Load verified providers (+ physiotherapy_center branches for walk-in)
  const loadProviders = useCallback(async () => {
    setLoadingProviders(true);
    setProvidersError('');
    try {
      const modality = mode === 'home_visit' ? 'home' : mode === 'in_person' ? 'clinic' : 'online';
      const [provRes, centerRes] = await Promise.all([
        providerScopeAPI.search({
          role,
          modality,
          district: mode !== 'online' && loc.district ? loc.district : undefined,
        }),
        role === 'physiotherapist' && mode === 'in_person'
          ? discoveryAPI
              .searchProviders({
                type: 'physiotherapy_center',
                city: loc.district || undefined,
              })
              .catch(() => ({ providers: [] as Array<Record<string, unknown>> }))
          : Promise.resolve({ providers: [] as Array<Record<string, unknown>> }),
      ]);
      const list = provRes.data?.providers || [];
      setProviders(list);

      const centers: PhysioCenterOrg[] = ((centerRes.providers || []) as Array<Record<string, unknown>>).map(
        (c) => ({
          id: String(c.provider_user_id || c.id || ''),
          name: String(c.display_name || c.name || 'Physiotherapy Centre'),
          address: String(c.address || ''),
          city: String(c.city || ''),
          district: String(c.district || ''),
          state: String(c.state || ''),
          min_price: typeof c.min_price === 'number' && c.min_price > 0 ? c.min_price : null,
        })
      );
      setPhysioCenters(centers);

      if (initialProviderId) {
        const matched = list.find(
          (p) => p.user_id === initialProviderId || p.id === initialProviderId
        );
        if (matched) {
          setSelectedProvider(matched);
          setAutoAssign(false);
        } else {
          setSelectedProvider((prev) =>
            prev && list.some((p) => p.user_id === prev.user_id) ? prev : null
          );
        }
      } else {
        setSelectedProvider((prev) =>
          prev && list.some((p) => p.user_id === prev.user_id) ? prev : null
        );
      }
    } catch (err) {
      setProvidersError(err instanceof Error ? err.message : 'Could not load verified specialists.');
      setProviders([]);
      setPhysioCenters([]);
    } finally {
      setLoadingProviders(false);
    }
  }, [role, mode, loc.district, initialProviderId]);

  useEffect(() => {
    loadProviders();
  }, [loadProviders]);

  // Auto-fill location when selecting a family member with saved address/coords
  const handleSelectFamilyMember = (memberId: string) => {
    setSelectedMemberId(memberId);
    const member = familyMembers.find((m) => m.id === memberId);
    if (!member) return;
    if (member.address) setAddress(member.address);
    if (member.city) setCity(member.city);
    if (member.district || member.state) {
      setLoc({
        state: member.state || loc.state,
        district: member.district || member.city || loc.district,
        detected: false,
      });
    }
    if (typeof member.lat === 'number' && typeof member.lng === 'number') {
      setCoords({ lat: member.lat, lng: member.lng });
    }
  };

  // Mode-filtered physiotherapy services (respecting named provider's active scope if set)
  const availableServices = useMemo(() => {
    const byMode = catalog.filter((svc) => modalityMatchesMode(svc.modality, mode));
    if (!autoAssign && selectedProvider && selectedProvider.scope_of_services?.length > 0) {
      const activeIds = new Set(
        selectedProvider.scope_of_services
          .filter((s) => s.is_active !== false && s.enabled !== false)
          .map((s) => String(s.id || '').toLowerCase())
      );
      const scoped = byMode.filter((svc) => activeIds.has(svc.id.toLowerCase()));
      if (scoped.length > 0) return scoped;
    }
    return byMode;
  }, [catalog, mode, autoAssign, selectedProvider]);

  const selectedService = useMemo(
    () => availableServices.find((s) => s.id === selectedServiceId) || null,
    [availableServices, selectedServiceId]
  );

  // Keep selectedServiceId valid when switching modes
  useEffect(() => {
    if (role !== 'physiotherapist') return;
    if (selectedServiceId && !availableServices.some((s) => s.id === selectedServiceId)) {
      setSelectedServiceId('');
    } else if (!selectedServiceId && initialServiceId && availableServices.some((s) => s.id === initialServiceId)) {
      setSelectedServiceId(initialServiceId);
    }
  }, [role, availableServices, selectedServiceId, initialServiceId]);

  // Reset repeatSessions if selected service does not support repeat
  useEffect(() => {
    if (selectedService && !selectedService.supports_repeat && repeatSessions > 1) {
      setRepeatSessions(1);
    }
  }, [selectedService, repeatSessions]);

  const unitPrice = useMemo(() => {
    if (role === 'dietitian') {
      if (!selectedProvider) return null;
      const fee = mode === 'home_visit' ? selectedProvider.home_visit_fee : selectedProvider.consultation_fee;
      return fee != null && fee > 0 ? fee : null;
    }
    if (!selectedService) return null;
    return resolveServicePriceForProvider(selectedService, selectedProvider, autoAssign, mode);
  }, [role, selectedService, selectedProvider, autoAssign, mode]);

  const totalAmount = useMemo(() => {
    if (unitPrice == null || unitPrice <= 0) return 0;
    const count = role === 'physiotherapist' ? repeatSessions : 1;
    return Math.round(unitPrice * count * 100) / 100;
  }, [unitPrice, role, repeatSessions]);

  // Fetch /api/physio/coverage (14-day IST availability & slots)
  const fetchPhysioCoverage = useCallback(async () => {
    if (role !== 'physiotherapist') return;
    if (mode !== 'home_visit' && !selectedProvider) {
      setCoverage(null);
      return;
    }
    setCoverageLoading(true);
    setCoverageError('');
    setSelectedSlot(null);
    setUrgentNow(false);
    try {
      const res = await physioAPI.getCoverage({
        mode,
        target_date: date,
        provider_id: autoAssign && mode === 'home_visit' ? undefined : selectedProvider?.user_id,
        service_id: selectedService?.id,
        lat: mode === 'home_visit' ? coords?.lat : undefined,
        lng: mode === 'home_visit' ? coords?.lng : undefined,
        city: mode !== 'online' ? city || loc.district || undefined : undefined,
        district: mode !== 'online' ? loc.district || undefined : undefined,
      });
      setCoverage(res);
    } catch (err) {
      setCoverageError(
        err instanceof Error ? err.message : 'Unable to check slot availability right now.'
      );
      setCoverage(null);
    } finally {
      setCoverageLoading(false);
    }
  }, [role, mode, date, autoAssign, selectedProvider, selectedService?.id, coords?.lat, coords?.lng, city, loc.district]);

  useEffect(() => {
    if (role !== 'physiotherapist') return;
    if (step === 5 || (mode !== 'home_visit' && selectedProvider)) {
      fetchPhysioCoverage();
    }
  }, [role, step, mode, selectedProvider, fetchPhysioCoverage]);

  // Fetch Dietitian slots when applicable
  const fetchDietitianSlots = useCallback(async () => {
    if (role !== 'dietitian' || !selectedProvider || !date) {
      setDietSlots([]);
      return;
    }
    setDietSlotsLoading(true);
    setDietSlotsError('');
    setSelectedDietSlot(null);
    try {
      const res = await fetch(
        `${API_BASE}/api/providers/slots?provider_id=${encodeURIComponent(selectedProvider.user_id)}&target_date=${encodeURIComponent(date)}&mode=${encodeURIComponent(mode)}`,
        { headers: getToken() ? { Authorization: `Bearer ${getToken()}` } : {} }
      );
      const data = await res.json();
      if (!res.ok || !data?.success) {
        setDietSlotsError(data?.detail || 'Could not load dietitian slots.');
        setDietSlots([]);
        return;
      }
      setDietSlots(Array.isArray(data.slots) ? data.slots : []);
    } catch {
      setDietSlotsError('Network error loading dietitian slots.');
      setDietSlots([]);
    } finally {
      setDietSlotsLoading(false);
    }
  }, [role, selectedProvider, date, mode]);

  useEffect(() => {
    fetchDietitianSlots();
  }, [fetchDietitianSlots]);

  // Live online home coverage check for "Book Right Now (Urgent Home Visit)"
  const liveHomeCoverageReady = useMemo(() => {
    if (mode !== 'home_visit' || date !== istToday || !coverage?.serviceable) return false;
    return (coverage.providers || []).some((p: PhysioProviderPreview) => p.is_online);
  }, [mode, date, istToday, coverage]);

  const outOfRange = Boolean(
    role === 'physiotherapist' &&
      mode === 'home_visit' &&
      coords &&
      coverage &&
      !coverage.serviceable
  );

  const selectedMember = useMemo(
    () => familyMembers.find((m) => m.id === selectedMemberId) || null,
    [familyMembers, selectedMemberId]
  );

  const matchedCoverageProvider = useMemo((): PhysioProviderPreview | null => {
    if (!selectedProvider || !coverage?.providers) return null;
    return coverage.providers.find((p) => p.user_id === selectedProvider.user_id) || null;
  }, [selectedProvider, coverage]);

  const canProceedPayment = useMemo(() => {
    if (role !== 'physiotherapist') return false;
    if (!selectedService || unitPrice == null || unitPrice <= 0) return false;
    if (mode !== 'home_visit' && !selectedProvider) return false;
    if (mode === 'home_visit' && !autoAssign && !selectedProvider) return false;
    if (mode === 'home_visit' && (!address.trim() || !coords)) return false;
    if (!coverage?.serviceable) return false;
    if (!consentAccepted) return false;
    if (urgentNow && liveHomeCoverageReady && repeatSessions === 1) return true;
    return Boolean(selectedSlot && selectedSlot.is_available);
  }, [role, selectedService, unitPrice, mode, selectedProvider, autoAssign, address, coords, coverage, consentAccepted, urgentNow, liveHomeCoverageReady, repeatSessions, selectedSlot]);

  // ─── Payment Settlement / Retry / Cancel Unpaid Hold ─────────────────────
  const runPaymentSettlement = async (
    bookingId: string,
    amount: number,
    desc: string,
    holdExpiresAt: string | null,
    createdResponse: PhysioBookingCreateResponse
  ) => {
    const token = getToken() || '';
    if (!token) {
      router.push(`/auth/login?redirect=${encodeURIComponent('/booking/therapy?role=physiotherapist')}`);
      return;
    }
    const payRes = await settleBookingPayment({
      bookingId,
      amount,
      description: desc,
      method: paymentMethod,
      payConfig,
      token,
    });
    if (!payRes.ok) {
      setUnpaidHold({
        bookingId,
        totalAmount: amount,
        holdExpiresAt,
        description: desc,
        error: payRes.error || 'Payment was cancelled or failed before confirmation.',
      });
      setError(
        payRes.error ||
          'Payment was not completed. Your slot is held temporarily — retry payment or cancel the hold below.'
      );
      return;
    }
    if (payRes.redirected) return;
    setUnpaidHold(null);
    setError('');
    setBookingResult({
      ...createdResponse,
      status: payRes.bookingStatus || 'confirmed',
      payment_status:
        payRes.paymentStatus === 'qr_submitted_unverified'
          ? 'qr_submitted_unverified'
          : paymentMethod === 'test_bypass' || !payConfig.payments_enabled
          ? 'test_bypass'
          : 'paid',
      requires_payment: false,
    });
    if (createdResponse.dispatch_id) {
      localStorage.setItem('activeDispatchId', createdResponse.dispatch_id);
    }
    localStorage.setItem('activeBookingId', bookingId);
    setStep(6);
  };

  const handleBookPhysio = async () => {
    if (!canProceedPayment || !selectedService || unitPrice == null) return;
    const token = getToken();
    if (!token) {
      router.push(`/auth/login?redirect=${encodeURIComponent(`/booking/therapy?role=physiotherapist&mode=${mode}`)}`);
      return;
    }

    setSubmitting(true);
    setError('');
    setUnpaidHold(null);

    try {
      const created = await physioAPI.createBooking({
        provider_id: autoAssign && mode === 'home_visit' ? null : selectedProvider?.user_id || null,
        mode,
        service_ids: [selectedService.id],
        booking_date: date,
        slot_time: urgentNow && liveHomeCoverageReady && repeatSessions === 1 ? 'NOW' : selectedSlot!.time,
        repeat_sessions: repeatSessions,
        repeat_frequency: repeatFrequency,
        family_member_id: selectedMemberId || null,
        patient_lat: mode === 'home_visit' ? coords?.lat ?? null : null,
        patient_lng: mode === 'home_visit' ? coords?.lng ?? null : null,
        patient_address: mode === 'home_visit' ? address.trim() : '',
        city: mode !== 'online' ? city || loc.district : '',
        district: mode !== 'online' ? loc.district : '',
        urgency: urgentNow ? 'urgent' : 'scheduled',
        payment_method:
          !payConfig.payments_enabled || paymentMethod === 'test_bypass'
            ? 'test_bypass'
            : paymentMethod === 'cash'
            ? 'cash_on_visit'
            : paymentMethod === 'merchant_upi_qr'
            ? 'merchant_upi_qr'
            : 'online',
        notes: [
          notes.trim(),
          genderPreference !== 'any' ? `[Preferred Therapist Gender: ${genderPreference}]` : '',
          '[Informed Consent & Red-Flag Screening acknowledged by patient]',
        ]
          .filter(Boolean)
          .join(' '),
        total_price: totalAmount,
      });

      if (!created.success) {
        setError(created.message || 'Could not create physiotherapy booking.');
        return;
      }

      if (created.requires_payment && created.total_amount > 0 && paymentMethod !== 'cash' && payConfig.payments_enabled) {
        const desc = `CallMedex Physiotherapy: ${selectedService.service_name} (${created.sessions_count || repeatSessions} session${(created.sessions_count || repeatSessions) > 1 ? 's' : ''})`;
        await runPaymentSettlement(
          created.booking_id,
          created.total_amount,
          desc,
          created.hold_expires_at || null,
          created
        );
        return;
      }

      if (created.dispatch_id) localStorage.setItem('activeDispatchId', created.dispatch_id);
      if (created.booking_id) localStorage.setItem('activeBookingId', created.booking_id);
      setBookingResult(created);
      setStep(6);
    } catch (err) {
      if (err instanceof APIError && err.status === 409) {
        setError(`${err.message} Refreshing latest slots and tariffs…`);
        await Promise.all([loadCatalog(), fetchPhysioCoverage()]);
      } else {
        setError(err instanceof Error ? err.message : 'Network error — booking was not placed.');
      }
    } finally {
      setSubmitting(false);
    }
  };

  const handleRetryHoldPayment = async () => {
    if (!unpaidHold) return;
    setSubmitting(true);
    setError('');
    try {
      const token = getToken() || '';
      const payRes = await settleBookingPayment({
        bookingId: unpaidHold.bookingId,
        amount: unpaidHold.totalAmount,
        description: unpaidHold.description,
        method: paymentMethod,
        payConfig,
        token,
      });
      if (!payRes.ok) {
        setUnpaidHold({ ...unpaidHold, error: payRes.error || 'Payment failed again.' });
        setError(payRes.error || 'Payment was not completed.');
        return;
      }
      if (payRes.redirected) return;
      const tracking = await physioAPI.getTracking(unpaidHold.bookingId).catch(() => null);
      setBookingResult({
        success: true,
        booking_id: unpaidHold.bookingId,
        booking_ids: tracking?.series_sessions?.map((s) => s.id) || [unpaidHold.bookingId],
        series_id: tracking?.booking?.series_id || null,
        sessions_count: tracking?.series_sessions?.length || repeatSessions,
        mode,
        status: payRes.bookingStatus || tracking?.booking?.status || 'confirmed',
        payment_status:
          payRes.paymentStatus === 'qr_submitted_unverified'
            ? 'qr_submitted_unverified'
            : paymentMethod === 'test_bypass' || !payConfig.payments_enabled
            ? 'test_bypass'
            : 'paid',
        requires_payment: false,
        unit_price: unitPrice || unpaidHold.totalAmount,
        total_amount: unpaidHold.totalAmount,
        dispatch_id: tracking?.dispatch?.id || null,
        message: 'Payment completed and physiotherapy booking confirmed.',
      });
      if (tracking?.dispatch?.id) localStorage.setItem('activeDispatchId', tracking.dispatch.id);
      setUnpaidHold(null);
      setStep(6);
    } finally {
      setSubmitting(false);
    }
  };

  const handleCancelUnpaidHold = async () => {
    if (!unpaidHold) return;
    setSubmitting(true);
    try {
      await physioAPI.cancelBooking(unpaidHold.bookingId, {
        cancel_series: true,
        reason: 'Cancelled unpaid hold after payment failure',
      });
      setUnpaidHold(null);
      setError('');
      toast.success('Unpaid slot hold cancelled. You were not charged.');
      await fetchPhysioCoverage();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not cancel unpaid hold.');
    } finally {
      setSubmitting(false);
    }
  };

  const handleGenerateGuardianLink = async () => {
    if (!bookingResult?.booking_id) return;
    setGuardianLoading(true);
    try {
      const res = await dispatchAPI.shareGuardianLink(bookingResult.booking_id);
      const url = `${window.location.origin}${res.share_url}`;
      setGuardianLink(url);
      if (navigator.clipboard) {
        await navigator.clipboard.writeText(url).catch(() => {});
      }
      toast.success('Guardian tracking link generated and copied.');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Could not generate guardian tracking link.');
    } finally {
      setGuardianLoading(false);
    }
  };

  const handleBookDietitian = async () => {
    if (!selectedProvider || !selectedDietSlot || unitPrice == null || unitPrice <= 0) return;
    const token = getToken();
    if (!token) {
      router.push(`/auth/login?redirect=${encodeURIComponent('/booking/therapy?role=dietitian')}`);
      return;
    }
    setSubmitting(true);
    setError('');
    try {
      const body: Record<string, string | number> = {
        provider_id: selectedProvider.user_id,
        provider_type: 'dietitian',
        service_type: 'consultation',
        slot_id: `${selectedProvider.user_id}|${date}|${selectedDietSlot.time}`,
        consultation_mode: mode === 'in_person' ? 'in_person' : 'online',
        notes: notes.trim(),
        total_price: unitPrice,
        preferred_date: date,
        payment_method:
          !payConfig.payments_enabled || paymentMethod === 'test_bypass'
            ? 'test_bypass'
            : paymentMethod === 'cash'
            ? 'cash_on_visit'
            : paymentMethod === 'merchant_upi_qr'
            ? 'merchant_upi_qr'
            : 'online',
      };
      const res = await fetch(`${API_BASE}/api/bookings`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
        body: JSON.stringify(body),
      });
      const data = await res.json();
      if (!res.ok || !data?.success) {
        setError(data?.detail || data?.message || 'Could not complete dietitian booking.');
        return;
      }
      const bookingId = String(data.data?.id || data.data?.booking?.id || '');
      let qrMeta: { paymentStatus?: string; utrNumber?: string; allowImmediateAccess?: boolean } = {};
      if (bookingId && paymentMethod !== 'cash' && payConfig.payments_enabled) {
        const payRes = await settleBookingPayment({
          bookingId,
          amount: unitPrice,
          description: `CallMedex Dietitian Consultation — ${selectedProvider.full_name}`,
          method: paymentMethod,
          payConfig,
          token,
        });
        if (!payRes.ok) {
          setError(payRes.error || 'Payment failed. Your booking is pending payment in My Bookings.');
          return;
        }
        if (payRes.redirected) return;
        qrMeta = {
          paymentStatus: payRes.paymentStatus,
          utrNumber: payRes.utrNumber,
          allowImmediateAccess: payRes.allowImmediateAccess,
        };
      }
      setDietResult({
        bookingId,
        providerName: selectedProvider.full_name,
        date,
        slotDisplay: selectedDietSlot.display,
        mode,
        location: selectedDietSlot.location || selectedProvider.clinic_center_name,
        locationAddress: selectedDietSlot.location_address || '',
        ...qrMeta,
      });
    } catch {
      setError('Network error — dietitian booking was not placed.');
    } finally {
      setSubmitting(false);
    }
  };

  // ─── Dietitian Confirmation ──────────────────────────────────────────────
  if (dietResult) {
    return (
      <div className="cm-nb-page">
        <div className="cm-nb-shell">
          <section className="cm-nb-card">
            <div className={dietResult.paymentStatus === 'qr_submitted_unverified' ? 'cm-pt-banner cm-pt-banner--warn' : 'cm-pt-banner cm-pt-banner--ok'}>
              <CheckCircle2 size={20} />
              <div>
                <strong>
                  {dietResult.paymentStatus === 'qr_submitted_unverified'
                    ? 'Payment Submitted — Bank Verification Pending'
                    : 'Dietitian appointment confirmed'}
                </strong>
                <div>
                  Ref: {dietResult.bookingId.slice(0, 8).toUpperCase()} · {dietResult.providerName} ·{' '}
                  {formatDateLabel(dietResult.date)} at {dietResult.slotDisplay}
                  {dietResult.utrNumber ? ` · UTR: ${dietResult.utrNumber}` : ''}
                </div>
                {dietResult.paymentStatus === 'qr_submitted_unverified' && (
                  <div>
                    {dietResult.allowImmediateAccess === false
                      ? 'Your appointment activates once CallMedex Accounts verifies your UTR against the bank statement.'
                      : 'You can proceed while CallMedex Accounts verifies your UTR against the bank statement.'}
                  </div>
                )}
              </div>
            </div>
            {dietResult.mode === 'in_person' && dietResult.location && (
              <div className="cm-pt-banner cm-pt-banner--info">
                <MapPin size={16} />
                <div>
                  <strong>{dietResult.location}</strong>
                  {dietResult.locationAddress ? <div>{dietResult.locationAddress}</div> : null}
                </div>
              </div>
            )}
            <div className="cm-pt-actions-row">
              {dietResult.mode === 'online' && dietResult.bookingId && (
                <Link
                  href={`/consultation/${encodeURIComponent(selectedProvider?.user_id || 'doc')}?booking_id=${encodeURIComponent(dietResult.bookingId)}`}
                  className="cm-btn cm-btn--primary"
                >
                  <Video size={16} /> Join Video / Upload Reports
                </Link>
              )}
              <Link href="/dashboard/patient/bookings" className="cm-btn cm-btn--secondary">
                View in My Bookings
              </Link>
            </div>
          </section>
        </div>
      </div>
    );
  }

  // ─── Physiotherapy Confirmation Screen ───────────────────────────────────
  if (bookingResult) {
    const isHome = (bookingResult.mode || mode) === 'home_visit';
    const isOnline = (bookingResult.mode || mode) === 'online';
    const isInPerson = (bookingResult.mode || mode) === 'in_person';
    const sessionDates = bookingResult.package_summary?.session_dates || [];
    const targetProviderId = selectedProvider?.user_id || 'physio';

    return (
      <div className="cm-nb-page">
        <div className="cm-nb-shell">
          <section className="cm-nb-card">
            <div className="cm-pt-banner cm-pt-banner--ok">
              <CheckCircle2 size={22} />
              <div>
                <strong>Physiotherapy booking confirmed</strong>
                <div>
                  Primary Ref: {bookingResult.booking_id.slice(0, 8).toUpperCase()}
                  {bookingResult.series_id ? ` · Series ${bookingResult.series_id.slice(0, 8).toUpperCase()}` : ''}
                </div>
              </div>
            </div>

            <div className="cm-rehab-metrics">
              <div className="cm-rehab-metric">
                <div className="cm-rehab-metric__label">Delivery Mode</div>
                <div className="cm-rehab-metric__val">
                  {MODE_OPTIONS.find((m) => m.value === (bookingResult.mode || mode))?.label}
                </div>
              </div>
              <div className="cm-rehab-metric">
                <div className="cm-rehab-metric__label">Sessions</div>
                <div className="cm-rehab-metric__val">
                  {bookingResult.sessions_count || bookingResult.booking_ids.length} session
                  {(bookingResult.sessions_count || bookingResult.booking_ids.length) > 1 ? 's' : ''}
                </div>
              </div>
              <div className="cm-rehab-metric">
                <div className="cm-rehab-metric__label">Payment Status</div>
                <div className="cm-rehab-metric__val">
                  {String(bookingResult.payment_status || 'confirmed').replace(/_/g, ' ')}
                </div>
              </div>
              <div className="cm-rehab-metric">
                <div className="cm-rehab-metric__label">Total Amount</div>
                <div className="cm-rehab-metric__val">₹{bookingResult.total_amount}</div>
              </div>
            </div>

            {isHome && address && (
              <div className="cm-pt-banner cm-pt-banner--info">
                <MapPin size={16} />
                <div>
                  <strong>Home Visit Address</strong>
                  <div>{address}</div>
                </div>
              </div>
            )}

            {isInPerson && (selectedSlot?.location || selectedProvider?.clinic_center_name) && (
              <div className="cm-pt-banner cm-pt-banner--info">
                <Building2 size={16} />
                <div>
                  <strong>{selectedSlot?.location || selectedProvider?.clinic_center_name}</strong>
                  {selectedSlot?.location_address ? <div>{selectedSlot.location_address}</div> : null}
                </div>
              </div>
            )}

            {sessionDates.length > 1 && (
              <div>
                <div className="cm-pt-field-label">Scheduled Series Dates ({sessionDates.length} sessions)</div>
                <div className="cm-pt-series-list">
                  {sessionDates.map((d, idx) => (
                    <div key={`${d}-${idx}`} className="cm-pt-series-item">
                      <strong>Session {idx + 1}</strong>
                      <div>{formatDateLabel(d)}</div>
                    </div>
                  ))}
                </div>
              </div>
            )}

            <div className="cm-rehab-section">
              <div className="cm-pt-field-label">Cancellation Policy Summary (IST)</div>
              <ul className="cm-pt-policy-list">
                <li>More than 24 hours before session: Free cancellation.</li>
                <li>2 to 24 hours before session: 10% cancellation fee.</li>
                <li>Within 2 hours or after physiotherapist sets out: 20% cancellation fee.</li>
              </ul>
            </div>

            {isHome && guardianLink && (
              <div className="cm-pt-guardian-box">
                <div className="cm-pt-field-label">Guardian Live Tracking Link (valid 12 hours)</div>
                <div className="cm-pt-link-code">{guardianLink}</div>
                <button
                  type="button"
                  className="cm-btn cm-btn--secondary cm-btn--sm"
                  onClick={() => {
                    navigator.clipboard?.writeText(guardianLink).then(() => toast.success('Copied link.'));
                  }}
                >
                  <Copy size={14} /> Copy Link
                </button>
              </div>
            )}

            <div className="cm-pt-actions-row">
              {isOnline && (
                <Link
                  href={`/consultation/${encodeURIComponent(targetProviderId)}?booking_id=${encodeURIComponent(bookingResult.booking_id)}&name=${encodeURIComponent(selectedProvider?.full_name || 'Physiotherapist')}`}
                  className="cm-btn cm-btn--primary"
                >
                  <Video size={16} /> Join Video Consultation / Upload Pre-Call Reports
                </Link>
              )}
              {isHome && (
                <>
                  <button
                    type="button"
                    className="cm-btn cm-btn--primary"
                    onClick={() => router.push('/dashboard/patient#sample-tracking')}
                  >
                    <MapPin size={16} /> Track Live Home Visit
                  </button>
                  <button
                    type="button"
                    className="cm-btn cm-btn--secondary"
                    disabled={guardianLoading}
                    onClick={handleGenerateGuardianLink}
                  >
                    <Share2 size={15} /> {guardianLoading ? 'Generating…' : 'Share Guardian Link'}
                  </button>
                </>
              )}
              <Link href="/dashboard/patient/bookings" className="cm-btn cm-btn--secondary">
                View in My Bookings
              </Link>
            </div>
          </section>
        </div>
      </div>
    );
  }

  // ─── Dietitian Booking Flow (Preserved Cleanly) ──────────────────────────
  if (role === 'dietitian') {
    const canBookDiet =
      Boolean(selectedProvider && selectedDietSlot && selectedDietSlot.is_available && unitPrice != null && unitPrice > 0) &&
      !submitting;
    return (
      <div className="cm-nb-page">
        <div className="cm-nb-shell">
          <div className="cm-nb-hero">
            <div className="cm-nb-hero__left">
              <button type="button" className="cm-nb-back" onClick={() => router.push('/booking')}>
                <ArrowLeft size={15} /> Back
              </button>
              <div>
                <h1 className="cm-nb-hero__title">Consult a Dietitian</h1>
                <p className="cm-nb-hero__sub">Verified clinical nutritionists — Online Video or Clinic Walk-In.</p>
              </div>
            </div>
          </div>

          <section className="cm-nb-card">
            <div className="cm-pt-role-row">
              <button
                type="button"
                className="cm-pt-role-pill"
                onClick={() => {
                  setRole('physiotherapist');
                  setStep(1);
                }}
              >
                <Activity size={16} /> Physiotherapist
              </button>
              <button type="button" className="cm-pt-role-pill cm-pt-role-pill--active">
                Dietitian
              </button>
            </div>

            <div className="cm-pt-grid-2">
              {MODE_OPTIONS.filter((m) => m.value !== 'home_visit').map((m) => (
                <button
                  key={m.value}
                  type="button"
                  className={mode === m.value ? 'cm-pt-option cm-pt-option--active' : 'cm-pt-option'}
                  onClick={() => setMode(m.value)}
                >
                  <span className="cm-pt-option__title">
                    <ModeIcon mode={m.value} /> {m.label}
                  </span>
                  <span className="cm-pt-option__sub">{m.blurb}</span>
                </button>
              ))}
            </div>

            {mode === 'in_person' && (
              <StateDistrictPicker
                stateValue={loc.state}
                districtValue={loc.district}
                detected={loc.detected}
                onChange={setLoc}
              />
            )}

            {providersError ? (
              <div className="cm-pt-banner cm-pt-banner--error">
                <AlertTriangle size={16} />
                <span>{providersError}</span>
                <button type="button" className="cm-btn cm-btn--secondary cm-btn--sm" onClick={loadProviders}>
                  <RefreshCw size={13} /> Retry
                </button>
              </div>
            ) : loadingProviders ? (
              <p className="cm-pt-option__sub">Loading verified dietitians…</p>
            ) : providers.length === 0 ? (
              <div className="cm-pt-banner">
                <span>No verified dietitians are currently listed for this mode. Try switching to Online Video.</span>
              </div>
            ) : (
              <div className="cm-pt-grid-2">
                {providers.map((p) => {
                  const active = selectedProvider?.user_id === p.user_id;
                  const fee = p.consultation_fee;
                  return (
                    <button
                      key={p.user_id}
                      type="button"
                      className={active ? 'cm-pt-option cm-pt-option--active' : 'cm-pt-option'}
                      onClick={() => setSelectedProvider(p)}
                    >
                      <span className="cm-pt-option__title">{p.full_name}</span>
                      <span className="cm-pt-option__sub">{p.specialization}</span>
                      <span className="cm-pt-option__sub">
                        {p.qualification}
                        {p.years_of_experience ? ` · ${p.years_of_experience} yrs` : ''}
                        {p.district ? ` · ${p.district}` : ''}
                      </span>
                      <span className="cm-pt-option__price">
                        {fee != null && fee > 0 ? `₹${fee}` : 'Fee not configured'}
                      </span>
                    </button>
                  );
                })}
              </div>
            )}

            {selectedProvider && (
              <>
                <div>
                  <label className="cm-pt-field-label" htmlFor="diet-date">
                    Select Date (IST)
                  </label>
                  <input
                    id="diet-date"
                    type="date"
                    className="cm-pt-input"
                    min={istToday}
                    value={date}
                    onChange={(e) => setDate(e.target.value)}
                  />
                </div>

                {dietSlotsLoading ? (
                  <p className="cm-pt-option__sub">Loading slots…</p>
                ) : dietSlotsError ? (
                  <div className="cm-pt-banner cm-pt-banner--error">
                    <AlertTriangle size={16} />
                    <span>{dietSlotsError}</span>
                    <button type="button" className="cm-btn cm-btn--secondary cm-btn--sm" onClick={fetchDietitianSlots}>
                      Retry
                    </button>
                  </div>
                ) : dietSlots.length === 0 ? (
                  <p className="cm-pt-option__sub">No open slots on this date. Try another day.</p>
                ) : (
                  <div className="cm-pt-slots-grid">
                    {dietSlots.map((s) => (
                      <button
                        key={s.time}
                        type="button"
                        disabled={!s.is_available}
                        className={
                          selectedDietSlot?.time === s.time
                            ? 'cm-pt-slot-btn cm-pt-slot-btn--active'
                            : 'cm-pt-slot-btn'
                        }
                        onClick={() => setSelectedDietSlot(s)}
                      >
                        {s.display}
                      </button>
                    ))}
                  </div>
                )}

                <div>
                  <label className="cm-pt-field-label" htmlFor="diet-notes">
                    Health goals or notes (optional)
                  </label>
                  <textarea
                    id="diet-notes"
                    className="cm-pt-textarea"
                    value={notes}
                    onChange={(e) => setNotes(e.target.value)}
                    placeholder="Medical conditions, dietary preferences, lab context…"
                  />
                </div>

                {unitPrice != null && unitPrice > 0 ? (
                  <PaymentModeSelector
                    serviceKey="therapy"
                    amount={unitPrice}
                    value={paymentMethod}
                    onChange={setPaymentMethod}
                    config={payConfig}
                  />
                ) : (
                  <div className="cm-pt-banner cm-pt-banner--warn">
                    <AlertTriangle size={16} />
                    <span>This dietitian has not published a consultation fee yet, so booking is disabled.</span>
                  </div>
                )}

                {error && (
                  <div ref={errorRef} className="cm-pt-banner cm-pt-banner--error" role="alert">
                    <AlertTriangle size={16} />
                    <span>{error}</span>
                  </div>
                )}

                <button
                  type="button"
                  disabled={!canBookDiet}
                  className="cm-btn cm-btn--primary"
                  onClick={handleBookDietitian}
                >
                  {submitting ? 'Booking…' : 'Confirm Dietitian Appointment'}
                </button>
              </>
            )}
          </section>
        </div>
      </div>
    );
  }

  // ─── Physiotherapy 6-Step Nurse-Parity Flow ──────────────────────────────
  const stepsList = [
    { n: 1, label: 'Mode' },
    { n: 2, label: 'Patient' },
    { n: 3, label: 'Service' },
    { n: 4, label: 'Specialist' },
    { n: 5, label: 'Slot' },
    { n: 6, label: 'Pay' },
  ];

  return (
    <div className="cm-nb-page">
      <div className="cm-nb-shell">
        {/* Hero */}
        <div className="cm-nb-hero">
          <div className="cm-nb-hero__left">
            <button
              type="button"
              className="cm-nb-back"
              onClick={() => (step > 1 ? setStep(step - 1) : router.push('/booking'))}
            >
              <ArrowLeft size={15} /> Back
            </button>
            <div>
              <h1 className="cm-nb-hero__title">
                <Activity size={24} /> Physiotherapy &amp; Rehab
              </h1>
              <p className="cm-nb-hero__sub">
                Online Tele-Rehab, verified doorstep Home Visits, or Walk-In Clinic sessions — IST live availability.
              </p>
            </div>
          </div>

          <div className="cm-nb-stepper">
            {stepsList.map((s) => (
              <button
                key={s.n}
                type="button"
                className={
                  step === s.n
                    ? 'cm-nb-step-pill cm-nb-step-pill--active'
                    : step > s.n
                    ? 'cm-nb-step-pill cm-nb-step-pill--done'
                    : 'cm-nb-step-pill'
                }
                onClick={() => {
                  if (s.n <= step) setStep(s.n);
                }}
              >
                {s.n}. {s.label}
              </button>
            ))}
          </div>
        </div>

        {error && (
          <div ref={errorRef} className="cm-pt-banner cm-pt-banner--error" role="alert">
            <AlertTriangle size={18} />
            <span>{error}</span>
          </div>
        )}

        <div className="cm-nb-layout">
          <div>
            {/* Role switch pill bar */}
            <div className="cm-nb-card">
              <div className="cm-pt-role-row">
                <button type="button" className="cm-pt-role-pill cm-pt-role-pill--active">
                  <Activity size={16} /> Physiotherapist
                </button>
                <button
                  type="button"
                  className="cm-pt-role-pill"
                  onClick={() => {
                    setRole('dietitian');
                    if (mode === 'home_visit') setMode('online');
                  }}
                >
                  Dietitian
                </button>
              </div>

              {/* STEP 1: DELIVERY MODE */}
              {step === 1 && (
                <>
                  <div className="cm-nb-card__head">
                    <div>
                      <h2 className="cm-nb-card__title">1. Choose Delivery Mode</h2>
                      <p className="cm-nb-card__sub">
                        Pick how you want to meet your verified BPT / MPT physiotherapist.
                      </p>
                    </div>
                  </div>
                  <div className="cm-pt-grid-3">
                    {MODE_OPTIONS.map((opt) => (
                      <button
                        key={opt.value}
                        type="button"
                        className={mode === opt.value ? 'cm-pt-option cm-pt-option--active' : 'cm-pt-option'}
                        onClick={() => {
                          setMode(opt.value);
                          setSelectedSlot(null);
                          setUrgentNow(false);
                          if (opt.value !== 'home_visit') setAutoAssign(false);
                          else if (!selectedProvider) setAutoAssign(true);
                        }}
                      >
                        <span className="cm-pt-option__title">
                          <ModeIcon mode={opt.value} /> {opt.label}
                        </span>
                        <span className="cm-pt-option__sub">{opt.blurb}</span>
                      </button>
                    ))}
                  </div>
                  <div className="cm-pt-actions-row">
                    <span className="cm-pt-option__sub">Verified IAP / State Council practitioners only.</span>
                    <button type="button" className="cm-btn cm-btn--primary" onClick={() => setStep(2)}>
                      Continue <ArrowRight size={15} />
                    </button>
                  </div>
                </>
              )}

              {/* STEP 2: WHO IS THIS FOR? */}
              {step === 2 && (
                <>
                  <div>
                    <h2 className="cm-nb-card__title">2. Who is this session for?</h2>
                    <p className="cm-nb-card__sub">
                      Select yourself or a saved family member. Home visits auto-fill their saved address if available.
                    </p>
                  </div>

                  {familyLoading ? (
                    <p className="cm-pt-option__sub">Loading family members…</p>
                  ) : familyMembers.length === 0 ? (
                    <div className="cm-pt-banner">
                      <User size={16} />
                      <span>Booking for your account profile (Self). Add family members in your Patient Dashboard anytime.</span>
                    </div>
                  ) : (
                    <div className="cm-pt-grid-2">
                      {familyMembers.map((m) => {
                        const active = selectedMemberId === m.id;
                        return (
                          <button
                            key={m.id}
                            type="button"
                            className={active ? 'cm-pt-option cm-pt-option--active' : 'cm-pt-option'}
                            onClick={() => handleSelectFamilyMember(m.id)}
                          >
                            <span className="cm-pt-option__title">
                              <Users size={15} /> {m.full_name || 'Self'}
                            </span>
                            <span className="cm-pt-option__sub">
                              {m.is_self ? 'Self' : m.relationship || 'Family Member'}
                              {m.district || m.city ? ` · ${m.district || m.city}` : ''}
                            </span>
                            {m.address && <span className="cm-pt-option__sub">{m.address}</span>}
                          </button>
                        );
                      })}
                    </div>
                  )}

                  <div className="cm-pt-actions-row">
                    <button type="button" className="cm-btn cm-btn--secondary" onClick={() => setStep(1)}>
                      <ArrowLeft size={15} /> Back
                    </button>
                    <button type="button" className="cm-btn cm-btn--primary" onClick={() => setStep(3)}>
                      Choose Service <ArrowRight size={15} />
                    </button>
                  </div>
                </>
              )}

              {/* STEP 3: PROCEDURE / REHAB SERVICE + PACKAGE */}
              {step === 3 && (
                <>
                  <div>
                    <h2 className="cm-nb-card__title">3. Procedure &amp; Rehab Package</h2>
                    <p className="cm-nb-card__sub">
                      Live procedures for {MODE_OPTIONS.find((m) => m.value === mode)?.label}. Pick a single session or multi-session recovery plan.
                    </p>
                  </div>

                  {catalogLoading ? (
                    <p className="cm-pt-option__sub">Loading physiotherapy service catalog…</p>
                  ) : catalogError ? (
                    <div className="cm-pt-banner cm-pt-banner--error">
                      <AlertTriangle size={16} />
                      <span>{catalogError}</span>
                      <button type="button" className="cm-btn cm-btn--secondary cm-btn--sm" onClick={loadCatalog}>
                        <RefreshCw size={13} /> Retry
                      </button>
                    </div>
                  ) : availableServices.length === 0 ? (
                    <div className="cm-pt-banner">
                      <span>No procedures are listed for this mode right now. Try switching delivery mode.</span>
                    </div>
                  ) : (
                    <div className="cm-pt-grid-2">
                      {availableServices.map((svc) => {
                        const active = selectedServiceId === svc.id;
                        const displayPrice = resolveServicePriceForProvider(
                          svc,
                          selectedProvider,
                          autoAssign,
                          mode
                        );
                        return (
                          <button
                            key={svc.id}
                            type="button"
                            className={active ? 'cm-pt-option cm-pt-option--active' : 'cm-pt-option'}
                            onClick={() => setSelectedServiceId(svc.id)}
                          >
                            <span className="cm-pt-option__title">{svc.service_name}</span>
                            <span className="cm-pt-option__sub">{svc.description}</span>
                            <div className="cm-pt-meta-row">
                              <span className="cm-pill cm-pill--neutral">{svc.category}</span>
                              <span>
                                <Clock size={12} /> {svc.duration_minutes} min
                              </span>
                            </div>
                            <span className="cm-pt-option__price">
                              {displayPrice != null && displayPrice > 0
                                ? `₹${displayPrice} / session`
                                : 'Fee not configured'}
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  )}

                  {selectedService && (
                    <div className="cm-rehab-section">
                      <div className="cm-pt-field-label">
                        <Repeat size={13} /> Session Package &amp; Frequency
                      </div>
                      {!selectedService.supports_repeat ? (
                        <p className="cm-pt-option__sub">
                          Initial assessment is a single diagnostic session. Follow-up therapy packages are available after selecting a rehab procedure.
                        </p>
                      ) : (
                        <>
                          <div className="cm-tr-chip-row">
                            {SESSION_COUNTS.map((cnt) => (
                              <button
                                key={cnt}
                                type="button"
                                className={
                                  repeatSessions === cnt
                                    ? 'cm-tr-chip cm-tr-chip--active'
                                    : 'cm-tr-chip'
                                }
                                onClick={() => setRepeatSessions(cnt)}
                              >
                                {cnt === 1 ? 'Single Session' : `${cnt} Sessions`}
                              </button>
                            ))}
                          </div>
                          {repeatSessions > 1 && (
                            <div className="cm-pt-grid-2">
                              <div>
                                <label className="cm-pt-field-label" htmlFor="pt-freq">
                                  Repeat Frequency
                                </label>
                                <select
                                  id="pt-freq"
                                  className="cm-pt-select"
                                  value={repeatFrequency}
                                  onChange={(e) =>
                                    setRepeatFrequency(e.target.value as PhysioRepeatFrequency)
                                  }
                                >
                                  {REPEAT_FREQUENCIES.map((f) => (
                                    <option key={f.value} value={f.value}>
                                      {f.label}
                                    </option>
                                  ))}
                                </select>
                              </div>
                              <div className="cm-rehab-metric">
                                <div className="cm-rehab-metric__label">Package Total</div>
                                <div className="cm-rehab-metric__val">
                                  {unitPrice != null && unitPrice > 0
                                    ? `${repeatSessions} × ₹${unitPrice} = ₹${totalAmount}`
                                    : 'Fee unavailable'}
                                </div>
                              </div>
                            </div>
                          )}
                        </>
                      )}
                    </div>
                  )}

                  <div className="cm-pt-actions-row">
                    <button type="button" className="cm-btn cm-btn--secondary" onClick={() => setStep(2)}>
                      <ArrowLeft size={15} /> Back
                    </button>
                    <button
                      type="button"
                      className="cm-btn cm-btn--primary"
                      disabled={!selectedService}
                      onClick={() => setStep(4)}
                    >
                      Select Specialist <ArrowRight size={15} />
                    </button>
                  </div>
                </>
              )}

              {/* STEP 4: PROVIDER SELECTION (+ AUTO-ASSIGN FOR HOME VISIT) */}
              {step === 4 && (
                <>
                  <div>
                    <h2 className="cm-nb-card__title">4. Choose Your Physiotherapist</h2>
                    <p className="cm-nb-card__sub">
                      {mode === 'home_visit'
                        ? 'Auto-assign the nearest available verified physiotherapist or choose a specific specialist.'
                        : 'Select a verified physiotherapist below.'}
                    </p>
                  </div>

                  {mode !== 'online' && (
                    <StateDistrictPicker
                      stateValue={loc.state}
                      districtValue={loc.district}
                      detected={loc.detected}
                      onChange={setLoc}
                    />
                  )}

                  {mode === 'home_visit' && (
                    <button
                      type="button"
                      className={autoAssign ? 'cm-pt-option cm-pt-option--active' : 'cm-pt-option'}
                      onClick={() => {
                        setAutoAssign(true);
                        setSelectedProvider(null);
                      }}
                    >
                      <span className="cm-pt-option__title">
                        <Zap size={16} /> Auto-Assign Nearest Verified Physiotherapist (Recommended)
                      </span>
                      <span className="cm-pt-option__sub">
                        Broadcasts your visit to verified specialists covering your pinned address radius with fastest ETA and automatic reassignment.
                      </span>
                      {selectedService && (
                        <span className="cm-pt-option__price">₹{selectedService.price} / session</span>
                      )}
                    </button>
                  )}

                  {providersError ? (
                    <div className="cm-pt-banner cm-pt-banner--error">
                      <AlertTriangle size={16} />
                      <span>{providersError}</span>
                      <button type="button" className="cm-btn cm-btn--secondary cm-btn--sm" onClick={loadProviders}>
                        <RefreshCw size={13} /> Retry
                      </button>
                    </div>
                  ) : loadingProviders ? (
                    <p className="cm-pt-option__sub">Searching verified physiotherapists…</p>
                  ) : providers.length === 0 ? (
                    <div className="cm-pt-banner cm-pt-banner--warn">
                      <AlertTriangle size={16} />
                      <div>
                        No named verified physiotherapist matches this filter right now.
                        {mode === 'home_visit'
                          ? ' You can proceed with Auto-Assign to check live coverage for your address, or switch to Online Video.'
                          : ' Try clearing the district filter or switching to Online Video Tele-Rehab.'}
                      </div>
                    </div>
                  ) : (
                    <div className="cm-pt-grid-2">
                      {providers.map((p) => {
                        const isSel = !autoAssign && selectedProvider?.user_id === p.user_id;
                        const feeVal = selectedService
                          ? resolveServicePriceForProvider(selectedService, p, false, mode)
                          : mode === 'home_visit'
                          ? p.home_visit_fee
                          : p.consultation_fee;
                        return (
                          <button
                            key={p.user_id}
                            type="button"
                            className={isSel ? 'cm-pt-option cm-pt-option--active' : 'cm-pt-option'}
                            onClick={() => {
                              setAutoAssign(false);
                              setSelectedProvider(p);
                            }}
                          >
                            <div className="cm-pt-provider-head">
                              <div className="cm-pt-provider-main">
                                <div className="cm-pt-avatar cm-pt-avatar--initials">
                                  {initialsOf(p.full_name)}
                                </div>
                                <div className="cm-pt-provider-info">
                                  <span className="cm-pt-option__title">{p.full_name}</span>
                                  <span className="cm-pt-option__sub">
                                    {p.qualification || 'BPT / MPT'}
                                    {p.years_of_experience > 0 ? ` · ${p.years_of_experience} yrs exp` : ''}
                                  </span>
                                  <span className="cm-pt-option__sub">{p.specialization}</span>
                                </div>
                              </div>
                              <div className="cm-pt-provider-price">
                                <div className="cm-pt-option__price">
                                  {feeVal != null && feeVal > 0 ? `₹${feeVal}` : 'Fee not set'}
                                </div>
                                {p.rating != null && p.rating > 0 && (
                                  <span className="cm-pt-meta-row">
                                    <Star size={12} /> {p.rating.toFixed(1)}
                                    {p.total_reviews > 0 ? ` (${p.total_reviews})` : ''}
                                  </span>
                                )}
                              </div>
                            </div>
                            <div className="cm-pt-meta-row">
                              <span className="cm-pill cm-pill--done">
                                <ShieldCheck size={11} /> Verified
                              </span>
                              {(p.city || p.district) && (
                                <span>
                                  <MapPin size={11} /> {[p.city, p.district].filter(Boolean).join(', ')}
                                </span>
                              )}
                              {mode === 'in_person' && p.clinic_center_name && (
                                <span>
                                  <Building2 size={11} /> {p.clinic_center_name}
                                </span>
                              )}
                            </div>
                          </button>
                        );
                      })}
                    </div>
                  )}

                  {mode === 'in_person' && physioCenters.length > 0 && (
                    <div className="cm-rehab-section">
                      <div className="cm-pt-field-label">Registered Physiotherapy Centres</div>
                      <div className="cm-pt-grid-2">
                        {physioCenters.map((c) => (
                          <div key={c.id} className="cm-pt-series-item">
                            <strong>{c.name}</strong>
                            <div>{[c.address, c.city, c.district, c.state].filter(Boolean).join(', ')}</div>
                            <div>
                              {c.min_price != null && c.min_price > 0 ? `From ₹${c.min_price}` : 'Price varies'}
                            </div>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}

                  <div className="cm-pt-actions-row">
                    <button type="button" className="cm-btn cm-btn--secondary" onClick={() => setStep(3)}>
                      <ArrowLeft size={15} /> Back
                    </button>
                    <button
                      type="button"
                      className="cm-btn cm-btn--primary"
                      disabled={!(autoAssign && mode === 'home_visit') && !selectedProvider}
                      onClick={() => setStep(5)}
                    >
                      Check Date &amp; Slots <ArrowRight size={15} />
                    </button>
                  </div>
                </>
              )}

              {/* STEP 5: IST DATE & SLOT PICKER + COVERAGE RADAR */}
              {step === 5 && (
                <>
                  <div>
                    <h2 className="cm-nb-card__title">5. IST Date, Location &amp; Time Slot</h2>
                    <p className="cm-nb-card__sub">
                      Live 14-day IST availability backed by verified physiotherapist schedules and service radius checks.
                    </p>
                  </div>

                  {mode === 'home_visit' && (
                    <div>
                      <LocationPicker
                        label="Doorstep Visit Address (Required for radius verification)"
                        required
                        initialAddress={address}
                        onLocationSelect={(l) => {
                          setAddress(l.address);
                          setCoords({ lat: l.lat, lng: l.lng });
                          if (l.city) setCity(l.city);
                          if (l.city || l.state) {
                            setLoc((prev) => ({
                              state: l.state || prev.state,
                              district: l.city || prev.district,
                              detected: true,
                            }));
                          }
                        }}
                      />
                      {!coords && (
                        <div className="cm-pt-banner cm-pt-banner--warn" role="status">
                          <AlertTriangle size={16} />
                          <span>
                            GPS pin required to verify home-visit radius coverage. If location access is denied in your
                            browser, drop a pin manually or select your locality on the map above before continuing.
                          </span>
                        </div>
                      )}
                    </div>
                  )}

                  {matchedCoverageProvider && mode === 'home_visit' && (
                    <div className="cm-pt-banner cm-pt-banner--info">
                      <MapPin size={16} />
                      <span>
                        <strong>{matchedCoverageProvider.name}</strong>
                        {matchedCoverageProvider.service_radius_km != null
                          ? ` covers up to ${matchedCoverageProvider.service_radius_km} km`
                          : ''}
                        {matchedCoverageProvider.distance_km != null
                          ? ` · ${matchedCoverageProvider.distance_km.toFixed(1)} km away`
                          : ''}
                        {matchedCoverageProvider.eta_minutes != null
                          ? ` · Est. ${matchedCoverageProvider.eta_minutes} min`
                          : ''}
                      </span>
                    </div>
                  )}

                  {/* 14-day quick-pick calendar strip */}
                  <div>
                    <div className="cm-pt-field-label">
                      <Calendar size={13} /> 14-Day Availability (IST)
                    </div>
                    <div className="cm-pt-calendar-strip">
                      {(coverage?.available_dates?.length
                        ? coverage.available_dates
                        : Array.from({ length: 14 }, (_, i) => {
                            const d = getISTDateString(i);
                            const dt = new Date(`${d}T00:00:00+05:30`);
                            return {
                              date: d,
                              day_name: dt.toLocaleDateString('en-IN', { weekday: 'short' }),
                              has_slots: false,
                              open_slot_count: 0,
                            };
                          })
                      ).map((dItem) => {
                        const active = date === dItem.date;
                        const dayNum = dItem.date.slice(8, 10);
                        return (
                          <button
                            key={dItem.date}
                            type="button"
                            className={
                              active
                                ? 'cm-pt-day-chip cm-pt-day-chip--active'
                                : dItem.has_slots
                                ? 'cm-pt-day-chip'
                                : 'cm-pt-day-chip cm-pt-day-chip--empty'
                            }
                            onClick={() => setDate(dItem.date)}
                          >
                            <span>{dItem.day_name}</span>
                            <span className="cm-pt-day-chip__num">{dayNum}</span>
                            <span className="cm-pt-day-chip__slots">
                              {coverage?.available_dates?.length
                                ? dItem.has_slots
                                  ? `${dItem.open_slot_count} open`
                                  : 'Full'
                                : '—'}
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  </div>

                  <div>
                    <label className="cm-pt-field-label" htmlFor="pt-date-input">
                      Or pick a date (IST)
                    </label>
                    <input
                      id="pt-date-input"
                      type="date"
                      className="cm-pt-input"
                      min={istToday}
                      value={date}
                      onChange={(e) => setDate(e.target.value)}
                    />
                  </div>

                  {liveHomeCoverageReady && repeatSessions === 1 && (
                    <button
                      type="button"
                      className={urgentNow ? 'cm-pt-option cm-pt-option--active' : 'cm-pt-option'}
                      onClick={() => {
                        setUrgentNow(true);
                        setSelectedSlot(null);
                      }}
                    >
                      <span className="cm-pt-option__title">
                        <Zap size={16} /> Book Right Now (Urgent Home Visit)
                      </span>
                      <span className="cm-pt-option__sub">
                        Live physiotherapist coverage is online in your area right now. Dispatches immediately after confirmation.
                      </span>
                    </button>
                  )}

                  {coverageLoading ? (
                    <p className="cm-pt-option__sub">Checking live IST coverage &amp; slots…</p>
                  ) : coverageError ? (
                    <div className="cm-pt-banner cm-pt-banner--error">
                      <AlertTriangle size={16} />
                      <span>{coverageError}</span>
                      <button
                        type="button"
                        className="cm-btn cm-btn--secondary cm-btn--sm"
                        onClick={fetchPhysioCoverage}
                      >
                        <RefreshCw size={13} /> Retry
                      </button>
                    </div>
                  ) : outOfRange ? (
                    <div className="cm-pt-banner cm-pt-banner--warn">
                      <AlertTriangle size={16} />
                      <div>
                        <strong>Outside home visit coverage radius.</strong>{' '}
                        {coverage?.message || 'No verified physiotherapist covers this pinned address.'}
                        <div>
                          <button
                            type="button"
                            className="cm-btn cm-btn--secondary cm-btn--sm"
                            onClick={() => {
                              setMode('online');
                              setAutoAssign(false);
                              setStep(4);
                            }}
                          >
                            Switch to Online Video Tele-Rehab
                          </button>
                        </div>
                      </div>
                    </div>
                  ) : coverage && coverage.available_slots.length === 0 ? (
                    <div className="cm-pt-banner cm-pt-banner--warn">
                      <Clock size={16} />
                      <span>
                        No open slots on {formatDateLabel(date)} (IST). Pick a highlighted date in the 14-day strip above.
                      </span>
                    </div>
                  ) : coverage ? (
                    <div className="cm-pt-slots-grid">
                      {coverage.available_slots.map((s) => {
                        const active = !urgentNow && selectedSlot?.time === s.time;
                        return (
                          <button
                            key={s.time}
                            type="button"
                            disabled={!s.is_available}
                            className={active ? 'cm-pt-slot-btn cm-pt-slot-btn--active' : 'cm-pt-slot-btn'}
                            onClick={() => {
                              setUrgentNow(false);
                              setSelectedSlot(s);
                            }}
                          >
                            {s.display}
                          </button>
                        );
                      })}
                    </div>
                  ) : null}

                  {selectedSlot?.location && mode === 'in_person' && (
                    <div className="cm-pt-banner cm-pt-banner--info">
                      <Building2 size={16} />
                      <span>
                        <strong>{selectedSlot.location}</strong>
                        {selectedSlot.location_address ? ` — ${selectedSlot.location_address}` : ''}
                      </span>
                    </div>
                  )}

                  {unitPrice == null || unitPrice <= 0 ? (
                    <div className="cm-pt-banner cm-pt-banner--warn">
                      <AlertTriangle size={16} />
                      <span>
                        No valid tariff is configured for this selection, so booking at ₹0 is blocked. Pick another service or specialist.
                      </span>
                    </div>
                  ) : null}

                  <div className="cm-pt-actions-row">
                    <button type="button" className="cm-btn cm-btn--secondary" onClick={() => setStep(4)}>
                      <ArrowLeft size={15} /> Back
                    </button>
                    <button
                      type="button"
                      className="cm-btn cm-btn--primary"
                      disabled={!canProceedPayment}
                      onClick={() => setStep(6)}
                    >
                      Review &amp; Pay <ArrowRight size={15} />
                    </button>
                  </div>
                </>
              )}

              {/* STEP 6: NOTES, PAYMENT & UNPAID HOLD RECOVERY */}
              {step === 6 && (
                <>
                  <div>
                    <h2 className="cm-nb-card__title">6. Clinical Notes &amp; Payment</h2>
                    <p className="cm-nb-card__sub">
                      Online bookings hold your slot for 15 minutes until payment completes — your physiotherapist is notified only after payment succeeds.
                    </p>
                  </div>

                  <div>
                    <label className="cm-pt-field-label" htmlFor="pt-notes">
                      Symptoms, injury history or referring doctor notes (optional)
                    </label>
                    <textarea
                      id="pt-notes"
                      className="cm-pt-textarea"
                      value={notes}
                      onChange={(e) => setNotes(e.target.value)}
                      placeholder="e.g. Right knee pain after ACL repair, stairs painful…"
                    />
                  </div>

                  <div className="cm-rehab-section">
                    <label className="cm-pt-field-label" htmlFor="pt-gender-pref">
                      Preferred Therapist Gender (Advisory — subject to availability)
                    </label>
                    <select
                      id="pt-gender-pref"
                      className="cm-pt-select"
                      value={genderPreference}
                      onChange={(e) => setGenderPreference(e.target.value as 'any' | 'female' | 'male')}
                    >
                      <option value="any">Any verified physiotherapist</option>
                      <option value="female">Prefer female physiotherapist</option>
                      <option value="male">Prefer male physiotherapist</option>
                    </select>
                  </div>

                  <div className="cm-rehab-section">
                    <label className="cm-physio-check-row" htmlFor="pt-consent-check">
                      <input
                        id="pt-consent-check"
                        type="checkbox"
                        checked={consentAccepted}
                        onChange={(e) => setConsentAccepted(e.target.checked)}
                      />
                      <span>
                        <strong>Informed Consent &amp; Red-Flag Screening:</strong> I confirm I do not currently have
                        acute emergency symptoms (chest pain, sudden severe weakness/numbness, loss of bowel/bladder
                        control, uncontrolled fever, or suspected unhealed fracture — call <strong>108</strong> if
                        present) and consent to physiotherapy evaluation &amp; care.
                      </span>
                    </label>
                  </div>

                  <div className="cm-rehab-section">
                    <div className="cm-pt-field-label">Cancellation Policy (IST)</div>
                    <ul className="cm-pt-policy-list">
                      <li>24+ hours before appointment: Free cancellation.</li>
                      <li>2–24 hours before appointment: 10% fee.</li>
                      <li>Within 2 hours or en route: 20% fee.</li>
                    </ul>
                  </div>

                  {payConfig.testing_bypass_enabled && (
                    <div className="cm-pt-banner cm-pt-banner--info" role="status">
                      <ShieldCheck size={16} />
                      <span>
                        <strong>Testing Mode — No Real Money Charged.</strong> Online bookings can be confirmed using the
                        test bypass option below.
                      </span>
                    </div>
                  )}

                  {unitPrice != null && unitPrice > 0 ? (
                    <PaymentModeSelector
                      serviceKey="therapy"
                      amount={totalAmount}
                      value={paymentMethod}
                      onChange={setPaymentMethod}
                      config={payConfig}
                    />
                  ) : (
                    <div className="cm-pt-banner cm-pt-banner--error">
                      <AlertTriangle size={16} />
                      <span>Cannot book at ₹0 because the fee is not configured.</span>
                    </div>
                  )}

                  {unpaidHold && (
                    <div className="cm-pt-banner cm-pt-banner--warn" role="alert">
                      <AlertTriangle size={18} />
                      <div>
                        <strong>Payment incomplete — slot held temporarily</strong>
                        <div>{unpaidHold.error}</div>
                        <div>Ref: {unpaidHold.bookingId.slice(0, 8).toUpperCase()} · Due: ₹{unpaidHold.totalAmount}</div>
                        <div className="cm-pt-actions-row">
                          <button
                            type="button"
                            className="cm-btn cm-btn--primary cm-btn--sm"
                            disabled={submitting}
                            onClick={handleRetryHoldPayment}
                          >
                            Retry Payment (₹{unpaidHold.totalAmount})
                          </button>
                          <button
                            type="button"
                            className="cm-btn cm-btn--secondary cm-btn--sm"
                            disabled={submitting}
                            onClick={handleCancelUnpaidHold}
                          >
                            Cancel Unpaid Hold
                          </button>
                        </div>
                      </div>
                    </div>
                  )}

                  <div className="cm-pt-actions-row">
                    <button type="button" className="cm-btn cm-btn--secondary" onClick={() => setStep(5)}>
                      <ArrowLeft size={15} /> Back
                    </button>
                    {!unpaidHold && (
                      <button
                        type="button"
                        className="cm-btn cm-btn--primary"
                        disabled={!canProceedPayment || submitting}
                        onClick={handleBookPhysio}
                      >
                        {submitting
                          ? 'Processing…'
                          : paymentMethod === 'cash'
                          ? `Confirm Booking (₹${totalAmount} on Visit)`
                          : `Confirm & Proceed (₹${totalAmount})`}
                      </button>
                    )}
                  </div>
                </>
              )}
            </div>
          </div>

          {/* Sticky Summary Rail */}
          <aside className="cm-nb-summary">
            <h3 className="cm-nb-summary__title">Rehab Booking Summary</h3>
            <div className="cm-nb-summary__row">
              <span>Mode</span>
              <strong>{MODE_OPTIONS.find((m) => m.value === mode)?.label}</strong>
            </div>
            <div className="cm-nb-summary__row">
              <span>Patient</span>
              <strong>{selectedMember?.full_name || 'Self'}</strong>
            </div>
            <div className="cm-nb-summary__row">
              <span>Service</span>
              <strong>{selectedService?.service_name || 'Choose a service'}</strong>
            </div>
            <div className="cm-nb-summary__row">
              <span>Specialist</span>
              <strong>
                {autoAssign && mode === 'home_visit'
                  ? 'Auto-assign nearest'
                  : selectedProvider?.full_name || 'Choose specialist'}
              </strong>
            </div>
            <div className="cm-nb-summary__row">
              <span>Schedule (IST)</span>
              <strong>
                {urgentNow && liveHomeCoverageReady
                  ? 'Right now (Urgent)'
                  : selectedSlot
                  ? `${formatDateLabel(date)} · ${selectedSlot.display}`
                  : 'Select date & slot'}
              </strong>
            </div>
            <div className="cm-nb-summary__row">
              <span>Sessions</span>
              <strong>
                {repeatSessions} {repeatSessions > 1 ? `(${repeatFrequency.replace('_', ' ')})` : 'session'}
              </strong>
            </div>
            <div className="cm-nb-summary__total">
              <span>Total</span>
              <strong>{unitPrice != null && unitPrice > 0 ? `₹${totalAmount}` : '—'}</strong>
            </div>
            <div className="cm-nb-trust-list">
              <div className="cm-nb-trust-item">
                <ShieldCheck size={14} /> Verified BPT / MPT Physiotherapists
              </div>
              <div className="cm-nb-trust-item">
                <CheckCircle2 size={14} /> Digital Rehab Protocol &amp; ROM Tracking
              </div>
              {mode === 'home_visit' && (
                <div className="cm-nb-trust-item">
                  <MapPin size={14} /> 6-Digit Arrival OTP &amp; Live Tracking
                </div>
              )}
            </div>
          </aside>
        </div>
      </div>
    </div>
  );
}

export default function TherapyBookingPage() {
  return (
    <Suspense fallback={<div className="cm-nb-page"><div className="cm-nb-shell">Loading booking…</div></div>}>
      <TherapyBookingInner />
    </Suspense>
  );
}
