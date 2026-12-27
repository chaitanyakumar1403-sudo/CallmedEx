"""Comprehensive End-to-End Regression Suite:
Phlebotomy -> Barcode -> Handover -> Processing Center -> Report Upload -> Patient Dashboard.

Covers all P0/P1/P2 fixes plus database/task26_samples_constraints_and_cleanup.sql invariants.
"""
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from starlette.requests import Request

import app.routers.bookings as bookings_mod
import app.routers.patient_samples as patient_samples_mod
import app.routers.pc_operations as pc_ops_mod
import app.routers.phlebo_doorstep as doorstep_mod
import app.services.dispatch_engine as dispatch_engine_mod
import app.services.notification_engine as ne_mod
import app.services.ops_alerts as ops_alerts_mod
import app.services.payment as payment_mod
import app.services.processing_center as pc_svc_mod
import app.services.samples as samples_svc_mod
import app.services.wallet as wallet_mod
import app.workers.tasks.dispatch as dispatch_worker_mod
from app.config import settings
from app.services.storage import StorageService


class _Res:
    def __init__(self, data):
        self.data = data


class _Negated:
    def __init__(self, query):
        self._q = query

    def in_(self, col, vals):
        self._q._filters.append(("not_in", col, list(vals)))
        return self._q

    def is_(self, col, val):
        self._q._filters.append(("not_is", col, val))
        return self._q


class _Query:
    def __init__(self, store, table):
        self.store = store
        self.table = table
        self._op = "select"
        self._payload = None
        self._filters = []
        self._order = None
        self._limit = None
        self._range = None
        self.not_ = _Negated(self)

    def select(self, *_a, **_k):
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
        self._filters.append(("eq", col, val))
        return self

    def neq(self, col, val):
        self._filters.append(("neq", col, val))
        return self

    def in_(self, col, vals):
        self._filters.append(("in", col, list(vals)))
        return self

    def is_(self, col, val):
        self._filters.append(("is", col, val))
        return self

    def ilike(self, col, pattern):
        self._filters.append(("ilike", col, str(pattern)))
        return self

    def gt(self, col, val):
        self._filters.append(("gt", col, val))
        return self

    def gte(self, col, val):
        self._filters.append(("gte", col, val))
        return self

    def lt(self, col, val):
        self._filters.append(("lt", col, val))
        return self

    def lte(self, col, val):
        self._filters.append(("lte", col, val))
        return self

    def order(self, col, desc=False):
        self._order = (col, desc)
        return self

    def limit(self, n):
        self._limit = n
        return self

    def range(self, start, end):
        self._range = (start, end)
        return self

    def _matches(self, row):
        for kind, col, val in self._filters:
            rv = row.get(col)
            if kind == "eq" and rv != val:
                return False
            elif kind == "neq" and rv == val:
                return False
            elif kind == "in" and rv not in val:
                return False
            elif kind == "not_in" and rv in val:
                return False
            elif kind == "is":
                if val == "null" and rv is not None:
                    return False
                if val is None and rv is not None:
                    return False
            elif kind == "not_is":
                if val == "null" and rv is None:
                    return False
            elif kind == "ilike":
                needle = val.lower().replace("%", "")
                if needle not in str(rv or "").lower():
                    return False
            elif kind == "gt" and not (rv is not None and str(rv) > str(val)):
                return False
            elif kind == "gte" and not (rv is not None and str(rv) >= str(val)):
                return False
            elif kind == "lt" and not (rv is not None and str(rv) < str(val)):
                return False
            elif kind == "lte" and not (rv is not None and str(rv) <= str(val)):
                return False
        return True

    def execute(self):
        rows = self.store.setdefault(self.table, [])
        if self._op == "insert":
            items = self._payload if isinstance(self._payload, list) else [self._payload]
            out = []
            for item in items:
                rec = dict(item)
                rec.setdefault("id", str(uuid.uuid4()))
                rows.append(rec)
                out.append(dict(rec))
            return _Res(out)
        if self._op == "update":
            out = []
            for r in rows:
                if self._matches(r):
                    r.update(self._payload)
                    out.append(dict(r))
            return _Res(out)
        if self._op == "delete":
            kept = [r for r in rows if not self._matches(r)]
            deleted = [dict(r) for r in rows if self._matches(r)]
            self.store[self.table] = kept
            return _Res(deleted)

        matched = [dict(r) for r in rows if self._matches(r)]
        if self._order:
            col, desc = self._order
            matched.sort(key=lambda r: str(r.get(col) or ""), reverse=desc)
        if self._range:
            s, e = self._range
            matched = matched[s : e + 1]
        if self._limit is not None:
            matched = matched[: self._limit]
        return _Res(matched)


class _FakeDB:
    def __init__(self, initial=None):
        self.db = {k: [dict(r) for r in v] for k, v in (initial or {}).items()}

    def table(self, name):
        return _Query(self.db, name)


def _wire_db(monkeypatch, db):
    for mod in (
        pc_ops_mod,
        pc_svc_mod,
        doorstep_mod,
        samples_svc_mod,
        wallet_mod,
        dispatch_engine_mod,
        dispatch_worker_mod,
        bookings_mod,
        patient_samples_mod,
        ops_alerts_mod,
        payment_mod,
    ):
        monkeypatch.setattr(mod, "supabase", db)


def _dummy_req():
    return Request({"type": "http", "method": "POST", "path": "/api/phlebo/confirm-sample-collection", "headers": []})


# ── 1. Full End-to-End Happy Path + Partial Retry + Double-Pay Guard ─────────

@pytest.mark.asyncio
async def test_full_phlebo_pc_patient_lifecycle_e2e(monkeypatch):
    centre_id = str(uuid.uuid4())
    patient_id = str(uuid.uuid4())
    phlebo_id = str(uuid.uuid4())
    pc_staff_id = str(uuid.uuid4())
    booking_id = str(uuid.uuid4())
    fm_id = str(uuid.uuid4())
    subject_id = str(uuid.uuid4())
    hs_id = str(uuid.uuid4())
    bt_id = str(uuid.uuid4())
    dispatch_id = str(uuid.uuid4())

    db = _FakeDB({
        "processing_centers": [{
            "id": centre_id,
            "code": "HYD-01",
            "name": "Hyderabad Central PC",
            "city": "hyderabad",
            "daily_capacity": 100,
            "status": "active",
        }],
        "processing_center_areas": [{
            "processing_center_id": centre_id,
            "city": "hyderabad",
            "is_active": True,
            "priority": 1,
        }],
        "processing_center_staff": [{
            "processing_center_id": centre_id,
            "user_id": pc_staff_id,
            "pc_role": "technician",
            "is_active": True,
        }],
        "users": [
            {"id": patient_id, "full_name": "Kiran Rao", "mobile": "+919000000001", "role": "patient", "is_active": True},
            {"id": phlebo_id, "full_name": "Ravi Collector", "mobile": "+919000000002", "role": "phlebotomist", "is_active": True},
        ],
        "phlebotomists": [{
            "user_id": phlebo_id,
            "processing_center_id": centre_id,
            "verification_status": "verified",
            "phleb_type": "part_time",
            "per_collection_rate": 150.0,
        }],
        "family_members": [{"id": fm_id, "account_user_id": patient_id, "full_name": "Kiran Rao", "relationship": "self"}],
        "home_services": [{"id": hs_id, "code": "CBC", "name": "Complete Blood Count", "base_price": 450, "is_active": True}],
        "home_service_tubes": [{"home_service_id": hs_id, "tube_type_code": "edta_lavender"}],
        "tube_types": [{"code": "edta_lavender", "name": "EDTA Lavender", "cap_colour": "lavender", "is_active": True}],
        "bookings": [{
            "id": booking_id,
            "patient_id": patient_id,
            "processing_center_id": centre_id,  # Simulates partial failure with ZERO samples!
            "collection_city": "hyderabad",
            "collection_address": "12 Jubilee Hills, Hyderabad",
            "collection_date": "2026-12-27",
            "status": "confirmed",
            "payment_status": "paid",
            "service_type": "home_collection",
            "total_price": 450,
            "final_amount": 450,
        }],
        "booking_subjects": [{"id": subject_id, "booking_id": booking_id, "family_member_id": fm_id}],
        "booking_tests": [{"id": bt_id, "booking_id": booking_id, "booking_subject_id": subject_id, "home_service_id": hs_id}],
        "dispatch_requests": [{
            "id": dispatch_id,
            "booking_id": booking_id,
            "patient_id": patient_id,
            "assigned_provider_id": phlebo_id,
            "status": "in_progress",
        }],
        "samples": [],
        "sample_tests": [],
        "sample_events": [],
        "report_jobs": [],
        "wallet_transactions": [],
    })
    _wire_db(monkeypatch, db)
    monkeypatch.setattr(settings, "MEDIASSIST_ENABLED", False)
    monkeypatch.setattr(StorageService, "report_link", staticmethod(lambda p, expires=3600: f"https://signed.local/{p}"))
    notify_mock = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(ne_mod.NotificationEngine, "send_multi", notify_mock)
    monkeypatch.setattr("app.services.wallet_accrual.accrue_lab_booking_completion", lambda *a, **k: {"credited": False})

    # Step 1: assign_booking recovers from partial prior write (PC set, 0 samples)
    assigned_pc = pc_svc_mod.assign_booking(booking_id)
    assert assigned_pc == centre_id
    assert len(db.db["samples"]) == 1
    assert len(db.db["sample_tests"]) == 1
    sample_id = db.db["samples"][0]["id"]
    # Calling again is idempotent (no duplicate tubes!)
    assert pc_svc_mod.assign_booking(booking_id) == centre_id
    assert len(db.db["samples"]) == 1

    # Step 2: Phlebo scans/verifies barcode (reads mobile, collection_address/city/date)
    barcode = "CMX-261227-E2E001"
    v_res = await doorstep_mod.verify_barcode(
        doorstep_mod.VerifyBarcodeRequest(barcode=barcode, sample_id=sample_id),
        user={"sub": phlebo_id, "role": "phlebotomist"},
    )
    assert v_res["valid"] is True
    assert v_res["case"] == "VALID"
    assert v_res["patient_name"] == "Kiran Rao"
    assert v_res["collection_address"] == "12 Jubilee Hills, Hyderabad"
    assert v_res["collection_city"] == "hyderabad"
    assert v_res["collection_date"] == "2026-12-27"

    # Step 3: Phlebo confirms collection -> collection_lat/collection_lng + event='collected'
    c_res = await doorstep_mod.confirm_sample_collection(
        doorstep_mod.ConfirmSampleCollectionRequest(
            sample_id=sample_id, barcode=barcode, lat=17.4321, lng=78.4012
        ),
        request=_dummy_req(),
        user={"sub": phlebo_id, "role": "phlebotomist"},
    )
    assert c_res["success"] is True
    s_row = db.db["samples"][0]
    assert s_row["status"] == "collected"
    assert s_row["collection_lat"] == 17.4321
    assert s_row["collection_lng"] == 78.4012
    assert "lat" not in s_row and "lng" not in s_row
    assert any(e["event"] == "collected" for e in db.db["sample_events"])

    # Step 4: Submit run to processing centre
    sub_res = samples_svc_mod.SampleService.submit_run_to_centre(phlebo_id, [sample_id])
    assert sub_res["success"] is True
    assert db.db["samples"][0]["status"] == "in_transit"

    # Step 5: PC verifies incoming barcode (enriched with test_names + subject_name)
    staff = {"user_id": pc_staff_id, "processing_center_id": centre_id, "role": "processing_center", "pc_role": "technician"}
    inc = await pc_ops_mod.verify_incoming_barcode(
        pc_ops_mod.VerifyIncomingBarcodeRequest(barcode=barcode), staff=staff
    )
    assert inc["valid"] is True
    assert inc["test_names"] == ["Complete Blood Count"]
    assert inc["subject_name"] == "Kiran Rao"

    # Step 6: PC confirms receipt
    rcpt = await pc_ops_mod.confirm_sample_receipt(
        pc_ops_mod.ConfirmSampleReceiptRequest(sample_id=sample_id, barcode=barcode),
        staff=staff,
    )
    assert rcpt["status"] == "received"

    # Step 7: PC 5-point verify (credits phlebo once; paused MediAssist creates NO dead jobs!)
    ver = await pc_ops_mod.verify_sample(sample_id, pc_ops_mod.VerifyRequest(), staff=staff)
    assert ver["status"] == "verified"
    assert len(db.db["report_jobs"]) == 0
    credits = [t for t in db.db["wallet_transactions"] if t.get("reason") == "collection_payout"]
    assert len(credits) == 1
    assert float(credits[0]["amount"]) == 150.0

    # Double-verify attempt is idempotent and must NOT double-pay
    ver2 = await pc_ops_mod.verify_sample(sample_id, pc_ops_mod.VerifyRequest(), staff=staff)
    assert ver2["status"] == "verified"
    assert len([t for t in db.db["wallet_transactions"] if t.get("reason") == "collection_payout"]) == 1

    # Step 8: Deliver lab report -> booking flips completed -> patient reads signed URL
    obj_path = f"pc-{centre_id}/" + ("b" * 32) + ".pdf"
    rep = await pc_ops_mod.deliver_lab_report(
        sample_id, pc_ops_mod.DeliverReportRequest(report_url=obj_path, notes="All normal"), staff=staff
    )
    assert rep["report_url"] == f"https://signed.local/{obj_path}"
    assert db.db["bookings"][0]["status"] == "completed"

    monkeypatch.setattr(bookings_mod, "auto_expire_stale_bookings", lambda _uid: 0)
    monkeypatch.setattr("app.services.appointment_alerts.AppointmentAlertService.run_appointment_alerts_pass", AsyncMock())
    bk_res = await bookings_mod.get_my_bookings(current_user={"sub": patient_id, "role": "patient"})
    assert bk_res.data["bookings"][0]["report_url"] == f"https://signed.local/{obj_path}"

    ps_res = await patient_samples_mod.my_samples(user={"sub": patient_id, "role": "patient"})
    assert ps_res["samples"][0]["report_url"] == f"https://signed.local/{obj_path}"
    assert ps_res["samples"][0]["report_status"] == "ready"


# ── 2. Ghost Tubes Regression (/api/pc/queue + /api/pc/samples) ──────────────

@pytest.mark.asyncio
async def test_pc_queue_excludes_ghost_cancelled_expired_and_stale_tubes(monkeypatch):
    centre_id = "pc-ghost"
    now_ist = datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)
    today_ist = now_ist.date().isoformat()
    tomorrow_ist = (now_ist.date() + timedelta(days=1)).isoformat()
    yesterday_ist = (now_ist.date() - timedelta(days=3)).isoformat()
    old_ts = (datetime.now(timezone.utc) - timedelta(days=5)).isoformat()
    now_ts = datetime.now(timezone.utc).isoformat()

    db = _FakeDB({
        "processing_centers": [{"id": centre_id, "code": "VIZ-01", "name": "Vizag PC", "daily_capacity": 1000}],
        "tube_types": [
            {"code": "edta", "name": "EDTA Lavender", "cap_colour": "lavender", "is_active": True},
            {"code": "sst", "name": "SST Gold", "cap_colour": "gold", "is_active": True},
        ],
        "bookings": [
            {"id": "b-today", "status": "confirmed", "collection_date": today_ist, "payment_status": "paid"},
            {"id": "b-qr", "status": "pending_payment", "collection_date": today_ist, "payment_status": "qr_submitted_unverified"},
            {"id": "b-tmrw", "status": "confirmed", "collection_date": tomorrow_ist, "payment_status": "paid"},
            {"id": "b-cancel", "status": "cancelled", "collection_date": today_ist, "payment_status": "refunded"},
            {"id": "b-exp", "status": "expired", "collection_date": today_ist, "payment_status": "pending"},
            {"id": "b-srej", "status": "slot_rejected", "collection_date": today_ist, "payment_status": "pending"},
            {"id": "b-noshow", "status": "no_show", "collection_date": today_ist, "payment_status": "pending"},
            {"id": "b-unpaid", "status": "pending_payment", "collection_date": today_ist, "payment_status": "pending"},
            {"id": "b-stale", "status": "confirmed", "collection_date": yesterday_ist, "payment_status": "paid"},
        ],
        "samples": [
            # Live active today (2) + tomorrow (1)
            {"id": "s-today", "processing_center_id": centre_id, "booking_id": "b-today", "status": "pending_collection", "expected_tube_type_code": "edta", "created_at": now_ts},
            {"id": "s-qr", "processing_center_id": centre_id, "booking_id": "b-qr", "status": "pending_collection", "expected_tube_type_code": "sst", "created_at": now_ts},
            {"id": "s-tmrw", "processing_center_id": centre_id, "booking_id": "b-tmrw", "status": "pending_collection", "expected_tube_type_code": "edta", "created_at": now_ts},
            # Ghost tubes that MUST be excluded from live tiles & daily capacity!
            {"id": "s-samp-cancel", "processing_center_id": centre_id, "booking_id": "b-today", "status": "cancelled", "expected_tube_type_code": "edta", "created_at": now_ts},
            {"id": "s-b-cancel", "processing_center_id": centre_id, "booking_id": "b-cancel", "status": "pending_collection", "expected_tube_type_code": "edta", "created_at": now_ts},
            {"id": "s-b-exp", "processing_center_id": centre_id, "booking_id": "b-exp", "status": "pending_collection", "expected_tube_type_code": "edta", "created_at": now_ts},
            {"id": "s-b-srej", "processing_center_id": centre_id, "booking_id": "b-srej", "status": "pending_collection", "expected_tube_type_code": "edta", "created_at": now_ts},
            {"id": "s-b-noshow", "processing_center_id": centre_id, "booking_id": "b-noshow", "status": "pending_collection", "expected_tube_type_code": "edta", "created_at": now_ts},
            {"id": "s-b-unpaid", "processing_center_id": centre_id, "booking_id": "b-unpaid", "status": "pending_collection", "expected_tube_type_code": "edta", "created_at": now_ts},
            {"id": "s-b-stale", "processing_center_id": centre_id, "booking_id": "b-stale", "status": "pending_collection", "expected_tube_type_code": "edta", "created_at": old_ts},
            # Direct report uploaded today counts under Delivered
            {"id": "s-done", "processing_center_id": centre_id, "booking_id": "b-today", "status": "report_ready", "expected_tube_type_code": "edta", "report_delivered_at": now_ts, "verified_at": old_ts},
        ],
        "report_jobs": [],
    })
    _wire_db(monkeypatch, db)
    staff = {"processing_center_id": centre_id, "user_id": "pc-u", "pc_role": "technician"}

    q = await pc_ops_mod.queue_summary(scope="today", staff=staff)
    assert q["pending_collection_today"] == 2  # b-today + b-qr (qr_submitted_unverified stays live!)
    assert q["tomorrow_expected_count"] == 1
    assert q["pending_collection"] == 3
    assert q["pending_receipt"] == 3
    assert sum(t["count"] for t in q["tube_breakdown"]) == 2
    assert sum(t["count"] for t in q["tube_breakdown_tomorrow"]) == 1
    assert sum(t["count"] for t in q["tube_breakdown_upcoming"]) == 3
    assert q["daily_capacity_used"] == 3  # 2 pending today + 1 delivered today; old verified_at NOT double-counted
    assert q["delivered"] == 1
    assert q["stale_uncollected_count"] == 1
    assert q["cancelled_expired_count"] == 6

    # Default list_samples hides closed/cancelled rows; include_closed=True shows history
    active_list = await pc_ops_mod.list_samples(include_closed=False, staff=staff)
    active_ids = {s["id"] for s in active_list["samples"]}
    assert "s-today" in active_ids and "s-qr" in active_ids and "s-done" in active_ids
    assert "s-samp-cancel" not in active_ids and "s-b-cancel" not in active_ids and "s-b-exp" not in active_ids

    full_list = await pc_ops_mod.list_samples(include_closed=True, staff=staff)
    assert len(full_list["samples"]) == len(db.db["samples"])


# ── 3. IST Midnight Boundary (2026-12-26T20:00:00Z == 2026-12-27 01:30 IST) ───

@pytest.mark.asyncio
async def test_ist_midnight_boundary_queue_batch_and_roster(monkeypatch):
    centre_id = "pc-ist"
    fixed_utc = datetime(2026, 12, 26, 20, 0, 0, tzinfo=timezone.utc)

    class _FixedDT(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_utc if tz is None else fixed_utc.astimezone(tz)

    db = _FakeDB({
        "processing_centers": [{"id": centre_id, "code": "HYD-01", "name": "Hyd PC", "daily_capacity": 100}],
        "tube_types": [],
        "samples": [],
        "sample_batches": [],
        "report_jobs": [],
        "phlebotomists": [],
        "phlebotomist_roster": [],
        "bookings": [],
    })
    _wire_db(monkeypatch, db)
    monkeypatch.setattr(pc_ops_mod, "datetime", _FixedDT)
    staff = {"processing_center_id": centre_id, "user_id": "pc-u", "pc_role": "admin"}

    q = await pc_ops_mod.queue_summary(staff=staff)
    assert q["today_ist"] == "2026-12-27"
    assert q["tomorrow_ist"] == "2026-12-28"

    b = await pc_ops_mod.create_batch(staff=staff)
    assert b["batch_code"] == "HYD-01/2026-12-27/001"

    r = await pc_ops_mod.roster_summary(date=None, staff=staff)
    assert r["date"] == "2026-12-28"


# ── 4. _alert_no_provider cancels pending samples + triggers refund/QR check ─

def test_alert_no_provider_cancels_samples_and_initiates_refund(monkeypatch):
    db = _FakeDB({
        "bookings": [
            {"id": "b-paid", "patient_id": "p1", "status": "confirmed", "payment_status": "paid", "total_price": 600, "final_amount": 600, "notes": ""},
            {"id": "b-qr", "patient_id": "p2", "status": "pending_payment", "payment_status": "qr_submitted_unverified", "total_price": 500, "final_amount": 500, "notes": ""},
        ],
        "samples": [
            {"id": "s-paid", "booking_id": "b-paid", "processing_center_id": "pc-1", "status": "pending_collection"},
            {"id": "s-qr", "booking_id": "b-qr", "processing_center_id": "pc-1", "status": "pending_collection"},
        ],
        "sample_events": [],
    })
    _wire_db(monkeypatch, db)
    refund_calls = []
    monkeypatch.setattr(
        payment_mod.PaymentService,
        "initiate_refund",
        staticmethod(lambda **kw: refund_calls.append(kw) or {"success": True, "status": "initiated"}),
    )
    monkeypatch.setattr(ops_alerts_mod.OpsAlertService, "create_alert", staticmethod(lambda **kw: "alert-1"))
    monkeypatch.setattr(ne_mod.NotificationEngine, "send_multi", AsyncMock(return_value={"ok": True}))

    dispatch_worker_mod._alert_no_provider({"id": "d1", "booking_id": "b-paid", "patient_id": "p1", "provider_type": "phlebotomist"})
    dispatch_worker_mod._alert_no_provider({"id": "d2", "booking_id": "b-qr", "patient_id": "p2", "provider_type": "phlebotomist"})

    assert {s["id"]: s["status"] for s in db.db["samples"]} == {"s-paid": "cancelled", "s-qr": "cancelled"}
    assert len([e for e in db.db["sample_events"] if e["event"] == "cancelled"]) == 2
    assert {c["booking_id"] for c in refund_calls} == {"b-paid", "b-qr"}
    assert all(c["cancel_fee_override"] == 0.0 for c in refund_calls)


# ── 5. expire_stale_active_dispatches handles 'expired' bookings & voids tubes ─

def test_expire_stale_active_dispatches_voids_samples_for_expired_booking(monkeypatch):
    db = _FakeDB({
        "bookings": [{"id": "b-exp", "status": "expired", "patient_id": "p1"}],
        "dispatch_requests": [{"id": "d-exp", "booking_id": "b-exp", "status": "provider_accepted"}],
        "samples": [{"id": "s-exp", "booking_id": "b-exp", "processing_center_id": "pc-1", "status": "pending_collection"}],
        "sample_events": [],
    })
    _wire_db(monkeypatch, db)
    valid, expired_ids = dispatch_engine_mod.expire_stale_active_dispatches(sb=db)
    assert valid == []
    assert expired_ids == ["d-exp"]
    assert db.db["dispatch_requests"][0]["status"] == "cancelled"
    assert db.db["samples"][0]["status"] == "cancelled"
    assert db.db["sample_events"][0]["event"] == "cancelled"


# ── 6. reject_sample persists reason, notifies patient/phlebo & alerts ops ───

@pytest.mark.asyncio
async def test_reject_sample_persists_reason_notifies_and_alerts(monkeypatch):
    db = _FakeDB({
        "samples": [{
            "id": "s-rej",
            "processing_center_id": "pc-1",
            "patient_id": "pat-1",
            "phlebotomist_user_id": "ph-1",
            "booking_id": "b-1",
            "barcode": "CMX-REJ-001",
            "status": "received",
        }],
        "sample_events": [],
    })
    _wire_db(monkeypatch, db)
    notify_mock = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(ne_mod.NotificationEngine, "send_multi", notify_mock)
    alerts = []
    monkeypatch.setattr(ops_alerts_mod.OpsAlertService, "create_alert", staticmethod(lambda **kw: alerts.append(kw) or "a-1"))

    res = await pc_ops_mod.reject_sample(
        "s-rej",
        pc_ops_mod.RejectRequest(rejection_code="hemolyzed", notes=""),
        staff={"user_id": "pc-u", "processing_center_id": "pc-1", "pc_role": "technician"},
    )
    assert res["success"] is True
    assert db.db["samples"][0]["rejection_code"] == "hemolyzed"
    assert db.db["samples"][0]["rejection_reason"] == "Hemolyzed sample"
    assert len(alerts) == 1 and alerts[0]["alert_type"] == "sample_rejected_recollection_needed"
    notified_users = {call.kwargs["user_id"]: call.kwargs["channels"] for call in notify_mock.await_args_list}
    assert notified_users["pat-1"] == ["in_app", "push", "email"]
    assert notified_users["ph-1"] == ["in_app"]


# ── 7. Closed bookings blocked on doorstep + kit_requirements excludes cancelled

@pytest.mark.asyncio
@pytest.mark.parametrize("closed_status", ["cancelled", "expired", "slot_rejected", "no_show"])
async def test_doorstep_blocks_closed_bookings_and_kit_excludes_cancelled(monkeypatch, closed_status):
    db = _FakeDB({
        "bookings": [{"id": "b-cl", "status": closed_status, "patient_id": "p1"}],
        "users": [{"id": "p1", "full_name": "Pat", "mobile": "9999999999"}],
        "dispatch_requests": [{"booking_id": "b-cl", "assigned_provider_id": "ph-1", "status": "in_progress"}],
        "samples": [
            {"id": "s-cl", "booking_id": "b-cl", "patient_id": "p1", "barcode": "CMX-CLOSED1", "status": "pending_collection", "expected_tube_type_code": "edta"},
            {"id": "s-canc", "booking_id": "b-cl", "patient_id": "p1", "barcode": None, "status": "cancelled", "expected_tube_type_code": "sst"},
        ],
        "tube_types": [
            {"code": "edta", "name": "EDTA", "cap_colour": "lavender", "additive": "K2 EDTA", "typical_volume_ml": 3, "is_active": True},
            {"code": "sst", "name": "SST", "cap_colour": "gold", "additive": "Clot", "typical_volume_ml": 5, "is_active": True},
        ],
        "sample_tests": [],
        "kit_items": [],
    })
    _wire_db(monkeypatch, db)

    v = await doorstep_mod.verify_barcode(
        doorstep_mod.VerifyBarcodeRequest(barcode="CMX-CLOSED1"),
        user={"sub": "ph-1", "role": "phlebotomist"},
    )
    assert v["valid"] is False
    assert v["case"] in ("BOOKING_CANCELLED", "BOOKING_EXPIRED")

    with pytest.raises(HTTPException) as exc:
        await doorstep_mod.confirm_sample_collection(
            doorstep_mod.ConfirmSampleCollectionRequest(sample_id="s-cl", barcode="CMX-CLOSED1"),
            request=_dummy_req(),
            user={"sub": "ph-1", "role": "phlebotomist"},
        )
    assert exc.value.status_code == 400

    kit = await doorstep_mod.get_kit_requirements("b-cl", user={"sub": "ph-1", "role": "phlebotomist"})
    assert kit["total_tubes"] == 1
    assert [t["tube_type_code"] for t in kit["tubes"]] == ["edta"]


# ── 8. SampleService.collect populates processing_center_id & tube code ──────

@pytest.mark.asyncio
async def test_sample_service_collect_populates_processing_center_and_tube_code(monkeypatch):
    db = _FakeDB({
        "bookings": [{"id": "b-1", "processing_center_id": "pc-book", "status": "confirmed", "payment_status": "paid"}],
        "dispatch_requests": [{"id": "d-1", "booking_id": "b-1", "patient_id": "p-1", "assigned_provider_id": "ph-1", "status": "in_progress"}],
        "phlebotomists": [{"user_id": "ph-1", "processing_center_id": "pc-prof"}],
        "tube_types": [{"code": "edta_lavender", "name": "EDTA Lavender", "cap_colour": "lavender", "is_active": True}],
        "samples": [],
        "sample_events": [],
    })
    _wire_db(monkeypatch, db)
    monkeypatch.setattr(samples_svc_mod, "decrement_for_collection", lambda *a, **k: None)

    res = await samples_svc_mod.SampleService.collect(
        phlebotomist_user_id="ph-1",
        patient_id="p-1",
        booking_id="b-1",
        dispatch_request_id="d-1",
        container_type="EDTA purple-top",
    )
    assert res["success"] is True
    assert res["processing_center_id"] == "pc-book"
    assert db.db["samples"][0]["processing_center_id"] == "pc-book"
    assert db.db["samples"][0]["expected_tube_type_code"] == "edta_lavender"


# ── 9. add_doorstep_test logs registered event & syncs final_amount ──────────

@pytest.mark.asyncio
async def test_add_doorstep_test_logs_registered_and_syncs_final_amount(monkeypatch):
    db = _FakeDB({
        "bookings": [{
            "id": "b-add",
            "patient_id": "p-1",
            "processing_center_id": "pc-1",
            "status": "confirmed",
            "payment_status": "paid",
            "selected_tests": ["CBC"],
            "total_price": 400.0,
            "final_amount": 350.0,
        }],
        "dispatch_requests": [{"booking_id": "b-add", "assigned_provider_id": "ph-1", "status": "in_progress"}],
        "booking_subjects": [{"id": "sub-1", "booking_id": "b-add"}],
        "booking_tests": [],
        "home_services": [{"id": "hs-new", "name": "HbA1c", "base_price": 500.0, "is_active": True}],
        "home_service_tubes": [{"home_service_id": "hs-new", "tube_type_code": "fluoride_grey", "volume_ml": 2}],
        "samples": [],
        "sample_tests": [],
        "sample_events": [],
    })
    _wire_db(monkeypatch, db)

    res = await doorstep_mod.add_doorstep_test(
        doorstep_mod.DoorstepAddonRequest(booking_id="b-add", home_service_id="hs-new"),
        user={"sub": "ph-1", "role": "phlebotomist"},
    )
    assert res["success"] is True
    assert res["new_samples_created"] == 1
    assert res["additional_payment_due"] == 500.0
    assert db.db["bookings"][0]["total_price"] == 900.0
    assert db.db["bookings"][0]["final_amount"] == 850.0
    assert db.db["bookings"][0]["payment_status"] == "paid"
    assert db.db["sample_events"][0]["event"] == "registered"


# ── 10. by-barcode cross-centre hijack guard, roster filter & batch collision ─

@pytest.mark.asyncio
async def test_pc_by_barcode_hijack_guard_roster_filter_and_batch_retry(monkeypatch):
    db = _FakeDB({
        "processing_centers": [
            {"id": "pc-hyd", "code": "HYD-01", "city": "hyderabad"},
            {"id": "pc-viz", "code": "VIZ-01", "city": "visakhapatnam"},
        ],
        "city_aliases": [],
        "bookings": [{"id": "b-viz", "status": "confirmed", "collection_city": "visakhapatnam", "processing_center_id": None}],
        "samples": [
            {"id": "s-viz", "barcode": "CMX-VIZ-01", "booking_id": "b-viz", "patient_id": "p1", "processing_center_id": None, "status": "collected", "expected_tube_type_code": "edta"},
        ],
        "users": [
            {"id": "ph-real", "full_name": "Real Collector", "mobile": "1", "email": "real@example.com", "role": "phlebotomist", "is_active": True},
            {"id": "ph-unver", "full_name": "Unverified", "mobile": "2", "email": "u@example.com", "role": "phlebotomist", "is_active": True},
            {"id": "ph-test", "full_name": "Test Persona", "mobile": "3", "email": "bot@callmedex.internal", "role": "phlebotomist", "is_active": True, "registrant_role": "test_persona"},
        ],
        "phlebotomists": [
            {"user_id": "ph-real", "processing_center_id": "pc-hyd", "verification_status": "verified"},
            {"user_id": "ph-unver", "processing_center_id": "pc-hyd", "verification_status": "pending"},
            {"user_id": "ph-test", "processing_center_id": "pc-hyd", "verification_status": "verified"},
        ],
        "phlebotomist_roster": [],
        "dispatch_requests": [],
        "sample_batches": [],
    })
    _wire_db(monkeypatch, db)
    hyd_staff = {"processing_center_id": "pc-hyd", "user_id": "pc-u", "pc_role": "admin"}

    # Cross-city unassigned sample MUST be refused (403)
    with pytest.raises(HTTPException) as exc:
        await pc_ops_mod.get_sample_by_barcode("CMX-VIZ-01", staff=hyd_staff)
    assert exc.value.status_code == 403
    assert db.db["samples"][0]["processing_center_id"] is None

    # Roster excludes unverified & test personas
    r = await pc_ops_mod.roster_summary(date="2026-12-28", staff=hyd_staff)
    assert [p["user_id"] for p in r["phlebotomists"]] == ["ph-real"]

    # Batch creation retries on 23505 collision
    orig_table = db.table
    attempts = {"n": 0}

    def flaky_table(name):
        q = orig_table(name)
        if name == "sample_batches":
            orig_exec = q.execute

            def flaky_exec():
                if q._op == "insert" and attempts["n"] == 0:
                    attempts["n"] += 1
                    raise Exception('duplicate key value violates unique constraint "sample_batches_batch_code_key" (23505)')
                return orig_exec()

            q.execute = flaky_exec
        return q

    monkeypatch.setattr(db, "table", flaky_table)
    batch_res = await pc_ops_mod.create_batch(staff=hyd_staff)
    assert batch_res["batch_code"].endswith("/002")

    # Seal rejects empty batch even if cached sample_count lied
    db.db["sample_batches"][0]["sample_count"] = 5
    with pytest.raises(HTTPException) as seal_exc:
        await pc_ops_mod.seal_batch(batch_res["batch_id"], staff=hyd_staff)
    assert seal_exc.value.status_code == 400


# ── 11. SQL Migration invariants (task26_samples_constraints_and_cleanup.sql) ─

def test_task26_migration_sql_invariants():
    root = Path(__file__).resolve().parents[2]
    sql = (root / "database/task26_samples_constraints_and_cleanup.sql").read_text()

    assert "BEGIN;" in sql and "COMMIT;" in sql
    assert "NOTIFY pgrst, 'reload schema';" in sql
    assert "SECURITY INVOKER" in sql
    assert "SET search_path = ''" in sql
    assert "REVOKE EXECUTE ON FUNCTION public.set_updated_at()" in sql
    assert "pg_constraint" in sql
    assert "DROP CONSTRAINT IF EXISTS" in sql
    assert "ADD CONSTRAINT samples_status_check" in sql
    assert "ADD CONSTRAINT sample_events_event_check" in sql
    for st in ("pending_collection", "collected", "in_transit", "handover_requested", "received", "verified", "rejected", "batched", "sent_to_lab", "processing", "report_pending", "report_ready", "delivered", "completed", "cancelled"):
        assert f"'{st}'" in sql, f"Missing sample status {st} in task26"
    assert "'report_delivered'" in sql and "'barcode_bound'" in sql and "'cancelled'" in sql
    assert "qr_submitted_unverified" in sql
    assert "Asia/Kolkata" in sql
    assert "idx_samples_pc_status_created" in sql
    assert "schema_migrations" in sql
    assert "DELETE FROM" not in sql.upper(), "task26 backfill must be non-destructive!"
