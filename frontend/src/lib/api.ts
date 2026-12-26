/**
 * CallMedex — Centralized API Client
 * Handles all backend communication with:
 * - Automatic retry with exponential backoff
 * - Token refresh handling
 * - Request deduplication
 * - Loading state management
 * - Offline detection
 */

const API_ORIGIN = (process.env.NEXT_PUBLIC_API_URL || '').replace(/\/$/, '');
const API_BASE = API_ORIGIN ? `${API_ORIGIN}/api` : '/api';

// ─── Types ────────────────────────────────────────────────────────────────
interface APIResponse<T = any> {
  success: boolean;
  message?: string;
  data?: T;
  [key: string]: any;
}

interface RequestOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';
  body?: any;
  headers?: Record<string, string>;
  timeout?: number;
  retries?: number;
  skipAuth?: boolean;
}

class APIError extends Error {
  status: number;
  data: any;
  retryAfter?: number;

  constructor(message: string, status: number, data?: any) {
    super(message);
    this.name = 'APIError';
    this.status = status;
    this.data = data;
    if (data?.retry_after_seconds) {
      this.retryAfter = data.retry_after_seconds;
    }
  }
}

// ─── Deduplication cache ──────────────────────────────────────────────────
const inflightRequests = new Map<string, Promise<any>>();

function getDedupeKey(url: string, options?: RequestOptions): string {
  if (options?.method && options.method !== 'GET') return ''; // Only dedup GETs
  return url;
}

// ─── Core fetch wrapper ──────────────────────────────────────────────────
async function apiRequest<T = any>(
  endpoint: string,
  options: RequestOptions = {}
): Promise<T> {
  const {
    method = 'GET',
    body,
    headers = {},
    timeout = 15000,
    retries = (options.method && options.method !== 'GET') ? 0 : 2,
    skipAuth = false,
  } = options;

  const url = `${API_BASE}${endpoint}`;

  // Deduplication for GET requests
  const dedupeKey = getDedupeKey(url, options);
  if (dedupeKey && inflightRequests.has(dedupeKey)) {
    return inflightRequests.get(dedupeKey)!;
  }

  // Build headers
  const requestHeaders: Record<string, string> = {
    'Content-Type': 'application/json',
    'Accept': 'application/json',
    ...headers,
  };

  // Add auth token
  if (!skipAuth) {
    const token = typeof window !== 'undefined' ? localStorage.getItem('token') : null;
    if (token) {
      requestHeaders['Authorization'] = `Bearer ${token}`;
    }
  }

  // Build fetch options
  const fetchOptions: RequestInit = {
    method,
    headers: requestHeaders,
  };

  if (body && method !== 'GET') {
    fetchOptions.body = JSON.stringify(body);
  }

  // Retry logic with exponential backoff
  const execute = async (attempt: number): Promise<T> => {
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), timeout);
    fetchOptions.signal = controller.signal;

    try {
      const response = await fetch(url, fetchOptions);
      clearTimeout(timeoutId);

      // Handle auth errors. By the time a 401 reaches here the global
      // interceptor (lib/sessionKeeper) has already tried a refresh and
      // replayed the request, so a 401 that survives really is a dead
      // session — it clears storage and redirects itself.
      if (response.status === 401) {
        throw new APIError('Session expired. Please log in again.', 401);
      }

      // Handle rate limiting
      if (response.status === 429) {
        const data = await response.json().catch(() => ({}));
        const retryAfter = parseInt(response.headers.get('Retry-After') || '5');
        if (attempt < retries) {
          await sleep(retryAfter * 1000);
          return execute(attempt + 1);
        }
        throw new APIError('Too many requests. Please wait.', 429, data);
      }

      // Handle server errors with retry
      if (response.status >= 500 && attempt < retries) {
        await sleep(Math.pow(2, attempt) * 1000);
        return execute(attempt + 1);
      }

      const data = await response.json().catch(() => ({ success: false }));

      if (!response.ok) {
        throw new APIError(
          data.detail || data.message || `Request failed (${response.status})`,
          response.status,
          data
        );
      }

      return data as T;
    } catch (error: any) {
      clearTimeout(timeoutId);

      if (error.name === 'AbortError') {
        if (attempt < retries) {
          await sleep(Math.pow(2, attempt) * 1000);
          return execute(attempt + 1);
        }
        throw new APIError('Request timed out. Please try again.', 408);
      }

      if (error instanceof APIError) throw error;

      // Network error — retry
      if (attempt < retries) {
        await sleep(Math.pow(2, attempt) * 1000);
        return execute(attempt + 1);
      }

      throw new APIError(
        'Network error. Please check your connection.',
        0,
        { originalError: error.message }
      );
    }
  };

  const promise = execute(0).finally(() => {
    if (dedupeKey) inflightRequests.delete(dedupeKey);
  });

  if (dedupeKey) inflightRequests.set(dedupeKey, promise);

  return promise;
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

// ─── Convenience methods ─────────────────────────────────────────────────
export const api = {
  get: <T = any>(endpoint: string, options?: Omit<RequestOptions, 'method'>) =>
    apiRequest<T>(endpoint, { ...options, method: 'GET' }),

  post: <T = any>(endpoint: string, body?: any, options?: Omit<RequestOptions, 'method' | 'body'>) =>
    apiRequest<T>(endpoint, { ...options, method: 'POST', body }),

  put: <T = any>(endpoint: string, body?: any, options?: Omit<RequestOptions, 'method' | 'body'>) =>
    apiRequest<T>(endpoint, { ...options, method: 'PUT', body }),

  patch: <T = any>(endpoint: string, body?: any, options?: Omit<RequestOptions, 'method' | 'body'>) =>
    apiRequest<T>(endpoint, { ...options, method: 'PATCH', body }),

  delete: <T = any>(endpoint: string, options?: Omit<RequestOptions, 'method'>) =>
    apiRequest<T>(endpoint, { ...options, method: 'DELETE' }),
};

// ─── Authentication & Account Management API ──────────────────────────────
export const authAPI = {
  changePassword: (data: { current_password: string; new_password: string; confirm_password?: string }) =>
    api.post<{ success: boolean; message: string }>('/auth/change-password', data),

  requestAccountDeletionOTP: () =>
    api.post<{
      success: boolean;
      message: string;
      masked_email: string;
      expires_in_seconds: number;
    }>('/auth/delete-account/request-otp'),

  verifyAccountDeletion: (otp: string, reason?: string) =>
    api.post<{
      success: boolean;
      message: string;
    }>('/auth/delete-account/verify', { otp, reason }),
};


// ─── Telemedicine-specific API ───────────────────────────────────────────
export const telemedAPI = {
  listDoctors: (specialization?: string) => {
    const params = specialization ? `?specialization=${encodeURIComponent(specialization)}` : '';
    return api.get(`/telemed/doctors${params}`);
  },

  startConsultation: (doctorId: string, consentGiven: boolean, bookingId?: string, patientId?: string) =>
    api.post('/telemed/start', {
      doctor_id: doctorId,
      consent_given: consentGiven,
      booking_id: bookingId,
      patient_id: patientId,
    }),

  getBookingContext: (bookingId: string) =>
    api.get(`/telemed/booking/${bookingId}/context`),

  notifyReady: (bookingId: string) =>
    api.post(`/bookings/${bookingId}/notify-ready`),

  getRoomDetails: (consultationId: string) =>
    api.get(`/telemed/room/${consultationId}`),

  joinRoom: (consultationId: string) =>
    api.post(`/telemed/join/${consultationId}`),

  endConsultation: (consultationId: string) =>
    api.post('/telemed/end', { consultation_id: consultationId }),

  finalizeConsultation: (
    consultationId: string,
    transcript: string,
    structured?: {
      diagnosis?: string;
      medicines?: any[];
      lab_tests?: string[];
      clinical_notes?: string;
      advice?: string[];
      requires_followup?: boolean;
      followup_in_days?: number | null;
      vitals_recorded?: Record<string, string>;
      send_email?: boolean;
      patient_email?: string;
      patient_name?: string;
    }
  ) =>
    api.post('/telemed/finalize', {
      consultation_id: consultationId,
      raw_transcript: transcript,
      ...(structured || {}),
    }),

  parseRxDraft: (text: string) =>
    api.post('/telemed/parse-rx-draft', { text }),

  getIntake: (params: { bookingId?: string; consultationId?: string }) => {
    const q = new URLSearchParams();
    if (params.bookingId) q.set('booking_id', params.bookingId);
    if (params.consultationId) q.set('consultation_id', params.consultationId);
    return api.get(`/telemed/intake?${q.toString()}`);
  },

  submitPreIntake: (payload: {
    consultation_id?: string;
    booking_id?: string;
    symptoms: string;
    duration?: string;
    pain_score?: number;
    active_medications?: string;
    allergies?: string;
    vitals?: Record<string, string>;
  }) => api.post('/telemed/pre-intake', payload),

  listAttachments: (params: { bookingId?: string; consultationId?: string }) => {
    const q = new URLSearchParams();
    if (params.bookingId) q.set('booking_id', params.bookingId);
    if (params.consultationId) q.set('consultation_id', params.consultationId);
    return api.get(`/telemed/attachments?${q.toString()}`);
  },

  uploadAttachment: async (formData: FormData) => {
    const token = typeof window !== 'undefined' ? localStorage.getItem('token') : null;
    const res = await fetch(`${API_BASE}/telemed/attachments`, {
      method: 'POST',
      headers: token ? { Authorization: `Bearer ${token}` } : {},
      body: formData,
    });
    const d = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(d?.detail || 'Attachment upload failed');
    return d;
  },

  deleteAttachment: (attachmentId: string) =>
    api.delete(`/telemed/attachments/${attachmentId}`),

  listPrescriptions: (limit?: number) =>
    api.get(`/telemed/prescriptions${limit ? `?limit=${limit}` : ''}`),

  getPrescription: (rxId: string) =>
    api.get(`/telemed/prescriptions/${rxId}`),

  getPatientContext: (patientId: string) =>
    api.get(`/telemed/patient/${patientId}/context`),

  sendRxEmail: (payload: any) =>
    api.post('/telemed/send-rx-email', payload),

  getHistory: (limit?: number) =>
    api.get(`/telemed/history${limit ? `?limit=${limit}` : ''}`),

  getConsultation: (consultationId: string) =>
    api.get(`/telemed/${consultationId}`),
};

export const marketplaceAPI = {
  searchTests: (q: string, category?: string, limit: number = 60) => {
    const params = new URLSearchParams();
    if (q) params.set('q', q);
    if (category) params.set('category', category);
    params.set('limit', String(limit));
    return api.get(`/marketplace/tests/search?${params.toString()}`, { skipAuth: true });
  },
};

export const bookingsAPI = {
  cancelBooking: (bookingId: string) =>
    api.post(`/bookings/${bookingId}/cancel`),
};

// ─── Provider discovery (public search — Consultation page modes) ─────────
// These wrap the public /api/providers/search/* endpoints used by the
// location-based discovery flows (Walk-in / Home Visit).
export const discoveryAPI = {
  searchDoctors: (opts: {
    specialization?: string;
    city?: string;
    consultation_mode?: string;
    q?: string;
    limit?: number;
  } = {}) => {
    const params = new URLSearchParams();
    if (opts.specialization) params.set('specialization', opts.specialization);
    if (opts.city) params.set('city', opts.city);
    if (opts.consultation_mode) params.set('consultation_mode', opts.consultation_mode);
    if (opts.q) params.set('q', opts.q);
    params.set('limit', String(opts.limit ?? 50));
    return api.get(`/providers/search/doctors?${params.toString()}`);
  },

  searchOrganizations: (opts: {
    org_type?: string;
    city?: string;
    q?: string;
    exclude_diagnostic?: boolean;
    limit?: number;
  } = {}) => {
    const params = new URLSearchParams();
    if (opts.org_type) params.set('org_type', opts.org_type);
    if (opts.city) params.set('city', opts.city);
    if (opts.q) params.set('q', opts.q);
    if (opts.exclude_diagnostic) params.set('exclude_diagnostic', 'true');
    params.set('limit', String(opts.limit ?? 50));
    return api.get(`/providers/search/organizations?${params.toString()}`);
  },

  searchProviders: (opts: {
    type?: string;
    city?: string;
    home_service?: boolean;
    q?: string;
    limit?: number;
  } = {}) => {
    const params = new URLSearchParams();
    if (opts.type) params.set('type', opts.type);
    if (opts.city) params.set('city', opts.city);
    if (opts.home_service) params.set('home_service', 'true');
    if (opts.q) params.set('q', opts.q);
    params.set('limit', String(opts.limit ?? 50));
    return api.get(`/providers/search/providers?${params.toString()}`);
  },

  getNRIDoctors: (opts: { country?: string; specialization?: string } = {}) => {
    const params = new URLSearchParams();
    if (opts.country && opts.country.toLowerCase() !== 'all') params.set('country', opts.country);
    if (opts.specialization && opts.specialization.toLowerCase() !== 'all') params.set('specialization', opts.specialization);
    return api.get(`/providers/nri-doctors?${params.toString()}`);
  },
};

export const dispatchAPI = {
  cancelDispatch: (dispatchId: string) =>
    api.post(`/dispatch/${dispatchId}/cancel`),
  triggerEmergencySOS: (payload: { lat: number; lng: number; address: string; note?: string }) =>
    api.post('/dispatch/emergency-sos', payload),
  shareGuardianLink: (bookingId: string) =>
    api.post<{
      success: boolean;
      token: string;
      share_url: string;
      expires_in_hours: number;
      message: string;
    }>(`/dispatch/track/${encodeURIComponent(bookingId)}/share`),
};

// ─── Physiotherapy, Provider Scope & Wallet Types & APIs (Phases 1–4) ─────
export type PhysioMode = 'online' | 'home_visit' | 'in_person';
export type PhysioRepeatFrequency = 'daily' | 'alternate_days' | 'weekdays' | 'twice_weekly' | 'weekly';
export type PhysioSide = 'left' | 'right' | 'bilateral' | 'central' | 'unspecified';
export type PhysioAssessmentType = 'initial' | 'progress' | 'discharge' | 'home_session' | 'tele_rehab';

export interface PhysioCommercialSplit {
  platform_fee_pct: number;
  provider_share_pct: number;
}

export interface PhysioServiceItem {
  id: string;
  category: string;
  service_name: string;
  modality: string;
  duration: string;
  duration_minutes: number;
  benchmark_price: number;
  price: number;
  custom_price: number;
  platform_fee_pct: number;
  platform_fee_amount: number;
  provider_share_amount: number;
  description: string;
  supports_repeat: boolean;
}

export interface PhysioServicesResponse {
  success: boolean;
  services: PhysioServiceItem[];
  commercial_split: PhysioCommercialSplit;
}

export interface PhysioProviderPreview {
  provider_id: string;
  user_id: string;
  profile_id?: string | null;
  name: string;
  qualification: string;
  specializations: string[];
  years_of_experience: number;
  languages_spoken: string[];
  clinic_center_name: string;
  city: string;
  district: string;
  distance_km: number | null;
  eta_minutes: number | null;
  location_source: string;
  service_radius_km: number | null;
  consultation_fee: number | null;
  walkin_fee: number | null;
  home_visit_fee: number | null;
  rating: number | null;
  rating_count: number;
  is_online: boolean;
}

export interface PhysioCoverageSlot {
  time: string;
  end_time?: string;
  display: string;
  consultation_mode?: string;
  is_available: boolean;
  remaining_seats?: number;
  available_providers?: number;
  location?: string;
  location_address?: string;
}

export interface PhysioAvailableDate {
  date: string;
  day_name: string;
  has_slots: boolean;
  open_slot_count: number;
}

export interface PhysioCoverageResponse {
  success: boolean;
  serviceable: boolean;
  mode: PhysioMode;
  target_date: string;
  location_source?: string;
  provider_count?: number;
  providers: PhysioProviderPreview[];
  available_slots: PhysioCoverageSlot[];
  available_dates: PhysioAvailableDate[];
  message: string;
}

export interface PhysioBookingCreatePayload {
  provider_id?: string | null;
  mode: PhysioMode;
  service_ids: string[];
  booking_date: string;
  slot_time: string;
  repeat_sessions?: number;
  repeat_frequency?: PhysioRepeatFrequency;
  family_member_id?: string | null;
  patient_lat?: number | null;
  patient_lng?: number | null;
  patient_address?: string;
  city?: string;
  district?: string;
  urgency?: 'auto' | 'urgent' | 'scheduled';
  payment_method?: 'online' | 'cash_on_visit' | 'test_bypass' | 'merchant_upi_qr';
  notes?: string;
  total_price?: number;
}

export interface PhysioPackageSummary {
  series_id: string | null;
  sessions_count: number;
  repeat_frequency: string;
  session_dates: string[];
  unit_price: number;
  total_amount: number;
  platform_fee_pct: number;
  platform_fee_amount: number;
  provider_share_amount: number;
}

export interface PhysioBookingLineItem {
  id: string;
  service_name: string;
  modality: string;
  unit_price: number;
  duration_minutes: number;
}

export interface PhysioBookingCreateResponse {
  success: boolean;
  duplicate_suppressed?: boolean;
  booking_id: string;
  booking_ids: string[];
  series_id: string | null;
  sessions_count?: number;
  mode?: PhysioMode;
  status: string;
  payment_method?: string;
  payment_status?: string;
  requires_payment: boolean;
  hold_expires_at?: string | null;
  unit_price: number;
  total_amount: number;
  services?: PhysioBookingLineItem[];
  package_summary?: PhysioPackageSummary;
  dispatch_id?: string | null;
  dispatches?: Array<{
    booking_id?: string;
    dispatch_id?: string;
    status?: string;
    assignment_mode?: string;
  }>;
  message: string;
}

export interface PhysioCancelResponse {
  success: boolean;
  already_cancelled?: boolean;
  cancelled_count: number;
  booking_ids: string[];
  fee_applied: boolean;
  fee_amount: number;
  policy_tier?: string;
  refund_eligibility?: {
    refund_eligible_amount: number;
    refund_eligible_pct: number;
    fee_pct: number;
    fee_amount: number;
    policy_tier: string;
  };
  message: string;
}

export interface PhysioRescheduleResponse {
  success: boolean;
  booking_id: string;
  old_slot_start: string;
  new_slot_start: string;
  new_slot_end: string;
  slot_seat_index?: number;
  message: string;
}

export interface PhysioRosterEntry {
  id?: string;
  physio_user_id?: string;
  roster_date?: string;
  date?: string;
  status: 'available' | 'half_day' | 'leave' | 'unavailable';
  shift_window: 'all_day' | 'morning' | 'evening';
  max_jobs?: number;
  notes?: string;
}

export interface PhysioQueueBooking {
  id: string;
  patient_id: string;
  patient_name?: string;
  patient_mobile?: string;
  patient_phone?: string;
  patient_email?: string;
  patient_gender?: string | null;
  patient_date_of_birth?: string | null;
  family_member_name?: string;
  relationship?: string;
  provider_id?: string | null;
  service_type: string;
  service_subtype?: string | null;
  consultation_mode: PhysioMode;
  slot_start: string | null;
  slot_end?: string | null;
  slot_time?: string;
  slot_date?: string;
  collection_address?: string;
  home_visit_address?: string;
  clinic_address?: string;
  total_price?: number | null;
  final_amount?: number | null;
  status: string;
  payment_status?: string;
  payment_method?: string;
  notes?: string;
  series_id?: string | null;
  series_day?: number | null;
  series_total_days?: number | null;
  dispatch_id?: string | null;
  dispatch_status?: string | null;
  assessment_id?: string | null;
}

export interface PhysioTrackingResponse {
  success: boolean;
  booking: {
    id: string;
    status: string;
    payment_status?: string;
    payment_method?: string;
    consultation_mode: PhysioMode;
    service_subtype?: string | null;
    slot_start?: string | null;
    slot_end?: string | null;
    series_id?: string | null;
    series_day?: number | null;
    series_total_days?: number | null;
    total_price?: number | null;
    provider_id?: string | null;
  };
  dispatch: {
    id?: string;
    status?: string;
    patient_otp?: string;
    provider_lat?: number;
    provider_lng?: number;
    assignment_mode?: string;
  } | null;
  series_sessions: Array<{
    id: string;
    series_day?: number;
    series_total_days?: number;
    slot_start?: string | null;
    status: string;
    payment_status?: string;
    consultation_mode?: PhysioMode;
  }>;
  clinic: {
    provider_name?: string;
    clinic_center_name?: string;
    clinic_address?: string;
    city?: string;
    district?: string;
  };
  assessment_id: string | null;
  rehab_plan_available: boolean;
  exercise_plan_id: string | null;
}

export interface PhysioExerciseItem {
  name: string;
  sets?: number | null;
  reps?: number | null;
  hold_seconds?: number | null;
  frequency_per_day?: number | null;
  duration_weeks?: number | null;
  instructions?: string;
  precaution?: string;
}

export interface PhysioAssessmentRecord {
  id: string;
  booking_id?: string | null;
  consultation_id?: string | null;
  dispatch_request_id?: string | null;
  patient_id: string;
  physio_user_id: string;
  session_number: number;
  series_id?: string | null;
  chief_complaint: string;
  affected_region: string;
  side: PhysioSide;
  rom_measured_deg?: number | null;
  rom_normal_deg?: number | null;
  rom_motion?: string;
  vas_pain_score?: number | null;
  mmt_grade?: string;
  red_flags_screened: boolean;
  red_flags_notes?: string;
  modalities_used: string[];
  functional_notes?: string;
  precautions?: string;
  assessment_type: PhysioAssessmentType;
  created_at?: string;
  updated_at?: string;
}

export interface PhysioExercisePlanRecord {
  id: string;
  assessment_id?: string | null;
  booking_id?: string | null;
  consultation_id?: string | null;
  patient_id: string;
  physio_user_id: string;
  title: string;
  exercises: PhysioExerciseItem[];
  home_care_advice: string[];
  followup_in_days?: number | null;
  next_session_goal?: string;
  is_active: boolean;
  emailed_at?: string | null;
  emailed_to?: string;
  created_at?: string;
  updated_at?: string;
}

export interface PhysioSessionLogRecord {
  id: string;
  series_id?: string | null;
  booking_id?: string | null;
  assessment_id?: string | null;
  patient_id: string;
  physio_user_id: string;
  session_index?: number | null;
  pre_vas?: number | null;
  post_vas?: number | null;
  rom_deg?: number | null;
  session_notes?: string;
  patient_adherence_note?: string;
  completed_at?: string;
  created_at?: string;
}

export interface PhysioRecoveryPoint {
  source: 'assessment' | 'session_log';
  id: string;
  date: string;
  created_at?: string;
  session_number?: number | null;
  series_id?: string | null;
  affected_region?: string;
  side?: string;
  rom_motion?: string;
  rom_measured_deg?: number | null;
  rom_normal_deg?: number | null;
  rom_pct?: number | null;
  vas_pain_score?: number | null;
  pre_vas?: number | null;
  post_vas?: number | null;
  mmt_grade?: string;
  assessment_type?: string;
}

export interface PhysioPatientProgressResponse {
  success: boolean;
  patient_id: string;
  recovery_curve: PhysioRecoveryPoint[];
  assessments: PhysioAssessmentRecord[];
  session_logs: PhysioSessionLogRecord[];
  exercise_plans: PhysioExercisePlanRecord[];
  summary: {
    total_assessments: number;
    total_session_logs: number;
    active_plans_count: number;
    baseline_vas: number | null;
    latest_vas: number | null;
    vas_delta: number | null;
    baseline_rom_deg: number | null;
    latest_rom_deg: number | null;
    rom_delta_deg: number | null;
  };
}

export interface PhysioEmailDispatchResult {
  email_sent: boolean;
  emailed_at: string | null;
  emailed_to: string;
  notification_sent: boolean;
}

export interface PhysioAssessmentCreatePayload {
  booking_id?: string | null;
  consultation_id?: string | null;
  dispatch_request_id?: string | null;
  patient_id: string;
  session_number?: number;
  series_id?: string | null;
  chief_complaint?: string;
  affected_region: string;
  side?: PhysioSide;
  rom_measured_deg?: number | null;
  rom_normal_deg?: number | null;
  rom_motion?: string;
  vas_pain_score?: number | null;
  mmt_grade?: string;
  red_flags_screened?: boolean;
  red_flags_notes?: string;
  modalities_used?: string[];
  functional_notes?: string;
  precautions?: string;
  assessment_type?: PhysioAssessmentType;
  exercise_plan?: {
    title: string;
    exercises: PhysioExerciseItem[];
    home_care_advice: string[];
    followup_in_days?: number | null;
    next_session_goal?: string;
    send_email?: boolean;
  };
  session_log?: {
    session_index?: number;
    pre_vas?: number | null;
    post_vas?: number | null;
    rom_deg?: number | null;
    session_notes?: string;
    patient_adherence_note?: string;
  };
}

export interface PhysioExercisePlanCreatePayload {
  assessment_id?: string | null;
  booking_id?: string | null;
  consultation_id?: string | null;
  patient_id: string;
  title: string;
  exercises: PhysioExerciseItem[];
  home_care_advice?: string[];
  followup_in_days?: number | null;
  next_session_goal?: string;
  is_active?: boolean;
  send_email?: boolean;
}

export interface PhysioSessionCompletePayload {
  pre_vas?: number | null;
  post_vas?: number | null;
  rom_deg?: number | null;
  session_notes?: string;
  patient_adherence_note?: string;
  assessment_id?: string | null;
  session_index?: number | null;
  cash_collected?: boolean;
}

export interface PhysioSessionCompleteResponse {
  success: boolean;
  booking_id: string;
  status: string;
  already_completed: boolean;
  mode: PhysioMode;
  session_log: PhysioSessionLogRecord | null;
  payout: {
    mode: string;
    wallet_credited: boolean;
    gross_amount: number;
    platform_fee_pct: number;
    platform_fee_amount?: number;
    provider_share_amount?: number;
    balance?: number | null;
    cash_collection_status?: string;
    platform_commission_receivable?: number;
    error?: string | null;
  };
}

export interface WalletTransactionRecord {
  id: string;
  amount: number;
  type?: string;
  direction?: 'credit' | 'debit' | string;
  reason?: string;
  booking_id?: string | null;
  sample_id?: string | null;
  settlement_id?: string | null;
  balance_after?: number | null;
  notes?: string;
  created_at?: string;
}

export interface WalletSummaryResponse {
  success: boolean;
  balance?: number;
  available_to_settle?: number;
  pending_bank_verification?: number;
  pending_payout_queued?: number;
  cash_commission_owed?: number;
  lifetime_earned?: number;
  lifetime_paid?: number;
  total_earned?: number;
  total_paid?: number;
  pending_settlement?: number;
  settled_amount?: number;
  pending_payout?: number;
  on_hold?: boolean;
  hold_reason?: string;
  payout_hold?: boolean;
  last_settled_at?: string | null;
  incentive_month?: number;
  platform_fee_pct?: number;
  transactions?: WalletTransactionRecord[];
  [key: string]: unknown;
}

export interface ProviderScopeItem {
  id: string;
  service_name: string;
  category?: string;
  modality?: string;
  benchmark_price?: number;
  custom_price?: number;
  price?: number;
  platform_fee_pct?: number;
  platform_fee_amount?: number;
  provider_share_amount?: number;
  description?: string;
  is_active?: boolean;
  enabled?: boolean;
}

export interface ProviderScopeData {
  role: string;
  scope_of_services: ProviderScopeItem[];
  consultation_fee: number | null;
  consultation_fee_configured?: boolean;
  walkin_fee?: number | null;
  walkin_fee_configured?: boolean;
  home_visit_fee: number | null;
  home_visit_fee_configured?: boolean;
  available_for_online: boolean;
  available_for_home_visit: boolean;
  consultation_mode: string;
  clinic_center_name: string;
  specializations: string[];
  service_radius_km: number | null;
  is_online: boolean;
  verification_status: string;
  commercial_split: PhysioCommercialSplit;
  physio_license_number?: string;
}

export interface ScopedProviderSearchResult {
  id: string;
  user_id: string;
  full_name: string;
  role: string;
  specialization: string;
  qualification: string;
  years_of_experience: number;
  consultation_fee: number | null;
  home_visit_fee: number | null;
  rating: number | null;
  total_reviews: number;
  city: string;
  district: string;
  state: string;
  available_for_online: boolean;
  available_for_home_visit: boolean;
  clinic_center_name: string;
  scope_of_services: ProviderScopeItem[];
}

export const physioAPI = {
  getServices: () =>
    api.get<PhysioServicesResponse>('/physio/services', { skipAuth: true }),

  getCoverage: (params: {
    lat?: number | null;
    lng?: number | null;
    target_date?: string;
    mode?: PhysioMode;
    city?: string;
    district?: string;
    service_id?: string;
    provider_id?: string;
  }) => {
    const q = new URLSearchParams();
    if (params.lat != null) q.set('lat', String(params.lat));
    if (params.lng != null) q.set('lng', String(params.lng));
    if (params.target_date) q.set('target_date', params.target_date);
    if (params.mode) q.set('mode', params.mode);
    if (params.city) q.set('city', params.city);
    if (params.district) q.set('district', params.district);
    if (params.service_id) q.set('service_id', params.service_id);
    if (params.provider_id) q.set('provider_id', params.provider_id);
    return api.get<PhysioCoverageResponse>(`/physio/coverage?${q.toString()}`);
  },

  createBooking: (payload: PhysioBookingCreatePayload) =>
    api.post<PhysioBookingCreateResponse>('/physio/bookings', payload),

  listProviderBookings: (params?: { timeframe?: string; mode?: string; date?: string }) => {
    const q = new URLSearchParams();
    if (params?.timeframe) q.set('timeframe', params.timeframe);
    if (params?.mode) q.set('mode', params.mode);
    if (params?.date) q.set('date', params.date);
    const qs = q.toString();
    return api.get<{
      success: boolean;
      bookings: PhysioQueueBooking[];
      count: number;
      date: string;
      timeframe: string;
      mode: string;
    }>(`/physio/bookings${qs ? `?${qs}` : ''}`);
  },

  getTracking: (bookingId: string) =>
    api.get<PhysioTrackingResponse>(`/physio/bookings/${encodeURIComponent(bookingId)}/tracking`),

  cancelBooking: (bookingId: string, payload?: { cancel_series?: boolean; reason?: string }) =>
    api.post<PhysioCancelResponse>(`/physio/bookings/${encodeURIComponent(bookingId)}/cancel`, payload || {}),

  rescheduleBooking: (
    bookingId: string,
    payload: { new_date: string; new_slot_time: string; reason?: string }
  ) =>
    api.post<PhysioRescheduleResponse>(`/physio/bookings/${encodeURIComponent(bookingId)}/reschedule`, payload),

  getRoster: (fromDate?: string, toDate?: string) => {
    const q = new URLSearchParams();
    if (fromDate) q.set('from_date', fromDate);
    if (toDate) q.set('to_date', toDate);
    const qs = q.toString();
    return api.get<{ success: boolean; roster: PhysioRosterEntry[] }>(`/physio/roster${qs ? `?${qs}` : ''}`);
  },

  setAvailability: (payload: {
    date: string;
    status: 'available' | 'half_day' | 'leave' | 'unavailable';
    shift_window?: 'all_day' | 'morning' | 'evening';
    max_jobs?: number;
    notes?: string;
  }) =>
    api.post<{
      success: boolean;
      date: string;
      status: string;
      shift_window: string;
      reassigned: unknown[];
      named_bookings_cancelled: unknown[];
      warning: string | null;
    }>('/physio/availability', payload),

  createAssessment: (payload: PhysioAssessmentCreatePayload) =>
    api.post<{
      success: boolean;
      assessment: PhysioAssessmentRecord;
      exercise_plan: PhysioExercisePlanRecord | null;
      session_log: PhysioSessionLogRecord | null;
      email_result: PhysioEmailDispatchResult | null;
    }>('/physio/assessments', payload),

  listAssessments: (params?: {
    patient_id?: string;
    booking_id?: string;
    consultation_id?: string;
    series_id?: string;
    limit?: number;
  }) => {
    const q = new URLSearchParams();
    if (params?.patient_id) q.set('patient_id', params.patient_id);
    if (params?.booking_id) q.set('booking_id', params.booking_id);
    if (params?.consultation_id) q.set('consultation_id', params.consultation_id);
    if (params?.series_id) q.set('series_id', params.series_id);
    if (params?.limit != null) q.set('limit', String(params.limit));
    const qs = q.toString();
    return api.get<{ success: boolean; assessments: PhysioAssessmentRecord[]; count: number }>(
      `/physio/assessments${qs ? `?${qs}` : ''}`
    );
  },

  getAssessment: (assessmentId: string) =>
    api.get<{
      success: boolean;
      assessment: PhysioAssessmentRecord;
      exercise_plans: PhysioExercisePlanRecord[];
    }>(`/physio/assessments/${encodeURIComponent(assessmentId)}`),

  updateAssessment: (
    assessmentId: string,
    payload: Partial<
      Pick<
        PhysioAssessmentCreatePayload,
        | 'chief_complaint'
        | 'affected_region'
        | 'side'
        | 'rom_measured_deg'
        | 'rom_normal_deg'
        | 'rom_motion'
        | 'vas_pain_score'
        | 'mmt_grade'
        | 'red_flags_screened'
        | 'red_flags_notes'
        | 'modalities_used'
        | 'functional_notes'
        | 'precautions'
        | 'assessment_type'
      >
    >
  ) =>
    api.patch<{ success: boolean; assessment: PhysioAssessmentRecord; updated: boolean }>(
      `/physio/assessments/${encodeURIComponent(assessmentId)}`,
      payload
    ),

  createExercisePlan: (payload: PhysioExercisePlanCreatePayload) =>
    api.post<{
      success: boolean;
      exercise_plan: PhysioExercisePlanRecord;
      email_result: PhysioEmailDispatchResult | null;
    }>('/physio/exercise-plans', payload),

  listExercisePlans: (params?: {
    patient_id?: string;
    booking_id?: string;
    consultation_id?: string;
    assessment_id?: string;
    active_only?: boolean;
    limit?: number;
  }) => {
    const q = new URLSearchParams();
    if (params?.patient_id) q.set('patient_id', params.patient_id);
    if (params?.booking_id) q.set('booking_id', params.booking_id);
    if (params?.consultation_id) q.set('consultation_id', params.consultation_id);
    if (params?.assessment_id) q.set('assessment_id', params.assessment_id);
    if (params?.active_only) q.set('active_only', 'true');
    if (params?.limit != null) q.set('limit', String(params.limit));
    const qs = q.toString();
    return api.get<{ success: boolean; exercise_plans: PhysioExercisePlanRecord[]; count: number }>(
      `/physio/exercise-plans${qs ? `?${qs}` : ''}`
    );
  },

  sendExercisePlanEmail: (planId: string) =>
    api.post<{ success: boolean; plan_id: string } & PhysioEmailDispatchResult>(
      `/physio/exercise-plans/${encodeURIComponent(planId)}/send-email`
    ),

  getPatientProgress: (patientId: string) =>
    api.get<PhysioPatientProgressResponse>(
      `/physio/patients/${encodeURIComponent(patientId)}/progress`
    ),

  completeSession: (bookingId: string, payload?: PhysioSessionCompletePayload) =>
    api.post<PhysioSessionCompleteResponse>(
      `/physio/sessions/${encodeURIComponent(bookingId)}/complete`,
      payload || {}
    ),

  rateBooking: (bookingId: string, payload: { stars: number; comment?: string }) =>
    api.post<{
      success: boolean;
      booking_id: string;
      provider_user_id?: string;
      summary?: { average_stars: number; rating_count: number };
      message: string;
    }>(`/physio/bookings/${encodeURIComponent(bookingId)}/rate`, payload),

  getWallet: () => api.get<WalletSummaryResponse>('/physio/wallet'),

  getCommissionReceivables: () =>
    api.get<{
      success: boolean;
      receivables: Array<{
        id: string;
        booking_id: string;
        gross_amount: number;
        commission_pct: number;
        commission_amount: number;
        status: 'pending' | 'settled' | 'waived';
        notes?: string;
        created_at?: string;
        settled_at?: string | null;
      }>;
      pending_count: number;
      pending_total: number;
    }>('/physio/commission-receivables'),
};

export const providerScopeAPI = {
  getCatalog: (role: string) =>
    api.get<{
      success: boolean;
      message: string;
      data: { role: string; catalog: ProviderScopeItem[]; commercial_split: PhysioCommercialSplit };
    }>(`/providers/catalog/${encodeURIComponent(role)}`, { skipAuth: true }),

  getMyScope: () =>
    api.get<{ success: boolean; message: string; data: ProviderScopeData }>('/providers/me/scope'),

  updateMyScope: (payload: {
    scope_of_services: ProviderScopeItem[];
    consultation_fee?: number;
    walkin_fee?: number;
    home_visit_fee?: number;
    available_for_online?: boolean;
    available_for_home_visit?: boolean;
    consultation_mode?: 'online' | 'clinic' | 'both' | 'home_visit';
    clinic_center_name?: string;
    specializations?: string[];
    service_radius_km?: number;
  }) =>
    api.put<{
      success: boolean;
      message: string;
      data: { updated_scope: ProviderScopeItem[]; fields_updated: string[] };
    }>('/providers/me/scope', payload),

  search: (params: {
    role: 'doctor' | 'dietitian' | 'physiotherapist' | 'nurse';
    modality?: 'online' | 'home' | 'clinic';
    district?: string;
    q?: string;
  }) => {
    const q = new URLSearchParams({ role: params.role });
    if (params.modality) q.set('modality', params.modality);
    if (params.district) q.set('district', params.district);
    if (params.q) q.set('q', params.q);
    return api.get<{
      success: boolean;
      message: string;
      data: { providers: ScopedProviderSearchResult[]; count: number };
    }>(`/providers/search?${q.toString()}`, { skipAuth: true });
  },
};

export const walletAPI = {
  getSummary: (providerUserId?: string) => {
    const qs = providerUserId ? `?provider_user_id=${encodeURIComponent(providerUserId)}` : '';
    return api.get<WalletSummaryResponse>(`/wallet/summary${qs}`);
  },
};

// ─── Processing Centre API (Spec 2) ──────────────────────────────────────
export const pcAPI = {
  getMe: () => api.get('/pc/me'),
  getQueue: (scope?: 'today' | 'tomorrow' | 'upcoming') =>
    api.get(`/pc/queue${scope ? `?scope=${encodeURIComponent(scope)}` : ''}`),
  getSamples: (status?: string, includeClosed?: boolean) => {
    const params = new URLSearchParams();
    if (status) params.set('status', status);
    if (includeClosed) params.set('include_closed', 'true');
    const qs = params.toString();
    return api.get(`/pc/samples${qs ? `?${qs}` : ''}`);
  },
  getSampleByBarcode: (barcode: string) =>
    api.get(`/pc/samples/by-barcode/${encodeURIComponent(barcode)}`),
  receiveSample: (sampleId: string) =>
    api.post(`/pc/samples/${sampleId}/receive`),
  verifySample: (sampleId: string, checks: Record<string, boolean>) =>
    api.post(`/pc/samples/${sampleId}/verify`, checks),
  rejectSample: (sampleId: string, code: string, notes?: string) =>
    api.post(`/pc/samples/${sampleId}/reject`, { rejection_code: code, notes }),
  publishReport: (sampleId: string, reportUrl: string, notes?: string) =>
    api.post(`/samples/${sampleId}/report`, { report_url: reportUrl, notes }),
  listBatches: (status?: string) =>
    api.get(`/pc/batches${status ? `?status=${status}` : ''}`),
  createBatch: () => api.post('/pc/batches'),
  addToBatch: (batchId: string, sampleId: string) =>
    api.post(`/pc/batches/${batchId}/add-sample`, { sample_id: sampleId }),
  sealBatch: (batchId: string) =>
    api.post(`/pc/batches/${batchId}/seal`),
  sendBatch: (batchId: string, courierRef?: string) =>
    api.post(`/pc/batches/${batchId}/send`, { courier_reference: courierRef }),
  getRosterSummary: (date?: string) =>
    api.get(`/pc/roster-summary${date ? `?date=${date}` : ''}`),
  // Manual-assignment fallback for collections auto-assignment could not place.
  getUnassignedCollections: (date?: string) =>
    api.get(`/pc/unassigned-collections${date ? `?date=${date}` : ''}`),
  assignCollection: (bookingId: string, phlebotomistUserId: string) =>
    api.post('/pc/assign-collection', { booking_id: bookingId, phlebotomist_user_id: phlebotomistUserId }),
  getRoster: (date: string) =>
    api.get(`/pc/roster?date=${date}`),
  setRoster: (date: string, entries: any[]) =>
    api.put(`/pc/roster/${date}`, entries),
  runRosterPass: (date: string) =>
    api.post(`/pc/roster/${date}/run`),
  getCatalog: () => api.get('/pc/home-services'),
  // Staff & Team Management (Spec 2 PC Admin)
  getStaff: () => api.get('/pc/staff'),
  addStaff: (data: { email: string; full_name?: string; mobile?: string; password?: string; pc_role?: string }) =>
    api.post('/pc/staff', data),
  updateStaff: (userId: string, data: { pc_role?: string; is_active?: boolean }) =>
    api.patch(`/pc/staff/${userId}`, data),
  deleteStaff: (userId: string, permanent: boolean = false) =>
    api.delete(`/pc/staff/${userId}${permanent ? '?permanent=true' : ''}`),
  setPhlebotomistStatus: (userId: string, status: 'active' | 'paused' | 'suspended', reason?: string) =>
    api.patch(`/pc/phlebotomists/${userId}/status`, { status, reason }),
  removePhlebotomist: (userId: string) => api.delete(`/pc/phlebotomists/${userId}`),
  resetStaffPassword: (userId: string, password?: string) =>
    api.post(`/pc/staff/${userId}/reset-password`, { password }),
  // Lab Testing & Report Delivery
  startProcessingSample: (sampleId: string) =>
    api.post(`/pc/samples/${sampleId}/start-processing`),
  deliverReport: (sampleId: string, data: { report_url: string; notes?: string }) =>
    api.post(`/pc/samples/${sampleId}/deliver-report`, data),
  // Multipart, so it bypasses the JSON helper; the server stores the file privately.
  uploadReport: async (sampleId: string, file: File, notes?: string) => {
    const form = new FormData();
    form.append('file', file);
    form.append('notes', notes || '');
    const token = typeof window !== 'undefined' ? localStorage.getItem('token') : null;
    const res = await fetch(`${API_BASE}/pc/samples/${sampleId}/upload-report`, {
      method: 'POST',
      headers: token ? { Authorization: `Bearer ${token}` } : {},
      body: form,
    });
    const d = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(d?.detail || 'Report upload failed');
    return d;
  },
};

// ─── Phlebotomist doorstep API (Spec 3) ──────────────────────────────────
export const phleboAPI = {
  getBookingSamples: (bookingId: string) =>
    api.get(`/phlebo/booking-samples/${bookingId}`),
  verifyBarcode: (params: { barcode: string; sample_id?: string; booking_id?: string; patient_id?: string }) =>
    api.post('/phlebo/verify-barcode', params),
  scanTube: (sampleId: string, tubeTypeCode: string, scannedBarcode?: string) =>
    api.post('/phlebo/scan-tube', {
      sample_id: sampleId,
      scanned_tube_type_code: tubeTypeCode,
      scanned_barcode: scannedBarcode || null,
    }),
  confirmCollection: (params: {
    sample_id: string;
    barcode: string;
    rescan_barcode?: string;
    lat?: number;
    lng?: number;
    device_id?: string;
    device_model?: string;
    os_version?: string;
    app_version?: string;
  }) => api.post('/phlebo/confirm-sample-collection', params),
  ackMismatch: (sampleId: string) =>
    api.post(`/phlebo/scan-tube/${sampleId}/ack-mismatch`),
  addDoorstepTest: (bookingId: string, homeServiceId: string, subjectId?: string) =>
    api.post('/phlebo/doorstep-addon', {
      booking_id: bookingId,
      home_service_id: homeServiceId,
      booking_subject_id: subjectId,
    }),
  getJobs: (date: string) =>
    api.get(`/phlebo/jobs?date=${date}`),
  declineJob: (dispatchId: string) =>
    api.post(`/phlebo/jobs/${dispatchId}/decline`),
};

// ─── Patient sample status API (Spec 3) ──────────────────────────────────
export const patientSamplesAPI = {
  getMySamples: () => api.get('/patient/my-samples'),
};

export { APIError };
export default api;
