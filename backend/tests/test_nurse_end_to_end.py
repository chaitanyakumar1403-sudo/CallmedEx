"""
Comprehensive Real-World End-to-End Test Suite for Home Nursing Care:
  1. Locality coverage detection (no_coverage, immediate_available, city_fallback)
  2. Urgent <1hr radar broadcast to all free local nurses + atomic first-accept race
  3. Scheduled advance assignment: Full-Time priority > Part-Time + roster & slot-conflict guards
  4. Multi-day Daily Wound Dressing series (same-nurse preference + per-day leave fallback)
  5. Nurse decline & leave cascade reassignment
  6. Razorpay online payment series sum (`resolve_booking_amount`) + delayed dispatch activation
  7. Nurse bedside vitals authorization fix + real empty `GET /api/nurse/jobs` (no mock patients)
  8. 90-minute safety-net scheduled nurse radar trigger
"""
import copy
import hmac
import hashlib
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch, AsyncMock

import pytest

from app.services.nurse_dispatch import NurseDispatchService, IST
from app.services.dispatch_engine import UniversalDispatchEngine
from app.services.payment import PaymentService
from app.routers.nurse_visits import (
    record_nurse_visit_vitals,
    set_nurse_availability,
    NurseVitalsLogRequest,
    NurseAvailabilityRequest,
)
from app.routers.roster import my_nurse_jobs


class InMemoryTable:
    """Thread-safe minimal PostgREST query simulator for E2E nursing tests."""

    def __init__(self, store: dict, name: str):
        self._store = store
        self._name = name
        self._rows_ref = store.setdefault(name, [])
        self._op = "select"
        self._filters = []
        self._limit = None
        self._order_by = None
        self._order_desc = False
        self._payload = None
        self._invert = False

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

    @property
    def not_(self):
        self._invert = True
        return self

    def _next_inv(self):
        inv = self._invert
        self._invert = False
        return inv

    def eq(self, col, val):
        inv = self._next_inv()
        self._filters.append(lambda r: (r.get(col) != val) if inv else (r.get(col) == val))
        return self

    def neq(self, col, val):
        inv = self._next_inv()
        self._filters.append(lambda r: (r.get(col) == val) if inv else (r.get(col) != val))
        return self

    def in_(self, col, vals):
        inv = self._next_inv()
        val_set = list(vals)
        self._filters.append(
            lambda r: (r.get(col) not in val_set) if inv else (r.get(col) in val_set)
        )
        return self

    def is_(self, col, val):
        inv = self._next_inv()
        if str(val).lower() == "null":
            self._filters.append(
                lambda r: (r.get(col) is not None) if inv else (r.get(col) is None)
            )
        else:
            self._filters.append(
                lambda r: (r.get(col) != val) if inv else (r.get(col) == val)
            )
        return self

    def ilike(self, col, pattern):
        needle = str(pattern).replace("%", "").lower()
        self._filters.append(lambda r: needle in str(r.get(col) or "").lower())
        return self

    def gte(self, col, val):
        self._filters.append(lambda r: str(r.get(col) or "") >= str(val))
        return self

    def lte(self, col, val):
        self._filters.append(lambda r: str(r.get(col) or "") <= str(val))
        return self

    def or_(self, expr: str):
        clauses = [c.strip() for c in expr.split(",") if c.strip()]

        def _match(row):
            for c in clauses:
                parts = c.split(".", 2)
                if len(parts) != 3:
                    continue
                col, op, val = parts
                rval = row.get(col)
                if op == "eq" and str(rval) == val:
                    return True
                if op == "gte" and str(rval or "") >= val:
                    return True
            return False

        self._filters.append(_match)
        return self

    def order(self, col, desc=False):
        self._order_by = col
        self._order_desc = desc
        return self

    def limit(self, n):
        self._limit = n
        return self

    def _matches(self, row):
        return all(fn(row) for fn in self._filters)

    def execute(self):
        if self._op == "insert":
            items = self._payload if isinstance(self._payload, list) else [self._payload]
            inserted = []
            for item in items:
                row = copy.deepcopy(item)
                row.setdefault("id", str(uuid.uuid4()))
                self._rows_ref.append(row)
                inserted.append(copy.deepcopy(row))
            return type("Res", (), {"data": inserted})()

        matched = [r for r in self._rows_ref if self._matches(r)]

        if self._op == "update":
            updated = []
            for r in matched:
                r.update(copy.deepcopy(self._payload))
                updated.append(copy.deepcopy(r))
            return type("Res", (), {"data": updated})()

        if self._op == "delete":
            self._store[self._name] = [r for r in self._rows_ref if r not in matched]
            return type("Res", (), {"data": [copy.deepcopy(r) for r in matched]})()

        if self._order_by:
            matched.sort(key=lambda r: str(r.get(self._order_by) or ""), reverse=self._order_desc)
        if self._limit is not None:
            matched = matched[: self._limit]
        return type("Res", (), {"data": [copy.deepcopy(r) for r in matched]})()


class FakeSupabase:
    def __init__(self, initial: dict | None = None):
        self.store = copy.deepcopy(initial or {})
        for tbl in (
            "users",
            "nurses",
            "nurse_roster",
            "bookings",
            "dispatch_requests",
            "dispatch_offers",
            "dispatch_otps",
            "provider_locations",
            "nurse_visit_logs",
            "patient_biomarkers",
            "payments",
        ):
            self.store.setdefault(tbl, [])

    def table(self, name: str):
        return InMemoryTable(self.store, name)


def _seed_store():
    """Seed Visakhapatnam area patient, 2 Full-Time nurses (one close, one backup), 1 Part-Time nurse."""
    return {
        "users": [
            {"id": "pat-1", "role": "patient", "full_name": "Arun Rao", "mobile": "9000011111", "email": "arun@test.com"},
            {"id": "pat-2", "role": "patient", "full_name": "Meena Nair", "mobile": "9000022222", "email": "meena@test.com"},
            {"id": "nurse-ft-1", "role": "nurse", "full_name": "Anitha Devi", "mobile": "9111111111", "city": "Visakhapatnam", "district": "Visakhapatnam", "is_online": True, "profile_photo_url": ""},
            {"id": "nurse-ft-2", "role": "nurse", "full_name": "Kavitha Kumari", "mobile": "9222222222", "city": "Visakhapatnam", "district": "Visakhapatnam", "is_online": True, "profile_photo_url": ""},
            {"id": "nurse-pt-1", "role": "nurse", "full_name": "Priya Menon", "mobile": "9333333333", "city": "Visakhapatnam", "district": "Visakhapatnam", "is_online": True, "profile_photo_url": ""},
        ],
        "nurses": [
            {
                "id": "nr-1", "user_id": "nurse-ft-1", "verification_status": "verified",
                "nurse_type": "full_time", "is_online": True,
                "current_lat": 17.7300, "current_lng": 83.3185, "base_lat": 17.7300, "base_lng": 83.3185,
                "city": "Visakhapatnam", "district": "Visakhapatnam", "service_radius_km": 20, "rating": 4.9,
            },
            {
                "id": "nr-2", "user_id": "nurse-ft-2", "verification_status": "verified",
                "nurse_type": "full_time", "is_online": True,
                "current_lat": 17.7420, "current_lng": 83.3300, "base_lat": 17.7420, "base_lng": 83.3300,
                "city": "Visakhapatnam", "district": "Visakhapatnam", "service_radius_km": 20, "rating": 4.7,
            },
            {
                "id": "nr-3", "user_id": "nurse-pt-1", "verification_status": "verified",
                "nurse_type": "part_time", "is_online": True,
                # Slightly closer than FT-1, testing Full-Time preference for scheduled visits!
                "current_lat": 17.7285, "current_lng": 83.3165, "base_lat": 17.7285, "base_lng": 83.3165,
                "city": "Visakhapatnam", "district": "Visakhapatnam", "service_radius_km": 15, "rating": 4.8,
            },
        ],
        "provider_locations": [
            {"provider_id": "nurse-ft-1", "provider_type": "nurse", "is_online": True, "lat": 17.7300, "lng": 83.3185},
            {"provider_id": "nurse-ft-2", "provider_type": "nurse", "is_online": True, "lat": 17.7420, "lng": 83.3300},
            {"provider_id": "nurse-pt-1", "provider_type": "nurse", "is_online": True, "lat": 17.7285, "lng": 83.3165},
        ],
    }


def _ist_date(offset_days=0) -> str:
    return (datetime.now(IST) + timedelta(days=offset_days)).strftime("%Y-%m-%d")


@pytest.mark.asyncio
async def test_locality_coverage_states():
    db = FakeSupabase(_seed_store())

    with patch("app.services.nurse_dispatch.supabase", db):
        # 1. Local coverage in Visakhapatnam -> immediate_available
        cov = await NurseDispatchService.check_coverage_and_slots(
            patient_lat=17.7280,
            patient_lng=83.3160,
            target_date=_ist_date(1),
            city="Visakhapatnam",
        )
        assert cov["success"] is True
        assert cov["coverage_status"] == "immediate_available"
        assert cov["registered_nearby_count"] == 3
        assert cov["full_time_count"] == 2
        assert cov["part_time_count"] == 1
        assert len(cov["slots"]) > 0

        # 2. Rural / uncovered town far away -> no_coverage
        empty_cov = await NurseDispatchService.check_coverage_and_slots(
            patient_lat=12.1000,
            patient_lng=76.5000,
            target_date=_ist_date(1),
            city="UncoveredTown",
        )
        assert empty_cov["coverage_status"] == "no_coverage"
        assert empty_cov["registered_nearby_count"] == 0

        # 3. Attempting to book in uncovered area fails cleanly with no_coverage=True
        res = await NurseDispatchService.create_nurse_booking(
            patient_id="pat-1",
            service_id="nurse_minor_dressing",
            patient_lat=12.1000,
            patient_lng=76.5000,
            patient_address="1 Main St, UncoveredTown",
            city="UncoveredTown",
            booking_date=_ist_date(1),
            slot_time="10:00",
        )
        assert res["success"] is False
        assert res.get("no_coverage") is True


@pytest.mark.asyncio
async def test_urgent_radar_broadcast_and_atomic_first_accept():
    db = FakeSupabase(_seed_store())

    with patch("app.services.nurse_dispatch.supabase", db), \
         patch("app.services.dispatch_engine.supabase", db), \
         patch("app.services.otp.supabase", db), \
         patch("app.services.dispatch_engine.UniversalDispatchEngine._notify_offer_in_app", new_callable=AsyncMock), \
         patch("app.services.dispatch_engine.UniversalDispatchEngine._notify_patient_of_status", new_callable=AsyncMock), \
         patch("app.services.email.EmailService.send_magic_dispatch_email"):

        # Urgent "NOW" booking broadcasts radar offers to ALL 3 free nearby nurses
        res = await NurseDispatchService.create_nurse_booking(
            patient_id="pat-1",
            service_id="nurse_injection",
            patient_lat=17.7280,
            patient_lng=83.3160,
            patient_address="MVP Colony, Visakhapatnam",
            city="Visakhapatnam",
            booking_date=_ist_date(0),
            slot_time="NOW",
            urgency="auto",
            payment_method="cash_on_visit",
        )
        assert res["success"] is True
        assert res["dispatch_mode"] == "urgent_radar"
        dispatch_id = res["dispatch_id"]
        assert res["all_candidates"] == 3
        assert len(db.store["dispatch_offers"]) == 3

        # Nurse 1 accepts first -> wins atomically, OTP generated, other 2 offers expired
        offer_n1 = next(o for o in db.store["dispatch_offers"] if o["provider_id"] == "nurse-ft-1")
        offer_n3 = next(o for o in db.store["dispatch_offers"] if o["provider_id"] == "nurse-pt-1")

        acc1 = await UniversalDispatchEngine.respond_to_offer(offer_n1["id"], "nurse-ft-1", True)
        assert acc1["success"] is True

        dr = db.store["dispatch_requests"][0]
        assert dr["assigned_provider_id"] == "nurse-ft-1"
        assert dr["status"] == "provider_accepted"
        assert len(str(dr.get("patient_otp") or "")) == 6
        assert bool(dr.get("verification_otp"))

        # Second nurse races to accept -> cleanly rejected!
        acc2 = await UniversalDispatchEngine.respond_to_offer(offer_n3["id"], "nurse-pt-1", True)
        assert acc2["success"] is False


@pytest.mark.asyncio
async def test_scheduled_assignment_full_time_priority_and_daily_series():
    db = FakeSupabase(_seed_store())
    tomorrow = _ist_date(1)
    day3 = _ist_date(2)

    # Put Full-Time-1 on leave for Day 2 only, so Day 1 & Day 3+ use FT-1 (over closer PT-1!)
    # and Day 2 cleanly falls back to FT-2.
    db.store["nurse_roster"].append({
        "id": "ros-1",
        "nurse_user_id": "nurse-ft-1",
        "roster_date": day3,
        "status": "leave",
        "shift_window": "all_day",
    })

    with patch("app.services.nurse_dispatch.supabase", db), \
         patch("app.services.dispatch_engine.UniversalDispatchEngine._notify_offer_in_app", new_callable=AsyncMock), \
         patch("app.services.dispatch_engine.UniversalDispatchEngine._notify_patient_of_status", new_callable=AsyncMock), \
         patch("app.services.email.EmailService.send_magic_dispatch_email"):

        # 3-day Daily Wound Dressing series
        res = await NurseDispatchService.create_nurse_booking(
            patient_id="pat-1",
            service_id="nurse_minor_dressing",
            patient_lat=17.7280,
            patient_lng=83.3160,
            patient_address="MVP Colony, Visakhapatnam",
            city="Visakhapatnam",
            booking_date=tomorrow,
            slot_time="10:00",
            urgency="auto",
            repeat_days=3,
            repeat_frequency="daily",
            payment_method="cash_on_visit",
        )
        assert res["success"] is True
        assert res["dispatch_mode"] == "advance_assign"
        assert res["days_count"] == 3
        assert len(res["booking_ids"]) == 3
        assert res["total_amount"] == round(350.0 * 3, 2)

        dispatches = res["dispatches"]
        # Day 1 picks Full-Time nurse-ft-1 over closer Part-Time nurse-pt-1
        assert dispatches[0]["assigned_nurse_id"] == "nurse-ft-1"
        # Day 2 (nurse-ft-1 is on leave) falls back to nurse-ft-2 (still Full-Time priority!)
        assert dispatches[1]["assigned_nurse_id"] == "nurse-ft-2"
        # Day 3 returns to preferred primary nurse-ft-1
        assert dispatches[2]["assigned_nurse_id"] == "nurse-ft-1"

        # Another patient tries to book same tomorrow 10:00 AM -> must NOT collide with FT-1!
        res2 = await NurseDispatchService.create_nurse_booking(
            patient_id="pat-2",
            service_id="nurse_vitals",
            patient_lat=17.7280,
            patient_lng=83.3160,
            patient_address="Beach Road, Visakhapatnam",
            city="Visakhapatnam",
            booking_date=tomorrow,
            slot_time="10:00",
            payment_method="cash_on_visit",
        )
        assert res2["success"] is True
        assert res2["dispatches"][0]["assigned_nurse_id"] == "nurse-ft-2"


@pytest.mark.asyncio
async def test_decline_and_leave_cascade_reassignment():
    db = FakeSupabase(_seed_store())
    tomorrow = _ist_date(1)

    with patch("app.services.nurse_dispatch.supabase", db), \
         patch("app.services.dispatch_engine.UniversalDispatchEngine._notify_offer_in_app", new_callable=AsyncMock), \
         patch("app.services.dispatch_engine.UniversalDispatchEngine._notify_patient_of_status", new_callable=AsyncMock), \
         patch("app.services.email.EmailService.send_magic_dispatch_email"):

        booked = await NurseDispatchService.create_nurse_booking(
            patient_id="pat-1",
            service_id="nurse_catheter",
            patient_lat=17.7280,
            patient_lng=83.3160,
            patient_address="MVP Colony, Visakhapatnam",
            city="Visakhapatnam",
            booking_date=tomorrow,
            slot_time="11:00",
            payment_method="cash_on_visit",
        )
        d_id = booked["dispatch_id"]
        assert db.store["dispatch_requests"][0]["assigned_provider_id"] == "nurse-ft-1"

        # Nurse-FT-1 marks leave for tomorrow via /api/nurse/availability
        with patch("app.routers.nurse_visits.supabase", db):
            leave_res = await set_nurse_availability(
                NurseAvailabilityRequest(date=tomorrow, status="leave", shift_window="all_day"),
                user={"sub": "nurse-ft-1", "role": "nurse"},
            )
        assert leave_res["ok"] is True
        assert len(leave_res["reassigned"]) == 1
        assert db.store["dispatch_requests"][0]["assigned_provider_id"] == "nurse-ft-2"

        # Now Nurse-FT-2 also declines -> cascades to Part-Time nurse-pt-1!
        reassigned2 = await NurseDispatchService.reassign_nurse_dispatch(d_id, declined_nurse_id="nurse-ft-2")
        assert reassigned2["reassigned"] is True
        assert reassigned2["assigned_to"] == "nurse-pt-1"


@pytest.mark.asyncio
async def test_razorpay_online_series_amount_and_delayed_dispatch():
    db = FakeSupabase(_seed_store())
    tomorrow = _ist_date(1)

    class _FakeRazorpayOrder:
        @staticmethod
        def create(data):
            return {"id": f"order_rzp_{uuid.uuid4().hex[:8]}", **data}

    class _FakeRazorpayPayment:
        def __init__(self, amount_paise: int):
            self._amount = amount_paise

        def fetch(self, pay_id: str):
            return {"id": pay_id, "amount": self._amount, "status": "captured"}

    class _FakeRazorpayClient:
        def __init__(self, amount_paise: int):
            self.order = _FakeRazorpayOrder()
            self.payment = _FakeRazorpayPayment(amount_paise)

    fake_client = _FakeRazorpayClient(int(round(350.0 * 4 * 100)))

    with patch("app.services.nurse_dispatch.supabase", db), \
         patch("app.services.payment.supabase", db), \
         patch("app.services.payment.settings") as mock_settings, \
         patch("app.services.payment._get_razorpay_client", return_value=fake_client), \
         patch("app.workers.tasks.payments.send_payment_receipt.delay"), \
         patch("app.services.dispatch_engine.UniversalDispatchEngine._notify_offer_in_app", new_callable=AsyncMock), \
         patch("app.services.dispatch_engine.UniversalDispatchEngine._notify_patient_of_status", new_callable=AsyncMock), \
         patch("app.services.email.EmailService.send_magic_dispatch_email"):

        mock_settings.APP_ENV = "development"
        mock_settings.ENABLE_DEV_MOCK_PAYMENT = True
        mock_settings.RAZORPAY_KEY_ID = "rzp_test_123"
        mock_settings.RAZORPAY_KEY_SECRET = "secret_xyz"

        # 1. Online booking starts as 'pending' and creates NO dispatches before payment capture
        booked = await NurseDispatchService.create_nurse_booking(
            patient_id="pat-1",
            service_id="nurse_minor_dressing",
            patient_lat=17.7280,
            patient_lng=83.3160,
            patient_address="MVP Colony, Visakhapatnam",
            city="Visakhapatnam",
            booking_date=tomorrow,
            slot_time="09:00",
            repeat_days=4,
            repeat_frequency="daily",
            payment_method="online",
        )
        assert booked["requires_payment"] is True
        assert booked["total_amount"] == round(350.0 * 4, 2)
        assert len(db.store["dispatch_requests"]) == 0
        assert all(b["status"] == "pending_payment" for b in db.store["bookings"])

        # 2. Server-side resolve_booking_amount sums the full 4-day series
        owed = PaymentService.resolve_booking_amount(booked["booking_id"], "pat-1")
        assert owed == round(350.0 * 4, 2)

        # 3. Create Razorpay order + verify HMAC signature -> auto-dispatches all 4 days!
        order = PaymentService.create_order(
            amount=owed,
            booking_id=booked["booking_id"],
            patient_id="pat-1",
            description="4-day Wound Dressing Series",
        )
        sig = hmac.new(
            b"secret_xyz",
            f"{order['razorpay_order_id']}|pay_mock_1".encode(),
            hashlib.sha256,
        ).hexdigest()

        verified = PaymentService.verify_payment(
            razorpay_order_id=order["razorpay_order_id"],
            razorpay_payment_id="pay_mock_1",
            razorpay_signature=sig,
        )
        assert verified["verified"] is True
        assert all(b["payment_status"] == "paid" for b in db.store["bookings"])
        assert len(db.store["dispatch_requests"]) == 4


@pytest.mark.asyncio
async def test_nurse_vitals_auth_fix_and_clean_empty_jobs():
    db = FakeSupabase(_seed_store())

    # Clean nurse with no jobs must receive [] (never fake patients dr-nurse-01..04)
    with patch("app.routers.roster.supabase", db):
        empty_res = await my_nurse_jobs(timeframe="today", user={"sub": "nurse-ft-1", "role": "nurse"})
        assert empty_res["jobs"] == []

    # Booking assigned via dispatch_requests (even if bookings.provider_id is still None)
    db.store["bookings"].append({
        "id": "bk-vit-1",
        "patient_id": "pat-1",
        "service_type": "nurse_visit",
        "status": "provider_accepted",
        "provider_id": None,
    })
    db.store["dispatch_requests"].append({
        "id": "dr-vit-1",
        "booking_id": "bk-vit-1",
        "patient_id": "pat-1",
        "provider_type": "nurse",
        "assigned_provider_id": "nurse-ft-1",
        "status": "provider_accepted",
    })

    with patch("app.routers.nurse_visits.supabase", db):
        # Assigned nurse logs vitals -> succeeds!
        ok_res = await record_nurse_visit_vitals(
            booking_id="bk-vit-1",
            payload=NurseVitalsLogRequest(
                vitals={"bp_systolic": 122, "bp_diastolic": 78, "heart_rate": 74, "spo2": 99},
                wound_care_notes="Clean healing margins",
            ),
            current_user={"sub": "nurse-ft-1", "role": "nurse"},
        )
        assert ok_res["success"] is True
        assert len(db.store["nurse_visit_logs"]) == 1
        assert {r["observation_code"] for r in db.store["patient_biomarkers"]} == {
            "SPO2", "HEART_RATE", "BP_SYSTOLIC", "BP_DIASTOLIC",
        }

        # Unrelated nurse trying to log vitals -> 403 Forbidden
        from fastapi import HTTPException
        with pytest.raises(HTTPException) as exc:
            await record_nurse_visit_vitals(
                booking_id="bk-vit-1",
                payload=NurseVitalsLogRequest(vitals={"spo2": 95}),
                current_user={"sub": "nurse-ft-2", "role": "nurse"},
            )
        assert exc.value.status_code == 403


def test_90min_scheduled_safety_net_radar_trigger():
    db = FakeSupabase(_seed_store())
    now_utc = datetime.now(timezone.utc)
    slot_start = (now_utc + timedelta(minutes=30)).isoformat()
    window_start = (now_utc - timedelta(minutes=5)).isoformat()
    window_end = (now_utc + timedelta(minutes=90)).isoformat()

    db.store["bookings"].append({
        "id": "bk-soon-1",
        "patient_id": "pat-1",
        "service_type": "nurse_visit",
        "service_subtype": "nurse_minor_dressing",
        "status": "confirmed",
        "collection_lat": 17.7280,
        "collection_lng": 83.3160,
        "collection_address": "MVP Colony, Visakhapatnam",
        "slot_start": slot_start,
    })

    with patch("app.workers.tasks.scheduled_dispatch.supabase", db), \
         patch("app.services.nurse_dispatch.supabase", db), \
         patch("app.services.nurse_dispatch.NurseDispatchService.dispatch_bookings", new_callable=AsyncMock) as mock_db:
        mock_db.return_value = (None, [{"dispatch_id": "dr-auto-90", "all_candidates": 2}])
        from app.workers.tasks.scheduled_dispatch import _trigger_upcoming_nurse_dispatches
        count = _trigger_upcoming_nurse_dispatches(window_start, window_end)
        assert count == 1
        mock_db.assert_called_once()
        assert mock_db.call_args.kwargs["is_first_urgent"] is True
