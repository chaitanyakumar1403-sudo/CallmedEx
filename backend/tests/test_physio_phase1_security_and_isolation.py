"""
Phase 1 Physiotherapist Rebuild — Security, Persona Isolation & Core Contract Tests.
"""
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from app.utils.personas import is_test_persona
from app.services.scope_catalogs import sanitize_selected_scope
from app.services.verification import VerificationService
from app.routers import verification as verif_router
from app.routers import provider_scope as ps_router
from app.routers import provider_management as pm_router
from app.routers import bookings as bk_router
from app.routers import dispatch as disp_router
from app.routers import telemedicine as tm_router
from app.models.schemas import BookingCreate, BookingStatus, ServiceType

IST = timezone(timedelta(hours=5, minutes=30))


class _MemQuery:
    def __init__(self, db: dict, table_name: str):
        self.db = db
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
        rows = [r for r in self.db.setdefault(self.table_name, []) if all(f(r) for f in self._filters)]
        if self._order_col:
            rows.sort(key=lambda r: str(r.get(self._order_col) or ""), reverse=self._order_desc)
        if self._limit is not None:
            rows = rows[: self._limit]
        return rows

    def execute(self):
        class _Res:
            def __init__(self, data):
                self.data = data

        if self._op == "select":
            return _Res([dict(r) for r in self._matched()])
        if self._op == "insert":
            items = self._payload if isinstance(self._payload, list) else [self._payload]
            inserted = []
            for item in items:
                row = dict(item)
                self.db.setdefault(self.table_name, []).append(row)
                inserted.append(dict(row))
            return _Res(inserted)
        if self._op == "update":
            updated = []
            for r in self._matched():
                r.update(self._payload)
                updated.append(dict(r))
            return _Res(updated)
        if self._op == "delete":
            keep = []
            removed = []
            matched_ids = {id(r) for r in self._matched()}
            for r in self.db.setdefault(self.table_name, []):
                if id(r) in matched_ids:
                    removed.append(dict(r))
                else:
                    keep.append(r)
            self.db[self.table_name] = keep
            return _Res(removed)
        return _Res([])


class _MemDB:
    def __init__(self, tables=None):
        self.db = {k: [dict(r) for r in v] for k, v in (tables or {}).items()}

    def table(self, name):
        return _MemQuery(self.db, name)


# ── 1. Persona isolation ─────────────────────────────────────────────────────

def test_is_test_persona_catches_vikram_and_allows_real_synthetic_patients():
    assert is_test_persona({
        "full_name": "Dr. Vikram Reddy",
        "email": "physio.chaitanyakumarf11@callmedex.internal",
        "role": "physiotherapist",
    }) is True
    assert is_test_persona({
        "email": "custom@example.com",
        "registrant_role": "master_persona",
        "role": "physiotherapist",
    }) is True
    assert is_test_persona({
        "email": "custom@example.com",
        "owner_email": "chaitanyakumarf11@gmail.com",
        "role": "physiotherapist",
    }) is True

    # Real WhatsApp / phone-OTP patients must NOT be treated as test personas
    assert is_test_persona({
        "email": "whatsapp+919999999999@patients.callmedex.internal",
        "role": "patient",
    }) is False
    assert is_test_persona({
        "email": "phone+919999999999@patients.callmedex.internal",
        "role": "patient",
    }) is False
    assert is_test_persona({
        "email": "phone+919999999999@patients.callmedex.internal",
    }) is False

    # Stamped test patient MUST still be caught
    assert is_test_persona({
        "email": "whatsapp+919999999999@patients.callmedex.internal",
        "role": "patient",
        "registrant_role": "master_persona",
    }) is True


@pytest.mark.asyncio
async def test_provider_search_filters_personas_unlisted_inactive_unverified_and_walkin(monkeypatch):
    def _pt(uid, name, *, email, v_status="verified", is_active=True, reg_status="active",
            reg_role="physiotherapist", owner_email=None, online=True, home=True, mode="both",
            district="Visakhapatnam", city="Visakhapatnam"):
        return {
            "id": f"row-{uid}",
            "user_id": uid,
            "verification_status": v_status,
            "available_for_online": online,
            "available_for_home_visit": home,
            "consultation_mode": mode,
            "specializations": ["Orthopedic Rehab"],
            "consultation_fee": 500.0,
            "home_visit_fee": 900.0,
            "users": {
                "id": uid,
                "full_name": name,
                "email": email,
                "owner_email": owner_email,
                "registrant_role": reg_role,
                "role": "physiotherapist",
                "is_active": is_active,
                "registration_status": reg_status,
                "district": district,
                "city": city,
                "state": "Andhra Pradesh",
            },
        }

    db = _MemDB({
        "physiotherapists": [
            _pt("u-real-walkin", "Real Walkin Physio", email="real1@example.com"),
            _pt("u-real-online", "Real Online Physio", email="real2@example.com", home=False, mode="online"),
            _pt("u-vikram", "Dr. Vikram Reddy", email="physio.chaitanyakumarf11@callmedex.internal", reg_role="master_persona"),
            _pt("u-unlisted", "Unlisted Physio", email="unlisted@example.com"),
            _pt("u-inactive", "Inactive Physio", email="inactive@example.com", is_active=False),
            _pt("u-suspended", "Suspended Physio", email="susp@example.com", reg_status="suspended"),
            _pt("u-pending", "Pending Physio", email="pending@example.com", v_status="pending"),
            _pt("u-north-goa", "Goa Physio", email="goa@example.com", home=False, district="North Goa", city="Panaji"),
        ],
        "provider_settings": [
            {"provider_user_id": "u-unlisted", "is_listed": False},
            {"provider_user_id": "u-real-walkin", "is_listed": True},
        ],
        "doctor_availability": [
            {"doctor_id": "u-real-walkin", "consultation_mode": "in_person", "is_active": True},
        ],
    })
    monkeypatch.setattr(ps_router, "supabase", db)

    res = await ps_router.search_providers(role="physiotherapist", modality=None, district=None, q=None)
    names = [p["full_name"] for p in res.data["providers"]]
    assert set(names) == {"Real Walkin Physio", "Real Online Physio", "Goa Physio"}
    # Ensure no sensitive identity fields leak in search response
    for p in res.data["providers"]:
        for secret in ("email", "mobile", "owner_email", "registrant_role"):
            assert secret not in p

    # Clinic / walk-in modality filters physiotherapists by in_person/both availability
    clinic = await ps_router.search_providers(role="physiotherapist", modality="clinic", district=None, q=None)
    assert [p["full_name"] for p in clinic.data["providers"]] == ["Real Walkin Physio"]

    # Home modality excludes online-only therapists
    home = await ps_router.search_providers(role="physiotherapist", modality="home", district=None, q=None)
    assert [p["full_name"] for p in home.data["providers"]] == ["Real Walkin Physio"]

    # District matching: alias vizag -> Visakhapatnam works, generic "north" does NOT match "North Goa"
    vizag = await ps_router.search_providers(role="physiotherapist", modality=None, district="vizag", q=None)
    assert {p["full_name"] for p in vizag.data["providers"]} == {"Real Walkin Physio", "Real Online Physio"}

    north = await ps_router.search_providers(role="physiotherapist", modality=None, district="north", q=None)
    assert north.data["providers"] == []


# ── 2. Scope sanitization & price validation ─────────────────────────────────

def test_sanitize_selected_scope_handles_strings_omits_nurse_net_and_validates_prices():
    out = sanitize_selected_scope("physiotherapist", [
        "Post-Operative Ortho Rehab",
        {"id": "custom_gait", "service_name": "Gait Training", "custom_price": 750.0},
    ])
    assert len(out) == 2
    assert "nurse_net" not in out[0]
    assert out[1]["provider_share_amount"] == 600.0
    assert out[1]["platform_fee_amount"] == 150.0

    # Nurse retains backward-compatible nurse_net
    nurse_out = sanitize_selected_scope("nurse", [
        {"id": "NUR-001", "service_name": "Injection", "custom_price": 500.0},
    ])
    assert nurse_out[0]["nurse_net"] == 400.0

    for bad_price in (float("nan"), float("inf"), -100, 0, 500000):
        with pytest.raises(ValueError):
            sanitize_selected_scope("physiotherapist", [
                {"id": "custom_bad", "service_name": "Bad Price", "custom_price": bad_price},
            ])


# ── 3. Physiotherapist profile update & verification ─────────────────────────

@pytest.mark.asyncio
async def test_put_profile_persists_real_physio_columns_and_preserves_verified(monkeypatch):
    import app.services.verification as verif_svc

    db = _MemDB({
        "users": [{"id": "pt-u1", "full_name": "A. Physio", "mobile": "9000000001", "role": "physiotherapist"}],
        "physiotherapists": [{
            "id": "pt-p1",
            "user_id": "pt-u1",
            "physio_license_number": "IAP-10001",
            "qualification": "BPT",
            "verification_status": "verified",
        }],
        "documents": [],
    })
    monkeypatch.setattr(pm_router, "supabase", db)
    monkeypatch.setattr(verif_svc, "supabase", db)

    body = pm_router.ProviderProfileUpdate(
        medical_license_number="IAP-99887",
        specialization="Ortho Rehab, Neuro Rehab",
        hospital_clinic_name="Vizag Physio Clinic",
        qualification="MPT",
        years_of_experience=8,
        consultation_fee=600.0,
        home_visit_fee=1100.0,
        service_radius_km=12.0,
        available_for_home_visit=True,
        consultation_mode="both",
    )
    res = await pm_router.update_provider_profile(body, {"sub": "pt-u1", "role": "physiotherapist"})
    assert res["success"] is True
    assert res["verification_status"] == "verified"

    saved = db.db["physiotherapists"][0]
    assert saved["physio_license_number"] == "IAP-99887"
    assert saved["specializations"] == ["Ortho Rehab", "Neuro Rehab"]
    assert saved["clinic_center_name"] == "Vizag Physio Clinic"
    assert "license_number" not in saved
    assert "hospital_clinic_name" not in saved
    assert saved["verification_status"] == "verified"


@pytest.mark.asyncio
async def test_verification_service_handles_physiotherapist_without_auto_verify(monkeypatch):
    assert "physiotherapist" in verif_router.AADHAAR_REQUIRED_ROLES

    db = _MemDB({
        "users": [
            {"id": "pt-new", "full_name": "New Physio", "role": "physiotherapist"},
            {"id": "pt-bad", "full_name": "Bad Physio", "role": "physiotherapist"},
        ],
        "physiotherapists": [
            {"id": "p1", "user_id": "pt-new", "physio_license_number": "IAP-45678", "qualification": "BPT", "verification_status": "pending"},
            {"id": "p2", "user_id": "pt-bad", "physio_license_number": "12", "qualification": "", "verification_status": "pending"},
        ],
        "documents": [],
    })
    monkeypatch.setattr("app.services.verification.supabase", db)

    ok = await VerificationService.run_verification("pt-new", "physiotherapist")
    assert ok["status"] == "pending"  # NOT "error", NOT auto-"verified"
    assert db.db["physiotherapists"][0]["verification_status"] == "pending"

    flagged = await VerificationService.run_verification("pt-bad", "physiotherapist")
    assert flagged["status"] == "flagged"
    assert db.db["physiotherapists"][1]["verification_status"] == "flagged"


# ── 4. Slots: expired/no_show, max_patients_per_slot, IST home lead time ─────

@pytest.mark.asyncio
async def test_slots_respect_expired_no_show_capacity_and_home_lead_time(monkeypatch):
    now_ist = datetime.now(IST)
    target = (now_ist + timedelta(days=2)).date()
    target_str = target.isoformat()
    dow = (target.weekday() + 1) % 7

    today_ist = now_ist.date()
    today_dow = (today_ist.weekday() + 1) % 7
    soon_start = (now_ist + timedelta(minutes=25)).replace(second=0, microsecond=0)
    later_start = (now_ist + timedelta(minutes=95)).replace(second=0, microsecond=0)

    db = _MemDB({
        "users": [{"id": "pt-u2", "email": "real.pt2@example.com", "role": "physiotherapist", "is_active": True}],
        "physiotherapists": [{"id": "pt-prof-2", "user_id": "pt-u2", "verification_status": "verified"}],
        "provider_settings": [{"provider_user_id": "pt-u2", "is_listed": True}],
        "doctor_blocked_dates": [],
        "doctor_availability": [
            {
                "id": "av-1",
                "doctor_id": "pt-u2",
                "day_of_week": dow,
                "start_time": "09:00",
                "end_time": "10:00",
                "slot_duration_minutes": 30,
                "consultation_mode": "in_person",
                "max_patients_per_slot": 2,
                "location_name": "Clinic A",
                "is_active": True,
            },
            # Duplicate block for same time/mode/location
            {
                "id": "av-dup",
                "doctor_id": "pt-u2",
                "day_of_week": dow,
                "start_time": "09:00",
                "end_time": "10:00",
                "slot_duration_minutes": 30,
                "consultation_mode": "in_person",
                "max_patients_per_slot": 2,
                "location_name": "Clinic A",
                "is_active": True,
            },
            {
                "id": "av-hv-today",
                "doctor_id": "pt-u2",
                "day_of_week": today_dow,
                "start_time": soon_start.strftime("%H:%M"),
                "end_time": (later_start + timedelta(minutes=30)).strftime("%H:%M"),
                "slot_duration_minutes": 30,
                "consultation_mode": "home_visit",
                "max_patients_per_slot": 1,
                "is_active": True,
            },
        ],
        "bookings": [
            # 1 confirmed at 09:00 (capacity 2 -> still available)
            {"provider_id": "pt-u2", "slot_id": f"pt-u2|{target_str}|09:00", "slot_start": f"{target_str}T09:00:00+05:30", "status": "confirmed"},
            # 1 expired at 09:00 (ignored!)
            {"provider_id": "pt-u2", "slot_id": f"pt-u2|{target_str}|09:00", "slot_start": f"{target_str}T09:00:00+05:30", "status": "expired"},
            # 2 confirmed at 09:30 (full!)
            {"provider_id": "pt-u2", "slot_id": f"pt-u2|{target_str}|09:30", "slot_start": f"{target_str}T09:30:00+05:30", "status": "confirmed"},
            {"provider_id": "pt-u2", "slot_id": f"pt-u2|{target_str}|09:30", "slot_start": f"{target_str}T09:30:00+05:30", "status": "confirmed"},
            # 1 no_show at 09:00 (ignored!)
            {"provider_id": "pt-u2", "slot_id": f"pt-u2|{target_str}|09:00", "slot_start": f"{target_str}T09:00:00+05:30", "status": "no_show"},
        ],
    })
    monkeypatch.setattr(pm_router, "supabase", db)

    # Resolve via physiotherapists.id (pt-prof-2)
    future = await pm_router.get_available_slots(
        provider_id="pt-prof-2",
        target_date=target_str,
        mode="in_person",
        current_user={"sub": "pat-1", "role": "patient"},
    )
    assert len(future["slots"]) == 2  # deduplicated
    by_time = {s["time"]: s for s in future["slots"]}
    assert by_time["09:00"]["is_available"] is True
    assert by_time["09:30"]["is_available"] is False

    # Same-day home visit applies 60-min IST lead time
    if soon_start.date() == today_ist and later_start.date() == today_ist and later_start > soon_start:
        hv = await pm_router.get_available_slots(
            provider_id="pt-u2",
            target_date=today_ist.isoformat(),
            mode="home_visit",
            current_user={"sub": "pat-1", "role": "patient"},
        )
        assert all(s["time"] != soon_start.strftime("%H:%M") for s in hv["slots"])


# ── 5. IDOR / AuthZ / OTP / Fee / Telemed hardening ──────────────────────────

@pytest.mark.asyncio
async def test_booking_authz_transitions_otp_bypass_and_role_copy(monkeypatch):
    db = _MemDB({
        "users": [{"id": "pat-1", "full_name": "Asha", "email": "asha@example.com", "mobile": "9876543210", "date_of_birth": "1990-01-01"}],
        "bookings": [
            {"id": "bk-1", "patient_id": "pat-1", "provider_id": "pt-1", "provider_type": "physiotherapist", "service_type": "physiotherapy", "status": "confirmed"},
            {"id": "bk-cancelled", "patient_id": "pat-1", "provider_id": "pt-1", "provider_type": "physiotherapist", "service_type": "physiotherapy", "status": "cancelled"},
            {"id": "bk-disp", "patient_id": "pat-1", "provider_id": "pt-1", "provider_type": "physiotherapist", "service_type": "physiotherapy", "status": "provider_accepted"},
        ],
        "booking_history": [{"booking_id": "bk-1", "old_status": "pending", "new_status": "confirmed"}],
        "dispatch_requests": [{"id": "d-1", "booking_id": "bk-disp", "status": "arrived", "assigned_provider_id": "pt-1"}],
        "notifications": [],
    })
    monkeypatch.setattr(bk_router, "supabase", db)
    monkeypatch.setattr("app.services.notification_engine.supabase", db)

    stranger = {"sub": "stranger", "role": "patient"}
    other_org = {"sub": "org-other", "role": "organization"}
    other_staff = {"sub": "staff-other", "role": "staff"}
    owner_pt = {"sub": "pt-1", "role": "physiotherapist", "name": "Priya Nair"}

    # IDOR blocked on GET detail, GET history, PATCH status
    for user in (stranger, other_org, other_staff):
        with pytest.raises(HTTPException) as e:
            await bk_router.get_booking_details("bk-1", user)
        assert e.value.status_code == 403
        with pytest.raises(HTTPException) as e:
            await bk_router.get_booking_history("bk-1", user)
        assert e.value.status_code == 403
        with pytest.raises(HTTPException) as e:
            await bk_router.update_booking_status("bk-1", BookingStatus.COMPLETED, user)
        assert e.value.status_code == 403

    # Owner & patient can read details (uses real `mobile` column)
    detail = await bk_router.get_booking_details("bk-1", owner_pt)
    assert detail.data["patient_mobile"] == "9876543210"
    assert detail.data["patient_age"] is not None

    # Illegal transition rejected (cancelled -> completed)
    with pytest.raises(HTTPException) as e:
        await bk_router.update_booking_status("bk-cancelled", BookingStatus.COMPLETED, owner_pt)
    assert e.value.status_code == 409

    # OTP bypass blocked on PATCH /status and POST /home-visit-update when active dispatch exists
    with pytest.raises(HTTPException) as e:
        await bk_router.update_booking_status("bk-disp", BookingStatus.IN_PROGRESS, owner_pt)
    assert e.value.status_code == 409
    with pytest.raises(HTTPException) as e:
        await bk_router.update_home_visit_progress("bk-disp", bk_router.HomeVisitUpdateRequest(stage="arrived"), owner_pt)
    assert e.value.status_code == 409

    # Role-aware label (Physiotherapist, NOT "Doctor") when no dispatch row exists
    hv = await bk_router.update_home_visit_progress("bk-1", bk_router.HomeVisitUpdateRequest(stage="en_route", eta_minutes=10), owner_pt)
    assert hv.message.startswith("Physiotherapist En Route")
    assert "Dr." not in hv.message


@pytest.mark.asyncio
async def test_create_booking_infers_provider_type_and_rejects_client_underquote(monkeypatch):
    future_date = (datetime.now(IST) + timedelta(days=2)).date().isoformat()
    db = _MemDB({
        "users": [{"id": "pt-u9", "role": "physiotherapist", "full_name": "Real PT"}],
        "physiotherapists": [{"id": "pt-p9", "user_id": "pt-u9", "consultation_fee": 600.0, "home_visit_fee": 1000.0}],
        "bookings": [],
    })
    monkeypatch.setattr(bk_router, "supabase", db)

    with pytest.raises(HTTPException) as exc:
        await bk_router.create_booking(
            BookingCreate(
                service_type=ServiceType.PHYSIOTHERAPY,
                provider_id="pt-p9",
                provider_type="",  # omitted/empty on purpose!
                consultation_mode="online",
                slot_id=f"pt-p9|{future_date}|10:00",
                preferred_date=future_date,
                total_price=1.0,  # attempted client underquote
            ),
            current_user={"sub": "pat-9", "role": "patient"},
        )
    assert exc.value.status_code == 409
    assert "600.00" in exc.value.detail


@pytest.mark.asyncio
async def test_dispatch_otp_and_accept_hardening(monkeypatch):
    db = _MemDB({
        "dispatch_requests": [{"id": "d-1", "patient_id": "pat-1", "assigned_provider_id": "pt-1", "provider_type": "physiotherapist", "status": "provider_notified"}],
        "users": [
            {"id": "nurse-1", "role": "nurse", "email": "n@example.com", "is_active": True},
            {"id": "pt-fake", "role": "physiotherapist", "email": "physio.chaitanyakumarf11@callmedex.internal", "is_active": True},
            {"id": "pt-unv", "role": "physiotherapist", "email": "u@example.com", "is_active": True},
        ],
        "physiotherapists": [{"user_id": "pt-unv", "verification_status": "pending"}],
    })
    monkeypatch.setattr(disp_router, "supabase", db)
    monkeypatch.setattr("app.database.supabase", db)

    # Non-assigned provider cannot generate OTP
    with pytest.raises(HTTPException) as e:
        await disp_router.generate_dispatch_otp("d-1", {"sub": "pt-other", "role": "physiotherapist"})
    assert e.value.status_code == 403

    # patient-otp fails closed on missing row
    with pytest.raises(HTTPException) as e:
        await disp_router.get_patient_otp("missing-dispatch", {"sub": "pat-1", "role": "patient"})
    assert e.value.status_code == 404

    # patient-otp fails closed (503) on DB error instead of swallowing
    class _BrokenDB:
        def table(self, _name):
            raise RuntimeError("db offline")

    monkeypatch.setattr(disp_router, "supabase", _BrokenDB())
    with pytest.raises(HTTPException) as e:
        await disp_router.get_patient_otp("d-1", {"sub": "pat-1", "role": "patient"})
    assert e.value.status_code == 503

    # accept_task rejects role mismatch, test persona, and unverified provider
    monkeypatch.setattr("app.database.supabase", db)
    monkeypatch.setattr(disp_router, "supabase", db)
    with pytest.raises(HTTPException) as e:
        await disp_router.accept_task("d-1", {"sub": "nurse-1", "role": "nurse"})
    assert e.value.status_code == 403
    with pytest.raises(HTTPException) as e:
        await disp_router.accept_task("d-1", {"sub": "pt-fake", "role": "physiotherapist", "email": "physio.chaitanyakumarf11@callmedex.internal"})
    assert e.value.status_code == 403
    with pytest.raises(HTTPException) as e:
        await disp_router.accept_task("d-1", {"sub": "pt-unv", "role": "physiotherapist"})
    assert e.value.status_code == 403


@pytest.mark.asyncio
async def test_telemed_start_gates_mode_payment_and_meeting_token_normalization(monkeypatch):
    slot_start = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
    db = _MemDB({
        "users": [
            {"id": "pt-u1", "role": "physiotherapist", "email": "real.pt@example.com", "is_active": True},
            {"id": "pat-1", "role": "patient", "email": "pat@example.com"},
        ],
        "physiotherapists": [{"id": "pt-prof-1", "user_id": "pt-u1", "verification_status": "verified"}],
        "bookings": [
            {"id": "bk-walkin", "patient_id": "pat-1", "provider_id": "pt-u1", "service_type": "physiotherapy", "consultation_mode": "in_person", "status": "confirmed", "slot_start": slot_start},
            {"id": "bk-unpaid", "patient_id": "pat-1", "provider_id": "pt-u1", "service_type": "physiotherapy", "consultation_mode": "online", "status": "confirmed", "payment_status": "pending", "slot_start": slot_start},
        ],
        "consultations": [
            {"id": "c-1", "patient_id": "pat-1", "doctor_id": "doc-prof-99", "video_room_name": "cmx-c1", "video_room_url": "https://daily.co/cmx-c1"},
        ],
    })
    monkeypatch.setattr(tm_router, "supabase", db)
    monkeypatch.setattr("app.services.telemedicine.supabase", db)
    monkeypatch.setattr(tm_router, "_get_payment_controls", lambda: {
        "payments_enabled": True,
        "testing_bypass_enabled": False,
        "require_upfront_payment": {"therapy": True, "consultation": True},
    })
    monkeypatch.setattr(tm_router, "_is_testing_mode_enabled", lambda: False)

    # Reject non-online booking
    with pytest.raises(HTTPException) as e:
        await tm_router.start_consultation(
            tm_router.StartConsultationRequest(doctor_id="pt-u1", booking_id="bk-walkin", consent_given=True),
            {"sub": "pat-1", "role": "patient"},
        )
    assert e.value.status_code == 400

    # Reject unpaid booking when live upfront payment is required
    with pytest.raises(HTTPException) as e:
        await tm_router.start_consultation(
            tm_router.StartConsultationRequest(doctor_id="pt-u1", booking_id="bk-unpaid", consent_given=True),
            {"sub": "pat-1", "role": "patient"},
        )
    assert e.value.status_code == 402

    # meeting-token normalizes doctor_id profile UUID -> user UUID
    monkeypatch.setattr(
        tm_router.TelemedicineService,
        "_normalize_doctor_user_id",
        staticmethod(lambda raw: "doc-usr-99" if raw == "doc-prof-99" else raw),
    )
    monkeypatch.setattr(
        tm_router.TelemedicineService,
        "generate_daily_meeting_token",
        AsyncMock(return_value="tok-mod"),
    )
    tok = await tm_router.get_daily_meeting_token("c-1", {"sub": "doc-usr-99", "role": "doctor", "name": "Dr. Nine"})
    assert tok["is_doctor"] is True
    assert tok["meeting_token"] == "tok-mod"
