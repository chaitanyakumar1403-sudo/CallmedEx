"""
End-to-end regressions for stale 'ongoing' / accepted bookings and dispatches.

Covers real-world scenarios where a provider (phlebotomist, nurse, etc.) accepted
a booking or dispatch (or tapped en_route/arrived/in_progress) on a past day (or
beyond an on-demand window) without ever completing the visit or collecting samples:
  1. auto_expire_stale_bookings cancels stale arrived/in_progress bookings when
     zero samples were collected, closing dispatch_requests + pending_collection tubes.
  2. Collected tubes and completed dispatches remain protected from auto-expiry.
  3. GET /api/dispatch/my-tasks preserves valid advance jobs created >24h ago for
     today/future, while expiring past-due accepted/arrived tasks and syncing bookings.
  4. Celery Beat expire_stale_dispatches sweeps stale accepted/on-demand tasks (>12h)
     and syncs linked bookings + pending samples.
  5. get_live_tracking returns closed ('cancelled') for past-date uncollected dispatches.
  6. Late-evening UTC timestamps resolving to today IST are not prematurely expired.
"""
from datetime import datetime, timedelta, timezone
import uuid

import pytest

from tests.test_sample_lifecycle import FakeSupabase

IST = timezone(timedelta(hours=5, minutes=30))


def _dates():
    now_utc = datetime.now(timezone.utc)
    now_ist = now_utc.astimezone(IST)
    return (
        now_utc,
        now_ist.strftime("%Y-%m-%d"),
        (now_ist - timedelta(days=1)).strftime("%Y-%m-%d"),
        (now_ist + timedelta(days=1)).strftime("%Y-%m-%d"),
    )


def test_past_arrived_or_in_progress_without_samples_expires_cleanly(monkeypatch):
    import app.routers.bookings as bookings_mod

    fake = FakeSupabase()
    monkeypatch.setattr(bookings_mod, "supabase", fake)
    _, _, yesterday_ist, _ = _dates()

    bid = str(uuid.uuid4())
    did = str(uuid.uuid4())
    sid = str(uuid.uuid4())
    fake.db["bookings"] = [{
        "id": bid,
        "patient_id": "pat-1",
        "service_type": "home_collection",
        "slot_start": f"{yesterday_ist}T09:00:00+05:30",
        "status": "in_progress",
        "notes": "CBC + Lipid Profile",
    }]
    fake.db["dispatch_requests"] = [{
        "id": did,
        "booking_id": bid,
        "patient_id": "pat-1",
        "status": "arrived",
        "scheduled_for": f"{yesterday_ist}T09:00:00+05:30",
    }]
    fake.db["samples"] = [{
        "id": sid,
        "booking_id": bid,
        "status": "pending_collection",
    }]

    expired = bookings_mod.auto_expire_stale_bookings("pat-1")
    assert expired == 1
    assert fake.db["bookings"][0]["status"] == "cancelled"
    assert fake.db["dispatch_requests"][0]["status"] == "cancelled"
    assert fake.db["samples"][0]["status"] == "cancelled"
    assert len(fake.db["notifications"]) == 1


def test_past_booking_with_collected_tube_is_preserved(monkeypatch):
    import app.routers.bookings as bookings_mod

    fake = FakeSupabase()
    monkeypatch.setattr(bookings_mod, "supabase", fake)
    _, _, yesterday_ist, _ = _dates()

    bid = str(uuid.uuid4())
    fake.db["bookings"] = [{
        "id": bid,
        "patient_id": "pat-1",
        "service_type": "lab_test",
        "slot_start": f"{yesterday_ist}T08:00:00+05:30",
        "status": "in_progress",
        "notes": "",
    }]
    fake.db["dispatch_requests"] = [{
        "id": str(uuid.uuid4()),
        "booking_id": bid,
        "status": "in_progress",
    }]
    fake.db["samples"] = [{
        "id": str(uuid.uuid4()),
        "booking_id": bid,
        "status": "collected",
    }]

    assert bookings_mod.auto_expire_stale_bookings("pat-1") == 0
    assert fake.db["bookings"][0]["status"] == "in_progress"
    assert fake.db["dispatch_requests"][0]["status"] == "in_progress"


def test_utc_timestamp_falling_on_today_ist_is_not_expired(monkeypatch):
    import app.routers.bookings as bookings_mod

    fake = FakeSupabase()
    monkeypatch.setattr(bookings_mod, "supabase", fake)
    _, today_ist, _, _ = _dates()

    # 20:00 UTC on yesterday UTC is 01:30 IST on today_ist
    today_0130_ist = datetime.fromisoformat(f"{today_ist}T01:30:00+05:30")
    utc_str = today_0130_ist.astimezone(timezone.utc).isoformat()

    bid = str(uuid.uuid4())
    fake.db["bookings"] = [{
        "id": bid,
        "patient_id": "pat-utc",
        "service_type": "lab_test",
        "slot_start": utc_str,
        "status": "provider_accepted",
        "notes": "",
    }]

    assert bookings_mod.auto_expire_stale_bookings("pat-utc") == 0
    assert fake.db["bookings"][0]["status"] == "provider_accepted"


@pytest.mark.asyncio
async def test_my_tasks_keeps_valid_advance_task_created_days_ago_and_expires_past_due(monkeypatch):
    import app.database as db_mod
    import app.routers.dispatch as dispatch_mod

    fake = FakeSupabase()
    monkeypatch.setattr(db_mod, "supabase", fake)
    monkeypatch.setattr(dispatch_mod, "supabase", fake, raising=False)
    now_utc, today_ist, yesterday_ist, _ = _dates()

    b_today = str(uuid.uuid4())
    b_past = str(uuid.uuid4())
    d_today = str(uuid.uuid4())
    d_past = str(uuid.uuid4())

    fake.db["bookings"] = [
        {
            "id": b_today,
            "patient_id": "pat-1",
            "service_type": "home_collection",
            "slot_start": f"{today_ist}T14:00:00+05:30",
            "status": "provider_accepted",
            "notes": "",
        },
        {
            "id": b_past,
            "patient_id": "pat-2",
            "service_type": "home_collection",
            "slot_start": f"{yesterday_ist}T10:00:00+05:30",
            "status": "provider_accepted",
            "notes": "",
        },
    ]
    fake.db["dispatch_requests"] = [
        {
            "id": d_today,
            "booking_id": b_today,
            "assigned_provider_id": "phleb-1",
            "patient_id": "pat-1",
            "assignment_mode": "advance",
            "scheduled_for": f"{today_ist}T14:00:00+05:30",
            "status": "provider_accepted",
            "created_at": (now_utc - timedelta(days=3)).isoformat(),
        },
        {
            "id": d_past,
            "booking_id": b_past,
            "assigned_provider_id": "phleb-1",
            "patient_id": "pat-2",
            "assignment_mode": "advance",
            "scheduled_for": f"{yesterday_ist}T10:00:00+05:30",
            "status": "en_route",
            "created_at": (now_utc - timedelta(days=2)).isoformat(),
        },
    ]
    fake.db["samples"] = [
        {"id": str(uuid.uuid4()), "booking_id": b_past, "status": "pending_collection"},
    ]

    res = await dispatch_mod.get_my_tasks(current_user={"sub": "phleb-1", "role": "phlebotomist"})
    returned_ids = [t["id"] for t in res["tasks"]]

    # Advance task for TODAY (booked 3 days ago) MUST stay active
    assert d_today in returned_ids
    # Past-due task from yesterday MUST be expired and removed along with booking/sample
    assert d_past not in returned_ids
    past_disp = next(d for d in fake.db["dispatch_requests"] if d["id"] == d_past)
    past_book = next(b for b in fake.db["bookings"] if b["id"] == b_past)
    assert past_disp["status"] == "cancelled"
    assert past_book["status"] == "cancelled"
    assert fake.db["samples"][0]["status"] == "cancelled"


def test_celery_sweep_expires_abandoned_urgent_accepted_dispatch_and_booking(monkeypatch):
    import app.workers.tasks.dispatch as sweep_mod
    import app.routers.bookings as bookings_mod

    fake = FakeSupabase()
    monkeypatch.setattr(sweep_mod, "supabase", fake)
    monkeypatch.setattr(bookings_mod, "supabase", fake)
    monkeypatch.setattr(sweep_mod, "_try_re_fan_out", lambda _id: None)
    monkeypatch.setattr(sweep_mod, "_alert_no_provider", lambda _row: None)

    now_utc, _, _, _ = _dates()
    bid = str(uuid.uuid4())
    did = str(uuid.uuid4())

    fake.db["bookings"] = [{
        "id": bid,
        "patient_id": "pat-urgent",
        "service_type": "home_collection",
        "status": "provider_accepted",
        "created_at": (now_utc - timedelta(hours=15)).isoformat(),
        "notes": "",
    }]
    fake.db["dispatch_requests"] = [{
        "id": did,
        "booking_id": bid,
        "patient_id": "pat-urgent",
        "assigned_provider_id": "phleb-9",
        "assignment_mode": "immediate",
        "status": "provider_accepted",
        "accepted_at": (now_utc - timedelta(hours=14)).isoformat(),
        "created_at": (now_utc - timedelta(hours=15)).isoformat(),
    }]

    out = sweep_mod.expire_stale_dispatches()
    assert out["expired"] >= 1
    assert fake.db["dispatch_requests"][0]["status"] == "cancelled"
    assert fake.db["bookings"][0]["status"] == "cancelled"


@pytest.mark.asyncio
async def test_live_tracking_closes_past_date_uncollected_dispatch(monkeypatch):
    import app.services.dispatch_engine as engine_mod

    fake = FakeSupabase()
    monkeypatch.setattr(engine_mod, "supabase", fake)
    _, _, yesterday_ist, _ = _dates()

    bid = str(uuid.uuid4())
    did = str(uuid.uuid4())
    fake.db["bookings"] = [{
        "id": bid,
        "patient_id": "pat-track",
        "service_type": "home_collection",
        "slot_start": f"{yesterday_ist}T07:30:00+05:30",
        "status": "in_progress",
    }]
    fake.db["dispatch_requests"] = [{
        "id": did,
        "booking_id": bid,
        "patient_id": "pat-track",
        "assigned_provider_id": "phleb-2",
        "provider_type": "phlebotomist",
        "assignment_mode": "immediate",
        "status": "arrived",
    }]

    res = await engine_mod.UniversalDispatchEngine.get_live_tracking(did)
    assert res["status"] == "cancelled"
    assert res["closed_reason"] == "booking_closed"
