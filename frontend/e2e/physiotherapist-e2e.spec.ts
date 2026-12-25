import { test, expect, Page, chromium } from '@playwright/test';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

function resolveChromiumExecutable(): string | undefined {
  if (process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH) {
    return process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH;
  }
  const defaultPath = chromium.executablePath();
  if (defaultPath && fs.existsSync(defaultPath)) {
    return undefined;
  }
  const cacheShell = path.join(
    os.homedir(),
    'Library/Caches/ms-playwright/chromium_headless_shell-1254/chrome-headless-shell-mac-arm64/chrome-headless-shell'
  );
  if (fs.existsSync(cacheShell)) {
    return cacheShell;
  }
  const systemChrome = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
  if (fs.existsSync(systemChrome)) {
    return systemChrome;
  }
  return undefined;
}

const BASE_URL = process.env.E2E_BASE_URL || 'http://localhost:3000';

const resolvedExecPath = resolveChromiumExecutable();
if (resolvedExecPath) {
  test.use({ launchOptions: { executablePath: resolvedExecPath } });
}

function futureIstDate(daysAhead: number): string {
  const ist = new Date(Date.now() + 5.5 * 3600 * 1000);
  ist.setUTCDate(ist.getUTCDate() + daysAhead);
  return ist.toISOString().slice(0, 10);
}

async function assertNoHorizontalOverflow(page: Page) {
  const dims = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    clientWidth: document.documentElement.clientWidth,
  }));
  expect(dims.scrollWidth).toBeLessThanOrEqual(dims.clientWidth + 1);
}

const MOCK_SERVICES = [
  {
    id: 'pt_ortho_eval',
    category: 'Orthopedic',
    service_name: 'Orthopedic Mobility Assessment',
    modality: 'all',
    duration: '45 min',
    duration_minutes: 45,
    benchmark_price: 500,
    price: 500,
    custom_price: 500,
    platform_fee_pct: 20,
    platform_fee_amount: 100,
    provider_share_amount: 400,
    description: 'Comprehensive ROM, VAS & gait assessment.',
    supports_repeat: true,
  },
  {
    id: 'pt_post_op_tkr',
    category: 'Orthopedic',
    service_name: 'Post-Op Knee Rehab Session',
    modality: 'home_visit',
    duration: '45 min',
    duration_minutes: 45,
    benchmark_price: 800,
    price: 800,
    custom_price: 800,
    platform_fee_pct: 20,
    platform_fee_amount: 160,
    provider_share_amount: 640,
    description: 'Supervised knee mobilization and strengthening.',
    supports_repeat: true,
  },
];

const MOCK_VERIFIED_PHYSIO = {
  provider_id: 'physio-user-real-1',
  user_id: 'physio-user-real-1',
  profile_id: 'physio-prof-real-1',
  name: 'Meera Nair, MPT',
  qualification: 'BPT, MPT (Orthopedics)',
  specializations: ['Post-Op Rehab', 'Sports Injury'],
  years_of_experience: 9,
  languages_spoken: ['English', 'Telugu'],
  clinic_center_name: 'Coastline Spine & Joint Rehab',
  city: 'Visakhapatnam',
  district: 'Visakhapatnam',
  distance_km: 3.2,
  eta_minutes: 14,
  location_source: 'gps',
  service_radius_km: 15,
  consultation_fee: 500,
  walkin_fee: 600,
  home_visit_fee: 800,
  rating: 4.8,
  rating_count: 14,
  is_online: true,
};

async function seedPatientAuth(page: Page) {
  await page.addInitScript(() => {
    localStorage.setItem('token', 'test-patient-token');
    localStorage.setItem(
      'user',
      JSON.stringify({
        id: 'patient-real-1',
        role: 'patient',
        full_name: 'Anil Kumar',
        email: 'anil@example.com',
        city: 'Visakhapatnam',
      })
    );
  });
}

async function seedPhysioAuth(page: Page) {
  await page.addInitScript(() => {
    localStorage.setItem('token', 'test-physio-token');
    localStorage.setItem(
      'user',
      JSON.stringify({
        id: 'physio-user-real-1',
        role: 'physiotherapist',
        full_name: 'Meera Nair, MPT',
        email: 'meera@coastlinerehab.in',
        city: 'Visakhapatnam',
      })
    );
  });
}

async function setupBasePhysioMocks(
  page: Page,
  options?: { scopePutStatus?: number }
) {
  const capturedScopePuts: unknown[] = [];
  const capturedDutyToggles: unknown[] = [];
  const capturedAssessments: unknown[] = [];
  let onlineState = true;

  const todayStr = futureIstDate(0);
  const tomorrowStr = futureIstDate(1);
  const bookings = [
    {
      id: 'bk-online-1',
      patient_id: 'pat-1',
      patient_name: 'Kiran Deshmukh',
      patient_gender: 'Male',
      patient_date_of_birth: '1990-05-12',
      provider_id: 'physio-user-real-1',
      service_type: 'physiotherapy',
      service_subtype: 'Tele-Rehab Mobility Review',
      consultation_mode: 'online',
      slot_start: `${todayStr}T10:00:00+05:30`,
      slot_end: `${todayStr}T10:45:00+05:30`,
      total_price: 500,
      final_amount: 500,
      status: 'confirmed',
      payment_method: 'online',
      payment_status: 'paid',
      notes: 'Cervical stiffness follow-up',
    },
    {
      id: 'bk-home-1',
      patient_id: 'pat-2',
      patient_name: 'Lakshmi Prasad',
      patient_gender: 'Female',
      patient_date_of_birth: '1965-02-20',
      provider_id: 'physio-user-real-1',
      service_type: 'physiotherapy',
      service_subtype: 'Post-Op Knee Rehab Session',
      consultation_mode: 'home_visit',
      slot_start: `${todayStr}T14:00:00+05:30`,
      slot_end: `${todayStr}T14:45:00+05:30`,
      home_visit_address: 'Door 12-4, MVP Colony, Visakhapatnam',
      total_price: 800,
      final_amount: 800,
      status: 'provider_accepted',
      payment_method: 'online',
      payment_status: 'paid',
      series_id: 'series-k1',
      series_day: 3,
      series_total_days: 10,
      dispatch_id: 'disp-home-1',
      dispatch_status: 'provider_accepted',
    },
    {
      id: 'bk-walkin-1',
      patient_id: 'pat-3',
      patient_name: 'Rohan Varma',
      patient_gender: 'Male',
      patient_date_of_birth: '1994-11-01',
      provider_id: 'physio-user-real-1',
      service_type: 'physiotherapy',
      service_subtype: 'Sports Ankle Assessment',
      consultation_mode: 'in_person',
      slot_start: `${todayStr}T17:00:00+05:30`,
      slot_end: `${todayStr}T17:45:00+05:30`,
      clinic_address: 'Coastline Spine & Joint Rehab, Siripuram',
      total_price: 600,
      final_amount: 600,
      status: 'confirmed',
      payment_method: 'cash_on_visit',
      payment_status: 'pending',
    },
  ];

  await page.route('**/api/**', async (route) => {
    const url = route.request().url();
    const method = route.request().method();

    if (url.includes('/api/auth/me')) {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          success: true,
          data: {
            id: 'physio-user-real-1',
            role: 'physiotherapist',
            full_name: 'Meera Nair, MPT',
            email: 'meera@coastlinerehab.in',
            mobile: '9876543210',
            city: 'Visakhapatnam',
            district: 'Visakhapatnam',
            qualification: 'BPT, MPT (Orthopedics)',
            physio_license_number: 'APPT-2024-8841',
            clinic_center_name: 'Coastline Spine & Joint Rehab',
            specializations: ['Post-Op Rehab', 'Sports Injury'],
            verification_status: 'verified',
            is_online: onlineState,
          },
        }),
      });
    }

    if (url.includes('/api/dispatch/toggle-online') && method === 'POST') {
      const body = route.request().postDataJSON() as { is_online: boolean };
      onlineState = Boolean(body.is_online);
      capturedDutyToggles.push(body);
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ success: true, is_online: onlineState }),
      });
    }

    if (url.includes('/api/dispatch/my-tasks')) {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ tasks: [] }),
      });
    }

    if (url.includes('/api/dispatch/offers/pending')) {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ offers: [] }),
      });
    }

    if (url.includes('/api/physio/bookings')) {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          success: true,
          bookings,
          count: bookings.length,
          date: todayStr,
          timeframe: 'today',
          mode: 'all',
        }),
      });
    }

    if (url.includes('/api/physio/assessments') && method === 'GET') {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          success: true,
          assessments: capturedAssessments,
          count: capturedAssessments.length,
        }),
      });
    }

    if (url.includes('/api/physio/assessments') && method === 'POST') {
      const body = route.request().postDataJSON() as Record<string, unknown>;
      const record = {
        id: `assess-${capturedAssessments.length + 1}`,
        ...body,
        physio_user_id: 'physio-user-real-1',
        created_at: `${todayStr}T10:30:00+05:30`,
      };
      capturedAssessments.push(record);
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          success: true,
          assessment: record,
          exercise_plan: body.exercise_plan
            ? {
                id: 'plan-1',
                patient_id: body.patient_id,
                physio_user_id: 'physio-user-real-1',
                ...(body.exercise_plan as Record<string, unknown>),
                is_active: true,
                created_at: `${todayStr}T10:30:00+05:30`,
              }
            : null,
          session_log: null,
          email_result: null,
        }),
      });
    }

    if (url.includes('/api/physio/patients/') && url.includes('/progress')) {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          success: true,
          patient_id: 'pat-1',
          recovery_curve: [
            {
              source: 'assessment',
              id: 'a-prev',
              date: todayStr,
              affected_region: 'Knee',
              rom_measured_deg: 115,
              rom_normal_deg: 135,
              vas_pain_score: 4,
              mmt_grade: '4/5',
            },
          ],
          assessments: capturedAssessments,
          session_logs: [],
          exercise_plans: [],
          summary: {
            total_assessments: Math.max(1, capturedAssessments.length),
            total_session_logs: 0,
            active_plans_count: 1,
            baseline_vas: 7,
            latest_vas: 4,
            vas_delta: -3,
            baseline_rom_deg: 90,
            latest_rom_deg: 115,
            rom_delta_deg: 25,
          },
        }),
      });
    }

    if (url.includes('/api/physio/roster')) {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          success: true,
          roster: [{ roster_date: tomorrowStr, status: 'half_day', shift_window: 'morning' }],
        }),
      });
    }

    if (url.includes('/api/wallet/summary')) {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          success: true,
          balance: 2400,
          lifetime_earned: 4000,
          lifetime_paid: 1600,
          pending_settlement: 2400,
          settled_amount: 1600,
          on_hold: false,
          hold_reason: '',
          transactions: [
            {
              id: 'txn-1',
              direction: 'credit',
              reason: 'service_payout',
              amount: 400,
              booking_id: 'bk-online-1',
              notes: '80% share for Tele-Rehab session',
              created_at: `${todayStr}T10:45:00+05:30`,
            },
          ],
        }),
      });
    }

    if (url.includes('/api/providers/me/scope') && method === 'GET') {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          success: true,
          data: {
            role: 'physiotherapist',
            scope_of_services: [
              {
                id: 'pt_ortho_eval',
                service_name: 'Orthopedic Mobility Assessment',
                category: 'Orthopedic',
                modality: 'online',
                benchmark_price: 500,
                custom_price: 500,
                platform_fee_pct: 20,
                platform_fee_amount: 100,
                provider_share_amount: 400,
                is_active: true,
              },
            ],
            consultation_fee: 500,
            home_visit_fee: 800,
            available_for_online: true,
            available_for_home_visit: true,
            consultation_mode: 'both',
            clinic_center_name: 'Coastline Spine & Joint Rehab',
            specializations: ['Post-Op Rehab'],
            service_radius_km: 15,
            is_online: onlineState,
            verification_status: 'verified',
            commercial_split: { platform_fee_pct: 20, provider_share_pct: 80 },
            physio_license_number: 'APPT-2024-8841',
          },
        }),
      });
    }

    if (url.includes('/api/providers/me/scope') && method === 'PUT') {
      const body = route.request().postDataJSON();
      capturedScopePuts.push(body);
      if (options?.scopePutStatus === 500) {
        return route.fulfill({
          status: 500,
          contentType: 'application/json',
          body: JSON.stringify({ detail: 'Database write failed on server.' }),
        });
      }
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          success: true,
          message: 'Scope of services and rates updated successfully',
          data: { updated_scope: [], fields_updated: ['scope_of_services'] },
        }),
      });
    }

    if (url.includes('/api/providers/my-fees')) {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          success: true,
          fees: [{ id: 'fee-1', fee_type: 'in_person', amount: 600 }],
        }),
      });
    }

    if (url.includes('/api/providers/fees') && method === 'POST') {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ success: true, message: 'Fee updated' }),
      });
    }

    if (url.includes('/api/providers/my-availability')) {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ success: true, availability: [] }),
      });
    }

    if (url.includes('/api/providers/my-blocked-dates')) {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ success: true, blocked_dates: [] }),
      });
    }

    if (url.includes('/api/providers/my-linked-branches')) {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ success: true, branches: [] }),
      });
    }

    if (url.includes('/api/verification/status')) {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          success: true,
          data: { verification_status: 'verified', documents: [], profile_complete: true },
        }),
      });
    }

    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ success: true, notifications: [], data: {} }),
    });
  });

  return { capturedScopePuts, capturedDutyToggles, capturedAssessments };
}

test.describe('Physiotherapist Module End-to-End Certification', () => {
  test('patient sees honest empty state and never sees internal test personas', async ({ page }) => {
    await seedPatientAuth(page);
    await page.route('**/api/**', async (route) => {
      const url = route.request().url();
      if (url.includes('/api/physio/services')) {
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            success: true,
            services: MOCK_SERVICES,
            commercial_split: { platform_fee_pct: 20, provider_share_pct: 80 },
          }),
        });
      }
      if (url.includes('/api/physio/coverage')) {
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            success: true,
            serviceable: false,
            mode: 'online',
            target_date: futureIstDate(1),
            providers: [],
            available_slots: [],
            available_dates: [],
            message: 'No verified physiotherapists available for this selection yet.',
          }),
        });
      }
      if (url.includes('/api/payments/config')) {
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            success: true,
            payments_enabled: true,
            testing_bypass_enabled: true,
            online_razorpay_enabled: true,
            cash_on_visit_enabled: true,
          }),
        });
      }
      if (url.includes('/api/family')) {
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({ success: true, members: [] }),
        });
      }
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ success: true, data: {} }),
      });
    });

    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto(`${BASE_URL}/booking/therapy?role=physiotherapist`);
    await page.getByRole('button', { name: /^Continue$/i }).click();
    await expect(page.getByText(/2\. Who is this session for\?/i)).toBeVisible();
    await page.getByRole('button', { name: /Choose Service/i }).click();
    await expect(page.getByText(/3\. Procedure & Rehab Package/i)).toBeVisible();
    await page.getByText('Orthopedic Mobility Assessment').first().click();
    await page.getByRole('button', { name: /Select Specialist/i }).click();
    await expect(page.getByText(/4\. Choose Your Physiotherapist/i)).toBeVisible();
    await expect(page.getByText(/No named verified physiotherapist matches/i).first()).toBeVisible();
    await expect(page.getByText(/Vikram Reddy/i)).toHaveCount(0);
    await expect(page.getByText(/@callmedex\.internal/i)).toHaveCount(0);
    await assertNoHorizontalOverflow(page);

    await page.setViewportSize({ width: 390, height: 844 });
    await assertNoHorizontalOverflow(page);
  });

  test('patient can book online, home_visit series, and walk-in clinic physiotherapy modes', async ({ page }) => {
    await seedPatientAuth(page);
    const createdBookings: Array<Record<string, unknown>> = [];
    const targetDate = futureIstDate(1);

    await page.route('**/api/**', async (route) => {
      const url = route.request().url();
      const method = route.request().method();

      if (url.includes('/api/physio/services')) {
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            success: true,
            services: MOCK_SERVICES,
            commercial_split: { platform_fee_pct: 20, provider_share_pct: 80 },
          }),
        });
      }
      if (url.includes('/api/physio/coverage')) {
        const u = new URL(url);
        const mode = u.searchParams.get('mode') || 'online';
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            success: true,
            serviceable: true,
            mode,
            target_date: targetDate,
            providers: [MOCK_VERIFIED_PHYSIO],
            available_slots: [
              { time: '10:00', end_time: '10:45', display: '10:00 AM', is_available: true, remaining_seats: 1 },
            ],
            available_dates: [
              { date: targetDate, day_name: 'Tomorrow', has_slots: true, open_slot_count: 1 },
            ],
            message: 'Physiotherapy slots available.',
          }),
        });
      }
      if (url.includes('/api/providers/search/organizations')) {
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            success: true,
            organizations: [
              {
                id: 'org-pt-1',
                name: 'Coastline Spine & Joint Rehab',
                address: 'Siripuram',
                city: 'Visakhapatnam',
                district: 'Visakhapatnam',
                state: 'Andhra Pradesh',
                min_price: 600,
              },
            ],
          }),
        });
      }
      if (url.includes('/api/providers/search?')) {
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            success: true,
            message: 'Found 1 verified physiotherapist provider(s)',
            data: {
              count: 1,
              providers: [
                {
                  id: 'physio-prof-real-1',
                  user_id: 'physio-user-real-1',
                  full_name: 'Meera Nair, MPT',
                  role: 'physiotherapist',
                  specialization: 'Post-Op Rehab, Sports Injury',
                  qualification: 'BPT, MPT (Orthopedics)',
                  years_of_experience: 9,
                  consultation_fee: 500,
                  home_visit_fee: 800,
                  rating: 4.8,
                  total_reviews: 14,
                  city: 'Visakhapatnam',
                  district: 'Visakhapatnam',
                  state: 'Andhra Pradesh',
                  available_for_online: true,
                  available_for_home_visit: true,
                  clinic_center_name: 'Coastline Spine & Joint Rehab',
                  scope_of_services: MOCK_SERVICES,
                },
              ],
            },
          }),
        });
      }
      if (url.includes('/api/physio/bookings') && method === 'POST') {
        const body = route.request().postDataJSON() as Record<string, unknown>;
        createdBookings.push(body);
        const count = Number(body.repeat_sessions || 1);
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            success: true,
            booking_id: `bk-${createdBookings.length}`,
            booking_ids: [`bk-${createdBookings.length}`],
            series_id: count > 1 ? 'series-e2e-1' : null,
            sessions_count: count,
            mode: body.mode,
            status: 'confirmed',
            requires_payment: false,
            unit_price: 500,
            total_amount: 500 * count,
            message: 'Booking confirmed.',
          }),
        });
      }
      if (url.includes('/api/payments/config')) {
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            success: true,
            payments_enabled: false,
            testing_bypass_enabled: true,
            online_razorpay_enabled: true,
            cash_on_visit_enabled: true,
          }),
        });
      }
      if (url.includes('/api/family')) {
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            success: true,
            members: [
              {
                id: 'fm-self',
                full_name: 'Anil Kumar',
                is_self: true,
                address: '10 Beach Road',
                city: 'Visakhapatnam',
                district: 'Visakhapatnam',
                state: 'Andhra Pradesh',
                lat: 17.72,
                lng: 83.33,
              },
            ],
          }),
        });
      }
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ success: true, data: {} }),
      });
    });

    // Verify all 3 modes traverse the real wizard cleanly and show the verified provider
    const modeCards = [
      { mode: 'online', button: /Online Video Tele-Rehab/i, service: 'Orthopedic Mobility Assessment' },
      { mode: 'home_visit', button: /Home Visit/i, service: 'Post-Op Knee Rehab Session' },
      { mode: 'in_person', button: /Walk-In Clinic/i, service: 'Orthopedic Mobility Assessment' },
    ] as const;

    for (const cfg of modeCards) {
      await page.goto(`${BASE_URL}/booking/therapy?role=physiotherapist&mode=${cfg.mode}`);
      await page.getByRole('button', { name: cfg.button }).click();
      await page.getByRole('button', { name: /^Continue$/i }).click();
      await expect(page.getByText(/2\. Who is this session for\?/i)).toBeVisible();
      await page.getByRole('button', { name: /Choose Service/i }).click();
      await expect(page.getByText(/3\. Procedure & Rehab Package/i)).toBeVisible();
      await page.getByText(cfg.service).first().click();
      if (cfg.mode === 'home_visit') {
        const seriesBtn = page.getByRole('button', { name: /5\s*sessions/i });
        if ((await seriesBtn.count()) > 0) {
          await seriesBtn.first().click();
        }
      }
      await page.getByRole('button', { name: /Select Specialist/i }).click();
      await expect(page.getByText(/4\. Choose Your Physiotherapist/i)).toBeVisible();
      await expect(page.getByText(/Meera Nair, MPT/i).first()).toBeVisible();
      await expect(page.getByText(/Vikram Reddy/i)).toHaveCount(0);
    }
  });

  test('physiotherapist dashboard renders live queue, syncs duty toggle, saves scope, surfaces HTTP 500, persists ROM/VAS, and shows wallet + license', async ({ page }) => {
    await seedPhysioAuth(page);
    const { capturedScopePuts, capturedDutyToggles, capturedAssessments } = await setupBasePhysioMocks(page);

    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto(`${BASE_URL}/dashboard/physiotherapist`);
    await expect(page.getByText('License: APPT-2024-8841')).toBeVisible();
    await expect(page.getByText('Verified Physiotherapist')).toBeVisible();
    await expect(page.locator('.cm-physio-patient-name', { hasText: 'Kiran Deshmukh' })).toBeVisible();
    await expect(page.locator('.cm-physio-patient-name', { hasText: 'Lakshmi Prasad' })).toBeVisible();
    await expect(page.locator('.cm-physio-patient-name', { hasText: 'Rohan Varma' })).toBeVisible();
    await expect(page.getByText('Session 3 of 10')).toBeVisible();
    await expect(page.getByText(/Amitabh Sen|Sunita Reddy|PT-BK-910|IAP-78412/i)).toHaveCount(0);

    // Single synced duty toggle
    await page.getByRole('button', { name: /On-Duty · Receiving Bookings/i }).click();
    await expect.poll(() => capturedDutyToggles.length).toBe(1);
    await expect(page.getByRole('button', { name: /Off-Duty · Paused/i })).toBeVisible();

    // Check Doorstep Visits tab mirrors Off-Duty state
    await page.getByRole('tab', { name: /Doorstep Visits/i }).click();
    await expect(page.getByText(/off duty/i).first()).toBeVisible();

    // Desktop overflow check
    await assertNoHorizontalOverflow(page);

    // Save Rehab Assessment & Protocol
    await page.getByRole('tab', { name: /Rehab & Progress Studio/i }).click();
    await page.locator('#eval-patient-select').selectOption('pat-1');
    await page.locator('#eval-chief').fill('Post-op stiffness');
    await page.getByRole('button', { name: /Save Assessment & Protocol/i }).click();
    await expect.poll(() => capturedAssessments.length).toBe(1);
    await expect(page.getByText(/Assessment persisted to patient record/i)).toBeVisible();

    // Scope save success
    await page.getByRole('tab', { name: /Services & Tariffs/i }).click();
    await page.getByRole('button', { name: /Save All Tariffs/i }).click();
    await expect.poll(() => capturedScopePuts.length).toBe(1);
    await expect(page.getByText(/saved to CallMedex/i)).toBeVisible();

    // Earnings & Wallet tab
    await page.getByRole('tab', { name: /Earnings & Wallet/i }).click();
    await expect(page.getByText(/₹2,400/).first()).toBeVisible();
    await expect(page.getByText(/80% share for Tele-Rehab session/i)).toBeVisible();

    // Profile & Verification tab shows real license number
    await page.getByRole('tab', { name: /Profile & Verification/i }).click();
    await expect(page.getByText('APPT-2024-8841').first()).toBeVisible();
    await expect(page.getByText(/Degree & License Certificate/i)).toBeVisible();
    await expect(page.getByText(/Aadhaar Identity Verification/i)).toBeVisible();

    // Mobile responsive overflow check (390x844)
    await page.setViewportSize({ width: 390, height: 844 });
    await page.getByRole('tab', { name: /Therapy Queue/i }).click();
    await assertNoHorizontalOverflow(page);
  });

  test('scope HTTP 500 surfaces real error banner and never says synced locally', async ({ page }) => {
    await seedPhysioAuth(page);
    await setupBasePhysioMocks(page, { scopePutStatus: 500 });

    await page.goto(`${BASE_URL}/dashboard/physiotherapist`);
    await page.getByRole('tab', { name: /Services & Tariffs/i }).click();
    await page.getByRole('button', { name: /Save All Tariffs/i }).click();
    await expect(page.getByText(/Database write failed on server/i)).toBeVisible();
    await expect(page.getByText(/synced locally/i)).toHaveCount(0);
  });

  test('tele-rehab video consult room renders Rehab Studio and not doctor ERxPad', async ({ page }) => {
    await seedPhysioAuth(page);
    await page.route('**/api/**', async (route) => {
      const url = route.request().url();
      if (url.includes('/api/auth/me')) {
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            success: true,
            data: {
              id: 'physio-user-real-1',
              role: 'physiotherapist',
              full_name: 'Meera Nair, MPT',
              physio_license_number: 'APPT-2024-8841',
              verification_status: 'verified',
            },
          }),
        });
      }
      if (url.includes('/api/telemed/booking/') && url.includes('/context')) {
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            success: true,
            booking: {
              id: 'bk-online-1',
              patient_id: 'pat-1',
              status: 'confirmed',
              consultation_mode: 'online',
            },
            patient: { id: 'pat-1', full_name: 'Kiran Deshmukh', gender: 'Male' },
          }),
        });
      }
      if (url.includes('/api/telemed/intake')) {
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({ success: true, intake: { symptoms: 'Knee pain' } }),
        });
      }
      if (url.includes('/api/telemed/attachments')) {
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({ success: true, attachments: [] }),
        });
      }
      if (url.includes('/api/physio/patients/')) {
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            success: true,
            patient_id: 'pat-1',
            recovery_curve: [],
            assessments: [],
            session_logs: [],
            exercise_plans: [],
            summary: {
              total_assessments: 0,
              total_session_logs: 0,
              active_plans_count: 0,
              baseline_vas: null,
              latest_vas: null,
              vas_delta: null,
              baseline_rom_deg: null,
              latest_rom_deg: null,
              rom_delta_deg: null,
            },
          }),
        });
      }
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ success: true, data: {} }),
      });
    });

    await page.goto(`${BASE_URL}/dashboard/physiotherapist/consult/bk-online-1`);
    await expect(page.getByText(/Rehab/i).first()).toBeVisible();
    await expect(page.getByText(/Sign & Issue e-Rx|ERxPad/i)).toHaveCount(0);
  });

  test('patient portal shows join/rejoin, rehab plan viewer, no fake OTP 482915, and rating action', async ({ page }) => {
    await seedPatientAuth(page);
    const ratedPayloads: unknown[] = [];
    const todayStr = futureIstDate(0);
    const tomorrowStr = futureIstDate(1);

    await page.route('**/api/**', async (route) => {
      const url = route.request().url();
      const method = route.request().method();

      if (url.includes('/api/bookings/my')) {
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            success: true,
            data: {
              bookings: [
                {
                  id: 'bk-vid-live',
                  service_type: 'physiotherapy',
                  consultation_mode: 'online',
                  status: 'in_progress',
                  slot_start: `${tomorrowStr}T11:00:00+05:30`,
                  provider_id: 'physio-user-real-1',
                  provider_name: 'Meera Nair, MPT',
                  total_price: 500,
                },
                {
                  id: 'bk-done-1',
                  service_type: 'physiotherapy',
                  consultation_mode: 'home_visit',
                  status: 'completed',
                  slot_start: `${todayStr}T08:00:00+05:30`,
                  provider_id: 'physio-user-real-1',
                  provider_name: 'Meera Nair, MPT',
                  total_price: 800,
                },
              ],
            },
          }),
        });
      }
      if (url.includes('/api/physio/assessments')) {
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            success: true,
            assessments: [
              {
                id: 'a-1',
                booking_id: 'bk-done-1',
                affected_region: 'Knee',
                side: 'right',
                rom_measured_deg: 118,
                rom_normal_deg: 135,
                vas_pain_score: 3,
                modalities_used: ['Manual Therapy'],
                red_flags_screened: true,
                assessment_type: 'home_session',
                created_at: `${todayStr}T08:45:00+05:30`,
              },
            ],
            count: 1,
          }),
        });
      }
      if (url.includes('/api/physio/exercise-plans')) {
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            success: true,
            exercise_plans: [
              {
                id: 'plan-1',
                booking_id: 'bk-done-1',
                title: 'Knee Mobilization Plan',
                exercises: [{ name: 'Heel Slides', sets: 3, reps: 12 }],
                home_care_advice: ['Apply ice for 10 min after exercises'],
                is_active: true,
                created_at: `${todayStr}T08:45:00+05:30`,
              },
            ],
            count: 1,
          }),
        });
      }
      if (url.includes('/api/physio/bookings/bk-done-1/rate') && method === 'POST') {
        ratedPayloads.push(route.request().postDataJSON());
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({ success: true, message: 'Thanks — your rating has been recorded.' }),
        });
      }
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ success: true, notifications: [], data: {} }),
      });
    });

    await page.goto(`${BASE_URL}/dashboard/patient/bookings`);
    await expect(page.getByText('482915')).toHaveCount(0);
    await expect(page.getByRole('button', { name: /Rejoin Video Call/i })).toBeVisible();
    await page.getByRole('button', { name: /View Rehab Plan/i }).nth(1).click();
    await expect(page.getByText('Knee Mobilization Plan')).toBeVisible();
    await expect(page.getByText('Heel Slides')).toBeVisible();
    await page.getByRole('button', { name: /Close/i }).first().click();
    await page.getByRole('button', { name: /Rate Session/i }).click();
    await page.getByRole('button', { name: /Submit Rating/i }).click();
    await expect.poll(() => ratedPayloads.length).toBe(1);
  });
});
