"""
Production-hardening regression suite for CallMedex Home Nursing (patient-to-nurse)
and shared cross-module P0 fixes (family_members.account_user_id, dispatch status CHECK).

Enforces real Postgres schema rules inside an in-memory PostgREST fake:
- Querying `family_members.user_id` raises 42703 (real column is `account_user_id`).
- Writing `dispatch_requests.status` outside the 11 valid CHECK values raises 23514.
- Writing `dispatch_requests.assignment_mode` outside ('advance','realtime','urgent') raises 23514.
- Writing `bookings.booking_kind` outside valid kinds raises 23514.
"""
from __future__ import annotations

import copy
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

import app.routers.dispatch as dispatch_router
import app.routers.nurse_visits as nv_mod
import app.routers.roster as roster_mod
import app.services.nurse_dispatch as nd_mod
import app.services.physio_dispatch as pd_mod
import app.workers.tasks.scheduled_dispatch as sd_mod
from app.services.nurse_dispatch import IST, NurseDispatchService, NurseServiceError
from app.services.physio_dispatch import ForbiddenPhysioError, PhysioServiceError

VALID_DISPATCH_STATUSES = frozenset({
    "searching",
    "provider_notified",
    "provider_accepted",
    "en_route",
    "arrived",
    "in_progress",
    "samples_delivered_to_lab",
    "completed",
    "cancelled",
    "no_provider",
    "needs_manual_assignment",
})
VALID_ASSIGNMENT_MODES = frozenset({"advance", "realtime", "urgent"})
VALID_BOOKING_KINDS = frozenset({
    "legacy", "home_collection", "walk_in", "nurse_visit", "physio_visit",
})


class _StrictResult:
    def __init__(self, data):
        self.data = data


class _StrictQuery:
    def __init__(self, db: "_StrictSchemaDB", table: str):
        self._db = db
        self._table = table
        self._op = "select"
        self._cols = ""
        self._payload = None
        self._filters = []
        self._order = None
        self._limit = None

    def _guard_column(self, col: str) -> None:
        if self._table == "family_members" and col == "user_id":
            raise RuntimeError("42703 column family_members.user_id does not exist")

    def _guard_payload(self, row: dict) -> None:
        if self._table == "family_members" and "user_id" in row:
            raise RuntimeError("42703 column family_members.user_id does not exist")
        if self._table == "dispatch_requests":
            if "status" in row and row["status"] not in VALID_DISPATCH_STATUSES:
                raise RuntimeError(
                    f"23514 dispatch_requests_status_check violated: {row['status']!r}"
                )
            if "assignment_mode" in row and row["assignment_mode"] not in VALID_ASSIGNMENT_MODES:
                raise RuntimeError(
                    f"23514 dispatch_requests_assignment_mode_check violated: {row['assignment_mode']!r}"
                )
        if self._table == "bookings" and "booking_kind" in row and row["booking_kind"] is not None:
            if row["booking_kind"] not in VALID_BOOKING_KINDS:
                raise RuntimeError(
                    f"23514 bookings_booking_kind_check violated: {row['booking_kind']!r}"
                )

    def select(self, cols="*"):
        self._op = "select"
        self._cols = cols or "*"
        if self._table == "family_members" and "user_id" in {c.strip() for c in self._cols.split(",")}:
            raise RuntimeError("42703 column family_members.user_id does not exist")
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
        self._guard_column(col)
        self._filters.append(("eq", col, val))
        return self

    def neq(self, col, val):
        self._guard_column(col)
        self._filters.append(("neq", col, val))
        return self

    def gte(self, col, val):
        self._guard_column(col)
        self._filters.append(("gte", col, val))
        return self

    def lte(self, col, val):
        self._guard_column(col)
        self._filters.append(("lte", col, val))
        return self

    def in_(self, col, vals):
        self._guard_column(col)
        self._filters.append(("in", col, list(vals)))
        return self

    @property
    def not_(self):
        parent = self

        class _Not:
            def in_(self, col, vals):
                parent._guard_column(col)
                parent._filters.append(("not_in", col, list(vals)))
                return parent

        return _Not()

    def order(self, col, desc=False):
        self._order = (col, bool(desc))
        return self

    def limit(self, n):
        self._limit = n
        return self

    def _matches(self, row: dict) -> bool:
        for op, col, val in self._filters:
            rv = row.get(col)
            if op == "eq" and rv != val:
                return False
            if op == "neq" and rv == val:
                return False
            if op == "gte" and (rv is None or str(rv) < str(val)):
                return False
            if op == "lte" and (rv is None or str(rv) > str(val)):
                return False
            if op == "in" and rv not in val:
                return False
            if op == "not_in" and rv in val:
                return False
        return True

    def execute(self):
        hook = self._db.hooks.get((self._op, self._table))
        if hook is not None:
            return hook(self)

        rows = self._db.db.setdefault(self._table, [])
        if self._op == "select":
            out = [copy.deepcopy(r) for r in rows if self._matches(r)]
            if self._order:
                col, desc = self._order
                out.sort(key=lambda r: str(r.get(col) or ""), reverse=desc)
            if self._limit is not None:
                out = out[: self._limit]
            return _StrictResult(out)

        if self._op == "insert":
            items = self._payload if isinstance(self._payload, list) else [self._payload]
            inserted = []
            for item in items:
                self._guard_payload(item)
                rec = copy.deepcopy(item)
                rec.setdefault("id", str(uuid.uuid4()))
                rows.append(rec)
                inserted.append(copy.deepcopy(rec))
            return _StrictResult(inserted)

        if self._op == "update":
            self._guard_payload(self._payload or {})
            updated = []
            for r in rows:
                if self._matches(r):
                    r.update(copy.deepcopy(self._payload or {}))
                    updated.append(copy.deepcopy(r))
            return _StrictResult(updated)

        if self._op == "delete":
            kept, removed = [], []
            for r in rows:
                (removed if self._matches(r) else kept).append(r)
            self._db.db[self._table] = kept
            return _StrictResult([copy.deepcopy(r) for r in removed])

        return _StrictResult([])


class _StrictSchemaDB:
    def __init__(self, seed: dict):
        self.db = copy.deepcopy(seed)
        self.hooks = {}

    def table(self, name: str) -> _StrictQuery:
        return _StrictQuery(self, name)


def _seed_env():
    pat_id = "11111111-1111-1111-1111-111111111111"
    nurse_id = "22222222-2222-2222-2222-222222222222"
    physio_id = "33333333-3333-3333-3333-333333333333"
    fm_self = "aaaa1111-1111-1111-1111-111111111111"
    fm_mom = "bbbb2222-2222-2222-2222-222222222222"
    fm_other = "cccc3333-3333-3333-3333-333333333333"
    return {
        "users": [
            {"id": pat_id, "full_name": "L S NAIDU", "mobile": "+919000000101", "role": "patient", "is_active": True, "registration_status": "active"},
            {"id": nurse_id, "full_name": "Ananya Nurse", "mobile": "+919000000202", "email": "ananya@example.com", "role": "nurse", "city": "Visakhapatnam", "is_active": True, "registration_status": "active"},
            {"id": physio_id, "full_name": "Rohan Physio", "mobile": "+919000000303", "email": "rohan@example.com", "role": "physiotherapist", "city": "Visakhapatnam", "is_active": True, "registration_status": "active"},
        ],
        "nurses": [
            {
                "user_id": nurse_id,
                "full_name": "Ananya Nurse",
                "verification_status": "verified",
                "nurse_type": "full_time",
                "is_online": True,
                "base_lat": 17.721,
                "base_lng": 83.301,
                "city": "Visakhapatnam",
                "service_radius_km": 20,
                "scope_of_services": [],
            }
        ],
        "physiotherapists": [
            {
                "id": "pt-row-1",
                "user_id": physio_id,
                "full_name": "Rohan Physio",
                "verification_status": "verified",
                "consultation_mode": "both",
                "available_for_home_visit": True,
                "available_for_online": True,
                "home_visit_fee": 700,
                "consultation_fee": 500,
                "base_lat": 17.722,
                "base_lng": 83.302,
                "city": "Visakhapatnam",
                "district": "Visakhapatnam",
                "service_radius_km": 15,
                "scope_of_services": [],
            }
        ],
        "doctor_availability": [
            {"id": f"av-{dow}", "doctor_id": physio_id, "day_of_week": dow, "start_time": "08:00", "end_time": "20:00", "slot_duration_minutes": 60, "consultation_mode": "home_visit", "max_patients_per_slot": 1, "is_active": True}
            for dow in range(7)
        ],
        "family_members": [
            {
                "id": fm_self,
                "account_user_id": pat_id,
                "full_name": "L S NAIDU",
                "is_self": True,
                "relationship": "self",
                "gender": "Male",
                "date_of_birth": "1985-05-10",
                "address": "Old Saved Home, MVP Colony",
                "city": "Visakhapatnam",
                "district": "Visakhapatnam",
                "lat": 17.740,
                "lng": 83.330,
            },
            {
                "id": fm_mom,
                "account_user_id": pat_id,
                "full_name": "Savitri Devi",
                "is_self": False,
                "relationship": "Mother",
                "gender": "Female",
                "date_of_birth": "1958-01-15",
                "address": "Saved Mom House",
                "city": "Visakhapatnam",
                "district": "Visakhapatnam",
                "lat": 17.735,
                "lng": 83.325,
            },
            {
                "id": fm_other,
                "account_user_id": "99999999-9999-9999-9999-999999999999",
                "full_name": "Stranger",
                "is_self": True,
                "address": "Elsewhere",
                "lat": 17.720,
                "lng": 83.300,
            },
        ],
        "provider_locations": [
            {"user_id": nurse_id, "provider_type": "nurse", "is_online": True, "current_lat": 17.721, "current_lng": 83.301},
        ],
        "provider_settings": [],
        "bookings": [],
        "booking_subjects": [],
        "booking_history": [],
        "dispatch_requests": [],
        "dispatch_offers": [],
        "nurse_roster": [],
        "nurse_visit_logs": [],
        "patient_biomarkers": [],
        "provider_commission_receivables": [],
        "physio_roster": [],
        "consultation_fees": [],
        "doctor_blocked_dates": [],
        "payments": [],
        "notifications": [],
    }


def _pay_controls_stub():
    return {
        "payments_enabled": True,
        "testing_bypass_enabled": False,
        "online_razorpay_enabled": False,
        "cashfree_enabled": False,
        "phonepe_enabled": False,
        "merchant_qr_enabled": True,
        "cash_on_visit_enabled": True,
        "require_upfront_payment": {},
    }


# ── P0-1, P1-4, P1-5, P1-7: Nursing family_members, coords, subjects, dup guard ─

@pytest.mark.asyncio
async def test_nursing_self_booking_coords_preservation_subjects_and_errors(monkeypatch):
    mem = _StrictSchemaDB(_seed_env())
    monkeypatch.setattr(nd_mod, "supabase", mem)
    monkeypatch.setattr(roster_mod, "supabase", mem)

    pat_id = "11111111-1111-1111-1111-111111111111"
    fm_self = "aaaa1111-1111-1111-1111-111111111111"
    fm_mom = "bbbb2222-2222-2222-2222-222222222222"
    fm_other = "cccc3333-3333-3333-3333-333333333333"
    future_day = (datetime.now(IST).date() + timedelta(days=2)).isoformat()

    with (
        patch("app.services.payment_controls.PaymentControlsService.get_controls", return_value=_pay_controls_stub()),
        patch("app.services.payment_controls.is_production_env", return_value=True),
        patch("app.services.ratings.get_summaries", return_value={}),
        patch.object(nd_mod, "_notify_nurse_offer", new=AsyncMock()),
    ):
        # 1. Self booking preserves freshly pinned Step 2 doorstep coords/address (P1-4)
        res = await NurseDispatchService.create_nurse_booking(
            patient_id=pat_id,
            service_id="nurse_rbs_monitoring",
            patient_lat=17.7111,
            patient_lng=83.2999,
            patient_address="Fresh Pinned Doorstep, Beach Rd",
            patient_address_details={"house": "Flat 4B", "floor": "4", "landmark": "Near Park"},
            city="Visakhapatnam",
            booking_date=future_day,
            slot_time="08:00",
            family_member_id=fm_self,
            payment_method="cash_on_visit",
        )
        assert res["success"] is True
        b1 = next(b for b in mem.db["bookings"] if b["id"] == res["booking_id"])
        assert b1["collection_lat"] == pytest.approx(17.7111)
        assert b1["collection_lng"] == pytest.approx(83.2999)
        assert b1["collection_address"] == "Fresh Pinned Doorstep, Beach Rd"
        assert "Doorstep details: House: Flat 4B, Floor: 4, Landmark: Near Park" in b1["notes"]
        # Verified subject persisted in booking_subjects (P1-7)
        assert any(s["booking_id"] == b1["id"] and s["family_member_id"] == fm_self for s in mem.db["booking_subjects"])

        # 2. Missing request coords (0,0) fall back to saved family_members address/coords
        res_fb = await NurseDispatchService.create_nurse_booking(
            patient_id=pat_id,
            service_id="nurse_vitals",
            patient_lat=0.0,
            patient_lng=0.0,
            patient_address="",
            city="",
            booking_date=future_day,
            slot_time="11:00",
            family_member_id=fm_mom,
            payment_method="cash_on_visit",
        )
        b_fb = next(b for b in mem.db["bookings"] if b["id"] == res_fb["booking_id"])
        assert b_fb["collection_lat"] == pytest.approx(17.735)
        assert b_fb["collection_lng"] == pytest.approx(83.325)
        assert b_fb["collection_address"] == "Saved Mom House"

        # 3. GET /api/nurse/jobs resolves actual family_members patient name from booking_subjects (P1-7)
        jobs_res = await roster_mod.my_nurse_jobs(
            timeframe="upcoming",
            date=None,
            user={"sub": "22222222-2222-2222-2222-222222222222", "role": "nurse"},
        )
        names_by_booking = {j["booking_id"]: j["patient_name"] for j in jobs_res["jobs"]}
        assert names_by_booking[res_fb["booking_id"]] == "Savitri Devi"

        # 4. Foreign family_member_id -> 403
        with pytest.raises(NurseServiceError) as exc_403:
            await NurseDispatchService.create_nurse_booking(
                patient_id=pat_id,
                service_id="nurse_rbs_monitoring",
                patient_lat=17.72,
                patient_lng=83.30,
                patient_address="Vizag",
                booking_date=future_day,
                slot_time="12:00",
                family_member_id=fm_other,
                payment_method="cash_on_visit",
            )
        assert exc_403.value.status_code == 403

        # 5. DB outage on family_members ownership check -> 503
        mem.hooks[("select", "family_members")] = lambda q: (_ for _ in ()).throw(RuntimeError("db down"))
        with pytest.raises(NurseServiceError) as exc_503:
            await NurseDispatchService.create_nurse_booking(
                patient_id=pat_id,
                service_id="nurse_rbs_monitoring",
                patient_lat=17.72,
                patient_lng=83.30,
                patient_address="Vizag",
                booking_date=future_day,
                slot_time="14:00",
                family_member_id=fm_self,
                payment_method="cash_on_visit",
            )
        assert exc_503.value.status_code == 503


@pytest.mark.asyncio
async def test_urgent_now_rbs_different_family_members_do_not_collide(monkeypatch):
    mem = _StrictSchemaDB(_seed_env())
    monkeypatch.setattr(nd_mod, "supabase", mem)
    pat_id = "11111111-1111-1111-1111-111111111111"
    fm_self = "aaaa1111-1111-1111-1111-111111111111"
    fm_mom = "bbbb2222-2222-2222-2222-222222222222"

    with (
        patch("app.services.payment_controls.PaymentControlsService.get_controls", return_value=_pay_controls_stub()),
        patch("app.services.payment_controls.is_production_env", return_value=True),
        patch("app.services.ratings.get_summaries", return_value={}),
        patch.object(nd_mod, "_notify_nurse_offer", new=AsyncMock()),
    ):
        r1 = await NurseDispatchService.create_nurse_booking(
            patient_id=pat_id,
            service_id="nurse_rbs_monitoring",
            patient_lat=17.72,
            patient_lng=83.30,
            patient_address="Door 1",
            slot_time="NOW",
            urgency="urgent",
            family_member_id=fm_self,
            payment_method="cash_on_visit",
        )
        r2 = await NurseDispatchService.create_nurse_booking(
            patient_id=pat_id,
            service_id="nurse_rbs_monitoring",
            patient_lat=17.72,
            patient_lng=83.30,
            patient_address="Door 1",
            slot_time="NOW",
            urgency="urgent",
            family_member_id=fm_mom,
            payment_method="cash_on_visit",
        )
        assert not r1.get("duplicate_suppressed")
        assert not r2.get("duplicate_suppressed")
        assert r1["booking_id"] != r2["booking_id"]

        # Rapid double-submit for same subject DOES suppress
        r1_dup = await NurseDispatchService.create_nurse_booking(
            patient_id=pat_id,
            service_id="nurse_rbs_monitoring",
            patient_lat=17.72,
            patient_lng=83.30,
            patient_address="Door 1",
            slot_time="NOW",
            urgency="urgent",
            family_member_id=fm_self,
            payment_method="cash_on_visit",
        )
        assert r1_dup.get("duplicate_suppressed") is True
        assert r1_dup["booking_id"] == r1["booking_id"]


# ── P0-1: Physio family_members.account_user_id + coords preservation ─────────

@pytest.mark.asyncio
async def test_physio_family_member_account_user_id_and_coords_preservation(monkeypatch):
    mem = _StrictSchemaDB(_seed_env())
    monkeypatch.setattr(pd_mod, "supabase", mem)
    pat_id = "11111111-1111-1111-1111-111111111111"
    fm_self = "aaaa1111-1111-1111-1111-111111111111"
    fm_other = "cccc3333-3333-3333-3333-333333333333"
    future_day = (datetime.now(IST).date() + timedelta(days=3)).isoformat()

    with (
        patch("app.services.payment_controls.PaymentControlsService.get_controls", return_value=_pay_controls_stub()),
        patch("app.services.payment_controls.is_production_env", return_value=True),
        patch("app.services.ratings.get_summaries", return_value={}),
        patch.object(pd_mod, "_notify_physio_offer", new=AsyncMock()),
    ):
        res = await pd_mod.PhysioDispatchService.create_physio_booking(
            patient_id=pat_id,
            service_ids=["pt_home_session"],
            mode="home_visit",
            booking_date=future_day,
            slot_time="10:00",
            family_member_id=fm_self,
            patient_lat=17.7105,
            patient_lng=83.2988,
            patient_address="Pinned Physio Doorstep",
            city="Visakhapatnam",
            district="Visakhapatnam",
            payment_method="cash_on_visit",
        )
        assert res["success"] is True
        b = next(r for r in mem.db["bookings"] if r["id"] == res["booking_id"])
        assert b["collection_lat"] == pytest.approx(17.7105)
        assert b["collection_lng"] == pytest.approx(83.2988)
        assert b["collection_address"] == "Pinned Physio Doorstep"

        with pytest.raises(ForbiddenPhysioError):
            await pd_mod.PhysioDispatchService.create_physio_booking(
                patient_id=pat_id,
                service_ids=["pt_home_session"],
                mode="home_visit",
                booking_date=future_day,
                slot_time="12:00",
                family_member_id=fm_other,
                patient_lat=17.7105,
                patient_lng=83.2988,
                patient_address="Vizag",
                payment_method="cash_on_visit",
            )

        mem.hooks[("select", "family_members")] = lambda q: (_ for _ in ()).throw(RuntimeError("db down"))
        with pytest.raises(PhysioServiceError) as exc_503:
            await pd_mod.PhysioDispatchService.create_physio_booking(
                patient_id=pat_id,
                service_ids=["pt_home_session"],
                mode="home_visit",
                booking_date=future_day,
                slot_time="14:00",
                family_member_id=fm_self,
                patient_lat=17.7105,
                patient_lng=83.2988,
                patient_address="Vizag",
                payment_method="cash_on_visit",
            )
        assert exc_503.value.status_code == 503


# ── P0-3: roster.py confirm_nurse_job & my_nurse_jobs closed-status filters ───

@pytest.mark.asyncio
async def test_roster_confirm_uses_provider_accepted_and_excludes_closed(monkeypatch):
    mem = _StrictSchemaDB(_seed_env())
    nurse_id = "22222222-2222-2222-2222-222222222222"
    today = datetime.now(IST).date().isoformat()

    mem.db["bookings"].append({
        "id": "b-open", "patient_id": "11111111-1111-1111-1111-111111111111",
        "service_type": "nurse_visit", "status": "confirmed", "collection_date": today, "slot_id": f"nurse|{today}|10:00|nurse_vitals",
    })
    mem.db["dispatch_requests"].extend([
        {"id": "dr-open", "booking_id": "b-open", "provider_type": "nurse", "assigned_provider_id": nurse_id, "scheduled_for": today, "status": "provider_notified", "assignment_mode": "advance"},
        {"id": "dr-done", "provider_type": "nurse", "assigned_provider_id": nurse_id, "scheduled_for": today, "status": "completed", "assignment_mode": "advance"},
        {"id": "dr-cancel", "provider_type": "nurse", "assigned_provider_id": nurse_id, "scheduled_for": today, "status": "cancelled", "assignment_mode": "advance"},
        {"id": "dr-noprov", "provider_type": "nurse", "assigned_provider_id": nurse_id, "scheduled_for": today, "status": "no_provider", "assignment_mode": "advance"},
        {"id": "dr-manual", "provider_type": "nurse", "assigned_provider_id": nurse_id, "scheduled_for": today, "status": "needs_manual_assignment", "assignment_mode": "advance"},
    ])
    monkeypatch.setattr(roster_mod, "supabase", mem)

    jobs_out = await roster_mod.my_nurse_jobs(timeframe="today", date=None, user={"sub": nurse_id, "role": "nurse"})
    assert [j["id"] for j in jobs_out["jobs"]] == ["dr-open"]
    assert jobs_out["jobs"][0]["awaiting_confirmation"] is True

    confirm_out = await roster_mod.confirm_nurse_job("dr-open", user={"sub": nurse_id, "role": "nurse"})
    assert confirm_out["confirmed"] is True
    updated_dr = next(d for d in mem.db["dispatch_requests"] if d["id"] == "dr-open")
    assert updated_dr["status"] == "provider_accepted"
    assert updated_dr.get("accepted_at")
    assert updated_dr.get("updated_at")


# ── P1-1 & P1-2: complete_nurse_session vitals, 6 biomarkers, URL & guards ───

@pytest.mark.asyncio
async def test_complete_nurse_session_persists_vitals_6_biomarkers_and_guards(monkeypatch):
    mem = _StrictSchemaDB(_seed_env())
    pat_id = "11111111-1111-1111-1111-111111111111"
    nurse_id = "22222222-2222-2222-2222-222222222222"
    b_id = "b-complete-1"
    mem.db["bookings"].append({
        "id": b_id,
        "patient_id": pat_id,
        "provider_id": nurse_id,
        "provider_type": "nurse",
        "service_type": "nurse_visit",
        "status": "in_progress",
        "payment_method": "online",
        "payment_status": "paid",
        "final_amount": 300.0,
        "total_price": 300.0,
    })
    mem.db["dispatch_requests"].append({
        "id": "dr-comp-1",
        "booking_id": b_id,
        "assigned_provider_id": nurse_id,
        "provider_type": "nurse",
        "status": "in_progress",
        "assignment_mode": "urgent",
    })
    monkeypatch.setattr(nv_mod, "supabase", mem)

    # 1. Rejects javascript: attachment_url with 422 before mutating status
    with pytest.raises(HTTPException) as exc_js:
        await nv_mod.complete_nurse_session(
            booking_id=b_id,
            body=nv_mod.NurseSessionCompleteRequest(attachment_url="javascript:alert(1)", procedure_notes="Bad"),
            current_user={"sub": nurse_id, "role": "nurse"},
        )
    assert exc_js.value.status_code == 422
    assert mem.db["bookings"][0]["status"] == "in_progress"

    # 2. Rejects provider_id == patient_id sentinel
    mem.db["bookings"].append({
        "id": "b-sentinel", "patient_id": pat_id, "provider_id": pat_id,
        "service_type": "nurse_visit", "status": "in_progress", "payment_status": "pay_on_visit",
    })
    with pytest.raises(HTTPException) as exc_sent:
        await nv_mod.complete_nurse_session(
            booking_id="b-sentinel",
            body=nv_mod.NurseSessionCompleteRequest(procedure_notes="Attempt"),
            current_user={"sub": pat_id, "role": "nurse"},
        )
    assert exc_sent.value.status_code == 409

    # 3. Persists vitals + wound/procedure notes & syncs all 6 biomarkers
    req = nv_mod.NurseSessionCompleteRequest(
        vitals={
            "bp_systolic": 122,
            "bp_diastolic": 78,
            "heart_rate": 76,
            "spo2": 98,
            "temperature_f": 98.4,
            "blood_glucose": 112,
        },
        wound_care_notes="Clean dry dressing applied.",
        procedure_notes="RBS + vitals logged.",
        attachment_url="https://cdn.example.com/wound.jpg",
    )
    with (
        patch("app.services.wallet.WalletService.credit", return_value={"success": True, "transaction_id": "tx-1", "balance": 240.0}),
        patch("app.services.payment.PaymentService._find_captured_payment_for_booking", return_value=None),
        patch("app.services.notification_engine.NotificationEngine.send_multi", new=AsyncMock()),
    ):
        out = await nv_mod.complete_nurse_session(b_id, req, {"sub": nurse_id, "role": "nurse"})
        assert out["success"] is True
        assert out["biomarkers_saved"] == 6
        assert len(mem.db["nurse_visit_logs"]) == 1
        codes = {r["observation_code"] for r in mem.db["patient_biomarkers"]}
        assert codes == {"SPO2", "HEART_RATE", "GLUCOSE_RANDOM", "BP_SYSTOLIC", "BP_DIASTOLIC", "TEMPERATURE_F"}

        # Retry with identical payload does NOT duplicate nurse_visit_logs
        retry_out = await nv_mod.complete_nurse_session(b_id, req, {"sub": nurse_id, "role": "nurse"})
        assert retry_out["already_completed"] is True
        assert len(mem.db["nurse_visit_logs"]) == 1


# ── P1-9a, P1-9b: dispatch.py nurse completion bypass block & assignment_mode ─

@pytest.mark.asyncio
async def test_dispatch_blocks_nurse_direct_complete_and_returns_assignment_mode(monkeypatch):
    mem = _StrictSchemaDB(_seed_env())
    pat_id = "11111111-1111-1111-1111-111111111111"
    nurse_id = "22222222-2222-2222-2222-222222222222"
    mem.db["bookings"].append({"id": "b-disp", "patient_id": pat_id, "service_type": "nurse_visit", "status": "in_progress"})
    mem.db["dispatch_requests"].append({
        "id": "dr-disp",
        "booking_id": "b-disp",
        "patient_id": pat_id,
        "assigned_provider_id": nurse_id,
        "provider_type": "nurse",
        "status": "in_progress",
        "assignment_mode": "advance",
    })
    monkeypatch.setattr(dispatch_router, "supabase", mem)
    import app.database as db_mod
    monkeypatch.setattr(db_mod, "supabase", mem)

    fb = await dispatch_router.get_dispatch_for_booking("b-disp", current_user={"sub": pat_id, "role": "patient"})
    assert fb["dispatch_id"] == "dr-disp"
    assert fb["assignment_mode"] == "advance"
    assert fb["status"] == "in_progress"

    with pytest.raises(HTTPException) as exc:
        await dispatch_router.update_task_status_lifecycle(
            "dr-disp",
            dispatch_router.StatusUpdate(status="completed"),
            current_user={"sub": nurse_id, "role": "nurse"},
        )
    assert exc.value.status_code == 409
    assert "/api/nurse/sessions/b-disp/complete" in exc.value.detail


# ── P1-9c, P1-9e, P1-3: IST midnight window, reassign guard, no sentinel ──────

def test_busy_windows_converts_utc_to_ist_around_midnight(monkeypatch):
    mem = _StrictSchemaDB(_seed_env())
    nurse_id = "22222222-2222-2222-2222-222222222222"
    # 2026-12-26T19:00:00Z == 2026-12-27T00:30:00+05:30 (IST date is 2026-12-27, NOT 2026-12-26!)
    mem.db["dispatch_requests"].append({
        "id": "dr-mid",
        "provider_type": "nurse",
        "assigned_provider_id": nurse_id,
        "status": "provider_accepted",
        "assignment_mode": "urgent",
        "created_at": "2026-12-26T19:00:00Z",
        "duration_minutes": 45,
    })
    monkeypatch.setattr(nd_mod, "supabase", mem)
    _, counts_27 = nd_mod._load_nurse_busy_windows([nurse_id], "2026-12-27")
    _, counts_26 = nd_mod._load_nurse_busy_windows([nurse_id], "2026-12-26")
    assert counts_27.get(nurse_id) == 1
    assert counts_26.get(nurse_id, 0) == 0


@pytest.mark.asyncio
async def test_reassign_refuses_in_flight_or_closed_statuses(monkeypatch):
    mem = _StrictSchemaDB(_seed_env())
    monkeypatch.setattr(nd_mod, "supabase", mem)
    for st in ("en_route", "arrived", "in_progress", "completed", "cancelled"):
        did = f"dr-{st}"
        mem.db["dispatch_requests"].append({"id": did, "provider_type": "nurse", "status": st, "assignment_mode": "advance"})
        res = await NurseDispatchService.reassign_nurse_dispatch(did, declined_nurse_id="22222222-2222-2222-2222-222222222222")
        assert res["reassigned"] is False
        assert res["skipped"] is True


def test_safe_insert_booking_never_sets_provider_id_to_patient_id(monkeypatch):
    mem = _StrictSchemaDB(_seed_env())
    def _reject_null_provider(q):
        raise RuntimeError("23502 null value in column provider_id violates not-null constraint")
    mem.hooks[("insert", "bookings")] = _reject_null_provider
    monkeypatch.setattr(nd_mod, "supabase", mem)

    with pytest.raises(RuntimeError, match="provider_id"):
        nd_mod._safe_insert_booking({
            "id": "b-null-prov",
            "patient_id": "11111111-1111-1111-1111-111111111111",
            "provider_id": None,
            "booking_kind": "nurse_visit",
        })


# ── P1-9f: scheduled_dispatch payment gate & searching deduplication ──────────

def test_trigger_upcoming_nurse_dispatches_checks_payment_and_dedupes_searching(monkeypatch):
    mem = _StrictSchemaDB(_seed_env())
    now_utc = datetime.now(timezone.utc)
    slot_iso = (now_utc + timedelta(minutes=30)).isoformat()
    mem.db["bookings"].extend([
        {
            "id": "b-unpaid", "patient_id": "p1", "service_type": "nurse_visit", "status": "confirmed",
            "payment_method": "online", "payment_status": "pending", "slot_start": slot_iso,
            "collection_lat": 17.72, "collection_lng": 83.30, "collection_city": "Visakhapatnam",
        },
        {
            "id": "b-searching", "patient_id": "p2", "service_type": "nurse_visit", "status": "confirmed",
            "payment_method": "cash_on_visit", "payment_status": "pay_on_visit", "slot_start": slot_iso,
            "collection_lat": 17.72, "collection_lng": 83.30, "collection_city": "Visakhapatnam",
        },
    ])
    mem.db["dispatch_requests"].append({
        "id": "dr-already-searching", "booking_id": "b-searching",
        "provider_type": "nurse", "status": "searching", "assignment_mode": "urgent",
    })
    monkeypatch.setattr(sd_mod, "supabase", mem)

    dispatch_mock = AsyncMock()
    with (
        patch.object(nd_mod.NurseDispatchService, "dispatch_bookings", new=dispatch_mock),
        patch("app.services.roster.ensure_collection_coords", return_value=True),
        patch("app.services.payment_controls.is_booking_payment_access_allowed", side_effect=lambda b: (b["id"] != "b-unpaid", "unpaid")),
    ):
        count = sd_mod._trigger_upcoming_nurse_dispatches(
            (now_utc - timedelta(minutes=10)).isoformat(),
            (now_utc + timedelta(minutes=90)).isoformat(),
        )
    assert count == 0
    dispatch_mock.assert_not_awaited()


# ── P2-4 & direct booking conflict on leave ───────────────────────────────────

@pytest.mark.asyncio
async def test_coverage_validation_and_direct_booking_leave_conflict(monkeypatch):
    mem = _StrictSchemaDB(_seed_env())
    nurse_id = "22222222-2222-2222-2222-222222222222"
    tomorrow = (datetime.now(IST).date() + timedelta(days=1)).isoformat()
    mem.db["bookings"].append({
        "id": "b-direct-leave",
        "patient_id": "11111111-1111-1111-1111-111111111111",
        "provider_id": nurse_id,
        "service_type": "nurse_visit",
        "status": "confirmed",
        "collection_date": tomorrow,
        "slot_start": f"{tomorrow}T10:00:00+05:30",
    })
    monkeypatch.setattr(nv_mod, "supabase", mem)

    with pytest.raises(HTTPException) as exc_lat:
        await nv_mod.check_nurse_coverage(lat=999.0, lng=83.30, target_date=tomorrow)
    assert exc_lat.value.status_code == 422

    with pytest.raises(HTTPException) as exc_dt:
        await nv_mod.check_nurse_coverage(lat=17.72, lng=83.30, target_date="not-a-date")
    assert exc_dt.value.status_code == 400

    with (
        patch("app.services.ops_alerts.OpsAlertService.create_alert") as alert_mock,
        patch("app.services.notification_engine.NotificationEngine.send_multi", new=AsyncMock()) as notif_mock,
    ):
        avail_res = await nv_mod.set_nurse_availability(
            nv_mod.NurseAvailabilityRequest(date=tomorrow, status="leave", shift_window="all_day"),
            user={"sub": nurse_id, "role": "nurse"},
        )
    assert avail_res["ok"] is True
    assert any(e.get("direct_booking_conflict") and e["booking_id"] == "b-direct-leave" for e in avail_res["escalated"])
    alert_mock.assert_called_once()
    notif_mock.assert_awaited_once()
