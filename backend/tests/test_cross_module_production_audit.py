"""
Cross-Module Forensic Audit Regression Suite
Covers Phlebotomy/Samples, Home Nursing, Physiotherapy, and Video Consultation:
  1. GET /api/samples/{sample_id}/timeline queries real bookings columns
     (collection_date, slot_start — NEVER non-existent bookings.scheduled_date).
  2. GET /api/phlebo/jobs excludes real terminal dispatch_requests statuses
     (completed, samples_delivered_to_lab, cancelled, no_provider,
     needs_manual_assignment) and NEVER uses non-existent 'declined'.
  3. PATCH /api/bookings/{booking_id}/complete delegates nurse_visit to
     complete_nurse_session (OTP check + settlement parity with physiotherapy).
  4. Video consultation payment gate enforced on ALL token/room endpoints:
     - GET /api/telemed/booking/{booking_id}/context omits active_room & token
       and returns payment_blocked=True when payment_status is rejected/pending
       or unverified QR with immediate access disabled.
     - GET /api/telemed/room/{consultation_id} -> 402
     - POST /api/telemed/join/{consultation_id} -> 402
     - GET /api/telemed/{consultation_id}/meeting-token -> 402
  5. POST /api/telemed/end and /api/telemed/finalize normalize physiotherapist
     profile IDs cleanly (never falsely 403ing a physiotherapist whose
     consultation stored physiotherapists.id).
"""
from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.middleware.auth import get_current_user
from app.routers import bookings as bookings_router
from app.routers import roster as roster_router
from app.routers import samples as samples_router
from app.routers import telemedicine as telemed_router

client = TestClient(app)


class _StrictQuery:
    def __init__(self, db: "_StrictDB", table: str):
        self.db = db
        self.table = table
        self._op = "select"
        self._cols = "*"
        self._payload = None
        self._filters = []
        self._invert = False
        self._limit = None
        self._order_col = None
        self._order_desc = False

    def select(self, cols="*", **kwargs):
        self._op = "select"
        self._cols = cols
        # Guard against non-existent bookings.scheduled_date regression
        if self.table == "bookings" and "scheduled_date" in str(cols):
            raise RuntimeError("42703 column bookings.scheduled_date does not exist")
        return self

    def insert(self, payload):
        self._op = "insert"
        self._payload = payload
        return self

    def update(self, payload):
        self._op = "update"
        self._payload = payload
        return self

    @property
    def not_(self):
        self._invert = True
        return self

    def _inv(self):
        v = self._invert
        self._invert = False
        return v

    def eq(self, col, val):
        inv = self._inv()
        self._filters.append(lambda r: (r.get(col) != val) if inv else (r.get(col) == val))
        return self

    def in_(self, col, vals):
        inv = self._inv()
        s = set(vals)
        if self.table == "dispatch_requests" and col == "status":
            invalid = s - {
                "searching", "provider_notified", "provider_accepted",
                "en_route", "arrived", "in_progress",
                "samples_delivered_to_lab", "completed",
                "cancelled", "no_provider", "needs_manual_assignment",
            }
            if invalid:
                raise RuntimeError(f"Invalid dispatch_requests.status literals: {sorted(invalid)}")
        self._filters.append(lambda r: (r.get(col) not in s) if inv else (r.get(col) in s))
        return self

    def gte(self, col, val):
        self._filters.append(lambda r: str(r.get(col) or "") >= str(val))
        return self

    def order(self, col, desc=False):
        self._order_col = col
        self._order_desc = desc
        return self

    def limit(self, n):
        self._limit = n
        return self

    def execute(self):
        rows = [
            r for r in self.db.data.setdefault(self.table, [])
            if all(f(r) for f in self._filters)
        ]
        if self._order_col:
            rows.sort(key=lambda r: str(r.get(self._order_col) or ""), reverse=self._order_desc)
        if self._limit is not None:
            rows = rows[: self._limit]
        if self._op == "update":
            for r in rows:
                r.update(self._payload)
            return SimpleNamespace(data=[dict(r) for r in rows])
        if self._op == "insert":
            item = dict(self._payload)
            item.setdefault("id", str(uuid.uuid4()))
            self.db.data.setdefault(self.table, []).append(item)
            return SimpleNamespace(data=[dict(item)])
        return SimpleNamespace(data=[dict(r) for r in rows])


class _StrictDB:
    def __init__(self, seed=None):
        self.data = {k: [dict(r) for r in v] for k, v in (seed or {}).items()}

    def table(self, name: str):
        return _StrictQuery(self, name)


@pytest.fixture(autouse=True)
def _cleanup():
    yield
    app.dependency_overrides.clear()


def test_sample_timeline_uses_real_booking_columns(monkeypatch):
    db = _StrictDB({
        "samples": [{
            "id": "samp-1",
            "booking_id": "bk-1",
            "patient_id": "pat-1",
            "barcode": "CMX123",
            "status": "collected",
            "created_at": "2026-12-27T02:00:00+00:00",
        }],
        "sample_events": [],
        "bookings": [{
            "id": "bk-1",
            "patient_id": "pat-1",
            "collection_date": "2026-12-27",
            "slot_start": "2026-12-27T08:00:00+05:30",
            "status": "confirmed",
            "created_at": "2026-12-27T01:00:00+00:00",
        }],
        "report_jobs": [],
        "ai_report_analyses": [],
    })
    monkeypatch.setattr(samples_router, "supabase", db)
    app.dependency_overrides[get_current_user] = lambda: {"sub": "pat-1", "role": "patient"}

    res = client.get("/api/samples/samp-1/timeline")
    assert res.status_code == 200
    body = res.json()
    assert body["sample_id"] == "samp-1"
    assert len(body["timeline"]) >= 1


def test_phlebo_jobs_excludes_closed_statuses_without_invalid_declined(monkeypatch):
    db = _StrictDB({
        "dispatch_requests": [
            {"id": "d-active", "booking_id": "b-1", "patient_id": "pat-1", "assigned_provider_id": "ph-1", "status": "provider_accepted", "scheduled_for": "2026-12-27"},
            {"id": "d-done", "booking_id": "b-2", "patient_id": "pat-1", "assigned_provider_id": "ph-1", "status": "completed", "scheduled_for": "2026-12-27"},
            {"id": "d-lab", "booking_id": "b-3", "patient_id": "pat-1", "assigned_provider_id": "ph-1", "status": "samples_delivered_to_lab", "scheduled_for": "2026-12-27"},
            {"id": "d-canc", "booking_id": "b-4", "patient_id": "pat-1", "assigned_provider_id": "ph-1", "status": "cancelled", "scheduled_for": "2026-12-27"},
            {"id": "d-manual", "booking_id": "b-5", "patient_id": "pat-1", "assigned_provider_id": "ph-1", "status": "needs_manual_assignment", "scheduled_for": "2026-12-27"},
        ],
        "bookings": [
            {"id": "b-1", "patient_id": "pat-1", "provider_id": "ph-1", "booking_kind": "home_collection", "status": "confirmed", "collection_date": "2026-12-27"},
            {"id": "b-2", "patient_id": "pat-1", "provider_id": "ph-1", "booking_kind": "home_collection", "status": "completed", "collection_date": "2026-12-27"},
        ],
        "users": [{"id": "pat-1", "full_name": "Kiran Rao", "mobile": "9000000001"}],
    })
    monkeypatch.setattr(roster_router, "supabase", db)
    app.dependency_overrides[get_current_user] = lambda: {"sub": "ph-1", "role": "phlebotomist"}

    res = client.get("/api/phlebo/jobs?date=2026-12-27")
    assert res.status_code == 200
    assert [j["id"] for j in res.json()["jobs"]] == ["d-active"]


def test_bookings_complete_delegates_nurse_visit(monkeypatch):
    db = _StrictDB({
        "bookings": [{
            "id": "bk-nurse-1",
            "patient_id": "pat-1",
            "provider_id": "nurse-1",
            "service_type": "nurse_visit",
            "status": "confirmed",
            "payment_method": "online",
            "payment_status": "paid",
        }],
        "dispatch_requests": [{
            "id": "dr-nurse-1",
            "booking_id": "bk-nurse-1",
            "assigned_provider_id": "nurse-1",
            "status": "in_progress",
        }],
    })
    monkeypatch.setattr(bookings_router, "supabase", db)
    app.dependency_overrides[get_current_user] = lambda: {"sub": "nurse-1", "role": "nurse"}

    delegate_mock = AsyncMock(return_value={"success": True, "booking_id": "bk-nurse-1", "status": "completed"})
    with (
        patch("app.services.payment_controls.is_booking_payment_access_allowed", return_value=(True, "")),
        patch("app.routers.nurse_visits.complete_nurse_session", delegate_mock),
    ):
        res = client.patch("/api/bookings/bk-nurse-1/complete")

    assert res.status_code == 200
    assert delegate_mock.call_count == 1
    assert delegate_mock.call_args.kwargs["booking_id"] == "bk-nurse-1"


def test_video_room_and_token_endpoints_block_unpaid_or_rejected_bookings(monkeypatch):
    booking = {
        "id": "bk-vid-1",
        "patient_id": "pat-1",
        "provider_id": "doc-1",
        "provider_type": "doctor",
        "service_type": "video_consult",
        "consultation_mode": "online",
        "status": "confirmed",
        "payment_method": "merchant_upi_qr",
        "payment_status": "payment_rejected",
    }
    consult = {
        "id": "con-1",
        "booking_id": "bk-vid-1",
        "patient_id": "pat-1",
        "doctor_id": "doc-1",
        "provider_role": "doctor",
        "status": "waiting",
        "video_room_name": "cmx-test",
        "video_room_url": "https://example.daily.co/cmx-test",
    }
    db = _StrictDB({
        "bookings": [booking],
        "consultations": [consult],
        "users": [
            {"id": "pat-1", "full_name": "Asha", "email": "asha@example.com", "role": "patient"},
            {"id": "doc-1", "full_name": "Kiran", "email": "kiran@example.com", "role": "doctor"},
        ],
        "doctors": [{"user_id": "doc-1", "specialization": "General Medicine"}],
    })
    monkeypatch.setattr(telemed_router, "supabase", db)
    app.dependency_overrides[get_current_user] = lambda: {"sub": "pat-1", "role": "patient", "name": "Asha"}

    token_spy = AsyncMock(return_value="should-never-be-minted")
    with (
        patch("app.services.payment_controls.is_booking_payment_access_allowed", return_value=(False, "Payment rejected by accounts.")),
        patch.object(telemed_router.TelemedicineService, "get_consultation", AsyncMock(return_value=consult)),
        patch.object(telemed_router.TelemedicineService, "get_consultation_by_booking", AsyncMock(return_value=consult)),
        patch.object(telemed_router.TelemedicineService, "generate_daily_meeting_token", token_spy),
        patch.object(telemed_router.TelemedicineService, "get_intake_data", AsyncMock(return_value=None)),
        patch.object(telemed_router.TelemedicineService, "list_attachments", AsyncMock(return_value=[])),
    ):
        # 1. /context loads metadata honestly but suppresses active_room & token
        r_ctx = client.get("/api/telemed/booking/bk-vid-1/context")
        assert r_ctx.status_code == 200
        assert r_ctx.json()["payment_blocked"] is True
        assert r_ctx.json()["active_room"] is None
        assert token_spy.call_count == 0

        # 2. /room, /join, and /meeting-token all fail closed with 402
        assert client.get("/api/telemed/room/con-1").status_code == 402
        assert client.post("/api/telemed/join/con-1").status_code == 402
        assert client.get("/api/telemed/con-1/meeting-token").status_code == 402
        assert token_spy.call_count == 0


def test_telemed_end_and_finalize_accept_physio_profile_id(monkeypatch):
    consult = {
        "id": "con-pt-1",
        "booking_id": "bk-pt-1",
        "patient_id": "pat-1",
        "doctor_id": "physio-profile-uuid",
        "provider_role": "physiotherapist",
        "consultation_kind": "physiotherapy",
        "status": "in_progress",
    }
    app.dependency_overrides[get_current_user] = lambda: {"sub": "physio-user-uuid", "role": "physiotherapist", "name": "Priya PT"}

    with (
        patch.object(telemed_router.TelemedicineService, "get_consultation", AsyncMock(return_value=consult)),
        patch.object(
            telemed_router.TelemedicineService,
            "_normalize_provider_user_id",
            return_value="physio-user-uuid",
        ) as norm_mock,
        patch.object(telemed_router.TelemedicineService, "end_consultation", AsyncMock(return_value={"success": True, "message": "Ended"})),
        patch.object(telemed_router.TelemedicineService, "finalize_consultation", AsyncMock(return_value={"success": True, "ai_analysis": {}})),
        patch.object(telemed_router, "_prescriber_credentials", return_value={"name": "Priya PT", "qualification": "MPT", "reg_number": "PT-123"}),
    ):
        r_end = client.post("/api/telemed/end", json={"consultation_id": "con-pt-1"})
        assert r_end.status_code == 200
        assert norm_mock.call_args.kwargs["expected_role"] == "physiotherapist"

        r_fin = client.post("/api/telemed/finalize", json={"consultation_id": "con-pt-1", "raw_transcript": "Rehab check"})
        assert r_fin.status_code == 200
