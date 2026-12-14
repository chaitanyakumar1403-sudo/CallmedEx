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

const resolvedExecPath = resolveChromiumExecutable();
if (resolvedExecPath) {
  test.use({ launchOptions: { executablePath: resolvedExecPath } });
}

async function attachErrorCollectors(page: Page) {
  const consoleErrors: string[] = [];
  const pageErrors: string[] = [];
  page.on('console', (msg) => {
    if (msg.type() === 'error') {
      consoleErrors.push(msg.text());
    }
  });
  page.on('pageerror', (err) => {
    pageErrors.push(err.message);
  });
  return { consoleErrors, pageErrors };
}

async function assertNoHorizontalOverflow(page: Page) {
  const dims = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    clientWidth: document.documentElement.clientWidth,
  }));
  expect(dims.scrollWidth).toBeLessThanOrEqual(dims.clientWidth);
}

async function mockDoctorApis(page: Page) {
  await page.addInitScript(() => {
    localStorage.setItem('token', 'test-doctor-token');
    localStorage.setItem(
      'user',
      JSON.stringify({
        id: 'doc-1',
        role: 'doctor',
        full_name: 'Dr. Kavita Rao',
        email: 'kavita@callmedex.in',
      })
    );
  });

  // Fallback for any background dashboard calls (notifications, etc.)
  await page.route('**/api/**', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ success: true, notifications: [], data: {} }),
    });
  });

  await page.route('**/api/communications/notifications*', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ success: true, notifications: [], unread_count: 0 }),
    });
  });

  await page.route('**/api/auth/me', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        success: true,
        data: {
          id: 'doc-1',
          role: 'doctor',
          full_name: 'Dr. Kavita Rao',
          qualification: 'MD (General Medicine)',
          registration_number: 'APMC-44821',
          medical_reg_number: 'APMC-44821',
          verification_status: 'verified',
          is_verified: true,
          email: 'kavita@callmedex.in',
        },
      }),
    });
  });

  await page.route('**/api/health', async (route) => {
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ok: true }) });
  });

  await page.route('**/api/telemed/active', async (route) => {
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ success: true, consultations: [] }) });
  });

  await page.route('**/api/telemed/prescriptions*', async (route) => {
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ success: true, prescriptions: [] }) });
  });

  await page.route('**/api/bookings/provider-bookings*', async (route) => {
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ success: true, data: { bookings: [] } }) });
  });

  await page.route('**/api/payments/my-earnings', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ success: true, total_earned: 0, settled: 0, pending_settlement: 0, transactions: [] }),
    });
  });

  await page.route('**/api/providers/my-fees', async (route) => {
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ success: true, fees: [] }) });
  });

  await page.route('**/api/marketplace/tests/search*', async (route) => {
    const url = new URL(route.request().url());
    const limitParam = url.searchParams.get('limit');
    const q = (url.searchParams.get('q') || '').toLowerCase();
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        success: true,
        query: q,
        limit: limitParam,
        tests: q.includes('xray')
          ? [
              {
                id: 'remote-xray-1',
                name: 'X-Ray Chest Portable AP (Partner)',
                category: 'imaging',
                sub_category: 'xray',
                reference_offer_price: 650,
              },
            ]
          : [
              {
                id: 'remote-extra-1',
                name: q.includes('blood') ? 'Complete Blood Picture (Remote Partner)' : 'Special Biomarker Assay',
                category: 'lab_test',
                sub_category: 'blood_test',
                reference_offer_price: 450,
              },
            ],
      }),
    });
  });

  await page.route('**/api/telemed/parse-rx-draft', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        success: true,
        diagnosis: 'Acute Pharyngitis (J02.9)',
        medicines: [
          {
            generic_name: 'Amoxicillin + Clavulanic Acid 625mg',
            form: 'Tablet',
            route: 'Oral',
            dosage: '1 tablet',
            frequency: 'BD (Twice daily)',
            duration: '5 days',
            instructions: 'After meals',
          },
          {
            generic_name: 'Ceftriaxone 1g',
            form: 'Injection',
            route: 'IV',
            dosage: '1 vial',
            frequency: 'Stat (Single dose)',
            duration: '1 day',
            instructions: 'Slow IV infusion',
          },
        ],
        lab_tests: ['Complete Blood Count (CBC)', 'C-Reactive Protein (CRP)'],
        clinical_notes: 'Maintain hydration.',
        advice: ['Warm saline gargles'],
        followup_in_days: 5,
      }),
    });
  });

  await page.route('**/api/telemed/end', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ success: true }),
    });
  });

  await page.route('**/api/telemed/finalize', async (route) => {
    const body = route.request().postDataJSON() || {};
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        success: true,
        email_dispatched: Boolean(body.send_email),
        ai_analysis: {
          diagnosis: body.diagnosis || 'Acute Pharyngitis (J02.9)',
          summary: body.clinical_notes || 'Clinical video consultation completed.',
          medicines: body.medicines || [],
          lab_tests: body.lab_tests || [],
          advice: body.advice || [],
          followup_in_days: body.followup_in_days ?? 5,
        },
      }),
    });
  });

  await page.route('**/api/telemed/booking/booking-active-1/context', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        success: true,
        booking: {
          id: 'booking-active-1',
          patient_id: 'pat-1',
          notes: 'Fever & sore throat for 2 days',
        },
        patient: {
          id: 'pat-1',
          name: 'Aarav Sharma',
          email: 'aarav.sharma.very.long.email.address.test@callmedex.example.com',
          mobile: '9876543210',
          age: 34,
          gender: 'male',
        },
        timing: {
          slot_display_ist: 'Today, 4:00 PM – 4:30 PM IST',
        },
        consultation_id: 'consult-active-1',
        room_url: 'about:blank',
        intake: {
          symptoms: 'High fever and throat pain since yesterday',
          duration: '2 days',
          pain_score: 6,
          allergies: 'Penicillin',
          active_medications: 'Paracetamol 500mg SOS',
          vitals: { bp: '122/80', pulse: '88', temp: '101.2', spo2: '98' },
        },
        attachments: [
          {
            id: 'att-1',
            title: 'Previous CBC Report.pdf',
            mime_type: 'application/pdf',
            signed_url: 'https://example.com/cbc.pdf',
          },
        ],
        ehr: { past_consultations: [], lab_reports: [], ai_analyses: [] },
      }),
    });
  });

  await page.route('**/api/telemed/start', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        success: true,
        consultation_id: 'consult-active-1',
        video_url: 'about:blank',
        meeting_token: 'mock-host-token',
      }),
    });
  });

  await page.route('**/api/telemed/patient/*/ehr', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ success: true, past_consultations: [], lab_reports: [], ai_analyses: [] }),
    });
  });
}

test.describe('Telemedicine e-Rx, Catalog Search & Mobile Alignment', () => {
  test('1. ERxPad broad lab search & category counts on Doctor e-Rx Studio (Desktop + Mobile)', async ({ page }) => {
    const { consoleErrors, pageErrors } = await attachErrorCollectors(page);
    await mockDoctorApis(page);

    let capturedSearchLimit: string | null = null;
    page.on('request', (req) => {
      if (req.url().includes('/api/marketplace/tests/search')) {
        capturedSearchLimit = new URL(req.url()).searchParams.get('limit');
      }
    });

    for (const vp of [
      { width: 1440, height: 900 },
      { width: 390, height: 844 },
    ]) {
      await page.setViewportSize(vp);
      await page.goto('http://localhost:3000/dashboard/doctor', { waitUntil: 'networkidle' });

      // Navigate to e-Prescription Pad tab
      await page.getByRole('tab', { name: /e-Prescription Pad/i }).click();
      await expect(page.getByTestId('erx-lab-match-count')).toBeVisible();

      // Default 'all' category must show ALL deduplicated catalog tests (701) matching the chip count
      await expect(page.getByRole('button', { name: 'All Services (701)' })).toBeVisible();
      const allCountText = await page.getByTestId('erx-lab-match-count').textContent();
      const allMatch = allCountText?.match(/Showing\s+(\d+)\s+matching\s+test/i);
      expect(allMatch).toBeTruthy();
      const allTotal = Number(allMatch![1]);
      expect(allTotal).toBe(701);

      // Select 'Blood & Lab Tests (481)' and confirm all 481 unique blood tests are displayed (matching chip label)
      await page.getByRole('button', { name: 'Blood & Lab Tests (481)' }).click();
      const bloodText = await page.getByTestId('erx-lab-match-count').textContent();
      const bloodMatch = bloodText?.match(/Showing\s+(\d+)\s+matching\s+test/i);
      expect(bloodMatch).toBeTruthy();
      expect(Number(bloodMatch![1])).toBe(481);

      // Select 'Digital X-Rays (61)' and search 'xray' — verify remote partner test with sub_category='xray' normalizes to 'xrays' and appears!
      await page.getByRole('button', { name: /Digital X-Rays/i }).click();
      const searchInput = page.getByPlaceholder(/Search any CallMedex lab test or scan/i);
      await searchInput.fill('xray');
      await expect(page.getByText('X-Ray Chest Portable AP (Partner)')).toBeVisible();

      // Switch back to All Services and perform broad search 'blood' (>400 matches across catalog, verifying no 100/120 cap)
      await page.getByRole('button', { name: /All Services/i }).click();
      await searchInput.fill('blood');

      // Wait for debounced remote search to fire with limit=250
      await expect.poll(() => capturedSearchLimit).toBe('250');

      const searchCountText = await page.getByTestId('erx-lab-match-count').textContent();
      const searchMatch = searchCountText?.match(/Showing\s+(\d+)\s+matching\s+test/i);
      expect(searchMatch).toBeTruthy();
      expect(Number(searchMatch![1])).toBeGreaterThan(400);

      // Clear search and verify spinner clears cleanly
      await searchInput.fill('');
      await expect(page.getByText('Searching catalog...')).toHaveCount(0);

      // Add a medicine, an injection, and test Dictate/Parse Rx (only once on desktop)
      if (vp.width === 1440) {
        const medInput = page.getByPlaceholder(/Generic name & strength/i);
        await medInput.fill('Paracetamol 650mg');
        await page.getByRole('button', { name: /Add to Rx/i }).click();

        await page.getByLabel('Formulation type').selectOption('Injection');
        await page.getByPlaceholder(/Injection & strength/i).fill('Ceftriaxone 1g');
        await page.getByRole('button', { name: /Add to Rx/i }).click();

        await expect(page.getByText('1. Paracetamol 650mg')).toBeVisible();
        await expect(page.getByText('2. Ceftriaxone 1g')).toBeVisible();

        // Parse dictated / pasted Rx draft with multiple meds + injection + labs
        await page.getByRole('button', { name: /Type \/ Paste Rx/i }).click();
        await page.getByPlaceholder(/Example:/i).fill('Tab Augmentin 625mg BD 5d\nInj Ceftriaxone 1g IV Stat\nLabs: CBC, CRP');
        await page.getByRole('button', { name: /Parse & Add to Rx/i }).click();
        await expect(page.getByText('3. Amoxicillin + Clavulanic Acid 625mg')).toBeVisible();
        await expect(page.getByText('4. Ceftriaxone 1g')).toBeVisible();
      }

      await assertNoHorizontalOverflow(page);
    }

    expect(pageErrors).toEqual([]);
    expect(consoleErrors).toEqual([]);
  });

  test('2. Doctor Consultation Cockpit staging, active room & finalized e-Rx view on 390px mobile & desktop', async ({ page }) => {
    const { consoleErrors, pageErrors } = await attachErrorCollectors(page);
    await mockDoctorApis(page);

    // Mobile 390x844 staging verification (including long email wrapping)
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto('http://localhost:3000/dashboard/doctor/consult/booking-active-1', { waitUntil: 'networkidle' });

    await expect(page.getByText('Aarav Sharma')).toBeVisible();
    await expect(page.getByText('Previous CBC Report.pdf')).toBeVisible();
    const enterBtn = page.getByRole('button', { name: /Enter Room/i });
    await expect(enterBtn).toBeVisible();

    const btnBox = await enterBtn.boundingBox();
    expect(btnBox).not.toBeNull();
    expect(btnBox!.x).toBeGreaterThanOrEqual(0);
    expect(btnBox!.x + btnBox!.width).toBeLessThanOrEqual(390);
    await assertNoHorizontalOverflow(page);

    // Desktop 1440x900 staging + enter room + Digital e-Rx Pad + Files & EHR verification
    await page.setViewportSize({ width: 1440, height: 900 });
    await enterBtn.click();
    await page.getByRole('button', { name: /Files & EHR/i }).click();
    await expect(page.getByText('High fever and throat pain since yesterday')).toBeVisible();
    await expect(page.getByText('Previous CBC Report.pdf')).toBeVisible();

    await page.getByRole('button', { name: /Digital e-Rx Pad/i }).click();
    await expect(page.getByTestId('erx-lab-match-count')).toBeVisible();
    await page.getByPlaceholder(/Generic name & strength/i).fill('Azithromycin 500mg');
    await page.getByRole('button', { name: /Add to Rx/i }).click();
    await assertNoHorizontalOverflow(page);

    // Also verify active room on mobile 390x844
    await page.setViewportSize({ width: 390, height: 844 });
    await assertNoHorizontalOverflow(page);

    // Conclude call & verify VIEW 3 (Finalized e-Rx & Email Dispatch) on both Mobile & Desktop
    await page.getByRole('button', { name: /Conclude Call & Issue e-Rx/i }).click();
    await expect(page.getByText(/Dispatch Official NMC-Compliant e-Prescription/i)).toBeVisible();
    await expect(page.getByText('1. Azithromycin 500mg')).toBeVisible();
    await assertNoHorizontalOverflow(page);

    await page.setViewportSize({ width: 1440, height: 900 });
    await assertNoHorizontalOverflow(page);

    expect(pageErrors).toEqual([]);
    expect(consoleErrors).toEqual([]);
  });

  test('3. Patient Bookings slot_end + 60m cutoff & reliable View e-Rx matching (Desktop + Mobile)', async ({ page }) => {
    const { consoleErrors, pageErrors } = await attachErrorCollectors(page);

    const now = Date.now();
    const thirtyMinsAgo = new Date(now - 30 * 60 * 1000).toISOString();
    const sixtyMinsAgo = new Date(now - 60 * 60 * 1000).toISOString();
    const ninetyMinsAgo = new Date(now - 90 * 60 * 1000).toISOString();
    const twoHoursAgo = new Date(now - 120 * 60 * 1000).toISOString();
    const twoHoursLater = new Date(now + 120 * 60 * 1000).toISOString();

    await page.addInitScript(() => {
      localStorage.setItem('token', 'test-patient-token');
      localStorage.setItem(
        'user',
        JSON.stringify({ id: 'pat-1', role: 'patient', full_name: 'Aarav Sharma', email: 'aarav@example.com' })
      );
    });

    await page.route('**/api/**', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ success: true, notifications: [], unread_count: 0, data: {} }),
      });
    });

    await page.route('**/api/auth/me', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          success: true,
          data: { id: 'pat-1', role: 'patient', full_name: 'Aarav Sharma', email: 'aarav@example.com' },
        }),
      });
    });

    await page.route('**/api/bookings/my', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          success: true,
          data: {
            bookings: [
              {
                id: 'b-within-grace',
                service_type: 'video_consult',
                consultation_mode: 'online',
                provider_id: 'doc-1',
                consultation_id: 'c-linked-consult',
                status: 'confirmed',
                slot_start: sixtyMinsAgo,
                slot_end: thirtyMinsAgo,
                notes: 'Doctor: Dr. Kavita Rao · Grace window test',
              },
              {
                id: 'b-past-grace',
                service_type: 'video_consult',
                consultation_mode: 'online',
                provider_id: 'doc-1',
                status: 'confirmed',
                slot_start: twoHoursAgo,
                slot_end: ninetyMinsAgo,
                notes: 'Doctor: Dr. Meera Nair · Past grace test',
              },
              {
                id: 'b-upcoming',
                service_type: 'video_consult',
                consultation_mode: 'online',
                provider_id: 'doc-1',
                status: 'confirmed',
                slot_start: twoHoursLater,
                notes: 'Doctor: Dr. Arjun Verma · Upcoming test',
              },
            ],
          },
        }),
      });
    });

    await page.route('**/api/telemed/prescriptions*', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          success: true,
          prescriptions: [
            {
              id: 'rx-1',
              consultation_id: 'c-linked-consult',
              booking_id: '',
              doctor_name: 'Dr. Kavita Rao',
              diagnosis: 'Acute Pharyngitis',
              medicines: [
                { generic_name: 'Paracetamol 650mg', form: 'Tablet', route: 'Oral', dosage: '1 tab', frequency: 'TID', duration: '3 days', instructions: 'After food' },
              ],
              lab_tests: ['CBC'],
              created_at: new Date().toISOString(),
            },
            {
              id: 'rx-2',
              consultation_id: 'c-other',
              booking_id: 'b-past-grace',
              doctor_name: 'Dr. Meera Nair',
              diagnosis: 'Viral Fever',
              medicines: [
                { generic_name: 'Ceftriaxone 1g', form: 'Injection', route: 'IV', dosage: '1 vial', frequency: 'Stat', duration: '1 day', instructions: 'Slow IV' },
              ],
              lab_tests: ['CRP'],
              created_at: new Date().toISOString(),
            },
          ],
        }),
      });
    });

    for (const vp of [
      { width: 1440, height: 900 },
      { width: 390, height: 844 },
    ]) {
      await page.setViewportSize(vp);
      await page.goto('http://localhost:3000/dashboard/patient/bookings', { waitUntil: 'networkidle' });

      const cards = page.locator('article.cm-pbk-card');
      await expect(cards).toHaveCount(3);

      // Card 0: slot_end 30m ago -> within slot_end + 60m -> MUST show Join / Upload Reports AND View e-Rx (via consultation_id)
      const cardGrace = cards.nth(0);
      await expect(cardGrace.getByRole('button', { name: /Join \/ Upload Reports/i })).toBeVisible();
      await expect(cardGrace.getByRole('button', { name: /View e-Rx/i })).toBeVisible();

      // Card 1: slot_end 90m ago -> past slot_end + 60m -> MUST NOT show Join / Upload Reports, MUST show View e-Rx (via booking_id)
      const cardPast = cards.nth(1);
      await expect(cardPast.getByRole('button', { name: /Join \/ Upload Reports/i })).toHaveCount(0);
      await expect(cardPast.getByRole('button', { name: /View e-Rx/i })).toBeVisible();

      // Card 2: upcoming -> MUST show Join / Upload Reports
      const cardUpcoming = cards.nth(2);
      await expect(cardUpcoming.getByRole('button', { name: /Join \/ Upload Reports/i })).toBeVisible();

      // Click View e-Rx on card 0 and verify modal opens
      await cardGrace.getByRole('button', { name: /View e-Rx/i }).click();
      await expect(page.getByText('Acute Pharyngitis')).toBeVisible();
      await page.getByRole('button', { name: /Close/i }).first().click();

      await assertNoHorizontalOverflow(page);

      // Also verify Patient Reports e-Prescription section renders cleanly on Desktop + Mobile
      await page.goto('http://localhost:3000/dashboard/patient/reports', { waitUntil: 'networkidle' });
      await expect(page.getByText('Consultation E-Prescriptions')).toBeVisible();
      await expect(page.getByText('Acute Pharyngitis')).toBeVisible();
      await assertNoHorizontalOverflow(page);
    }

    expect(pageErrors).toEqual([]);
    expect(consoleErrors).toEqual([]);
  });

  test('4. Patient Pre-Call Lobby & In-Room Reports/Concerns Drawer (Desktop + Mobile)', async ({ page }) => {
    const { consoleErrors, pageErrors } = await attachErrorCollectors(page);

    await page.addInitScript(() => {
      localStorage.setItem('token', 'test-patient-token');
      localStorage.setItem(
        'user',
        JSON.stringify({ id: 'pat-1', role: 'patient', full_name: 'Aarav Sharma', email: 'aarav@example.com' })
      );
    });

    await page.route('**/api/**', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ success: true, data: {}, notifications: [] }),
      });
    });

    await page.route('**/api/auth/me', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          success: true,
          data: { id: 'pat-1', role: 'patient', full_name: 'Aarav Sharma', email: 'aarav@example.com' },
        }),
      });
    });

    await page.route('**/api/telemed/booking/booking-lobby-1/context', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          success: true,
          booking: { id: 'booking-lobby-1', total_price: 500 },
          doctor: { id: 'doc-1', name: 'Dr. Kavita Rao', specialization: 'General Medicine' },
          timing: { can_join_now: true, window_status: 'open', slot_display_ist: 'Today, 5:00 PM IST' },
          intake: null,
          attachments: [],
        }),
      });
    });

    await page.route('**/api/telemed/attachments', async (route) => {
      if (route.request().method() === 'POST') {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            success: true,
            attachment: {
              id: 'att-uploaded-1',
              category: 'prescription',
              title: 'Prior Apollo Rx.png',
              notes: 'Taken last month',
              mime_type: 'image/png',
              signed_url: 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==',
            },
          }),
        });
        return;
      }
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ success: true, attachments: [] }) });
    });

    await page.route('**/api/telemed/pre-intake', async (route) => {
      const body = route.request().postDataJSON() || {};
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          success: true,
          intake: {
            symptoms: body.symptoms,
            duration: body.duration,
            pain_score: body.pain_score,
            active_medications: body.active_medications,
            allergies: body.allergies,
            vitals: body.vitals || {},
          },
        }),
      });
    });

    await page.route('**/api/telemed/start', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          success: true,
          consultation_id: 'consult-lobby-1',
          video_url: 'about:blank',
          room_name: 'cmx-lobby1',
          provider: 'jitsi',
        }),
      });
    });

    await page.route('**/api/telemed/join/*', async (route) => {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ success: true }) });
    });

    for (const vp of [
      { width: 1440, height: 900 },
      { width: 390, height: 844 },
    ]) {
      await page.setViewportSize(vp);
      await page.goto('http://localhost:3000/consultation/doc-1?booking_id=booking-lobby-1&name=Dr.%20Kavita%20Rao', {
        waitUntil: 'networkidle',
      });

      await expect(page.getByText('Ready to Meet Dr. Kavita Rao')).toBeVisible();

      // Upload prescription photo in pre-call lobby
      const fileInput = page.locator('input[type="file"]').first();
      await fileInput.setInputFiles({
        name: 'rx-photo.png',
        mimeType: 'image/png',
        buffer: Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0x00, 0x00, 0x00, 0x0d]),
      });
      await expect(page.getByText('Prior Apollo Rx.png', { exact: true })).toBeVisible();

      // Save patient concerns & vitals
      await page.getByRole('button', { name: /Your Concerns & Vitals/i }).click();
      await page.getByPlaceholder(/Describe what you are experiencing/i).fill('High fever and dry cough');
      await page.getByRole('button', { name: /Save & Share with Doctor/i }).click();
      await expect(page.getByText(/Shared your concerns & vitals with Dr\. Kavita Rao/i)).toBeVisible();
      await assertNoHorizontalOverflow(page);

      // Join Video Consultation -> NMC Consent -> In-Call VideoRoom -> Open Reports drawer
      if (vp.width === 390) {
        await page.getByRole('button', { name: /Join Video Consultation/i }).click();
        await page.getByRole('checkbox', { name: /I have read and agree/i }).check();
        await page.getByRole('button', { name: /I Agree & Join Call/i }).click();

        await expect(page.locator('.video-room')).toBeVisible();
        await page.getByRole('button', { name: /Reports \(1\)/i }).click();
        await expect(page.getByText(/Share Prescriptions, Reports & Concerns/i)).toBeVisible();
        await expect(page.getByText('Prior Apollo Rx.png', { exact: true })).toBeVisible();
        await assertNoHorizontalOverflow(page);
      }
    }

    expect(pageErrors).toEqual([]);
    expect(consoleErrors).toEqual([]);
  });
});
