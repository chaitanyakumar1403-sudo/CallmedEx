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
        doctors=[{"id": "doc-profile-1", "user_id": "doc-1", "specialization": "Cardiology", "qualification": "MD"}],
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
