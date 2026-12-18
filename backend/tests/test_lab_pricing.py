"""The server prices lab / imaging / package bookings; the browser cannot.

Before: the booking page sent total_price (taken from the URL's ?price=) and
that was billed. These tests pin the server-side price list, the package and
30%-add-on rules, and the tamper scenario end to end through create_booking
and PaymentService.
"""
import json
import uuid
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi import HTTPException

import app.routers.bookings as bookings_mod
import app.routers.family_members as fm_mod
import app.services.marketplace as marketplace_mod
import app.services.payment as payment_mod
import app.services.processing_center as pc_mod
from app.models.schemas import BookingCreate, ServiceType
from app.routers.bookings import create_booking
from app.services import lab_pricing
from app.services.lab_pricing import LabPriceError
from app.services.marketplace import MarketplaceService
from app.services.payment import PaymentService
from tests.test_sample_lifecycle import FakeSupabase

REPO = Path(__file__).resolve().parents[2]
FUTURE_DATE = (date.today() + timedelta(days=30)).isoformat()


# ── Price list rules ─────────────────────────────────────────────────────────

def test_sheet_test_is_priced_from_the_sheet():
    [item] = lab_pricing.price_callmedex(["iPTH (Intact Parathyroid Hormone)"])
    assert item["price"] == 1800.0


def test_name_matching_ignores_case_and_spacing():
    [item] = lab_pricing.price_callmedex(["  ipth  (intact parathyroid hormone) "])
    assert item["price"] == 1800.0


def test_unknown_item_is_refused():
    with pytest.raises(LabPriceError):
        lab_pricing.price_callmedex(["Totally Made Up Test"])


def test_empty_selection_is_refused():
    with pytest.raises(LabPriceError):
        lab_pricing.price_callmedex([])


def test_package_single_and_couple_prices():
    single, couple = lab_pricing.price_callmedex(
        ["Basic Screening (Non Diabetic)", "Basic Screening (Diabetic) (Couple Plan)"]
    )
    assert single["price"] == 349.0
    assert couple["price"] == 999.0


def test_couple_plan_where_none_exists_is_refused():
    with pytest.raises(LabPriceError):
        lab_pricing.price_callmedex(["PCOD Panel (Couple Plan)"])


def test_addon_is_30_percent_off_with_a_package():
    pkg, addon = lab_pricing.price_callmedex(
        ["Basic Screening (Non Diabetic)", "ECG (Add-on 30% OFF)"]
    )
    assert addon["price"] == 126.0  # ECG 180 x 0.70
    # Same result as the modal's Math.round(165 * 0.7) in the browser.
    assert lab_pricing._addon_price(165.0) == 115.0


def test_addon_without_a_package_is_refused():
    with pytest.raises(LabPriceError):
        lab_pricing.price_callmedex(["ECG (Add-on 30% OFF)"])


def test_centre_list_prices_from_its_own_rows():
    tests, pkgs = lab_pricing.centre_lists(
        [{"name": "CBC", "base_price": 300}, {"name": "Free", "base_price": 0}],
        [{"name": "Centre Pack", "price": 999}],
    )
    priced = lab_pricing.price_items(["cbc", "Centre Pack"], tests, pkgs)
    assert lab_pricing.total(priced) == 1299.0
    with pytest.raises(LabPriceError):  # an unpriced (0) row is not bookable
        lab_pricing.price_items(["Free"], tests, pkgs)


def test_backend_list_matches_what_patients_are_shown():
    """The server's list and the website's lists come from one generator."""
    backend = json.loads((REPO / "backend/app/data/lab_price_list.json").read_text())
    shown_tests = json.loads((REPO / "frontend/src/data/lab-test-prices.json").read_text())
    for t in shown_tests:
        assert backend["tests"][t["name"]] <= t["price"], t["name"]
    shown_pkgs = json.loads((REPO / "frontend/src/data/health-packages.json").read_text())
    for p in shown_pkgs:
        assert backend["packages"][p["name"]]["single"] == (p.get("single_price") or p["price"])
        assert backend["packages"][p["name"]]["couple"] == p.get("couple_price")


# ── End to end: create_booking + payment ─────────────────────────────────────

@pytest.fixture
def fake_db(monkeypatch):
    fake = FakeSupabase()
    for mod in (bookings_mod, fm_mod, marketplace_mod, pc_mod, payment_mod):
        monkeypatch.setattr(mod, "supabase", fake)
    MarketplaceService.invalidate_catalog()
    yield fake
    MarketplaceService.invalidate_catalog()


def _booking(**overrides):
    fields = dict(
        provider_id="on_demand", provider_type="phlebotomist",
        service_type=ServiceType.HOME_COLLECTION,
        slot_id=f"on_demand|{FUTURE_DATE}|08:00",
        selected_tests=["iPTH (Intact Parathyroid Hormone)"],
    )
    fields.update(overrides)
    return BookingCreate(**fields)


def _patient():
    return {"sub": str(uuid.uuid4()), "role": "patient", "full_name": "P"}


@pytest.mark.asyncio
async def test_a_tampered_lower_price_is_refused(fake_db):
    with pytest.raises(HTTPException) as exc:
        await create_booking(_booking(total_price=1), current_user=_patient())
    assert exc.value.status_code == 409
    assert fake_db.db.get("bookings", []) == []


@pytest.mark.asyncio
async def test_server_price_is_booked_and_billed(fake_db):
    patient = _patient()
    # A stale page quoting MORE is booked at the real (lower) price.
    result = await create_booking(_booking(total_price=5000), current_user=patient)
    row = fake_db.db["bookings"][0]
    assert row["total_price"] == 1800.0
    assert row["final_amount"] == 1800.0
    assert result.data["total_price"] == 1800.0
    # Payment bills the server figure even if per-test rows disagree.
    fake_db.db.setdefault("booking_tests", []).append({"booking_id": row["id"], "price_charged": 1})
    assert PaymentService.resolve_booking_amount(row["id"], patient["sub"]) == 1800.0


@pytest.mark.asyncio
async def test_package_with_addon_is_priced_by_the_server(fake_db):
    await create_booking(_booking(
        service_type=ServiceType.LAB_TEST,
        selected_tests=["Basic Screening (Non Diabetic) (Couple Plan)", "ECG (Add-on 30% OFF)"],
        total_price=None,
    ), current_user=_patient())
    assert fake_db.db["bookings"][0]["total_price"] == 599.0 + 126.0


@pytest.mark.asyncio
async def test_lab_booking_without_tests_is_refused(fake_db):
    with pytest.raises(HTTPException) as exc:
        await create_booking(_booking(selected_tests=None, total_price=999), current_user=_patient())
    assert exc.value.status_code == 422


@pytest.mark.asyncio
async def test_radiology_card_is_priced_from_the_centres_live_offer(fake_db, monkeypatch):
    centre = str(uuid.uuid4())
    monkeypatch.setattr(MarketplaceService, "radiology_services_with_offers", staticmethod(lambda city=None: [
        {"name": "ECG (12-Lead)", "offers": [{"provider_id": centre, "callmedex_price": 240.0}]},
    ]))
    req = dict(provider_id=centre, provider_type="organization", service_type=ServiceType.IMAGING,
               slot_id=f"diag|{FUTURE_DATE}|10:00AM", selected_tests=["ECG (12-Lead)"])
    with pytest.raises(HTTPException) as exc:
        await create_booking(BookingCreate(**req, total_price=1), current_user=_patient())
    assert exc.value.status_code == 409
    await create_booking(BookingCreate(**req, total_price=240), current_user=_patient())
    assert fake_db.db["bookings"][0]["total_price"] == 240.0
