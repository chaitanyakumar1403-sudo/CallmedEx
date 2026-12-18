"""Regression: an 08:00 IST nurse visit was shown as 2:30 AM.

Nurse slot ids have four parts ("nurse|date|HH:MM|service"), so readers that
only trusted three-part ids sliced the clock out of slot_start -- which
Postgres returns in UTC.
"""
from app.utils.slot_time import slot_date_ist, slot_hhmm_ist


def test_nurse_four_part_slot_id():
    row = {"slot_id": "nurse|2026-12-17|08:00|wound_dressing",
           "slot_start": "2026-12-17T02:30:00+00:00"}
    assert slot_hhmm_ist(row) == "08:00"
    assert slot_date_ist(row) == "2026-12-17"


def test_utc_slot_start_converted_to_ist():
    row = {"slot_start": "2026-12-17T02:30:00+00:00"}
    assert slot_hhmm_ist(row) == "08:00"
    # 00:00 IST is the previous day in UTC: the IST date must win.
    assert slot_date_ist({"slot_start": "2026-12-16T18:30:00+00:00"}) == "2026-12-17"


def test_urgent_now_slot_falls_back_to_slot_start():
    row = {"slot_id": "nurse|2026-12-17|NOW|iv", "slot_start": "2026-12-17T09:45:00+05:30"}
    assert slot_hhmm_ist(row) == "09:45"


def test_missing_slot():
    assert slot_hhmm_ist({}) == ""
    assert slot_date_ist({"slot_start": "garbage"}) == ""


def test_twelve_hour_doctor_slot_ids():
    assert slot_hhmm_ist({"slot_id": "doc|2026-09-10|02:30 PM"}) == "14:30"
    assert slot_hhmm_ist({"slot_id": "doc|2026-09-10|10:00 AM"}) == "10:00"
