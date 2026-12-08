"""
End-to-End Tests for Platform Admin Payment Controls & Testing Bypass Mode:
  1. Default testing state keeps payment options visible & testing bypass enabled
  2. Non-admin users are rejected (403) from reading or modifying admin payment settings
  3. Admin toggles persist to platform_settings and propagate to /api/payments/config
  4. Test bypass confirmation works when testing_bypass_enabled=True and rejects (403) when False
  5. Master payments_enabled=False waives payment charges & dispatches nurse bookings cleanly
  6. Per-service upfront payment enforcement rejects cash_on_visit when testing_bypass_enabled=False
"""
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from app.routers.admin import (
    PaymentControlsUpdate,
    UpfrontPaymentRules,
    get_admin_payment_settings,
    update_admin_payment_settings,
)
from app.routers.payments import (
    BypassConfirmRequest,
    CreateOrderRequest,
    bypass_confirm_payment,
    create_order,
    get_payment_config,
)
from app.services.nurse_dispatch import IST, NurseDispatchService
from tests.test_nurse_end_to_end import FakeSupabase, _seed_store


def _make_db():
    seed = _seed_store()
    seed["platform_settings"] = [
        {"key": "default_platform_fee_pct", "value": {"percent": 20}},
    ]
    seed["users"].append({"id": "admin-1", "role": "admin", "full_name": "Super Admin", "managed_city": None})
    return FakeSupabase(seed)


@pytest.mark.asyncio
async def test_admin_only_authorization_and_persistence():
    db = _make_db()
    with patch("app.services.payment_controls.supabase", db), \
         patch("app.routers.admin.supabase", db):

        # Patient / nurse cannot access admin payment settings
        with pytest.raises(HTTPException) as exc:
            await get_admin_payment_settings(current_user={"sub": "pat-1", "role": "patient"})
        assert exc.value.status_code == 403

        with pytest.raises(HTTPException) as exc2:
            await update_admin_payment_settings(
                PaymentControlsUpdate(testing_bypass_enabled=False),
                current_user={"sub": "nurse-ft-1", "role": "nurse"},
            )
        assert exc2.value.status_code == 403

        # Admin toggles testing_bypass_enabled=False & platform_fee_percent=15
        res = await update_admin_payment_settings(
            PaymentControlsUpdate(
                testing_bypass_enabled=False,
                platform_fee_percent=15,
                require_upfront_payment=UpfrontPaymentRules(nurse_visit=True),
            ),
            current_user={"sub": "admin-1", "role": "admin"},
        )
        assert res["success"] is True
        assert res["testing_bypass_enabled"] is False
        assert res["platform_fee_percent"] == 15.0
        assert res["require_upfront_payment"]["nurse_visit"] is True

        # Public booking config reflects updated admin state immediately
        pub = await get_payment_config()
        assert pub["testing_bypass_enabled"] is False
        assert pub["platform_fee_percent"] == 15.0
        assert pub["require_upfront_payment"]["nurse_visit"] is True

        # Reset back to testing mode
        await update_admin_payment_settings(
            PaymentControlsUpdate(
                payments_enabled=True,
                testing_bypass_enabled=True,
                require_upfront_payment=UpfrontPaymentRules(nurse_visit=False),
            ),
            current_user={"sub": "admin-1", "role": "admin"},
        )


@pytest.mark.asyncio
async def test_testing_bypass_on_vs_off_enforcement():
    db = _make_db()
    tomorrow = (datetime.now(IST) + timedelta(days=1)).strftime("%Y-%m-%d")

    with patch("app.services.payment_controls.supabase", db), \
         patch("app.routers.admin.supabase", db), \
         patch("app.routers.payments.supabase", db), \
         patch("app.services.payment.supabase", db), \
         patch("app.services.nurse_dispatch.supabase", db), \
         patch("app.services.dispatch_engine.UniversalDispatchEngine._notify_offer_in_app", new_callable=AsyncMock), \
         patch("app.services.dispatch_engine.UniversalDispatchEngine._notify_patient_of_status", new_callable=AsyncMock), \
         patch("app.services.email.EmailService.send_magic_dispatch_email"):

        # 1. Admin enables testing_bypass_enabled=True
        await update_admin_payment_settings(
            PaymentControlsUpdate(
                payments_enabled=True,
                testing_bypass_enabled=True,
                online_razorpay_enabled=True,
                cash_on_visit_enabled=True,
                require_upfront_payment=UpfrontPaymentRules(nurse_visit=False),
            ),
            current_user={"sub": "admin-1", "role": "admin"},
        )

        # Online booking creates pending record, then /test-confirm confirms & dispatches!
        booked = await NurseDispatchService.create_nurse_booking(
            patient_id="pat-1",
            service_id="nurse_minor_dressing",
            patient_lat=17.7280,
            patient_lng=83.3160,
            patient_address="MVP Colony, Visakhapatnam",
            city="Visakhapatnam",
            booking_date=tomorrow,
            slot_time="10:00",
            payment_method="online",
        )
        assert booked["requires_payment"] is True
        assert len(db.store["dispatch_requests"]) == 0

        tc = await bypass_confirm_payment(
            BypassConfirmRequest(booking_id=booked["booking_id"]),
            current_user={"sub": "pat-1", "role": "patient"},
        )
        assert tc["success"] is True
        assert tc["data"]["status"] == "test_bypass"
        assert db.store["bookings"][0]["status"] == "confirmed"
        assert db.store["bookings"][0]["payment_status"] in ("paid", "test_bypass")
        assert db.store["bookings"][0]["payment_method"] == "test_bypass"
        assert len(db.store["dispatch_requests"]) == 1

        # 2. Admin switches to Live Production Mode (testing_bypass_enabled=False, upfront required)
        await update_admin_payment_settings(
            PaymentControlsUpdate(
                payments_enabled=True,
                testing_bypass_enabled=False,
                require_upfront_payment=UpfrontPaymentRules(nurse_visit=True),
            ),
            current_user={"sub": "admin-1", "role": "admin"},
        )

        # /test-confirm is strictly forbidden (403)
        with pytest.raises(HTTPException) as exc:
            await bypass_confirm_payment(
                BypassConfirmRequest(booking_id=booked["booking_id"]),
                current_user={"sub": "pat-1", "role": "patient"},
            )
        assert exc.value.status_code == 403

        # test_bypass or cash_on_visit rejected when upfront required & testing bypass OFF
        with pytest.raises(ValueError):
            await NurseDispatchService.create_nurse_booking(
                patient_id="pat-1",
                service_id="nurse_minor_dressing",
                patient_lat=17.7280,
                patient_lng=83.3160,
                patient_address="MVP Colony, Visakhapatnam",
                city="Visakhapatnam",
                booking_date=tomorrow,
                slot_time="12:00",
                payment_method="cash_on_visit",
            )


@pytest.mark.asyncio
async def test_master_payments_waived_mode():
    db = _make_db()
    tomorrow = (datetime.now(IST) + timedelta(days=1)).strftime("%Y-%m-%d")

    with patch("app.services.payment_controls.supabase", db), \
         patch("app.routers.admin.supabase", db), \
         patch("app.routers.payments.supabase", db), \
         patch("app.services.nurse_dispatch.supabase", db), \
         patch("app.services.dispatch_engine.UniversalDispatchEngine._notify_offer_in_app", new_callable=AsyncMock), \
         patch("app.services.dispatch_engine.UniversalDispatchEngine._notify_patient_of_status", new_callable=AsyncMock), \
         patch("app.services.email.EmailService.send_magic_dispatch_email"):

        # Admin turns payments_enabled=False (Waived)
        await update_admin_payment_settings(
            PaymentControlsUpdate(payments_enabled=False, show_payment_options=True),
            current_user={"sub": "admin-1", "role": "admin"},
        )

        # Even if client sends payment_method='online', booking confirms & dispatches immediately with waived status
        booked = await NurseDispatchService.create_nurse_booking(
            patient_id="pat-1",
            service_id="nurse_injection",
            patient_lat=17.7280,
            patient_lng=83.3160,
            patient_address="MVP Colony, Visakhapatnam",
            city="Visakhapatnam",
            booking_date=tomorrow,
            slot_time="14:00",
            payment_method="online",
        )
        assert booked["requires_payment"] is False
        assert db.store["bookings"][0]["status"] == "confirmed"
        assert db.store["bookings"][0]["payment_status"] == "waived"
        assert len(db.store["dispatch_requests"]) == 1

        # /payments/create-order refuses creating Razorpay order when payments are waived
        with pytest.raises(HTTPException) as exc:
            await create_order(
                CreateOrderRequest(booking_id=booked["booking_id"]),
                current_user={"sub": "pat-1", "role": "patient"},
            )
        assert exc.value.status_code == 409

        # Restore defaults
        await update_admin_payment_settings(
            PaymentControlsUpdate(payments_enabled=True, testing_bypass_enabled=True),
            current_user={"sub": "admin-1", "role": "admin"},
        )
