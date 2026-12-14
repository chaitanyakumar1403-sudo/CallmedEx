"""
Comprehensive End-to-End Tests for:
  1. Pre-call & in-room patient concerns / intake & home vitals (before and after room creation)
  2. Patient prescription / lab report / symptom photo upload, magic-byte validation, signed URLs, access control, legacy fallback
  3. Doctor Rx dictation / free-text parser (multiple medicines, injections IV/IM/SC, lab tests, diagnosis)
  4. Doctor-authored consultation finalization (preserving all medicines/injections/labs without requiring GROQ_API_KEY)
  5. e-Prescription email dispatch (HTML escaping + injection form/route) + EHR persistence + patient/doctor dashboard listing & tenant isolation
"""
import io
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException, UploadFile


class MemoryTable:
    def __init__(self, rows, fail_on_insert=False):
        self.rows = rows
        self._filtered = list(rows)
        self._op = "select"
        self._payload = None
        self._fail_on_insert = fail_on_insert

    def select(self, *args, **kwargs):
        self._op = "select"
        return self

    def eq(self, col, val):
        self._filtered = [r for r in self._filtered if r.get(col) == val]
        return self

    def in_(self, col, vals):
        vs = set(vals)
        self._filtered = [r for r in self._filtered if r.get(col) in vs]
        return self

    def or_(self, *args, **kwargs):
        return self

    def order(self, col, desc=False):
        self._filtered = sorted(self._filtered, key=lambda r: str(r.get(col) or ""), reverse=desc)
        return self

    def limit(self, n):
        self._filtered = self._filtered[:n]
        return self

    def range(self, start, end):
        self._filtered = self._filtered[start:end + 1]
        return self

    def neq(self, col, val):
        self._filtered = [r for r in self._filtered if r.get(col) != val]
        return self

    def single(self):
        return self

    def maybe_single(self):
        return self

    def insert(self, payload):
        self._op = "insert"
        self._payload = dict(payload)
        return self

    def update(self, payload):
        self._op = "update"
        self._payload = dict(payload)
        return self

    def delete(self):
        self._op = "delete"
        return self

    def execute(self):
        if self._op == "insert":
            if self._fail_on_insert:
                raise Exception('relation "consultation_attachments" does not exist')
            self.rows.append(self._payload)
            return MagicMock(data=[self._payload])
        if self._op == "update":
            for r in self._filtered:
                r.update(self._payload)
            return MagicMock(data=list(self._filtered))
        if self._op == "delete":
            ids = {id(r) for r in self._filtered}
            self.rows[:] = [r for r in self.rows if id(r) not in ids]
            return MagicMock(data=list(self._filtered), count=len(self._filtered))
        return MagicMock(data=list(self._filtered), count=len(self._filtered))


class MemorySB:
    def __init__(self, missing_attachments_table=False):
        self.missing_attachments_table = missing_attachments_table
        self.tables = {
            "users": [
                {"id": "pat-1", "full_name": "Asha Patient", "email": "asha@test.com", "mobile": "+919999999991", "role": "patient", "gender": "female", "age": 31},
                {"id": "pat-2", "full_name": "Vikram Other", "email": "vikram@test.com", "mobile": "+919999999992", "role": "patient"},
                {"id": "doc-1", "full_name": "Kiran Rao", "email": "rao@test.com", "role": "doctor"},
            ],
            "doctors": [
                {"id": "doc-prof-1", "user_id": "doc-1", "specialization": "General Medicine", "qualification": "MBBS, MD", "medical_license_number": "APMC-99887"},
            ],
            "bookings": [
                {"id": "bk-1", "patient_id": "pat-1", "provider_id": "doc-1", "service_type": "video_consult", "consultation_mode": "online", "status": "confirmed", "notes": "Fever since 2 days"},
            ],
            "consultations": [],
            "consultation_attachments": [],
            "documents": [],
            "samples": [],
            "ai_report_analyses": [],
            "notifications": [],
        }

    def table(self, name):
        fail_att = self.missing_attachments_table and name == "consultation_attachments"
        return MemoryTable(self.tables.setdefault(name, []), fail_on_insert=fail_att)


@pytest.mark.asyncio
async def test_pre_intake_before_room_creation_and_access_control(monkeypatch):
    import app.routers.telemedicine as tm_router
    import app.services.telemedicine as tm_svc

    sb = MemorySB()
    monkeypatch.setattr(tm_router, "supabase", sb)
    monkeypatch.setattr(tm_svc, "supabase", sb)

    # Stranger blocked
    with pytest.raises(HTTPException) as exc:
        await tm_router.submit_pre_consultation_intake(
            tm_router.PreIntakeRequest(booking_id="bk-1", symptoms="Headache", duration="1 day"),
            current_user={"sub": "pat-2", "role": "patient"},
        )
    assert exc.value.status_code == 403

    # Patient submits concerns + vitals BEFORE consultation room exists
    res = await tm_router.submit_pre_consultation_intake(
        tm_router.PreIntakeRequest(
            booking_id="bk-1",
            symptoms="High fever and sore throat",
            duration="2 days",
            pain_score=7,
            active_medications="Paracetamol 500mg",
            allergies="Penicillin",
            vitals={"temp": "101.4°F", "spo2": "98%"},
        ),
        current_user={"sub": "pat-1", "role": "patient"},
    )
    assert res["success"] is True
    assert res["intake"]["allergies"] == "Penicillin"
    assert res["intake"]["vitals"]["temp"] == "101.4°F"

    # Doctor reads intake from /api/telemed/intake
    doc_view = await tm_router.get_consultation_intake(
        booking_id="bk-1",
        consultation_id=None,
        current_user={"sub": "doc-1", "role": "doctor"},
    )
    assert doc_view["intake"]["symptoms"] == "High fever and sore throat"
    assert doc_view["intake"]["pain_score"] == 7
    assert doc_view["ehr"] is not None


@pytest.mark.asyncio
async def test_attachment_upload_magic_bytes_signed_urls_and_fallback(monkeypatch):
    import app.routers.telemedicine as tm_router
    import app.services.telemedicine as tm_svc
    from app.services.storage import StorageService

    sb = MemorySB(missing_attachments_table=True)  # Tests documents fallback too!
    monkeypatch.setattr(tm_router, "supabase", sb)
    monkeypatch.setattr(tm_svc, "supabase", sb)
    monkeypatch.setattr(StorageService, "upload_document", staticmethod(lambda uid, b, ext, bucket=None: f"{uid}/test-file.{ext}"))
    monkeypatch.setattr(StorageService, "signed_url", staticmethod(lambda path, expires=3600, bucket=None: f"https://signed.example/{path}"))

    # 1. Reject spoofed bytes claiming image/jpeg
    bad_file = UploadFile(
        filename="fake.jpg",
        file=io.BytesIO(b"not-a-real-jpeg-file"),
        headers={"content-type": "image/jpeg"},
    )
    with pytest.raises(HTTPException) as bad_exc:
        await tm_router.upload_consultation_attachment(
            file=bad_file,
            booking_id="bk-1",
            consultation_id=None,
            category="prescription",
            title="Old Rx",
            notes="",
            current_user={"sub": "pat-1", "role": "patient"},
        )
    assert bad_exc.value.status_code == 400

    # 2. Valid JPEG magic bytes succeed and fallback stores in documents
    valid_jpeg = b"\xff\xd8\xff\xe0" + b"0" * 100
    good_file = UploadFile(
        filename="old_rx.jpg",
        file=io.BytesIO(valid_jpeg),
        headers={"content-type": "image/jpeg"},
    )
    up_res = await tm_router.upload_consultation_attachment(
        file=good_file,
        booking_id="bk-1",
        consultation_id=None,
        category="prescription",
        title="Old Apollo Rx",
        notes="Taken last month",
        current_user={"sub": "pat-1", "role": "patient"},
    )
    assert up_res["success"] is True
    att_id = up_res["attachment"]["id"]
    assert up_res["attachment"]["signed_url"].startswith("https://signed.example/pat-1/")

    # 3. Doctor sees uploaded file
    listed = await tm_router.list_consultation_attachments(
        booking_id="bk-1",
        consultation_id=None,
        current_user={"sub": "doc-1", "role": "doctor"},
    )
    assert len(listed["attachments"]) == 1
    assert listed["attachments"][0]["title"] == "Old Apollo Rx"

    # 4. Non-owner cannot delete attachment
    with pytest.raises(HTTPException) as del_exc:
        await tm_router.delete_consultation_attachment(att_id, current_user={"sub": "doc-1", "role": "doctor"})
    assert del_exc.value.status_code == 403

    # 5. Patient owner can delete attachment
    del_res = await tm_router.delete_consultation_attachment(att_id, current_user={"sub": "pat-1", "role": "patient"})
    assert del_res["success"] is True


@pytest.mark.asyncio
async def test_parse_rx_draft_handles_multiple_medicines_injections_and_labs(monkeypatch):
    import app.routers.telemedicine as tm_router
    import app.services.telemedicine as tm_svc

    monkeypatch.setattr(tm_svc.settings, "GROQ_API_KEY", "")

    # Patient cannot call parse-rx-draft
    with pytest.raises(HTTPException) as exc:
        await tm_router.parse_rx_draft(
            tm_router.ParseRxDraftRequest(text="Tab Paracetamol 650mg"),
            current_user={"sub": "pat-1", "role": "patient"},
        )
    assert exc.value.status_code == 403

    text = (
        "Diagnosis: Acute Bacterial Tonsillitis (J03.9)\n"
        "Inj. Ceftriaxone 1g IV BD for 5 days\n"
        "Tab. Paracetamol 650mg TID for 3 days after meals\n"
        "Cap. Pantoprazole 40mg OD for 5 days before breakfast\n"
        "Labs: CBC, CRP, Widal\n"
        "Follow up in 5 days"
    )
    res = await tm_router.parse_rx_draft(
        tm_router.ParseRxDraftRequest(text=text),
        current_user={"sub": "doc-1", "role": "doctor"},
    )
    assert res["success"] is True
    assert "Tonsillitis" in res["diagnosis"]
    assert len(res["medicines"]) == 3
    inj = res["medicines"][0]
    assert inj["form"] == "Injection"
    assert inj["route"] == "IV"
    assert "Ceftriaxone" in inj["generic_name"]
    assert "Complete Blood Count (CBC)" in res["lab_tests"]
    assert "C-Reactive Protein (CRP)" in res["lab_tests"]
    assert res["followup_in_days"] == 5


@pytest.mark.asyncio
async def test_finalize_and_send_rx_persists_and_isolates_patient_dashboard(monkeypatch):
    import app.routers.telemedicine as tm_router
    import app.services.telemedicine as tm_svc
    import app.services.email as email_mod
    import app.services.notification_engine as notif_mod

    sb = MemorySB()
    sb.tables["consultations"].append({
        "id": "consult-1",
        "patient_id": "pat-1",
        "doctor_id": "doc-1",
        "booking_id": "bk-1",
        "status": "in_progress",
    })
    monkeypatch.setattr(tm_router, "supabase", sb)
    monkeypatch.setattr(tm_svc, "supabase", sb)
    monkeypatch.setattr(notif_mod, "supabase", sb)
    monkeypatch.setattr(tm_svc.settings, "GROQ_API_KEY", "")  # No Groq needed when doctor authored Rx!

    sent_emails = []
    monkeypatch.setattr(
        email_mod.EmailService,
        "send_eprescription_email",
        staticmethod(lambda **kw: sent_emails.append(kw) or True),
    )

    fin_res = await tm_router.finalize_consultation(
        tm_router.FinalizeConsultationRequest(
            consultation_id="consult-1",
            raw_transcript="Fever and throat infection",
            diagnosis="Acute Pharyngitis (J02.9)",
            medicines=[
                {"generic_name": "Ceftriaxone 1g", "form": "Injection", "route": "IV", "dosage": "1 vial", "frequency": "BD", "duration": "3 days", "instructions": "Slow IV"},
                {"generic_name": "Paracetamol 650mg", "form": "Tablet", "route": "Oral", "dosage": "1 tab", "frequency": "TID", "duration": "3 days", "instructions": "After meals"},
            ],
            lab_tests=["Complete Blood Count (CBC)", "C-Reactive Protein (CRP)"],
            clinical_notes="Hydration and warm saline gargles",
            followup_in_days=5,
            send_email=True,
            patient_email="asha@test.com",
            patient_name="Asha Patient",
        ),
        current_user={"sub": "doc-1", "role": "doctor", "name": "Kiran Rao"},
    )
    assert fin_res["success"] is True
    assert fin_res["email_dispatched"] is True
    assert len(sent_emails) == 1
    assert sent_emails[0]["doctor_reg_number"] == "APMC-99887"
    assert len(sent_emails[0]["medicines"]) == 2
    assert sb.tables["bookings"][0]["status"] == "completed"

    # Patient 1 sees the e-prescription in dashboard
    pat1_rx = await tm_router.list_my_prescriptions(limit=20, current_user={"sub": "pat-1", "role": "patient"})
    assert pat1_rx["count"] == 1
    rx = pat1_rx["prescriptions"][0]
    assert rx["diagnosis"] == "Acute Pharyngitis (J02.9)"
    assert len(rx["medicines"]) == 2
    assert rx["medicines"][0]["form"] == "Injection"
    assert rx["medicines"][0]["route"] == "IV"
    assert "Complete Blood Count (CBC)" in rx["lab_tests"]

    # Patient 2 sees ZERO prescriptions (tenant isolation)
    pat2_rx = await tm_router.list_my_prescriptions(limit=20, current_user={"sub": "pat-2", "role": "patient"})
    assert pat2_rx["count"] == 0
    with pytest.raises(HTTPException) as iso_exc:
        await tm_router.get_single_prescription("consult-1", current_user={"sub": "pat-2", "role": "patient"})
    assert iso_exc.value.status_code == 404

    # Doctor also sees issued prescription in doctor dashboard
    doc_rx = await tm_router.list_my_prescriptions(limit=20, current_user={"sub": "doc-1", "role": "doctor"})
    assert doc_rx["count"] == 1


def test_email_template_escapes_html_and_renders_injection_route(monkeypatch):
    from app.services.email import EmailService

    captured = {}

    def fake_send(to_email, subject, html_content, text_content, attachments=None):
        captured["html"] = html_content
        captured["subject"] = subject
        return True

    monkeypatch.setattr(EmailService, "_send_real_email", staticmethod(fake_send))

    EmailService.send_eprescription_email(
        to_email="pat@example.com",
        patient_name="Asha <script>alert(1)</script>",
        doctor_name="Dr. Kiran Rao",
        doctor_qualification="MBBS, MD",
        doctor_reg_number="APMC-1122",
        diagnosis="Severe Pyrexia",
        medicines=[
            {"name": "Ceftriaxone 1g", "form": "Injection", "route": "IV", "dose": "1 vial", "freq": "BD", "days": "5 days", "notes": "Slow IV"},
        ],
        lab_tests=["Complete Blood Count (CBC)"],
        clinical_notes="Rest & fluids",
        consultation_id="abc12345",
        followup_in_days=5,
    )
    assert "<script>" not in captured["html"]
    assert "&lt;script&gt;" in captured["html"]
    assert "Injection · IV" in captured["html"]
    assert "Complete Blood Count (CBC)" in captured["html"]
    assert "5 day(s)" in captured["html"]


@pytest.mark.asyncio
async def test_parse_rx_draft_continuous_dictation_custom_labs_and_no_false_positives(monkeypatch):
    import app.routers.telemedicine as tm_router
    import app.services.telemedicine as tm_svc

    monkeypatch.setattr(tm_svc.settings, "GROQ_API_KEY", "")

    # Continuous speech without commas/newlines + custom labs + specific imaging + "effect" word
    text = (
        "Diagnosis Acute Viral Fever "
        "Take Tab Paracetamol 650mg twice a day for 3 days after meals "
        "Give Inj Ceftriaxone 1g IV stat "
        "Labs: CBC, Serum Ferritin, CT Brain "
        "Note: Monitor for side effect of drug"
    )
    res = await tm_router.parse_rx_draft(
        tm_router.ParseRxDraftRequest(text=text),
        current_user={"sub": "doc-1", "role": "doctor"},
    )
    assert res["diagnosis"] == "Acute Viral Fever"
    assert len(res["medicines"]) == 2
    assert res["medicines"][0]["generic_name"] == "Paracetamol 650mg"
    assert res["medicines"][0]["frequency"] == "BD (Twice daily)"
    assert res["medicines"][1]["form"] == "Injection"
    assert res["medicines"][1]["route"] == "IV"
    assert res["medicines"][1]["generic_name"] == "Ceftriaxone 1g"
    assert "Complete Blood Count (CBC)" in res["lab_tests"]
    assert "Serum Ferritin" in res["lab_tests"]
    assert "CT Brain" in res["lab_tests"]
    assert "CT Scan" not in res["lab_tests"]


@pytest.mark.asyncio
async def test_attachment_octet_stream_canonical_mime_and_patient_context_isolation(monkeypatch):
    import app.routers.telemedicine as tm_router
    import app.services.telemedicine as tm_svc
    from app.services.storage import StorageService

    sb = MemorySB()
    monkeypatch.setattr(tm_router, "supabase", sb)
    monkeypatch.setattr(tm_svc, "supabase", sb)
    monkeypatch.setattr(StorageService, "upload_document", staticmethod(lambda uid, b, ext, bucket=None, content_type=None: f"{uid}/cam.{ext}"))
    monkeypatch.setattr(StorageService, "signed_url", staticmethod(lambda path, expires=3600, bucket=None: f"https://signed.example/{path}"))

    # Mobile camera capture sometimes sends application/octet-stream for a .jpg file
    valid_jpeg = b"\xff\xd8\xff\xe0" + b"0" * 64
    cam_file = UploadFile(
        filename="photo.jpg",
        file=io.BytesIO(valid_jpeg),
        headers={"content-type": "application/octet-stream"},
    )
    up = await tm_router.upload_consultation_attachment(
        file=cam_file,
        booking_id="bk-1",
        consultation_id=None,
        category="symptom_photo",
        title="Throat photo",
        notes="",
        current_user={"sub": "pat-1", "role": "patient"},
    )
    assert up["attachment"]["mime_type"] == "image/jpeg"

    # Unlinked doctor cannot read patient context
    with pytest.raises(HTTPException) as ctx_exc:
        await tm_router.get_patient_consult_context("pat-1", current_user={"sub": "doc-stranger", "role": "doctor"})
    assert ctx_exc.value.status_code == 403

    # Linked doctor gets demographics + attachments + ehr
    ctx = await tm_router.get_patient_consult_context("pat-1", current_user={"sub": "doc-1", "role": "doctor"})
    assert ctx["patient"]["email"] == "asha@test.com"
    assert len(ctx["attachments"]) == 1


@pytest.mark.asyncio
async def test_send_rx_email_unconfirmed_delivery_does_not_stamp_rx_sent_at(monkeypatch):
    import app.routers.telemedicine as tm_router
    import app.services.telemedicine as tm_svc
    import app.services.email as email_mod
    import app.services.notification_engine as notif_mod

    sb = MemorySB()
    sb.tables["consultations"].append({
        "id": "consult-2",
        "patient_id": "pat-1",
        "doctor_id": "doc-1",
        "booking_id": "bk-1",
        "status": "completed",
    })
    monkeypatch.setattr(tm_router, "supabase", sb)
    monkeypatch.setattr(tm_svc, "supabase", sb)
    monkeypatch.setattr(notif_mod, "supabase", sb)
    monkeypatch.setattr(email_mod.EmailService, "send_eprescription_email", staticmethod(lambda **kw: False))

    res = await tm_router.send_rx_email(
        tm_router.SendRxEmailRequest(
            patient_email="asha@test.com",
            patient_name="Asha Patient",
            diagnosis="URI",
            medicines=[{"generic_name": "Paracetamol 500mg", "form": "Tablet", "route": "Oral", "dosage": "1 tab", "frequency": "OD", "duration": "3 days"}],
            consultation_id="bk-1",
        ),
        current_user={"sub": "doc-1", "role": "doctor", "name": "Kiran Rao"},
    )
    assert res["success"] is True
    assert res["email_sent"] is False
    assert "could not be confirmed" in res["message"]
    assert sb.tables["consultations"][0].get("rx_sent_at") is None
    assert len(sb.tables["documents"]) == 1

