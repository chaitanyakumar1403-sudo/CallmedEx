"""
End-to-End Telemedicine & Daily.co Production Flow Test Suite.
Covers:
  1. Daily.co REST room creation + already-exists idempotent reuse + role-scoped meeting tokens
  2. Single shared room reuse per booking_id across patient & doctor
  3. Non-participant access rejection (403)
  4. Scheduled slot timing window gating (T-15m vs too_early vs testing bypass)
  5. Pre-consultation staged reminders (day_of, 60m_before, 15m_before) idempotency
  6. Consultation finalization updating linked booking status -> completed
"""
from datetime import datetime, timezone, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from fastapi import HTTPException


class InMemTable:
    def __init__(self, rows):
        self.rows = rows
        self._filtered = list(rows)
        self._op = "select"
        self._payload = None

    def select(self, *args, **kwargs):
        self._op = "select"
        return self

    def eq(self, col, val):
        self._filtered = [r for r in self._filtered if r.get(col) == val]
        return self

    def in_(self, col, vals):
        val_set = set(vals)
        self._filtered = [r for r in self._filtered if r.get(col) in val_set]
        return self

    def order(self, col, desc=False):
        self._filtered = sorted(self._filtered, key=lambda r: r.get(col) or "", reverse=desc)
        return self

    def limit(self, n):
        self._filtered = self._filtered[:n]
        return self

    def insert(self, payload):
        self._op = "insert"
        self._payload = dict(payload)
        return self

    def update(self, payload):
        self._op = "update"
        self._payload = dict(payload)
        return self

    def execute(self):
        if self._op == "insert":
            self.rows.append(self._payload)
            return type("R", (), {"data": [self._payload]})()
        if self._op == "update":
            for r in self._filtered:
                r.update(self._payload)
            return type("R", (), {"data": list(self._filtered)})()
        return type("R", (), {"data": list(self._filtered)})()


class FakeSB:
    def __init__(self, users=None, doctors=None, bookings=None, consultations=None, notifications=None):
        self.tables = {
            "users": users or [],
            "doctors": doctors or [],
            "bookings": bookings or [],
            "consultations": consultations or [],
            "notifications": notifications or [],
        }

    def table(self, name):
        return InMemTable(self.tables.setdefault(name, []))


@pytest.mark.asyncio
async def test_daily_room_idempotent_creation_and_role_tokens(monkeypatch):
    from app.services.telemedicine import TelemedicineService

    monkeypatch.setattr("app.services.telemedicine.settings.DAILY_API_KEY", "daily-test-secret")
    monkeypatch.setattr("app.services.telemedicine.settings.APP_ENV", "production")

    calls = []

    class MockClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, url, json=None, headers=None):
            calls.append(("POST", url, json))
            if url.endswith("/v1/rooms") and len([c for c in calls if c[1].endswith("/v1/rooms")]) == 1:
                return MagicMock(status_code=200, json=lambda: {"url": "https://callmedex.daily.co/cmx-room1", "name": "cmx-room1"})
            if url.endswith("/v1/rooms"):
                return MagicMock(status_code=400, text='{"error":"room already exists"}')
            if url.endswith("/v1/rooms/cmx-room1"):
                return MagicMock(status_code=200, json=lambda: {"url": "https://callmedex.daily.co/cmx-room1", "name": "cmx-room1"})
            if url.endswith("/v1/meeting-tokens"):
                is_owner = json["properties"]["is_owner"]
                tok = "owner-tok" if is_owner else "patient-tok"
                return MagicMock(status_code=200, json=lambda: {"token": tok})
            return MagicMock(status_code=404, text="not found")

        async def get(self, url, headers=None):
            calls.append(("GET", url, None))
            return MagicMock(status_code=200, json=lambda: {"url": "https://callmedex.daily.co/cmx-room1", "name": "cmx-room1"})

    with patch("httpx.AsyncClient", return_value=MockClient()):
        first = await TelemedicineService.generate_daily_room(room_name_override="cmx-room1")
        assert first["provider"] == "daily"
        assert first["room_url"] == "https://callmedex.daily.co/cmx-room1"

        second = await TelemedicineService.generate_daily_room(room_name_override="cmx-room1")
        assert second["room_url"] == "https://callmedex.daily.co/cmx-room1"

        doc_tok = await TelemedicineService.generate_daily_meeting_token("cmx-room1", "Dr. Rao", is_doctor=True)
        pat_tok = await TelemedicineService.generate_daily_meeting_token("cmx-room1", "Asha", is_doctor=False)
        assert doc_tok == "owner-tok"
        assert pat_tok == "patient-tok"


@pytest.mark.asyncio
async def test_shared_room_reuse_and_access_control(monkeypatch):
    import app.routers.telemedicine as tm_router
    import app.services.telemedicine as tm_svc

    now_utc = datetime.now(timezone.utc)
    slot_start = (now_utc + timedelta(minutes=5)).isoformat()
    fake_sb = FakeSB(
        users=[
            {"id": "pat-1", "full_name": "Asha Patient", "email": "asha@test.com", "mobile": "+919876543210", "role": "patient"},
            {"id": "doc-1", "full_name": "Rao", "email": "rao@test.com", "role": "doctor"},
            {"id": "stranger-1", "full_name": "Stranger", "role": "patient"},
        ],
        doctors=[{"id": "doc-profile-1", "user_id": "doc-1", "specialization": "Cardiology", "qualification": "MD", "verification_status": "verified"}],
        bookings=[{
            "id": "bk-vid-1",
            "patient_id": "pat-1",
            "provider_id": "doc-1",
            "service_type": "video_consult",
            "consultation_mode": "video",
            "status": "confirmed",
            "slot_start": slot_start,
            "notes": "Chest checkup",
            "total_price": 500,
        }],
    )
    monkeypatch.setattr(tm_router, "supabase", fake_sb)
    monkeypatch.setattr(tm_svc, "supabase", fake_sb)
    monkeypatch.setattr(tm_router, "_is_testing_mode_enabled", lambda: False)
    monkeypatch.setattr("app.services.telemedicine.settings.DAILY_API_KEY", "daily-test-key")

    async def fake_gen_room(consultation_id=None, room_name_override=None):
        name = room_name_override or "cmx-bkvid1"
        return {"room_url": f"https://callmedex.daily.co/{name}", "room_name": name, "provider": "daily"}

    async def fake_gen_token(room_name, user_name, is_doctor):
        return f"tok-{'doc' if is_doctor else 'pat'}-{room_name}"

    monkeypatch.setattr(tm_svc.TelemedicineService, "generate_daily_room", staticmethod(fake_gen_room))
    monkeypatch.setattr(tm_svc.TelemedicineService, "generate_daily_meeting_token", staticmethod(fake_gen_token))
    monkeypatch.setattr(tm_svc.TelemedicineService, "ensure_room_active", staticmethod(
        lambda c: AsyncMock(return_value={
            "room_url": c["video_room_url"],
            "room_name": c["video_room_name"],
            "provider": "daily",
        })()
    ))
    monkeypatch.setattr(tm_svc.TelemedicineService, "_notify_provider_waiting", AsyncMock())

    # 1. Stranger cannot access booking context
    with pytest.raises(HTTPException) as exc:
        await tm_router.get_booking_consult_context("bk-vid-1", {"sub": "stranger-1", "role": "patient"})
    assert exc.value.status_code == 403

    # 2. Patient starts consultation -> creates Daily room + gets attendee token
    pat_res = await tm_router.start_consultation(
        tm_router.StartConsultationRequest(doctor_id="doc-1", consent_given=True, booking_id="bk-vid-1"),
        {"sub": "pat-1", "role": "patient", "name": "Asha Patient"},
    )
    assert pat_res["provider"] == "daily"
    assert pat_res["is_doctor"] is False
    assert pat_res["meeting_token"].startswith("tok-pat-")

    # 3. Doctor opens the same booking -> reuses SAME consultation & room, gets moderator token
    doc_res = await tm_router.start_consultation(
        tm_router.StartConsultationRequest(doctor_id="doc-1", consent_given=True, booking_id="bk-vid-1"),
        {"sub": "doc-1", "role": "doctor", "name": "Dr. Rao"},
    )
    assert doc_res["consultation_id"] == pat_res["consultation_id"]
    assert doc_res["video_url"] == pat_res["video_url"]
    assert doc_res["reused"] is True
    assert doc_res["is_doctor"] is True
    assert doc_res["meeting_token"].startswith("tok-doc-")
    assert len(fake_sb.tables["consultations"]) == 1

    # 4. Booking context exposes active room for doctor
    ctx = await tm_router.get_booking_consult_context("bk-vid-1", {"sub": "doc-1", "role": "doctor", "name": "Dr. Rao"})
    assert ctx["active_room"]["consultation_id"] == pat_res["consultation_id"]
    assert ctx["patient"]["name"] == "Asha Patient"


@pytest.mark.asyncio
async def test_slot_timing_gating_respects_early_window_and_testing_bypass(monkeypatch):
    import app.routers.telemedicine as tm_router
    import app.services.telemedicine as tm_svc

    far_future = (datetime.now(timezone.utc) + timedelta(hours=4)).isoformat()
    fake_sb = FakeSB(
        bookings=[{
            "id": "bk-early-1",
            "patient_id": "pat-1",
            "provider_id": "doc-1",
            "service_type": "video_consult",
            "status": "confirmed",
            "slot_start": far_future,
        }]
    )
    monkeypatch.setattr(tm_router, "supabase", fake_sb)
    monkeypatch.setattr(tm_svc, "supabase", fake_sb)

    # Strict production (testing_bypass_enabled=False): patient blocked >15m before slot
    monkeypatch.setattr(tm_router, "_is_testing_mode_enabled", lambda: False)
    with pytest.raises(HTTPException) as exc:
        await tm_router.start_consultation(
            tm_router.StartConsultationRequest(doctor_id="doc-1", consent_given=True, booking_id="bk-early-1"),
            {"sub": "pat-1", "role": "patient"},
        )
    assert exc.value.status_code == 409

    # Admin Testing Bypass enabled: patient can enter lobby early
    monkeypatch.setattr(tm_router, "_is_testing_mode_enabled", lambda: True)
    monkeypatch.setattr(tm_svc.TelemedicineService, "generate_daily_room", AsyncMock(return_value={
        "room_url": "https://callmedex.daily.co/cmx-early", "room_name": "cmx-early", "provider": "daily"
    }))
    monkeypatch.setattr(tm_svc.TelemedicineService, "generate_daily_meeting_token", AsyncMock(return_value="tok-test"))
    monkeypatch.setattr(tm_svc.TelemedicineService, "_notify_provider_waiting", AsyncMock())

    ok_res = await tm_router.start_consultation(
        tm_router.StartConsultationRequest(doctor_id="doc-1", consent_given=True, booking_id="bk-early-1"),
        {"sub": "pat-1", "role": "patient"},
    )
    assert ok_res["success"] is True
    assert ok_res["timing"]["early_testing_override"] is True


@pytest.mark.asyncio
async def test_staged_pre_consultation_reminders_and_idempotency(monkeypatch):
    from app.services.appointment_alerts import AppointmentAlertService

    ist_tz = timezone(timedelta(hours=5, minutes=30))
    now_ist = datetime.now(timezone.utc).astimezone(ist_tz)
    # 10 minutes from now (triggers day_of + 15m_before), plus 45m from now (triggers 60m_before)
    slot_10m = (now_ist + timedelta(minutes=10)).isoformat()
    slot_45m = (now_ist + timedelta(minutes=45)).isoformat()
    today_ist = now_ist.strftime("%Y-%m-%d")

    bookings = [
        {
            "id": "bk-soon-10m",
            "patient_id": "pat-1",
            "provider_id": "doc-1",
            "service_type": "video_consult",
            "consultation_mode": "video",
            "slot_start": slot_10m,
            "status": "confirmed",
            "reminder_sent": False,
        },
        {
            "id": "bk-soon-45m",
            "patient_id": "pat-1",
            "provider_id": "doc-1",
            "service_type": "video_consult",
            "consultation_mode": "video",
            "slot_start": slot_45m,
            "status": "confirmed",
            "reminder_sent": True,
        },
    ]
    users = [
        {"id": "pat-1", "full_name": "Asha", "email": "asha@example.com"},
        {"id": "doc-1", "full_name": "Kiran Rao", "email": "kiran@example.com", "role": "doctor"},
    ]
    fake_sb = FakeSB(users=users, bookings=bookings)
    monkeypatch.setattr("app.services.appointment_alerts.supabase", fake_sb)
    monkeypatch.setattr("app.services.notification_engine.supabase", fake_sb)

    # First pass dispatches day_of + 15m_before for bk-soon-10m and 60m_before for bk-soon-45m
    res1 = await AppointmentAlertService.run_appointment_alerts_pass(target_date_ist=today_ist)
    assert res1["status"] == "success"
    assert res1["sent_count"] == 2

    stages_logged = {
        (n.get("user_id"), (n.get("data") or {}).get("booking_id"), (n.get("data") or {}).get("reminder_stage"))
        for n in fake_sb.tables["notifications"]
    }
    assert ("doc-1", "bk-soon-10m", "day_of") in stages_logged
    assert ("doc-1", "bk-soon-10m", "15m_before") in stages_logged
    assert ("pat-1", "bk-soon-10m", "15m_before") in stages_logged
    assert ("doc-1", "bk-soon-45m", "60m_before") in stages_logged

    # Second immediate pass must be 100% idempotent (zero duplicate reminders sent)
    count_before = len(fake_sb.tables["notifications"])
    res2 = await AppointmentAlertService.run_appointment_alerts_pass(target_date_ist=today_ist)
    assert res2["sent_count"] == 0
    assert len(fake_sb.tables["notifications"]) == count_before


@pytest.mark.asyncio
async def test_finalize_consultation_marks_booking_completed(monkeypatch):
    import app.services.telemedicine as tm_svc

    fake_sb = FakeSB(
        consultations=[{"id": "c-done-1", "booking_id": "bk-done-1", "status": "in_progress"}],
        bookings=[{"id": "bk-done-1", "status": "confirmed"}],
    )
    monkeypatch.setattr(tm_svc, "supabase", fake_sb)
    monkeypatch.setattr(
        tm_svc.TelemedicineService,
        "process_consultation_transcript",
        AsyncMock(return_value={"summary": "Viral fever", "diagnosis": "J06.9", "medicines": []}),
    )

    out = await tm_svc.TelemedicineService.finalize_consultation("c-done-1", "Patient recovering well")
    assert out["success"] is True
    assert fake_sb.tables["consultations"][0]["status"] == "completed"
    assert fake_sb.tables["bookings"][0]["status"] == "completed"


@pytest.mark.asyncio
async def test_online_slots_returned_for_published_doctor_and_normalised_mode(monkeypatch):
    import app.routers.provider_management as pm
    from app.routers.bookings import _normalised_mode, _resolve_provider_fee

    assert _normalised_mode("video") == "online"
    assert _normalised_mode("online") == "online"

    # Compute tomorrow IST date so slots never skip due to current time-of-day
    ist_tz = timezone(timedelta(hours=5, minutes=30))
    tomorrow_ist = (datetime.now(timezone.utc).astimezone(ist_tz) + timedelta(days=1)).date()
    db_day = (tomorrow_ist.weekday() + 1) % 7
    target_date_str = tomorrow_ist.strftime("%Y-%m-%d")

    class SlotFakeTable(InMemTable):
        def or_(self, *args, **kwargs):
            return self

        @property
        def not_(self):
            class _Not:
                def __init__(self, tbl):
                    self.tbl = tbl
                def in_(self, col, vals):
                    vs = set(vals)
                    self.tbl._filtered = [r for r in self.tbl._filtered if r.get(col) not in vs]
                    return self.tbl
            return _Not(self)

        def gte(self, *args, **kwargs):
            return self

        def lte(self, *args, **kwargs):
            return self

    class SlotSB:
        def __init__(self):
            self.tables = {
                "doctors": [{"id": "doc-row-1", "user_id": "doc-usr-1", "consultation_fee": 700, "verification_status": "verified"}],
                "doctor_blocked_dates": [],
                "doctor_availability": [
                    {
                        "id": "av-inperson",
                        "doctor_id": "doc-usr-1",
                        "day_of_week": db_day,
                        "start_time": "09:00",
                        "end_time": "10:00",
                        "slot_duration_minutes": 10,
                        "consultation_mode": "in_person",
                        "template_group_id": "branch-uuid-1",
                        "is_active": True,
                    },
                    {
                        "id": "av-online-am",
                        "doctor_id": "doc-usr-1",
                        "day_of_week": db_day,
                        "start_time": "08:00",
                        "end_time": "09:00",
                        "slot_duration_minutes": 10,
                        "consultation_mode": "online",
                        "template_group_id": "random-group-uuid",
                        "is_active": True,
                    },
                    {
                        "id": "av-online-pm",
                        "doctor_id": "doc-usr-1",
                        "day_of_week": db_day,
                        "start_time": "19:00",
                        "end_time": "20:00",
                        "slot_duration_minutes": 10,
                        "consultation_mode": "online",
                        "template_group_id": "random-group-uuid",
                        "is_active": True,
                    },
                ],
                "bookings": [],
                "consultation_fees": [{"doctor_id": "doc-usr-1", "fee_type": "online", "amount": 500, "is_active": True}],
            }

        def table(self, name):
            return SlotFakeTable(self.tables.setdefault(name, []))

    slot_sb = SlotSB()
    monkeypatch.setattr(pm, "supabase", slot_sb)
    monkeypatch.setattr("app.routers.bookings.supabase", slot_sb)

    # Online mode must return all 12 online slots (6 AM + 6 PM) and ignore any stray branch_id
    res = await pm.get_available_slots(
        provider_id="doc-usr-1",
        target_date=target_date_str,
        mode="online",
        branch_id="main",
    )
    assert res["success"] is True
    assert len(res["slots"]) == 12
    assert res["slots"][0]["time"] == "08:00"
    assert res["slots"][-1]["time"] == "19:50"
    assert all(s["consultation_mode"] == "online" for s in res["slots"])

    # Online consultation fee resolves Rs 500 (not walk-in Rs 700)
    assert _resolve_provider_fee("doc-usr-1", "doctor", "online") == 500.0
    assert _resolve_provider_fee("doc-usr-1", "doctor", "in_person") == 700.0


@pytest.mark.asyncio
async def test_walkin_home_visit_completion_and_eta_updates(monkeypatch):
    import app.routers.provider_management as pm
    import app.routers.bookings as bk_router

    ist_tz = timezone(timedelta(hours=5, minutes=30))
    tomorrow_ist = (datetime.now(timezone.utc).astimezone(ist_tz) + timedelta(days=1)).date()
    db_day = (tomorrow_ist.weekday() + 1) % 7
    target_date_str = tomorrow_ist.strftime("%Y-%m-%d")

    class FullTable(InMemTable):
        def or_(self, *args, **kwargs):
            return self

        @property
        def not_(self):
            class _Not:
                def __init__(self, tbl):
                    self.tbl = tbl
                def in_(self, col, vals):
                    vs = set(vals)
                    self.tbl._filtered = [r for r in self.tbl._filtered if r.get(col) not in vs]
                    return self.tbl
            return _Not(self)

        def gte(self, *args, **kwargs):
            return self

        def lte(self, *args, **kwargs):
            return self

    class FullSB:
        def __init__(self):
            self.tables = {
                "doctors": [{"id": "doc-row-1", "user_id": "doc-usr-1", "consultation_fee": 700, "home_visit_fee": 1200, "verification_status": "verified"}],
                "doctor_blocked_dates": [],
                "doctor_availability": [
                    {
                        "id": "av-walkin",
                        "doctor_id": "doc-usr-1",
                        "day_of_week": db_day,
                        "start_time": "09:00",
                        "end_time": "10:00",
                        "slot_duration_minutes": 15,
                        "consultation_mode": "in_person",
                        "location_name": "Visakha Clinic",
                        "location_address": "MG Road, Vizag",
                        "is_active": True,
                    },
                    {
                        "id": "av-home",
                        "doctor_id": "doc-usr-1",
                        "day_of_week": db_day,
                        "start_time": "16:00",
                        "end_time": "17:00",
                        "slot_duration_minutes": 30,
                        "consultation_mode": "home_visit",
                        "is_active": True,
                    },
                ],
                "bookings": [
                    {
                        "id": "bk-walkin-1",
                        "patient_id": "pat-1",
                        "provider_id": "doc-usr-1",
                        "service_type": "doctor_appointment",
                        "consultation_mode": "in_person",
                        "status": "confirmed",
                    },
                    {
                        "id": "bk-home-1",
                        "patient_id": "pat-1",
                        "provider_id": "doc-usr-1",
                        "service_type": "doctor_appointment",
                        "consultation_mode": "home_visit",
                        "status": "confirmed",
                        "notes": "Doctor: Dr. Rao\nHome Visit Address: MVP Colony Sector 4, Vizag",
                    },
                ],
                "booking_history": [],
                "notifications": [],
                "users": [{"id": "pat-1", "full_name": "Rohan", "email": "rohan@test.com"}],
                "family_members": [],
                "booking_subjects": [],
            }

        def table(self, name):
            return FullTable(self.tables.setdefault(name, []))

    fsb = FullSB()
    monkeypatch.setattr(pm, "supabase", fsb)
    monkeypatch.setattr(bk_router, "supabase", fsb)
    monkeypatch.setattr("app.services.notification_engine.supabase", fsb)

    # 1. Walk-in OP slots include clinic name/address metadata
    walkin_res = await pm.get_available_slots(provider_id="doc-usr-1", target_date=target_date_str, mode="in_person")
    assert len(walkin_res["slots"]) == 4
    assert walkin_res["slots"][0]["location"] == "Visakha Clinic"

    # 2. Home visit slots load strictly from home_visit mode
    hv_res = await pm.get_available_slots(provider_id="doc-usr-1", target_date=target_date_str, mode="home_visit")
    assert len(hv_res["slots"]) == 2
    assert hv_res["slots"][0]["time"] == "16:00"

    # 3. _enrich_bookings_with_patient_info extracts home_visit_address cleanly
    enriched = bk_router._enrich_bookings_with_patient_info([dict(fsb.tables["bookings"][1])])
    assert enriched[0]["home_visit_address"] == "MVP Colony Sector 4, Vizag"

    # 4. Doctor can broadcast home visit ETA & arrival and complete booking
    eta_res = await bk_router.update_home_visit_progress(
        "bk-home-1",
        bk_router.HomeVisitUpdateRequest(stage="en_route", eta_minutes=15),
        {"sub": "doc-usr-1", "role": "doctor", "name": "Rao"},
    )
    assert eta_res.success is True
    assert fsb.tables["bookings"][1]["status"] == "in_progress"

    comp_res = await bk_router.complete_booking("bk-walkin-1", {"sub": "doc-usr-1", "role": "doctor"})
    assert comp_res.success is True
    assert fsb.tables["bookings"][0]["status"] == "completed"


@pytest.mark.asyncio
async def test_create_consultation_adapts_legacy_consultations_schema_cleanly(monkeypatch):
    import app.services.telemedicine as tm_svc

    class LegacyConsultTable(InMemTable):
        def execute(self):
            if self._op == "insert":
                if "video_room_name" in self._payload:
                    raise Exception("PGRST204: Could not find the 'video_room_name' column of 'consultations'")
                if self._payload.get("status") == "waiting":
                    raise Exception("23514: new row violates check constraint consultations_status_check")
                if self._payload.get("doctor_id") == "doc-usr-9":
                    raise Exception("23503: insert violates foreign key constraint consultations_doctor_id_fkey")
            return super().execute()

    class LegacySB:
        def __init__(self):
            self.tables = {
                "users": [{"id": "doc-usr-9", "full_name": "Dr. Legacy"}, {"id": "pat-9", "full_name": "Patient 9"}],
                "doctors": [{"id": "doc-profile-9", "user_id": "doc-usr-9"}],
                "consultations": [],
                "notifications": [],
            }

        def table(self, name):
            if name == "consultations":
                return LegacyConsultTable(self.tables["consultations"])
            return InMemTable(self.tables.setdefault(name, []))

    lsb = LegacySB()
    monkeypatch.setattr(tm_svc, "supabase", lsb)
    monkeypatch.setattr(tm_svc.TelemedicineService, "generate_daily_room", AsyncMock(return_value={
        "room_url": "https://callmedex.daily.co/cmx-legacy9",
        "room_name": "cmx-legacy9",
        "provider": "daily",
    }))
    monkeypatch.setattr(tm_svc.TelemedicineService, "_notify_provider_waiting", AsyncMock())

    created = await tm_svc.TelemedicineService.create_consultation(
        patient_id="pat-9",
        doctor_id="doc-usr-9",
        booking_id="bk-leg-9",
        notify_waiting=False,
    )
    assert created["video_url"] == "https://callmedex.daily.co/cmx-legacy9"
    assert len(lsb.tables["consultations"]) == 1
    row = lsb.tables["consultations"][0]
    assert row["doctor_id"] == "doc-profile-9"
    assert row["status"] == "scheduled"



