"""
Phase 4 Physiotherapist Rebuild — Native Tele-Rehab Video, Rehab Clinical Records,
Protocol Email, Appointment Alerts, Razorpay Webhook, Refunds, Wallet Settlement & Ratings.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.main import app
from app.middleware.auth import get_current_user
from app.routers import physio as physio_router
from app.routers import telemedicine as telemed_router
from app.routers import payments as payments_router
from app.services import appointment_alerts as aa_mod
from app.services import email as email_mod
from app.services import notification_engine as ne_mod
from app.services import payment as pay_mod
from app.services import payment_controls as pc_mod
from app.services import payment_gateways as pg_mod
from app.services import physio_dispatch as pd_mod
from app.services import ratings as ratings_mod
from app.services import telemedicine as tm_mod
from app.services import wallet as wallet_mod
from app.services import audit as audit_mod
from app.services import ops_alerts as ops_mod
from app.workers.tasks import payments as worker_payments

IST = timezone(timedelta(hours=5, minutes=30))
client = TestClient(app)


class _MemQuery:
    def __init__(self, mem: "_MemDB", table_name: str):
        self.mem = mem
        self.table_name = table_name
        self._op = "select"
        self._payload = None
        self._filters = []
        self._negate = False
        self._limit = None
        self._order_col = None
        self._order_desc = False

    def select(self, *args, **kwargs):
        self._op = "select"
        return self

    def insert(self, payload):
        self._op = "insert"
        self._payload = payload
        return self

    def update(self, payload):
        self._op = "update"
        self._payload = payload
        return self

    def delete(self):
        self._op = "delete"
        return self

    def eq(self, col, val):
        neg = self._negate
        self._negate = False
        self._filters.append(lambda r: (r.get(col) != val) if neg else (r.get(col) == val))
        return self

    def neq(self, col, val):
        self._filters.append(lambda r: r.get(col) != val)
        return self

    def in_(self, col, vals):
        neg = self._negate
        self._negate = False
        val_set = set(vals)
        self._filters.append(lambda r: (r.get(col) not in val_set) if neg else (r.get(col) in val_set))
        return self

    def gte(self, col, val):
        self._filters.append(lambda r: str(r.get(col) or "") >= str(val))
        return self

    def lte(self, col, val):
        self._filters.append(lambda r: str(r.get(col) or "") <= str(val))
        return self

    def or_(self, expr: str):
        parts = [p.strip() for p in expr.split(",") if ".eq." in p]
        conds = [tuple(p.split(".eq.", 1)) for p in parts]
        self._filters.append(lambda r: any(str(r.get(c)) == str(v) for c, v in conds))
        return self

    @property
    def not_(self):
        self._negate = True
        return self

    def order(self, col, desc=False):
        self._order_col = col
        self._order_desc = desc
        return self

    def limit(self, n):
        self._limit = n
        return self

    def _matched(self):
        rows = [r for r in self.mem.db.setdefault(self.table_name, []) if all(f(r) for f in self._filters)]
        if self._order_col:
            rows.sort(key=lambda r: str(r.get(self._order_col) or ""), reverse=self._order_desc)
        if self._limit is not None:
            rows = rows[: self._limit]
        return rows

    def execute(self):
        self.mem.calls.append((self.table_name, self._op))
        if self.table_name in self.mem.fail_on and self._op in self.mem.fail_on[self.table_name]:
            raise self.mem.fail_on[self.table_name][self._op]

        if self._op == "select":
            return SimpleNamespace(data=[dict(r) for r in self._matched()])
        if self._op == "insert":
            rows = self._payload if isinstance(self._payload, list) else [self._payload]
            inserted = []
            for r in rows:
                copy_r = dict(r)
                copy_r.setdefault("id", str(uuid.uuid4()))
                copy_r.setdefault("created_at", datetime.now(timezone.utc).isoformat())
                self.mem.db.setdefault(self.table_name, []).append(copy_r)
                inserted.append(dict(copy_r))
            return SimpleNamespace(data=inserted)
        if self._op == "update":
            updated = []
            for r in self.mem.db.setdefault(self.table_name, []):
                if all(f(r) for f in self._filters):
                    r.update(self._payload)
                    updated.append(dict(r))
            return SimpleNamespace(data=updated)
        if self._op == "delete":
            keep = []
            removed = []
            for r in self.mem.db.setdefault(self.table_name, []):
                if all(f(r) for f in self._filters):
                    removed.append(dict(r))
                else:
                    keep.append(r)
            self.mem.db[self.table_name] = keep
            return SimpleNamespace(data=removed)
        return SimpleNamespace(data=[])


class _MemDB:
    def __init__(self, seed: dict | None = None):
        self.db = {k: [dict(x) for x in v] for k, v in (seed or {}).items()}
        self.calls: list = []
        self.fail_on: dict = {}

    def table(self, name: str):
        return _MemQuery(self, name)


def _wire_db(monkeypatch, mem: _MemDB):
    for mod in (
        tm_mod, telemed_router, physio_router, pd_mod, aa_mod,
        ne_mod, pay_mod, payments_router, pg_mod, wallet_mod,
        ratings_mod, audit_mod, ops_mod, worker_payments,
    ):
        if hasattr(mod, "supabase"):
            monkeypatch.setattr(mod, "supabase", mem)


def _seed_common():
    now_ist = datetime.now(IST)
    slot_start = (now_ist + timedelta(minutes=10)).isoformat()
    slot_end = (now_ist + timedelta(minutes=40)).isoformat()
    return {
        "users": [
            {"id": "pat-1", "full_name": "Asha Patient", "email": "asha@example.com", "mobile": "9876543210", "role": "patient", "is_active": True},
            {"id": "pat-2", "full_name": "Other Patient", "email": "other@example.com", "mobile": "9876543211", "role": "patient", "is_active": True},
            {"id": "pt-u1", "full_name": "Kiran Rao", "email": "kiran.pt@example.com", "mobile": "9000000001", "role": "physiotherapist", "is_active": True},
            {"id": "pt-u2", "full_name": "Unrelated Physio", "email": "other.pt@example.com", "mobile": "9000000002", "role": "physiotherapist", "is_active": True},
            {"id": "doc-u1", "full_name": "Meera Nair", "email": "meera.doc@example.com", "mobile": "9000000003", "role": "doctor", "is_active": True},
            {"id": "admin-1", "full_name": "Admin User", "email": "admin@example.com", "role": "admin", "is_active": True},
        ],
        "physiotherapists": [
            {
                "id": "pt-prof-1",
                "user_id": "pt-u1",
                "verification_status": "verified",
                "qualification": "MPT (Ortho)",
                "specializations": ["Orthopedic Rehab", "Sports Injury"],
                "physio_license_number": "IAP-AP-4455",
                "clinic_center_name": "VitalMove Rehab Studio",
                "profile_photo_url": "https://cdn.example.com/kiran.jpg",
                "consultation_fee": 600.0,
                "home_visit_fee": 900.0,
                "walkin_fee": 500.0,
                "available_for_online": True,
                "available_for_home_visit": True,
                "rating": None,
                "total_reviews": 0,
            },
            {
                "id": "pt-prof-2",
                "user_id": "pt-u2",
                "verification_status": "verified",
                "qualification": "BPT",
                "specializations": ["Neuro Rehab"],
                "physio_license_number": "IAP-AP-9988",
                "clinic_center_name": "Other Physio Clinic",
            },
        ],
        "doctors": [
            {
                "id": "doc-prof-1",
                "user_id": "doc-u1",
                "verification_status": "verified",
                "qualification": "MBBS, MD",
                "specialization": "Internal Medicine",
                "medical_license_number": "APMC-778899",
                "hospital_clinic_name": "City Care Hospital",
            }
        ],
        "bookings": [
            {
                "id": "bk-pt-online",
                "patient_id": "pat-1",
                "provider_id": "pt-u1",
                "provider_type": "physiotherapist",
                "service_type": "physiotherapy",
                "consultation_mode": "online",
                "status": "confirmed",
                "payment_method": "online",
                "payment_status": "paid",
                "total_price": 600.0,
                "final_amount": 600.0,
                "slot_start": slot_start,
                "slot_end": slot_end,
                "reminder_sent": False,
            },
            {
                "id": "bk-pt-home",
                "patient_id": "pat-1",
                "provider_id": "pt-u1",
                "provider_type": "physiotherapist",
                "service_type": "physiotherapy",
                "consultation_mode": "home_visit",
                "status": "confirmed",
                "payment_method": "online",
                "payment_status": "paid",
                "total_price": 1000.0,
                "final_amount": 1000.0,
                "slot_start": slot_start,
                "slot_end": slot_end,
                "reminder_sent": False,
            },
            {
                "id": "bk-pt-walkin",
                "patient_id": "pat-1",
                "provider_id": "pt-u1",
                "provider_type": "physiotherapist",
                "service_type": "physiotherapy",
                "consultation_mode": "in_person",
                "status": "confirmed",
                "payment_method": "cash_on_visit",
                "payment_status": "pay_on_visit",
                "total_price": 500.0,
                "final_amount": 500.0,
                "slot_start": slot_start,
                "slot_end": slot_end,
                "reminder_sent": False,
            },
            {
                "id": "bk-doc-online",
                "patient_id": "pat-1",
                "provider_id": "doc-u1",
                "provider_type": "doctor",
                "service_type": "video_consult",
                "consultation_mode": "online",
                "status": "confirmed",
                "payment_method": "online",
                "payment_status": "paid",
                "total_price": 700.0,
                "final_amount": 700.0,
                "slot_start": slot_start,
                "slot_end": slot_end,
            },
        ],
        "payments": [
            {
                "id": "pay-pt-online",
                "booking_id": "bk-pt-online",
                "patient_id": "pat-1",
                "provider_id": "pt-u1",
                "amount": 600.0,
                "platform_fee": 120.0,
                "provider_payout": 480.0,
                "currency": "INR",
                "gateway": "razorpay",
                "payment_method": "razorpay",
                "razorpay_order_id": "order_pt_1",
                "razorpay_payment_id": "pay_rz_pt_1",
                "status": "captured",
                "wallet_credited": False,
            },
            {
                "id": "pay-pt-home",
                "booking_id": "bk-pt-home",
                "patient_id": "pat-1",
                "provider_id": "pt-u1",
                "amount": 1000.0,
                "platform_fee": 200.0,
                "provider_payout": 800.0,
                "currency": "INR",
                "gateway": "razorpay",
                "payment_method": "razorpay",
                "razorpay_order_id": "order_pt_2",
                "razorpay_payment_id": "pay_rz_pt_2",
                "status": "captured",
                "wallet_credited": False,
            },
        ],
        "consultations": [],
        "physio_assessments": [],
        "physio_exercise_plans": [],
        "physio_session_logs": [],
        "dispatch_requests": [],
        "notifications": [],
        "provider_wallets": [],
        "wallet_transactions": [],
        "payment_refunds": [],
        "provider_ratings": [],
        "ops_alerts": [],
        "audit_log": [],
        "settlements": [],
        "booking_history": [],
    }


def _as(user: dict):
    app.dependency_overrides[get_current_user] = lambda: user


@pytest.fixture(autouse=True)
def _cleanup():
    yield
    app.dependency_overrides.clear()


# ─── 1. Native Tele-Rehab Video Consultations ────────────────────────────────

@pytest.mark.asyncio
async def test_physio_video_consult_creation_context_token_and_waiting_alert(monkeypatch):
    mem = _MemDB(_seed_common())
    _wire_db(monkeypatch, mem)

    # Mock Daily.co room + capture is_doctor/is_owner passed to token generator
    token_calls = []
    async def _fake_room(consultation_id=None, room_name_override=None):
        return {"room_url": "https://callmedex.daily.co/cmx-rehab1", "room_name": "cmx-rehab1", "provider": "daily"}
    async def _fake_token(room_name, user_name, is_doctor):
        token_calls.append({"room_name": room_name, "user_name": user_name, "is_owner": is_doctor})
        return f"tok-{'owner' if is_doctor else 'guest'}"
    monkeypatch.setattr(tm_mod.TelemedicineService, "generate_video_room", _fake_room)
    monkeypatch.setattr(tm_mod.TelemedicineService, "generate_daily_meeting_token", _fake_token)
    monkeypatch.setattr(tm_mod.TelemedicineService, "ensure_room_active", AsyncMock(return_value={
        "room_url": "https://callmedex.daily.co/cmx-rehab1", "room_name": "cmx-rehab1", "provider": "daily",
    }))
    monkeypatch.setattr(pc_mod.PaymentControlsService, "get_controls", lambda: {
        "payments_enabled": True, "testing_bypass_enabled": True, "require_upfront_payment": {"therapy": False, "consultation": False},
    })

    # Patient starts video room using physiotherapists.id (NOT users.id) to verify role-aware normalization
    _as({"sub": "pat-1", "role": "patient", "name": "Asha Patient"})
    res = client.post("/api/telemed/start", json={"doctor_id": "pt-prof-1", "booking_id": "bk-pt-online", "consent_given": True})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["provider_role"] == "physiotherapist"
    assert body["consultation_kind"] == "physiotherapy"
    assert body["is_provider"] is False
    assert body["rehab_consult_url"] == "/dashboard/physiotherapist/consult/bk-pt-online"
    assert token_calls[-1]["is_owner"] is False

    # Verify DB row persisted provider_role/consultation_kind and NEVER queried `doctors`
    assert len(mem.db["consultations"]) == 1
    c_row = mem.db["consultations"][0]
    assert c_row["doctor_id"] == "pt-u1"
    assert c_row["provider_role"] == "physiotherapist"
    assert c_row["consultation_kind"] == "physiotherapy"
    assert not any(tbl == "doctors" for tbl, _ in mem.calls)

    # Waiting notification goes to physio tele-rehab route with proper copy
    await tm_mod.TelemedicineService._notify_provider_waiting(
        doctor_id="pt-u1", patient_id="pat-1", consultation_id=c_row["id"],
        booking_id="bk-pt-online", provider_role="physiotherapist",
    )
    pt_notifs = [n for n in mem.db["notifications"] if n["user_id"] == "pt-u1"]
    assert pt_notifs
    assert pt_notifs[0]["title"] == "Patient waiting in tele-rehab video room"
    assert pt_notifs[0]["data"]["action_url"] == "/dashboard/physiotherapist/consult/bk-pt-online"

    # Booking context returns real physiotherapist metadata, NEVER "General Medicine"
    ctx_res = client.get("/api/telemed/booking/bk-pt-online/context")
    assert ctx_res.status_code == 200, ctx_res.text
    ctx = ctx_res.json()
    assert ctx["provider_role"] == "physiotherapist"
    assert ctx["consultation_kind"] == "physiotherapy"
    assert ctx["specializations"] == ["Orthopedic Rehab", "Sports Injury"]
    assert ctx["qualification"] == "MPT (Ortho)"
    assert ctx["physio_license_number"] == "IAP-AP-4455"
    assert ctx["clinic_center_name"] == "VitalMove Rehab Studio"
    assert ctx["profile_photo_url"] == "https://cdn.example.com/kiran.jpg"
    assert "General Medicine" not in json.dumps(ctx)

    # Assigned physio gets owner=True Daily token on /room and /meeting-token
    _as({"sub": "pt-u1", "role": "physiotherapist", "name": "Kiran Rao"})
    room_res = client.get(f"/api/telemed/room/{c_row['id']}")
    assert room_res.status_code == 200, room_res.text
    assert room_res.json()["is_provider"] is True
    assert room_res.json()["is_doctor"] is True
    assert room_res.json()["provider_role"] == "physiotherapist"
    assert room_res.json()["meeting_token"] == "tok-owner"
    assert token_calls[-1]["is_owner"] is True

    # Unrelated physiotherapist gets 403 on room, meeting-token, and start
    _as({"sub": "pt-u2", "role": "physiotherapist", "name": "Unrelated Physio"})
    assert client.get(f"/api/telemed/room/{c_row['id']}").status_code == 403
    assert client.get(f"/api/telemed/{c_row['id']}/meeting-token").status_code == 403
    assert client.post("/api/telemed/start", json={"doctor_id": "pt-u1", "booking_id": "bk-pt-online"}).status_code == 403


@pytest.mark.asyncio
async def test_active_queue_and_history_match_physio_profile_id_and_filter_closed(monkeypatch):
    mem = _MemDB(_seed_common())
    _wire_db(monkeypatch, mem)

    mem.db["bookings"].append({
        "id": "bk-cancelled", "patient_id": "pat-1", "provider_id": "pt-u1",
        "service_type": "physiotherapy", "consultation_mode": "online", "status": "cancelled",
    })
    mem.db["consultations"] = [
        {
            "id": "c-live", "patient_id": "pat-1", "doctor_id": "pt-prof-1",
            "provider_role": "physiotherapist", "consultation_kind": "physiotherapy",
            "booking_id": "bk-pt-online", "status": "waiting", "created_at": datetime.now(timezone.utc).isoformat(),
        },
        {
            "id": "c-cancelled", "patient_id": "pat-1", "doctor_id": "pt-u1",
            "provider_role": "physiotherapist", "consultation_kind": "physiotherapy",
            "booking_id": "bk-cancelled", "status": "waiting", "created_at": datetime.now(timezone.utc).isoformat(),
        },
    ]

    active = await tm_mod.TelemedicineService.get_active_consultations("pt-u1")
    assert [c["id"] for c in active] == ["c-live"]
    assert active[0]["service_type"] == "bk-pt-online" or active[0]["consultation_kind"] == "physiotherapy"

    hist = await tm_mod.TelemedicineService.get_consultation_history("pt-u1", role="physiotherapist")
    assert [c["id"] for c in hist] == ["c-live"]


# ─── 2. Clinical Scope Enforcement & Physio Finalize / Prescriptions ─────────

def test_physio_blocked_from_drug_erx_while_doctor_unaffected(monkeypatch):
    mem = _MemDB(_seed_common())
    _wire_db(monkeypatch, mem)
    mem.db["consultations"].append({
        "id": "c-pt-1", "patient_id": "pat-1", "doctor_id": "pt-u1",
        "provider_role": "physiotherapist", "consultation_kind": "physiotherapy",
        "booking_id": "bk-pt-online", "status": "in_progress",
    })
    mem.db["consultations"].append({
        "id": "c-doc-1", "patient_id": "pat-1", "doctor_id": "doc-u1",
        "provider_role": "doctor", "consultation_kind": "medical",
        "booking_id": "bk-doc-online", "status": "completed",
        "ai_medicines": [{"generic_name": "Paracetamol 500mg"}],
    })

    # Physio blocked 403 on all 3 allopathic Rx endpoints
    _as({"sub": "pt-u1", "role": "physiotherapist", "name": "Kiran Rao"})
    expected_msg = "Physiotherapists issue rehabilitation & exercise protocols, not medical drug prescriptions."

    r1 = client.post("/api/telemed/parse-rx-draft", json={"text": "Tab Amoxicillin 500mg BD x 5 days"})
    assert r1.status_code == 403 and r1.json()["detail"] == expected_msg

    r2 = client.post("/api/telemed/send-rx-email", json={
        "patient_email": "asha@example.com", "patient_name": "Asha Patient",
        "diagnosis": "Low back pain", "medicines": [{"name": "Diclofenac 50mg"}],
    })
    assert r2.status_code == 403 and r2.json()["detail"] == expected_msg

    r3 = client.post("/api/telemed/order-prescribed", json={"consultation_id": "c-pt-1", "action_type": "pharmacy"})
    assert r3.status_code == 403 and r3.json()["detail"] == expected_msg

    # Even patient cannot order pharmacy drugs against a physio tele-rehab consult
    _as({"sub": "pat-1", "role": "patient", "name": "Asha Patient"})
    r4 = client.post("/api/telemed/order-prescribed", json={"consultation_id": "c-pt-1", "action_type": "pharmacy"})
    assert r4.status_code == 403 and r4.json()["detail"] == expected_msg

    # Doctor remains 100% unaffected
    _as({"sub": "doc-u1", "role": "doctor", "name": "Dr. Meera Nair"})
    r_doc_parse = client.post("/api/telemed/parse-rx-draft", json={"text": "Tab Paracetamol 500mg BD for 3 days"})
    assert r_doc_parse.status_code == 200, r_doc_parse.text
    assert r_doc_parse.json()["success"] is True

    monkeypatch.setattr(email_mod.EmailService, "send_eprescription_email", lambda **kwargs: True)
    r_doc_email = client.post("/api/telemed/send-rx-email", json={
        "patient_email": "asha@example.com", "patient_name": "Asha Patient",
        "diagnosis": "Viral Fever", "medicines": [{"name": "Paracetamol 500mg", "dose": "1 tab", "freq": "BD", "days": "3 days"}],
        "consultation_id": "c-doc-1",
    })
    assert r_doc_email.status_code == 200, r_doc_email.text
    assert r_doc_email.json()["email_sent"] is True


@pytest.mark.asyncio
async def test_physio_finalize_links_rehab_no_drugs_and_list_prescriptions_enriched(monkeypatch):
    mem = _MemDB(_seed_common())
    _wire_db(monkeypatch, mem)

    mem.db["consultations"].append({
        "id": "c-pt-fin", "patient_id": "pat-1", "doctor_id": "pt-u1",
        "provider_role": "physiotherapist", "consultation_kind": "physiotherapy",
        "booking_id": "bk-pt-online", "status": "in_progress",
    })
    mem.db["physio_assessments"].append({
        "id": "as-1", "booking_id": "bk-pt-online", "consultation_id": "c-pt-fin",
        "patient_id": "pat-1", "physio_user_id": "pt-u1", "affected_region": "Right Knee",
        "functional_notes": "Post-ACL week 6 flexion improving", "vas_pain_score": 4,
    })
    mem.db["physio_exercise_plans"].append({
        "id": "ep-1", "assessment_id": "as-1", "booking_id": "bk-pt-online", "consultation_id": "c-pt-fin",
        "patient_id": "pat-1", "physio_user_id": "pt-u1", "title": "ACL Phase 2 Rehab",
        "exercises": [{"name": "Heel Slides", "sets": 3, "reps": 12}], "followup_in_days": 5,
    })

    # Groq drug e-Rx pipeline MUST NOT be called for physio
    monkeypatch.setattr(
        tm_mod.TelemedicineService, "process_consultation_transcript",
        AsyncMock(side_effect=AssertionError("AI drug e-Rx pipeline must not run for physiotherapist!")),
    )

    fin = await tm_mod.TelemedicineService.finalize_consultation(
        consultation_id="c-pt-fin",
        transcript="Discussed knee flexion progress",
        doctor_rx={"medicines": [{"name": "ShouldNotPersist"}], "lab_tests": ["CBC"]},
    )
    assert fin["success"] is True
    assert fin["provider_role"] == "physiotherapist"
    assert fin["consultation_kind"] == "physiotherapy"
    assert fin["assessment_ids"] == ["as-1"]
    assert fin["exercise_plan_ids"] == ["ep-1"]
    assert fin["ai_analysis"]["medicines"] == []
    assert fin["ai_analysis"]["investigations"] == []
    assert fin["prescription"] is None

    c_saved = mem.db["consultations"][0]
    assert c_saved["status"] == "completed"
    assert c_saved["ai_medicines"] == []
    assert c_saved["ai_investigations"] == []
    assert next(b for b in mem.db["bookings"] if b["id"] == "bk-pt-online")["status"] == "completed"

    # list_prescriptions enriches physio name/qual/reg from physiotherapists with NO "Dr." prefix
    items = await tm_mod.TelemedicineService.list_prescriptions("pt-u1", role="physiotherapist")
    assert len(items) == 1
    assert items[0]["is_rehab_plan"] is True
    assert items[0]["provider_role"] == "physiotherapist"
    assert not items[0]["doctor_name"].startswith("Dr.")
    assert items[0]["doctor_qualification"] == "MPT (Ortho)"
    assert items[0]["doctor_reg_number"] == "IAP-AP-4455"
    assert items[0]["medicines"] == []


# ─── 3. Assessments, Exercise Plans, Email Protocol, Progress & Isolation ────

def test_physio_assessment_plan_email_progress_and_cross_patient_isolation(monkeypatch):
    mem = _MemDB(_seed_common())
    _wire_db(monkeypatch, mem)
    sent_emails = []
    def _capture_email(to_email, subject, html_content, text_content, attachments=None):
        sent_emails.append({"to": to_email, "subject": subject, "html": html_content, "text": text_content})
        return True
    monkeypatch.setattr(email_mod.EmailService, "_send_real_email", _capture_email)

    # Create assessment with nested exercise plan (send_email=True) & session log
    _as({"sub": "pt-u1", "role": "physiotherapist", "name": "Kiran Rao"})
    create_res = client.post("/api/physio/assessments", json={
        "booking_id": "bk-pt-online",
        "patient_id": "pat-1",
        "session_number": 1,
        "affected_region": "Right Shoulder",
        "side": "right",
        "rom_measured_deg": 95,
        "rom_normal_deg": 180,
        "rom_motion": "Abduction",
        "vas_pain_score": 7,
        "mmt_grade": "3+/5",
        "red_flags_screened": True,
        "red_flags_notes": "No cervical radiculopathy or fever",
        "modalities_used": ["IFT", "Cryotherapy"],
        "functional_notes": "Painful arc above 90 deg",
        "precautions": "Avoid overhead heavy lifting",
        "assessment_type": "tele_rehab",
        "exercise_plan": {
            "title": "Rotator Cuff Early Mobility",
            "exercises": [
                {"name": "Pendulum Swings", "sets": 3, "reps": 15, "hold_seconds": 5, "frequency_per_day": 2, "duration_weeks": 2, "instructions": "Gentle circles"},
                {"name": "Wall Crawl", "sets": 2, "reps": 10, "hold_seconds": 10, "frequency_per_day": 2, "duration_weeks": 2, "precaution": "Stop if sharp pinch"},
            ],
            "home_care_advice": ["Apply ice pack for 15 min post exercise"],
            "followup_in_days": 5,
            "next_session_goal": "Reach 120 deg pain-free abduction",
            "send_email": True,
        },
        "session_log": {"pre_vas": 7, "post_vas": 5, "rom_deg": 95, "session_notes": "Good tolerance"},
    })
    assert create_res.status_code == 200, create_res.text
    created = create_res.json()
    as_id = created["assessment"]["id"]
    plan_id = created["exercise_plan"]["id"]
    assert created["email_result"]["email_sent"] is True
    assert created["exercise_plan"]["emailed_to"] == "asha@example.com"
    assert created["exercise_plan"]["emailed_at"] is not None

    # Verify protocol email content: BPT/MPT + IAP reg, NO "Dr.", NO NMC drug Rx
    assert len(sent_emails) == 1
    mail = sent_emails[0]
    assert "Kiran Rao" in mail["html"]
    assert "Dr. Kiran Rao" not in mail["html"]
    assert "MPT (Ortho)" in mail["html"]
    assert "IAP-AP-4455" in mail["html"]
    assert "95" in mail["html"] and "180" in mail["html"]
    assert "7/10" in mail["html"]
    assert "Pendulum Swings" in mail["html"]
    assert "NMC 2026" not in mail["html"]
    assert "Physiotherapy Rehabilitation &amp; Exercise Protocol" in mail["html"]

    # Patient received in_app + push notification linking to /dashboard/patient
    pat_notifs = [n for n in mem.db["notifications"] if n["user_id"] == "pat-1"]
    assert {n["channel"] for n in pat_notifs} >= {"in_app", "push"}
    assert any(n["data"].get("action_url") == "/dashboard/patient" for n in pat_notifs)

    # Second progress assessment to verify longitudinal recovery curve delta
    r2 = client.post("/api/physio/assessments", json={
        "booking_id": "bk-pt-online", "patient_id": "pat-1", "session_number": 2,
        "affected_region": "Right Shoulder", "side": "right",
        "rom_measured_deg": 125, "rom_normal_deg": 180, "rom_motion": "Abduction",
        "vas_pain_score": 4, "assessment_type": "progress",
    })
    assert r2.status_code == 200

    # Owner physio PATCH works (6) and is audited; unrelated physio gets 403
    assert client.patch(f"/api/physio/assessments/{as_id}", json={"vas_pain_score": 6}).status_code == 200
    assert any(a["action"] == "physio_assessment.updated" for a in mem.db["audit_log"])

    _as({"sub": "pt-u2", "role": "physiotherapist", "name": "Unrelated Physio"})
    assert client.patch(f"/api/physio/assessments/{as_id}", json={"vas_pain_score": 1}).status_code == 403
    assert client.get(f"/api/physio/assessments/{as_id}").status_code == 403
    assert client.get("/api/physio/patients/pat-1/progress").status_code == 403
    assert client.post(f"/api/physio/exercise-plans/{plan_id}/send-email").status_code == 403

    # Cross-patient 403 isolation
    _as({"sub": "pat-2", "role": "patient", "name": "Other Patient"})
    assert client.get("/api/physio/assessments?patient_id=pat-1").status_code == 403
    assert client.get("/api/physio/exercise-plans?patient_id=pat-1").status_code == 403
    assert client.get("/api/physio/patients/pat-1/progress").status_code == 403
    assert client.get(f"/api/physio/assessments/{as_id}").status_code == 403

    # Patient sees OWN records & longitudinal recovery curve (baseline VAS reflects PATCHed 6 -> 4)
    _as({"sub": "pat-1", "role": "patient", "name": "Asha Patient"})
    prog = client.get("/api/physio/patients/pat-1/progress")
    assert prog.status_code == 200, prog.text
    s = prog.json()["summary"]
    assert s["total_assessments"] == 2
    assert s["baseline_rom_deg"] == 95.0
    assert s["latest_rom_deg"] == 125.0
    assert s["rom_delta_deg"] == 30.0
    assert s["baseline_vas"] == 6
    assert s["latest_vas"] == 4
    assert s["vas_delta"] == -2

    # Patient context endpoint allows physio linked via dispatch_requests + physiotherapists.id
    mem.db["dispatch_requests"].append({
        "id": "dr-link", "patient_id": "pat-2", "assigned_provider_id": "pt-prof-2",
        "provider_type": "physiotherapist", "status": "provider_accepted",
    })
    _as({"sub": "pt-u2", "role": "physiotherapist", "name": "Unrelated Physio"})
    pc_res = client.get("/api/telemed/patient/pat-2/context")
    assert pc_res.status_code == 200, pc_res.text
    assert "physio_assessments" in pc_res.json()
    assert "physio_exercise_plans" in pc_res.json()


def test_assessment_atomic_cleanup_on_exercise_plan_failure(monkeypatch):
    mem = _MemDB(_seed_common())
    _wire_db(monkeypatch, mem)
    mem.fail_on["physio_exercise_plans"] = {"insert": RuntimeError("Simulated DB error")}

    _as({"sub": "pt-u1", "role": "physiotherapist", "name": "Kiran Rao"})
    res = client.post("/api/physio/assessments", json={
        "booking_id": "bk-pt-online", "patient_id": "pat-1", "affected_region": "Lumbar Spine",
        "exercise_plan": {"title": "Should Rollback", "exercises": [{"name": "Cat-Cow", "sets": 2, "reps": 10}]},
    })
    assert res.status_code == 500
    assert mem.db["physio_assessments"] == []
    assert mem.db["physio_exercise_plans"] == []


# ─── 4. Appointment Alerts (60m, 15m, Day-Of for Physio Modes) ──────────────

@pytest.mark.asyncio
async def test_appointment_alerts_physio_online_60m_15m_and_home_walkin(monkeypatch):
    now_utc = datetime.now(timezone.utc)
    ist_now = now_utc + timedelta(hours=5, minutes=30)
    today_ist = ist_now.strftime("%Y-%m-%d")

    mem = _MemDB({
        "users": [
            {"id": "pat-1", "full_name": "Asha Patient", "email": "asha@example.com"},
            {"id": "pt-u1", "full_name": "Kiran Rao", "email": "kiran@example.com", "role": "physiotherapist"},
        ],
        "physiotherapists": [{"id": "pt-prof-1", "user_id": "pt-u1"}],
        "doctors": [],
        "bookings": [
            {
                "id": "bk-60m", "patient_id": "pat-1", "provider_id": "pt-prof-1",
                "provider_type": "physiotherapist", "service_type": "physiotherapy",
                "consultation_mode": "online", "status": "confirmed", "reminder_sent": True,
                "slot_start": (now_utc + timedelta(minutes=45)).isoformat(),
            },
            {
                "id": "bk-15m", "patient_id": "pat-1", "provider_id": "pt-u1",
                "provider_type": "physiotherapist", "service_type": "physiotherapy",
                "consultation_mode": "online", "status": "confirmed", "reminder_sent": True,
                "slot_start": (now_utc + timedelta(minutes=10)).isoformat(),
            },
            {
                "id": "bk-home", "patient_id": "pat-1", "provider_id": "pt-u1",
                "provider_type": "physiotherapist", "service_type": "physiotherapy",
                "consultation_mode": "home_visit", "status": "confirmed", "reminder_sent": False,
                "slot_start": f"{today_ist}T23:00:00+05:30",
            },
            {
                "id": "bk-walkin", "patient_id": "pat-1", "provider_id": "pt-u1",
                "provider_type": "physiotherapist", "service_type": "physiotherapy",
                "consultation_mode": "in_person", "status": "confirmed", "reminder_sent": False,
                "slot_start": f"{today_ist}T23:30:00+05:30",
            },
        ],
        "notifications": [],
    })
    _wire_db(monkeypatch, mem)

    res = await aa_mod.AppointmentAlertService.run_appointment_alerts_pass(target_date_ist=today_ist)
    assert res["status"] == "success"
    assert res["sent_count"] == 4

    pt_notifs = [n for n in mem.db["notifications"] if n["user_id"] == "pt-u1" and n["channel"] == "in_app"]
    by_bk = {n["data"]["booking_id"]: n for n in pt_notifs}

    assert by_bk["bk-60m"]["data"]["reminder_stage"] == "60m_before"
    assert by_bk["bk-60m"]["data"]["action_url"] == "/dashboard/physiotherapist/consult/bk-60m"
    assert "Physiotherapist Reminder" in by_bk["bk-60m"]["title"]

    assert by_bk["bk-15m"]["data"]["reminder_stage"] == "15m_before"
    assert by_bk["bk-15m"]["data"]["action_url"] == "/dashboard/physiotherapist/consult/bk-15m"

    assert by_bk["bk-home"]["data"]["reminder_stage"] == "day_of"
    assert by_bk["bk-home"]["data"]["action_url"] == "/dashboard/physiotherapist"

    assert by_bk["bk-walkin"]["data"]["reminder_stage"] == "day_of"
    assert by_bk["bk-walkin"]["data"]["action_url"] == "/dashboard/physiotherapist"

    # Never label a physiotherapist as "Dr. CallMedex Consultant" or "Dr. Kiran"
    all_text = json.dumps(mem.db["notifications"])
    assert "Dr. CallMedex Consultant" not in all_text
    assert "Dr. Kiran" not in all_text


# ─── 5. Series Pricing, finalize_capture, test-confirm & Razorpay Webhook ────

def test_resolve_booking_amount_sums_physio_series_and_activates_idempotently(monkeypatch):
    mem = _MemDB(_seed_common())
    _wire_db(monkeypatch, mem)

    mem.db["bookings"].extend([
        {"id": "ser-1", "patient_id": "pat-1", "provider_id": "pt-u1", "series_id": "ser-uuid", "service_type": "physiotherapy", "status": "pending_payment", "final_amount": 800.0, "total_price": 800.0},
        {"id": "ser-2", "patient_id": "pat-1", "provider_id": "pt-u1", "series_id": "ser-uuid", "service_type": "physiotherapy", "status": "pending_payment", "final_amount": 800.0, "total_price": 800.0},
        {"id": "ser-3", "patient_id": "pat-1", "provider_id": "pt-u1", "series_id": "ser-uuid", "service_type": "physiotherapy", "status": "cancelled", "final_amount": 800.0, "total_price": 800.0},
    ])
    assert pay_mod.PaymentService.resolve_booking_amount("ser-1", "pat-1") == 1600.0

    activate_mock = AsyncMock(return_value={"success": True, "activated_count": 2})
    monkeypatch.setattr(pd_mod.PhysioDispatchService, "activate_paid_physio_bookings", activate_mock)
    monkeypatch.setattr(pay_mod.PaymentService, "_notify_payment_receipt", lambda p: None)

    pay_mod.PaymentService.finalize_capture({"id": "p-ser", "booking_id": "ser-1", "patient_id": "pat-1", "amount": 1600.0})
    assert activate_mock.await_count == 1

    # test-confirm refuses to overwrite an already-paid booking with test_bypass (409)
    monkeypatch.setattr(pc_mod.PaymentControlsService, "get_controls", lambda: {
        "payments_enabled": True, "testing_bypass_enabled": True, "platform_fee_percent": 20,
    })
    _as({"sub": "pat-1", "role": "patient", "name": "Asha Patient"})
    paid_tc_res = client.post("/api/payments/test-confirm", json={"booking_id": "ser-1"})
    assert paid_tc_res.status_code == 409, paid_tc_res.text

    # test-confirm on an unpaid booking also triggers activate_paid_physio_bookings
    mem.db["bookings"].append({
        "id": "ser-tc", "patient_id": "pat-1", "provider_id": "pt-u1",
        "service_type": "physiotherapy", "status": "pending_payment",
        "payment_status": "pending", "final_amount": 800.0, "total_price": 800.0,
    })
    tc_res = client.post("/api/payments/test-confirm", json={"booking_id": "ser-tc"})
    assert tc_res.status_code == 200, tc_res.text
    assert activate_mock.await_count == 2


def test_razorpay_webhook_hmac_validation_and_idempotent_capture_and_refund_events(monkeypatch):
    mem = _MemDB(_seed_common())
    _wire_db(monkeypatch, mem)

    mem.db["bookings"].append({
        "id": "bk-wh-1", "patient_id": "pat-1", "provider_id": "pt-u1",
        "service_type": "physiotherapy", "consultation_mode": "online",
        "status": "pending_payment", "payment_status": "pending", "final_amount": 600.0,
    })
    mem.db["payments"].append({
        "id": "pay-wh-1", "booking_id": "bk-wh-1", "patient_id": "pat-1", "provider_id": "pt-u1",
        "amount": 600.0, "status": "created", "razorpay_order_id": "order_wh_1", "gateway": "razorpay",
    })
    mem.db["payment_refunds"].append({
        "id": "ref-wh-1", "payment_id": "pay-wh-1", "booking_id": "bk-wh-1", "patient_id": "pat-1",
        "gateway": "razorpay", "gateway_refund_id": "rfnd_rz_1", "amount": 600.0, "status": "processing",
    })

    payload_bytes = json.dumps({
        "event": "payment.captured",
        "payload": {"payment": {"entity": {"id": "pay_rz_wh_1", "order_id": "order_wh_1", "amount": 60000}}},
    }).encode("utf-8")

    # 1. Fail closed 401 when secret unset
    monkeypatch.setattr(pay_mod.settings, "RAZORPAY_WEBHOOK_SECRET", "")
    assert client.post("/api/payments/webhook/razorpay", content=payload_bytes, headers={"x-razorpay-signature": "abc"}).status_code == 401

    # 2. Reject invalid / missing signature
    monkeypatch.setattr(pay_mod.settings, "RAZORPAY_WEBHOOK_SECRET", "whsec_test_123")
    assert client.post("/api/payments/webhook/razorpay", content=payload_bytes).status_code == 401
    assert client.post("/api/payments/webhook/razorpay", content=payload_bytes, headers={"x-razorpay-signature": "bad"}).status_code == 401

    # 3. Valid HMAC captures ONCE & activates physio idempotently
    activate_mock = AsyncMock(return_value={"success": True})
    monkeypatch.setattr(pd_mod.PhysioDispatchService, "activate_paid_physio_bookings", activate_mock)
    monkeypatch.setattr(pay_mod.PaymentService, "_notify_payment_receipt", lambda p: None)

    good_sig = hmac.new(b"whsec_test_123", payload_bytes, hashlib.sha256).hexdigest()
    r1 = client.post("/api/payments/webhook/razorpay", content=payload_bytes, headers={"x-razorpay-signature": good_sig, "Content-Type": "application/json"})
    r2 = client.post("/api/payments/webhook/razorpay", content=payload_bytes, headers={"x-razorpay-signature": good_sig, "Content-Type": "application/json"})
    assert r1.status_code == 200 and r1.json()["status"] == "captured"
    assert r2.status_code == 200 and r2.json().get("duplicate") is True
    assert activate_mock.await_count == 1

    # 4. refund.failed updates payment_refunds status & creates OpsAlert
    rf_bytes = json.dumps({
        "event": "refund.failed",
        "payload": {"refund": {"entity": {"id": "rfnd_rz_1"}}},
    }).encode("utf-8")
    rf_sig = hmac.new(b"whsec_test_123", rf_bytes, hashlib.sha256).hexdigest()
    r_rf = client.post("/api/payments/webhook/razorpay", content=rf_bytes, headers={"x-razorpay-signature": rf_sig, "Content-Type": "application/json"})
    assert r_rf.status_code == 200 and r_rf.json()["status"] == "failed"
    assert mem.db["payment_refunds"][0]["status"] == "failed"
    assert any(a["alert_type"] == "refund_failed" for a in mem.db["ops_alerts"])


# ─── 6. Refund Pipeline (Idempotency, Cancellation Fee, Honest Failure) ─────

def test_refund_pipeline_idempotency_fee_math_and_honest_failure(monkeypatch):
    mem = _MemDB(_seed_common())
    _wire_db(monkeypatch, mem)

    fake_rz = MagicMock()
    fake_rz.payment.refund.return_value = {"id": "rfnd_ok_1", "status": "processed"}
    monkeypatch.setattr(pay_mod, "_get_razorpay_client", lambda: fake_rz)

    # Non-admin blocked 403
    _as({"sub": "pat-1", "role": "patient", "name": "Asha Patient"})
    assert client.post("/api/payments/refund", json={"booking_id": "bk-pt-home"}).status_code == 403

    # Admin triggers refund with ₹200 cancellation fee (20% of ₹1000 -> ₹800 refund)
    _as({"sub": "admin-1", "role": "admin", "name": "Admin User"})
    r1 = pay_mod.PaymentService.initiate_refund(
        booking_id="bk-pt-home", reason="Late cancel", actor_role="patient", cancel_fee_override=200.0,
    )
    assert r1["success"] is True and r1["amount"] == 800.0 and r1["status"] == "completed"
    fake_rz.payment.refund.assert_called_once_with(
        "pay_rz_pt_2", {"amount": 80000, "notes": {"booking_id": "bk-pt-home", "refund_id": r1["refund_id"], "reason": "Late cancel"}},
    )

    # Second call is strictly idempotent — NEVER calls Razorpay again!
    r2 = pay_mod.PaymentService.initiate_refund(
        booking_id="bk-pt-home", reason="Late cancel retry", actor_role="patient", cancel_fee_override=200.0,
    )
    assert r2["success"] is True and r2.get("duplicate") is True
    assert fake_rz.payment.refund.call_count == 1

    # Unconfigured gateway fails honestly (status='failed' + OpsAlert, HTTP 502)
    monkeypatch.setattr(pay_mod, "_get_razorpay_client", lambda: None)
    r_fail = client.post("/api/payments/refund", json={"booking_id": "bk-pt-online", "reason": "Provider cancel"})
    assert r_fail.status_code == 502
    failed_ref = next(r for r in mem.db["payment_refunds"] if r["booking_id"] == "bk-pt-online")
    assert failed_ref["status"] == "failed"
    assert any(a["alert_type"] == "refund_failed" and a["entity_id"] == failed_ref["id"] for a in mem.db["ops_alerts"])

    # Cashfree / PhonePe unconfigured refunds fail honestly
    monkeypatch.setattr(pg_mod.settings, "CASHFREE_APP_ID", "")
    with pytest.raises(pg_mod.GatewayError):
        pg_mod.initiate_refund("cashfree", "cmx_1", "ref_1", 500.0)
    monkeypatch.setattr(pg_mod.settings, "PHONEPE_CLIENT_ID", "")
    with pytest.raises(pg_mod.GatewayError):
        pg_mod.initiate_refund("phonepe", "cmx_2", "ref_2", 500.0)


# ─── 7. Session Completion, OTP Gate, 80/20 Wallet Credit & Cash Receivable ──

def test_session_completion_otp_gate_wallet_80_20_idempotent_and_cash_honesty(monkeypatch):
    mem = _MemDB(_seed_common())
    _wire_db(monkeypatch, mem)

    _as({"sub": "pt-u1", "role": "physiotherapist", "name": "Kiran Rao"})

    # 1. Home visit without OTP arrival proof (dispatch missing or not in_progress) -> 409
    r_blocked = client.post("/api/physio/sessions/bk-pt-home/complete", json={"pre_vas": 7, "post_vas": 4})
    assert r_blocked.status_code == 409

    mem.db["dispatch_requests"].append({
        "id": "dr-home-1", "booking_id": "bk-pt-home", "patient_id": "pat-1",
        "assigned_provider_id": "pt-u1", "provider_type": "physiotherapist", "status": "arrived",
    })
    assert client.post("/api/physio/sessions/bk-pt-home/complete").status_code == 409

    # Once OTP starts session (in_progress), completion succeeds & credits 80% = ₹800
    mem.db["dispatch_requests"][0]["status"] = "in_progress"
    r_ok1 = client.post("/api/physio/sessions/bk-pt-home/complete", json={"pre_vas": 7, "post_vas": 4, "rom_deg": 115})
    assert r_ok1.status_code == 200, r_ok1.text
    p1 = r_ok1.json()["payout"]
    assert p1["wallet_credited"] is True
    assert p1["gross_amount"] == 1000.0
    assert p1["platform_fee_amount"] == 200.0
    assert p1["provider_share_amount"] == 800.0
    assert p1["balance"] == 800.0

    # Payment row marked wallet_credited = True
    pay_row = next(p for p in mem.db["payments"] if p["id"] == "pay-pt-home")
    assert pay_row["wallet_credited"] is True
    assert pay_row["wallet_tx_id"] == p1["transaction_id"]

    # Double completion MUST NOT double-credit wallet!
    r_ok2 = client.post("/api/physio/sessions/bk-pt-home/complete", json={"pre_vas": 7, "post_vas": 4})
    assert r_ok2.status_code == 200
    assert r_ok2.json()["payout"]["duplicate"] is True
    assert len([t for t in mem.db["wallet_transactions"] if t["booking_id"] == "bk-pt-home"]) == 1
    assert mem.db["provider_wallets"][0]["balance"] == 800.0

    # 2. cash_on_visit does NOT credit wallet; records cash collection & commission receivable
    r_cash = client.post("/api/physio/sessions/bk-pt-walkin/complete", json={"cash_collected": True})
    assert r_cash.status_code == 200, r_cash.text
    pc = r_cash.json()["payout"]
    assert pc["mode"] == "cash_on_visit"
    assert pc["wallet_credited"] is False
    assert pc["cash_collection_status"] == "cash_collected"
    assert pc["platform_commission_receivable"] == 100.0
    assert pc["provider_retained_cash"] == 500.0
    assert mem.db["provider_wallets"][0]["balance"] == 800.0  # unchanged!

    # 3. GET /api/wallet/summary & GET /api/physio/wallet expose live ledger
    ws = client.get("/api/wallet/summary")
    assert ws.status_code == 200, ws.text
    assert ws.json()["balance"] == 800.0
    assert ws.json()["lifetime_earned"] == 800.0
    assert len(ws.json()["transactions"]) == 1
    assert client.get("/api/physio/wallet").json()["balance"] == 800.0

    # 4. Worker process_pending_settlements skips on_hold wallet, then settles cleanly when lifted
    mem.db["provider_wallets"][0]["on_hold"] = True
    worker_payments.process_pending_settlements.run()
    assert next(p for p in mem.db["payments"] if p["id"] == "pay-pt-home")["status"] == "captured"

    mem.db["provider_wallets"][0]["on_hold"] = False
    res_settle = worker_payments.process_pending_settlements.run()
    # Phase 7: automated sweep queues pending_payout honestly; never debits wallet or marks completed pre-transfer
    assert res_settle["queued"] >= 1
    assert res_settle["settled"] == 0
    assert next(p for p in mem.db["payments"] if p["id"] == "pay-pt-home")["status"] == "captured"
    queued_row = next(s for s in mem.db["settlements"] if s["payment_id"] == "pay-pt-home")
    assert queued_row["status"] == "pending_payout"
    assert not any(t["reason"] == "settlement" for t in mem.db["wallet_transactions"])

    # Admin confirms real payout transfer -> debits wallet and marks settled/completed
    from app.routers import payments as pay_router
    monkeypatch.setattr(pay_router, "supabase", mem)
    app.dependency_overrides[get_current_user] = lambda: {"sub": "admin-1", "role": "admin"}
    conf = client.post(
        f"/api/payments/settlements/{queued_row['id']}/confirm-transfer",
        json={"bank_reference": "UTR123456789"},
    )
    assert conf.status_code == 200, conf.text
    assert next(p for p in mem.db["payments"] if p["id"] == "pay-pt-home")["status"] == "settled"
    assert any(t["reason"] == "settlement" and t["direction"] == "debit" and t["amount"] == 800.0 for t in mem.db["wallet_transactions"])


# ─── 8. Ratings Across All 3 Physio Modes ───────────────────────────────────

def test_physio_ratings_online_walkin_and_home_visit(monkeypatch):
    mem = _MemDB(_seed_common())
    _wire_db(monkeypatch, mem)

    # Mark all 3 bookings completed
    for b in mem.db["bookings"]:
        if b["id"] in ("bk-pt-online", "bk-pt-walkin", "bk-pt-home"):
            b["status"] = "completed"
    mem.db["bookings"].append({
        "id": "bk-pt-open", "patient_id": "pat-1", "provider_id": "pt-u1",
        "provider_type": "physiotherapist", "service_type": "physiotherapy",
        "consultation_mode": "online", "status": "confirmed",
    })

    # Non-owner gets 403
    _as({"sub": "pat-2", "role": "patient", "name": "Other Patient"})
    assert client.post("/api/physio/bookings/bk-pt-online/rate", json={"stars": 5}).status_code == 403

    # Uncompleted booking gets 409
    _as({"sub": "pat-1", "role": "patient", "name": "Asha Patient"})
    assert client.post("/api/physio/bookings/bk-pt-open/rate", json={"stars": 5}).status_code == 409

    # Rate online (5), walk-in (4), home visit (3) -> average 4.0, count 3
    assert client.post("/api/physio/bookings/bk-pt-online/rate", json={"stars": 5, "comment": "Great video guidance"}).status_code == 200
    assert client.post("/api/physio/bookings/bk-pt-walkin/rate", json={"stars": 4}).status_code == 200
    r_home = client.post("/api/physio/bookings/bk-pt-home/rate", json={"stars": 3})
    assert r_home.status_code == 200
    assert r_home.json()["summary"] == {"average_stars": 4.0, "rating_count": 3}

    # Re-rating online from 5 -> 5 updates in place (count stays 3, never stacks!)
    r_upd = client.post("/api/physio/bookings/bk-pt-online/rate", json={"stars": 5, "comment": "Updated"})
    assert r_upd.status_code == 200
    assert r_upd.json()["summary"] == {"average_stars": 4.0, "rating_count": 3}
    assert len(mem.db["provider_ratings"]) == 3

    pt_prof = next(p for p in mem.db["physiotherapists"] if p["user_id"] == "pt-u1")
    assert pt_prof["rating"] == 4.0
    assert pt_prof["total_reviews"] == 3

    # Unrated physio stays NULL
    pt_unrated = next(p for p in mem.db["physiotherapists"] if p["user_id"] == "pt-u2")
    assert pt_unrated.get("rating") is None
