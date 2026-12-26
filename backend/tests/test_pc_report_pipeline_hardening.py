"""Regression tests for Processing Center report pipeline hardening (#1-#10)."""
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from starlette.requests import Request

import app.routers.bookings as bookings_mod
import app.routers.patient_samples as patient_samples_mod
import app.routers.pc_operations as pc_ops_mod
import app.routers.samples as samples_router_mod
import app.services.notification_engine as ne_mod
from app.services.storage import StorageService


class _FakeResult:
    def __init__(self, data, count=None):
        self.data = data
        self.count = len(data) if count is None else count


class _FakeQuery:
    def __init__(self, db, table):
        self.db = db
        self.table = table
        self._op = "select"
        self._payload = None
        self._filters = []
        self._limit = None
        self._range = None
        self._order = None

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

    def eq(self, col, val):
        self._filters.append(("eq", col, val))
        return self

    def in_(self, col, vals):
        self._filters.append(("in", col, list(vals)))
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
            if kind == "eq" and row.get(col) != val:
                return False
            if kind == "in" and row.get(col) not in val:
                return False
        return True

    def execute(self):
        rows = self.db.setdefault(self.table, [])
        if self._op == "insert":
            rec = dict(self._payload)
            rows.append(rec)
            return _FakeResult([rec])
        if self._op == "update":
            updated = []
            for r in rows:
                if self._matches(r):
                    r.update(self._payload)
                    updated.append(dict(r))
            return _FakeResult(updated)
        matched = [dict(r) for r in rows if self._matches(r)]
        if self._order:
            col, desc = self._order
            matched.sort(key=lambda r: str(r.get(col) or ""), reverse=desc)
        if self._range:
            s, e = self._range
            matched = matched[s : e + 1]
        if self._limit is not None:
            matched = matched[: self._limit]
        return _FakeResult(matched)


class _FakeDB:
    def __init__(self, initial=None):
        self.data = {k: [dict(r) for r in v] for k, v in (initial or {}).items()}

    def table(self, name):
        return _FakeQuery(self.data, name)


def _patch_db(monkeypatch, db):
    monkeypatch.setattr(pc_ops_mod, "supabase", db)
    monkeypatch.setattr(samples_router_mod, "supabase", db)
    monkeypatch.setattr(patient_samples_mod, "supabase", db)
    monkeypatch.setattr(bookings_mod, "supabase", db)


def _dummy_request():
    return Request({"type": "http", "method": "POST", "path": "/api/samples/s1/report", "headers": []})


@pytest.mark.asyncio
async def test_pc_samples_enriches_patient_name_test_names_and_tube_code(monkeypatch):
    centre_id = str(uuid.uuid4())
    patient_id = str(uuid.uuid4())
    sample_id = str(uuid.uuid4())
    bt_id = str(uuid.uuid4())
    hs_id = str(uuid.uuid4())
    db = _FakeDB({
        "users": [{"id": patient_id, "full_name": "Ananya Rao"}],
        "samples": [{
            "id": sample_id,
            "processing_center_id": centre_id,
            "patient_id": patient_id,
            "booking_id": str(uuid.uuid4()),
            "expected_tube_type_code": "edta",
            "status": "received",
            "barcode": "CMX-TEST-001",
            "created_at": "2026-12-26T06:00:00+00:00",
        }],
        "tube_types": [{"code": "edta", "name": "Lavender Top EDTA", "cap_colour": "purple", "is_active": True}],
        "sample_tests": [{"sample_id": sample_id, "booking_test_id": bt_id}],
        "booking_tests": [{"id": bt_id, "home_service_id": hs_id}],
        "home_services": [{"id": hs_id, "name": "Complete Blood Count", "code": "CBC"}],
    })
    _patch_db(monkeypatch, db)

    res = await pc_ops_mod.list_samples(
        status="received,verified,batched,sent_to_lab,processing",
        staff={"processing_center_id": centre_id, "user_id": "u-pc", "pc_role": "technician"},
    )
    assert res["count"] == 1
    row = res["samples"][0]
    assert row["patient_name"] == "Ananya Rao"
    assert row["test_names"] == ["Complete Blood Count"]
    assert row["tube_type_code"] == "edta"
    assert row["expected_tube_name"] == "Lavender Top EDTA"


@pytest.mark.asyncio
async def test_deliver_report_rejects_unsafe_urls_and_foreign_paths(monkeypatch):
    centre_id = str(uuid.uuid4())
    sample_id = str(uuid.uuid4())
    db = _FakeDB({
        "samples": [{
            "id": sample_id,
            "processing_center_id": centre_id,
            "status": "verified",
            "patient_id": "p1",
            "barcode": "CMX-1",
        }],
    })
    _patch_db(monkeypatch, db)
    staff = {"processing_center_id": centre_id, "user_id": "u-pc", "pc_role": "technician"}

    bad_urls = [
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "http://insecure.example.com/report.pdf",
        "pc-other-centre/0123456789abcdef0123456789abcdef.pdf",
        f"pc-{centre_id}/../secret.pdf",
        "",
    ]
    for bad in bad_urls:
        with pytest.raises(HTTPException) as exc:
            await pc_ops_mod.deliver_lab_report(
                sample_id=sample_id,
                body=pc_ops_mod.DeliverReportRequest(report_url=bad),
                staff=staff,
            )
        assert exc.value.status_code == 400, f"Expected 400 for {bad!r}"


@pytest.mark.asyncio
async def test_deliver_report_syncs_fields_booking_completion_and_multichannel_notify(monkeypatch):
    centre_id = str(uuid.uuid4())
    booking_id = str(uuid.uuid4())
    patient_id = str(uuid.uuid4())
    s1 = str(uuid.uuid4())
    s2 = str(uuid.uuid4())
    obj_path = f"pc-{centre_id}/" + ("a" * 32) + ".pdf"

    db = _FakeDB({
        "samples": [
            {"id": s1, "booking_id": booking_id, "processing_center_id": centre_id, "patient_id": patient_id, "status": "received", "barcode": "CMX-101"},
            {"id": s2, "booking_id": booking_id, "processing_center_id": centre_id, "patient_id": patient_id, "status": "processing", "barcode": "CMX-102"},
        ],
        "bookings": [{"id": booking_id, "patient_id": patient_id, "status": "confirmed", "service_type": "home_collection"}],
        "sample_events": [],
        "report_jobs": [],
    })
    _patch_db(monkeypatch, db)
    monkeypatch.setattr(StorageService, "report_link", staticmethod(lambda v, expires=3600: f"https://signed.example/{v}"))
    notify_mock = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(ne_mod.NotificationEngine, "send_multi", notify_mock)
    monkeypatch.setattr("app.services.wallet_accrual.accrue_lab_booking_completion", lambda *a, **k: {"skipped": True})

    staff = {"processing_center_id": centre_id, "user_id": "u-pc", "pc_role": "technician"}

    # Upload first tube while second tube is still processing -> booking stays confirmed
    res1 = await pc_ops_mod.deliver_lab_report(
        s1, pc_ops_mod.DeliverReportRequest(report_url=obj_path, notes="Normal"), staff
    )
    assert res1["success"] is True
    assert res1["report_url"] == f"https://signed.example/{obj_path}"
    assert db.data["samples"][0]["report_status"] == "ready"
    assert db.data["samples"][0]["report_uploaded_at"]
    assert db.data["samples"][0]["report_delivered_at"]
    assert db.data["bookings"][0]["status"] == "confirmed"
    assert db.data["sample_events"][-1]["event"] == "report_uploaded"
    notify_mock.assert_awaited_once()
    assert notify_mock.await_args.kwargs["channels"] == ["in_app", "push", "email"]

    # Upload second tube -> every active tube done -> booking completes automatically
    await pc_ops_mod.deliver_lab_report(
        s2, pc_ops_mod.DeliverReportRequest(report_url="https://lims.example.org/r2.pdf"), staff
    )
    assert db.data["bookings"][0]["status"] == "completed"

    # Patient dashboard bookings list gets signed report_url automatically
    monkeypatch.setattr(bookings_mod, "auto_expire_stale_bookings", lambda _uid: 0)
    monkeypatch.setattr("app.services.appointment_alerts.AppointmentAlertService.run_appointment_alerts_pass", AsyncMock())
    bk_resp = await bookings_mod.get_my_bookings(current_user={"sub": patient_id, "role": "patient"})
    bk_item = bk_resp.data["bookings"][0]
    assert bk_item["report_count"] == 2
    assert bk_item["report_url"].startswith("https://")

    # Patient samples inbox exposes report_delivered_at & signed report_url
    ps_resp = await patient_samples_mod.my_samples(user={"sub": patient_id, "role": "patient"})
    assert ps_resp["count"] == 2
    assert ps_resp["samples"][0]["report_delivered_at"]


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["organization", "staff", "admin", "phlebotomist", "patient"])
async def test_samples_report_route_blocks_non_processing_center_roles(monkeypatch, role):
    db = _FakeDB()
    _patch_db(monkeypatch, db)
    with pytest.raises(HTTPException) as exc:
        await samples_router_mod.publish_report(
            sample_id="s1",
            body=samples_router_mod.ReportRequest(report_url="https://lims.example.org/r.pdf"),
            request=_dummy_request(),
            current_user={"sub": "u1", "role": role},
        )
    assert exc.value.status_code == 403
    assert "Processing Center" in exc.value.detail


def test_sql_migrations_define_pc_report_columns_and_hardened_trigger():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    task22 = (root / "database/task22_merchant_qr_and_unified_wallet.sql").read_text()
    task23 = (root / "database/task23_accounts_role_and_payout_details.sql").read_text()
    task24 = (root / "database/task24_samples_pc_report_columns.sql").read_text()

    for sql_name, sql in (("task22", task22), ("task23", task23)):
        assert "SECURITY INVOKER" in sql, f"{sql_name} missing SECURITY INVOKER"
        assert "SET search_path = ''" in sql, f"{sql_name} missing empty search_path"
        assert "REVOKE EXECUTE ON FUNCTION public.set_updated_at()" in sql, f"{sql_name} missing REVOKE EXECUTE"

    for col in ("processing_started_at", "processing_by", "report_delivered_at", "delivered_by", "lab_notes"):
        assert col in task24, f"task24 missing column {col}"
    assert "'processing_started'" in task24 and "'report_uploaded'" in task24
    assert "'processing'" in task24 and "'report_delivered'" in task24
