"""
Test suite for Processing Center Staff Auto-Provisioning, Area Editing,
PC Staff Management, and Lab Testing/Report Delivery.
"""
import uuid
from datetime import datetime, timezone
import pytest
from fastapi import HTTPException

from app.routers.processing_center_admin import (
    add_staff as admin_add_staff,
    reset_staff_password as admin_reset_staff_password,
    update_area as admin_update_area,
    delete_area as admin_delete_area,
    StaffIn,
    StaffPasswordResetIn,
    AreaIn,
    AreaUpdateIn,
)
from app.routers.pc_operations import (
    list_pc_staff,
    create_pc_staff,
    update_pc_staff,
    remove_pc_staff,
    reset_pc_staff_password,
    start_sample_processing,
    deliver_lab_report,
    get_sample_by_barcode,
    verify_sample,
    VerifyRequest,
    PCStaffCreateRequest,
    PCStaffUpdateRequest,
    PCStaffPasswordResetRequest,
    DeliverReportRequest,
)
from tests.test_sample_lifecycle import FakeSupabase


@pytest.fixture
def mock_db(monkeypatch):
    fake = FakeSupabase()
    import app.routers.processing_center_admin as pca_mod
    import app.routers.pc_operations as pco_mod
    monkeypatch.setattr(pca_mod, "supabase", fake)
    monkeypatch.setattr(pco_mod, "supabase", fake)
    return fake


@pytest.mark.asyncio
async def test_admin_add_staff_auto_provisions_unregistered_email(mock_db):
    """When CallMedex admin adds staff with an unregistered email, account is auto-created with role processing_center."""
    center_id = str(uuid.uuid4())
    mock_db.db["processing_centers"] = [{"id": center_id, "code": "VSPK-01", "name": "Vizag Lab"}]
    mock_db.db["users"] = []
    mock_db.db["processing_center_staff"] = []

    res = await admin_add_staff(
        center_id=center_id,
        payload=StaffIn(email="newadmin@vizaglab.com", pc_role="admin"),
        user={"role": "admin", "sub": "admin-1"},
    )

    assert res["ok"] is True
    assert res["auto_created"] is True
    assert res["email"] == "newadmin@vizaglab.com"
    assert res["pc_role"] == "admin"
    assert res["temporary_password"] == "CallMedex@2026"

    # User row was inserted with active status and processing_center role (NO MOU required)
    users = mock_db.db["users"]
    assert len(users) == 1
    assert users[0]["email"] == "newadmin@vizaglab.com"
    assert users[0]["role"] == "processing_center"
    assert users[0]["registration_status"] == "active"

    # Staff row was inserted
    staff = mock_db.db["processing_center_staff"]
    assert len(staff) == 1
    assert staff[0]["processing_center_id"] == center_id
    assert staff[0]["pc_role"] == "admin"
    assert staff[0]["is_active"] is True


@pytest.mark.asyncio
async def test_admin_add_staff_with_existing_user(mock_db):
    """When CallMedex admin adds an existing user by email, assigns role and records prior role."""
    center_id = str(uuid.uuid4())
    existing_user_id = str(uuid.uuid4())
    mock_db.db["users"] = [{
        "id": existing_user_id,
        "email": "doctor.chaitanya@callmedex.com",
        "full_name": "Dr. Chaitanya",
        "role": "doctor",
    }]
    mock_db.db["processing_center_staff"] = []

    res = await admin_add_staff(
        center_id=center_id,
        payload=StaffIn(email="doctor.chaitanya@callmedex.com", pc_role="admin"),
        user={"role": "admin", "sub": "admin-1"},
    )

    assert res["ok"] is True
    assert res["auto_created"] is False
    assert res["user_id"] == existing_user_id

    # Check staff row recorded prior_role
    staff = mock_db.db["processing_center_staff"]
    assert len(staff) == 1
    assert staff[0]["prior_role"] == "doctor"
    assert staff[0]["pc_role"] == "admin"

    # User role updated to processing_center
    assert mock_db.db["users"][0]["role"] == "processing_center"


@pytest.mark.asyncio
async def test_admin_update_and_delete_service_area(mock_db):
    """CallMedex admin can update radius_km, city, priority of service areas and delete them."""
    center_id = str(uuid.uuid4())
    area_id = str(uuid.uuid4())
    mock_db.db["processing_center_areas"] = [{
        "id": area_id,
        "processing_center_id": center_id,
        "city": "visakhapatnam",
        "pincode": "530001",
        "radius_km": 20.0,
        "priority": 100,
        "is_active": True,
    }]

    # Update radius from 20.0 to 50.0 km
    res_update = await admin_update_area(
        center_id=center_id,
        area_id=area_id,
        payload=AreaUpdateIn(radius_km=50.0, priority=50),
        user={"role": "admin"},
    )
    assert res_update["ok"] is True
    assert mock_db.db["processing_center_areas"][0]["radius_km"] == 50.0
    assert mock_db.db["processing_center_areas"][0]["priority"] == 50

    # Delete area
    res_delete = await admin_delete_area(
        center_id=center_id,
        area_id=area_id,
        user={"role": "admin"},
    )
    assert res_delete["ok"] is True
    assert len(mock_db.db["processing_center_areas"]) == 0


@pytest.mark.asyncio
async def test_pc_staff_management_by_pc_admin(mock_db):
    """Processing Center Admin can list, create, update, and remove staff from their centre."""
    center_id = str(uuid.uuid4())
    admin_user_id = str(uuid.uuid4())
    tech_user_id = str(uuid.uuid4())

    mock_db.db["users"] = [
        {"id": admin_user_id, "email": "admin@lab.com", "full_name": "PC Admin", "role": "processing_center"},
        {"id": tech_user_id, "email": "tech@lab.com", "full_name": "Lab Tech", "role": "processing_center"},
    ]
    mock_db.db["processing_center_staff"] = [
        {"id": str(uuid.uuid4()), "processing_center_id": center_id, "user_id": admin_user_id, "pc_role": "admin", "is_active": True},
        {"id": str(uuid.uuid4()), "processing_center_id": center_id, "user_id": tech_user_id, "pc_role": "technician", "is_active": True},
    ]

    # List staff
    list_res = await list_pc_staff(staff={"processing_center_id": center_id, "user_id": admin_user_id, "pc_role": "admin"})
    assert len(list_res["staff"]) == 2
    roles = {s["email"]: s["pc_role"] for s in list_res["staff"]}
    assert roles["admin@lab.com"] == "admin"
    assert roles["tech@lab.com"] == "technician"

    # Add a new technician by email (auto-created)
    create_res = await create_pc_staff(
        payload=PCStaffCreateRequest(email="newtech@lab.com", full_name="New Tech", pc_role="technician"),
        staff={"processing_center_id": center_id, "user_id": admin_user_id, "pc_role": "admin"},
    )
    assert create_res["ok"] is True
    assert create_res["auto_created"] is True
    assert len(mock_db.db["processing_center_staff"]) == 3

    # Update technician to admin
    update_res = await update_pc_staff(
        user_id=tech_user_id,
        payload=PCStaffUpdateRequest(pc_role="admin"),
        staff={"processing_center_id": center_id, "user_id": admin_user_id, "pc_role": "admin"},
    )
    assert update_res["ok"] is True

    # Remove technician
    del_res = await remove_pc_staff(
        user_id=tech_user_id,
        staff={"processing_center_id": center_id, "user_id": admin_user_id, "pc_role": "admin"},
    )
    assert del_res["ok"] is True
    tech_row = [s for s in mock_db.db["processing_center_staff"] if s["user_id"] == tech_user_id][0]
    assert tech_row["is_active"] is False


@pytest.mark.asyncio
async def test_pc_sample_processing_and_report_delivery(mock_db):
    """Processing center technician/admin can transition sample to processing and deliver lab report."""
    center_id = str(uuid.uuid4())
    sample_id = str(uuid.uuid4())
    staff_user_id = str(uuid.uuid4())
    patient_id = str(uuid.uuid4())

    mock_db.db["samples"] = [{
        "id": sample_id,
        "processing_center_id": center_id,
        "status": "verified",
        "barcode": "CMX-260927-123456",
        "patient_id": patient_id,
        "booking_id": str(uuid.uuid4()),
    }]
    mock_db.db["sample_events"] = []
    mock_db.db["report_jobs"] = [{
        "id": str(uuid.uuid4()),
        "sample_id": sample_id,
        "patient_id": patient_id,
        "processing_center_id": center_id,
        "status": "processing",
    }]

    staff_ctx = {"processing_center_id": center_id, "user_id": staff_user_id, "pc_role": "technician"}

    # 1. Start lab processing
    proc_res = await start_sample_processing(sample_id=sample_id, staff=staff_ctx)
    assert proc_res["success"] is True
    assert mock_db.db["samples"][0]["status"] == "processing"

    # Verify canonical event logged (matches task1 & task24 CHECK constraint)
    events = [e for e in mock_db.db["sample_events"] if e["sample_id"] == sample_id]
    assert any(e["event"] == "processing_started" for e in events)

    # 2. Deliver laboratory report
    deliv_res = await deliver_lab_report(
        sample_id=sample_id,
        body=DeliverReportRequest(
            report_url="https://storage.callmedex.internal/reports/lab_result_123456.pdf",
            notes="Complete Blood Count within normal limits.",
        ),
        staff=staff_ctx,
    )
    assert deliv_res["success"] is True
    assert deliv_res["status"] == "report_ready"

    # Sample updated with canonical report fields & event
    assert mock_db.db["samples"][0]["status"] == "report_ready"
    assert mock_db.db["samples"][0]["report_status"] == "ready"
    assert mock_db.db["samples"][0]["report_uploaded_at"]
    assert mock_db.db["samples"][0]["report_delivered_at"]
    assert mock_db.db["samples"][0]["report_url"] == "https://storage.callmedex.internal/reports/lab_result_123456.pdf"
    events = [e for e in mock_db.db["sample_events"] if e["sample_id"] == sample_id]
    assert any(e["event"] == "report_uploaded" for e in events)

    # Report job updated to delivered
    assert mock_db.db["report_jobs"][0]["status"] == "delivered"


@pytest.mark.asyncio
async def test_pc_staff_permanent_removal_and_sample_intake_autolink(mock_db):
    """Test hard purge of misassigned staff and auto-linking sample on barcode scan intake."""
    center_id = str(uuid.uuid4())
    admin_user_id = str(uuid.uuid4())
    phlebo_user_id = str(uuid.uuid4())

    mock_db.db["users"] = [
        {"id": admin_user_id, "email": "admin@lab.com", "full_name": "PC Admin", "role": "processing_center"},
        {"id": phlebo_user_id, "email": "phlebo@field.com", "full_name": "Field Phlebo", "role": "processing_center"},
    ]
    mock_db.db["phlebotomists"] = [
        {"id": str(uuid.uuid4()), "user_id": phlebo_user_id, "processing_center_id": center_id, "on_duty": True, "verification_status": "verified"}
    ]
    mock_db.db["processing_center_staff"] = [
        {"id": str(uuid.uuid4()), "processing_center_id": center_id, "user_id": admin_user_id, "pc_role": "admin", "is_active": True},
        {"id": str(uuid.uuid4()), "processing_center_id": center_id, "user_id": phlebo_user_id, "pc_role": "technician", "prior_role": "phlebotomist", "is_active": False},
    ]

    staff_ctx = {"processing_center_id": center_id, "user_id": admin_user_id, "pc_role": "admin"}

    # 1. Verify list_pc_staff identifies phlebo role and returns bound phlebotomists
    list_res = await list_pc_staff(staff=staff_ctx)
    staff_items = list_res["staff"]
    phlebo_item = [s for s in staff_items if s["user_id"] == phlebo_user_id][0]
    assert phlebo_item["is_phlebotomist"] is True
    assert phlebo_item["prior_role"] == "phlebotomist"
    assert len(list_res["phlebotomists"]) == 1
    assert list_res["phlebotomists"][0]["user_id"] == phlebo_user_id

    # 2. Hard purge misassigned staff member
    del_res = await remove_pc_staff(
        user_id=phlebo_user_id,
        permanent=True,
        staff=staff_ctx,
    )
    assert del_res["ok"] is True
    # Row completely deleted from processing_center_staff
    assert not any(s["user_id"] == phlebo_user_id for s in mock_db.db["processing_center_staff"])
    # User's role restored to prior_role (phlebotomist)
    assert mock_db.db["users"][1]["role"] == "phlebotomist"

    # 3. Sample Intake & Auto-linking test
    unassigned_sample_id = str(uuid.uuid4())
    test_barcode = "CMX-TUBE-999888"
    mock_db.db["samples"] = [{
        "id": unassigned_sample_id,
        "processing_center_id": None, # Unassigned initially
        "barcode": test_barcode,
        "status": "in_transit",
        "expected_tube_type_code": "LAV",
    }]
    mock_db.db["sample_events"] = []

    # Barcode lookup auto-links sample to center_id
    tech_ctx = {"processing_center_id": center_id, "user_id": admin_user_id, "pc_role": "technician"}
    scanned = await get_sample_by_barcode(barcode=test_barcode, staff=tech_ctx)
    assert scanned["id"] == unassigned_sample_id
    assert mock_db.db["samples"][0]["processing_center_id"] == center_id

    # 4. Verify sample in transit automatically marks intake receipt and verifies
    v_res = await verify_sample(
        sample_id=unassigned_sample_id,
        body=VerifyRequest(
            tube_received=True,
            barcode_match=True,
            tube_type_correct=True,
            label_present=True,
            quality_acceptable=True,
        ),
        staff=tech_ctx,
    )
    assert v_res["success"] is True
    assert v_res["status"] == "verified"
    assert mock_db.db["samples"][0]["status"] == "verified"


@pytest.mark.asyncio
async def test_admin_and_pc_admin_staff_password_reset(mock_db):
    """Both platform admin and PC admin can reset staff temporary passwords."""
    from app.utils.security import verify_password
    center_id = str(uuid.uuid4())
    admin_user_id = str(uuid.uuid4())
    tech_user_id = str(uuid.uuid4())

    mock_db.db["processing_centers"] = [{"id": center_id, "code": "VSPK-01", "name": "Vizag Lab"}]
    mock_db.db["users"] = [
        {"id": admin_user_id, "email": "pcadmin@vizaglab.com", "role": "processing_center", "token_version": 1, "password_hash": "oldhash"},
        {"id": tech_user_id, "email": "tech@vizaglab.com", "role": "processing_center", "token_version": 1, "password_hash": "oldhash"},
    ]
    mock_db.db["processing_center_staff"] = [
        {"id": str(uuid.uuid4()), "processing_center_id": center_id, "user_id": admin_user_id, "pc_role": "admin", "is_active": True},
        {"id": str(uuid.uuid4()), "processing_center_id": center_id, "user_id": tech_user_id, "pc_role": "technician", "is_active": True},
    ]

    # 1. Platform admin resets PC Admin's password to custom password
    res_admin = await admin_reset_staff_password(
        center_id=center_id,
        user_id=admin_user_id,
        payload=StaffPasswordResetIn(password="SecurePass@2026!"),
        user={"role": "admin", "sub": "platform-admin-id"},
    )
    assert res_admin["ok"] is True
    assert res_admin["temporary_password"] == "SecurePass@2026!"
    user_admin = [u for u in mock_db.db["users"] if u["id"] == admin_user_id][0]
    assert user_admin["token_version"] == 2
    assert verify_password("SecurePass@2026!", user_admin["password_hash"]) is True

    # 2. PC Admin resets Technician's password (defaults to CallMedex@2026)
    pc_admin_ctx = {"processing_center_id": center_id, "user_id": admin_user_id, "pc_role": "admin"}
    res_pc = await reset_pc_staff_password(
        user_id=tech_user_id,
        payload=None,
        staff=pc_admin_ctx,
    )
    assert res_pc["ok"] is True
    assert res_pc["temporary_password"] == "CallMedex@2026"
    user_tech = [u for u in mock_db.db["users"] if u["id"] == tech_user_id][0]
    assert user_tech["token_version"] == 2
    assert verify_password("CallMedex@2026", user_tech["password_hash"]) is True



@pytest.mark.asyncio
async def test_pc_uploads_report_file_straight_to_patient(mock_db, monkeypatch):
    """Kriya AI paused: the centre uploads the PDF and it lands on the patient's dashboard."""
    import io
    from starlette.datastructures import UploadFile
    from app.routers.pc_operations import upload_lab_report
    from app.services.storage import StorageService

    center_id, sample_id = str(uuid.uuid4()), str(uuid.uuid4())
    mock_db.db["samples"] = [{
        "id": sample_id, "status": "verified", "processing_center_id": center_id,
        "barcode": "CMX-1", "patient_id": "pat-1", "booking_id": None,
    }]
    mock_db.db["report_jobs"] = []
    stored = {}

    def fake_upload(owner, data, ext, bucket=None):
        stored["path"] = f"{owner}/r.{ext}"
        return stored["path"]

    monkeypatch.setattr(StorageService, "upload_document", staticmethod(fake_upload))
    monkeypatch.setattr(StorageService, "signed_url", staticmethod(lambda p, expires=3600, bucket=None: f"https://signed/{p}"))
    staff = {"processing_center_id": center_id, "user_id": "tech-1", "pc_role": "technician"}

    res = await upload_lab_report(
        sample_id, file=UploadFile(io.BytesIO(b"%PDF-1.4 x"), filename="cbc.pdf"), notes="", staff=staff,
    )
    assert res["status"] == "report_ready"
    assert mock_db.db["samples"][0]["report_url"] == stored["path"]  # private path, not a public URL
    assert res["report_url"].startswith("https://signed/")

    # wrong file type and someone else's sample are refused
    with pytest.raises(HTTPException) as e:
        await upload_lab_report(sample_id, file=UploadFile(io.BytesIO(b"x"), filename="a.exe"), notes="", staff=staff)
    assert e.value.status_code == 400
    with pytest.raises(HTTPException) as e:
        await upload_lab_report(
            sample_id, file=UploadFile(io.BytesIO(b"%PDF"), filename="a.pdf"), notes="",
            staff={**staff, "processing_center_id": "other"},
        )
    assert e.value.status_code == 403


@pytest.mark.asyncio
async def test_report_refused_for_rejected_sample(mock_db):
    center_id, sample_id = str(uuid.uuid4()), str(uuid.uuid4())
    mock_db.db["samples"] = [{"id": sample_id, "status": "rejected", "processing_center_id": center_id}]
    with pytest.raises(HTTPException) as e:
        await deliver_lab_report(
            sample_id=sample_id, body=DeliverReportRequest(report_url="https://x/r.pdf"),
            staff={"processing_center_id": center_id, "user_id": "t"},
        )
    assert e.value.status_code == 409


@pytest.mark.asyncio
async def test_pc_pause_releases_jobs_and_blocks_new_work(mock_db, monkeypatch):
    from app.routers.pc_operations import (
        set_phlebotomist_status, remove_phlebotomist_from_centre, PhleboStatusUpdate,
    )
    import app.services.roster as roster_mod
    monkeypatch.setattr(roster_mod, "supabase", mock_db)
    centre = str(uuid.uuid4())
    mock_db.db["phlebotomists"] = [{
        "user_id": "ph-1", "processing_center_id": centre, "on_duty": True,
        "verification_status": "verified", "base_lat": 17.7, "base_lng": 83.2, "phleb_type": "full_time",
    }]
    mock_db.db["provider_locations"] = []
    mock_db.db["dispatch_requests"] = [
        {"id": "d-future", "assigned_provider_id": "ph-1", "status": "provider_accepted", "scheduled_for": "2999-01-01"},
        {"id": "d-enroute", "assigned_provider_id": "ph-1", "status": "en_route", "scheduled_for": "2999-01-01"},
    ]
    admin = {"processing_center_id": centre, "user_id": "adm", "pc_role": "admin"}

    res = await set_phlebotomist_status("ph-1", PhleboStatusUpdate(status="paused"), admin)
    assert res["jobs_released"] == 1
    phlebo = mock_db.db["phlebotomists"][0]
    assert phlebo["pc_status"] == "paused" and phlebo["on_duty"] is False
    by_id = {d["id"]: d for d in mock_db.db["dispatch_requests"]}
    assert by_id["d-future"]["status"] == "needs_manual_assignment"
    assert by_id["d-enroute"]["assigned_provider_id"] == "ph-1"   # work under way stays
    assert roster_mod.held_phlebo_ids(["ph-1"]) == {"ph-1"}

    # another centre's admin cannot touch them
    with pytest.raises(HTTPException) as e:
        await set_phlebotomist_status("ph-1", PhleboStatusUpdate(status="active"),
                                      {**admin, "processing_center_id": "other"})
    assert e.value.status_code == 404

    await set_phlebotomist_status("ph-1", PhleboStatusUpdate(status="active"), admin)
    assert roster_mod.held_phlebo_ids(["ph-1"]) == set()

    await remove_phlebotomist_from_centre("ph-1", admin)
    assert mock_db.db["phlebotomists"][0]["processing_center_id"] is None
