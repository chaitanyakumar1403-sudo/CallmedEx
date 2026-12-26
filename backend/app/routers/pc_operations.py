"""
Processing Centre operations — Spec 2 write paths.

The read-only centre endpoints (GET /api/pc/me, GET /api/pc/home-services) live
in processing_center_admin.py and home_services.py. This module adds the WRITE
paths that Spec 2's dashboard consumes:

    Queue tiles   →  GET  /api/pc/queue
    Sample list   →  GET  /api/pc/samples
    Receive       →  POST /api/pc/samples/{id}/receive
    5-point verify→  POST /api/pc/samples/{id}/verify
    Reject        →  POST /api/pc/samples/{id}/reject
    Batch CRUD    →  POST /api/pc/batches  (+ add-sample, seal, send)
    Roster summary→  GET  /api/pc/roster-summary

Every endpoint is scoped through get_current_pc_staff — the centre id comes
from the JWT, never from the request URL or body.
"""
import logging
import re
import uuid
from datetime import datetime, date, timedelta, timezone
from typing import Dict, List, Optional
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field

from app.config import settings
from app.database import supabase
from app.middleware.pc_auth import get_current_pc_staff, require_pc_admin
from app.models.schemas import ConnectorType
from app.services.processing_center import create_canonical_report_job_for_sample
from app.services.report_submission import submit_report_job_to_mediassist
from app.services.samples import validate_sample_transition
from app.services.storage import StorageService
from app.utils.db_helpers import _rows

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/pc", tags=["Processing Center Operations"])

REJECTION_CODES = {
    "wrong_tube", "barcode_missing", "label_missing", "broken_tube",
    "leaking_tube", "hemolyzed", "insufficient_sample", "other",
}


def _first(result) -> dict:
    rows = _rows(result)
    return rows[0] if rows else {}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _log_event(
    sample_id: str, event: str, actor_id: str,
    processing_center_id: str, notes: str = "",
) -> None:
    """Append to the immutable custody log. Raises on failure to guarantee custody integrity."""
    if not supabase:
        return
    supabase.table("sample_events").insert({
        "id": str(uuid.uuid4()),
        "sample_id": sample_id,
        "event": event,
        "actor_id": actor_id,
        "actor_role": "processing_center",
        "processing_center_id": processing_center_id,
        "location_label": "processing centre intake desk",
        "notes": notes,
        "created_at": _now_iso(),
    }).execute()


# ─── Queue tiles ──────────────────────────────────────────────────────────

@router.get("/queue")
async def queue_summary(staff: dict = Depends(get_current_pc_staff)):
    """Capacity & queue tiles for the dashboard.

    Returns today's and tomorrow's expected booking volumes with tube counts
    by type, so the centre knows what is coming before the courier arrives.
    """
    centre_id = staff["processing_center_id"]
    today = date.today().isoformat()
    tomorrow = (date.today() + timedelta(days=1)).isoformat()

    # All samples for this centre
    all_samples = _rows(
        supabase.table("samples")
        .select("id, status, expected_tube_type_code, booking_id, created_at")
        .eq("processing_center_id", centre_id)
        .execute()
    )

    # Centre info for capacity
    centre_row = _first(
        supabase.table("processing_centers")
        .select("daily_capacity, code, name")
        .eq("id", centre_id)
        .limit(1)
        .execute()
    )

    # Tube type reference for display names
    tube_types = _rows(
        supabase.table("tube_types")
        .select("code, name, cap_colour")
        .eq("is_active", True)
        .execute()
    )
    tube_map = {t["code"]: t for t in tube_types}

    # All report_jobs for this centre
    all_jobs = _rows(
        supabase.table("report_jobs")
        .select("id, status, created_at")
        .eq("processing_center_id", centre_id)
        .execute()
    ) if supabase else []

    # 10 Laboratory Workflow Widgets (100% DB-driven)
    # `collected` was missing here, so a tube the collector had already
    # barcoded at the patient's door counted in no tile at all — the centre
    # could not see that a run existed until someone scanned it at intake.
    pending_receipt = len([
        s for s in all_samples
        if s.get("status") in
        ("pending_collection", "collected", "in_transit", "handover_requested")
    ])
    # Split out so the dashboard can distinguish "not collected yet" from
    # "collected and on its way to us".
    in_hand_of_collector = len([s for s in all_samples if s.get("status") == "collected"])
    in_transit_to_centre = len([
        s for s in all_samples if s.get("status") in ("in_transit", "handover_requested")
    ])
    received_cnt = len([s for s in all_samples if s.get("status") == "received"])
    verification_queue = received_cnt
    verified_cnt = len([s for s in all_samples if s.get("status") in ("verified", "batched", "sent_to_lab")])

    submitted_to_mediassist = len([j for j in all_jobs if j.get("status") in ("submitted", "accepted")])
    awaiting_report = len([j for j in all_jobs if j.get("status") in ("queued", "submitted", "accepted", "processing")])
    report_processing = len([j for j in all_jobs if j.get("status") == "processing"])
    delivered_cnt = len([j for j in all_jobs if j.get("status") == "delivered"])
    corrected_reports = len([j for j in all_jobs if j.get("status") == "corrected"])
    failed_jobs = len([j for j in all_jobs if j.get("status") in ("failed", "dead_letter", "expired")])

    # Pending collection (backward compatibility)
    pending = [s for s in all_samples if s.get("status") == "pending_collection"]
    # Samples awaiting verification
    received = [s for s in all_samples if s.get("status") == "received"]
    # Already verified
    verified = [s for s in all_samples if s.get("status") == "verified"]
    # Rejected
    rejected = [s for s in all_samples if s.get("status") == "rejected"]

    # Tube breakdown for pending samples
    tube_counts: Dict[str, int] = {}
    for s in pending:
        code = s.get("expected_tube_type_code") or "unknown"
        tube_counts[code] = tube_counts.get(code, 0) + 1

    tube_breakdown = []
    for code, count in sorted(tube_counts.items(), key=lambda x: -x[1]):
        info = tube_map.get(code, {})
        tube_breakdown.append({
            "tube_type_code": code,
            "name": info.get("name", code),
            "cap_colour": info.get("cap_colour", ""),
            "count": count,
        })

    return {
        "centre_code": centre_row.get("code", ""),
        "centre_name": centre_row.get("name", ""),
        "daily_capacity": centre_row.get("daily_capacity", 0),
        # Legacy/Backward compatibility fields
        "pending_collection": len(pending),
        "awaiting_verification": len(received),
        "verified_today": len(verified),
        "rejected_today": len(rejected),
        "total_samples": len(all_samples),
        # 10 Canonical Laboratory Workflow Widgets
        "pending_receipt": pending_receipt,
        "collected_awaiting_submission": in_hand_of_collector,
        "in_transit_to_centre": in_transit_to_centre,
        "received": received_cnt,
        "verification_queue": verification_queue,
        "verified": verified_cnt,
        "submitted_to_mediassist": submitted_to_mediassist,
        "awaiting_report": awaiting_report,
        "report_processing": report_processing,
        "delivered": delivered_cnt,
        "corrected_reports": corrected_reports,
        "failed_jobs": failed_jobs,
        "tube_breakdown": tube_breakdown,
    }


# ─── Sample list ──────────────────────────────────────────────────────────

@router.get("/samples")
async def list_samples(
    status: Optional[str] = Query(default=None),
    staff: dict = Depends(get_current_pc_staff),
):
    """All samples for this centre, filterable by status."""
    centre_id = staff["processing_center_id"]
    query = (
        supabase.table("samples")
        .select("*")
        .eq("processing_center_id", centre_id)
        .order("created_at", desc=True)
    )
    if status:
        statuses = [s.strip() for s in status.split(",")]
        query = query.in_("status", statuses)

    samples = _rows(query.limit(500).execute())

    # Enrich with booking subject names
    subject_ids = list({s.get("booking_subject_id") for s in samples
                        if s.get("booking_subject_id")})
    subject_map: Dict[str, dict] = {}
    if subject_ids:
        subjects = _rows(
            supabase.table("booking_subjects")
            .select("id, family_member_id")
            .in_("id", subject_ids)
            .execute()
        )
        fm_ids = list({s["family_member_id"] for s in subjects
                       if s.get("family_member_id")})
        fm_map: Dict[str, str] = {}
        if fm_ids:
            members = _rows(
                supabase.table("family_members")
                .select("id, full_name, relationship")
                .in_("id", fm_ids)
                .execute()
            )
            fm_map = {m["id"]: m for m in members}
        for s in subjects:
            fm = fm_map.get(s.get("family_member_id", ""), {})
            subject_map[s["id"]] = {
                "subject_name": fm.get("full_name", ""),
                "relationship": fm.get("relationship", ""),
            }

    # Enrich with patient account names (safe display name for lab identity check)
    patient_ids = list({s.get("patient_id") for s in samples if s.get("patient_id")})
    patient_map: Dict[str, str] = {}
    if patient_ids:
        try:
            users = _rows(
                supabase.table("users")
                .select("id, full_name")
                .in_("id", patient_ids)
                .execute()
            )
            patient_map = {u["id"]: (u.get("full_name") or "").strip() for u in users}
        except Exception as exc:
            logger.warning(f"Could not enrich PC samples with patient names: {exc}")

    # Enrich with test names (sample_tests -> booking_tests -> home_services)
    sample_tests_map: Dict[str, List[str]] = {}
    sample_ids = [s["id"] for s in samples if s.get("id")]
    if sample_ids:
        try:
            st_rows = _rows(
                supabase.table("sample_tests")
                .select("sample_id, booking_test_id")
                .in_("sample_id", sample_ids)
                .execute()
            )
            bt_ids = list({st["booking_test_id"] for st in st_rows if st.get("booking_test_id")})
            bt_map: Dict[str, dict] = {}
            if bt_ids:
                bt_rows = _rows(
                    supabase.table("booking_tests")
                    .select("id, home_service_id")
                    .in_("id", bt_ids)
                    .execute()
                )
                hs_ids = list({bt["home_service_id"] for bt in bt_rows if bt.get("home_service_id")})
                hs_map: Dict[str, dict] = {}
                if hs_ids:
                    hs_rows = _rows(
                        supabase.table("home_services")
                        .select("id, name, code")
                        .in_("id", hs_ids)
                        .execute()
                    )
                    hs_map = {h["id"]: h for h in hs_rows}
                bt_map = {bt["id"]: hs_map.get(bt.get("home_service_id", ""), {}) for bt in bt_rows}
            for st in st_rows:
                svc = bt_map.get(st.get("booking_test_id", ""), {})
                label = svc.get("name") or svc.get("code", "")
                if label:
                    sample_tests_map.setdefault(st["sample_id"], []).append(label)
        except Exception as exc:
            logger.warning(f"Could not enrich PC samples with test names: {exc}")

    # Enrich with tube type info
    tube_types = _rows(
        supabase.table("tube_types")
        .select("code, name, cap_colour")
        .eq("is_active", True)
        .execute()
    )
    tube_map = {t["code"]: t for t in tube_types}

    for s in samples:
        sub = subject_map.get(s.get("booking_subject_id", ""), {})
        s["patient_name"] = patient_map.get(s.get("patient_id", ""), "")
        s["subject_name"] = sub.get("subject_name", "")
        s["subject_relationship"] = sub.get("relationship", "")
        s["test_names"] = sample_tests_map.get(s.get("id", ""), [])
        expected = s.get("expected_tube_type_code") or s.get("tube_type_code") or ""
        s["tube_type_code"] = s.get("tube_type_code") or expected
        tube_info = tube_map.get(expected, {})
        s["expected_tube_name"] = tube_info.get("name", expected)
        s["expected_cap_colour"] = tube_info.get("cap_colour", "")
        if s.get("report_url"):
            s["report_url"] = StorageService.report_link(s["report_url"])

    return {"samples": samples, "count": len(samples)}


# ─── By-barcode lookup ─────────────────────────────────────────────────────

@router.get("/samples/by-barcode/{barcode}")
async def get_sample_by_barcode(
    barcode: str,
    staff: dict = Depends(get_current_pc_staff),
):
    """Resolve a scanned barcode to a sample at this centre.

    Returns the sample ONLY if it belongs to the caller's processing centre.
    404 otherwise — no cross-centre leakage.
    Includes patient name via users join.
    """
    centre_id = staff["processing_center_id"]

    rows = _rows(
        supabase.table("samples")
        .select("*")
        .eq("barcode", barcode.strip().upper())
        .eq("processing_center_id", centre_id)
        .limit(1)
        .execute()
    )
    if not rows:
        # Check if sample exists globally and is unassigned or routing to this centre
        global_rows = _rows(
            supabase.table("samples")
            .select("*")
            .eq("barcode", barcode.strip().upper())
            .limit(1)
            .execute()
        )
        if not global_rows:
            raise HTTPException(404, "Sample not found at this centre.")
        candidate = global_rows[0]
        cand_center = candidate.get("processing_center_id")
        if cand_center and cand_center != centre_id:
            raise HTTPException(403, "This sample belongs to another processing centre.")
        # Auto-link to this processing centre on intake scan
        supabase.table("samples").update({
            "processing_center_id": centre_id,
            "updated_at": _now_iso(),
        }).eq("id", candidate["id"]).execute()
        candidate["processing_center_id"] = centre_id
        rows = [candidate]

    sample = rows[0]

    # Enrich with patient name
    patient_name = ""
    patient_id = sample.get("patient_id")
    if patient_id:
        user = _first(
            supabase.table("users")
            .select("full_name")
            .eq("id", patient_id)
            .limit(1)
            .execute()
        )
        patient_name = user.get("full_name", "")

    # Enrich with tube type info
    tube_types = _rows(
        supabase.table("tube_types")
        .select("code, name, cap_colour")
        .eq("is_active", True)
        .execute()
    )
    tube_map = {t["code"]: t for t in tube_types}
    expected = sample.get("expected_tube_type_code", "")
    tube_info = tube_map.get(expected, {})

    # Enrich with subject name
    subject_name = ""
    subject_id = sample.get("booking_subject_id")
    if subject_id:
        subjects = _rows(
            supabase.table("booking_subjects")
            .select("id, family_member_id")
            .eq("id", subject_id)
            .limit(1)
            .execute()
        )
        if subjects:
            fm_id = subjects[0].get("family_member_id")
            if fm_id:
                member = _first(
                    supabase.table("family_members")
                    .select("full_name, relationship")
                    .eq("id", fm_id)
                    .limit(1)
                    .execute()
                )
                subject_name = member.get("full_name", "")

    return {
        "id": sample["id"],
        "barcode": sample.get("barcode", ""),
        "status": sample.get("status", ""),
        "test_names": sample.get("test_names", []),
        "tube_type_code": sample.get("tube_type_code", ""),
        "expected_tube_type_code": expected,
        "expected_tube_name": tube_info.get("name", expected),
        "expected_cap_colour": tube_info.get("cap_colour", ""),
        "patient_name": patient_name,
        "subject_name": subject_name,
        "booking_id": sample.get("booking_id", ""),
        "processing_center_id": sample.get("processing_center_id", ""),
        "report_url": sample.get("report_url"),
    }


# ─── Processing Center Receipt Acknowledgment ─────────────────────────────

class VerifyIncomingBarcodeRequest(BaseModel):
    barcode: str


@router.post("/verify-incoming-barcode")
async def verify_incoming_barcode(
    body: VerifyIncomingBarcodeRequest,
    staff: dict = Depends(get_current_pc_staff),
):
    """
    Processing Center receipt verification step when an incoming tube barcode is scanned.
    Lookups sample, verifies it belongs to staff's processing center, retrieves context
    (Booking, Patient, Tube, Tests, Collection Status), and returns context WITHOUT mutating status.
    """
    centre_id = staff["processing_center_id"]
    raw_barcode = (body.barcode or "").strip().upper()
    if not raw_barcode:
        raise HTTPException(400, "Barcode is required.")

    rows = _rows(
        supabase.table("samples")
        .select("*")
        .eq("barcode", raw_barcode)
        .limit(1)
        .execute()
    )
    if not rows:
        return {
            "valid": False,
            "case": "BARCODE_NOT_FOUND",
            "message": f"Barcode {raw_barcode} not found at this processing center.",
            "barcode": raw_barcode,
        }

    sample = rows[0]

    # Verify processing center assignment
    if sample.get("processing_center_id") != centre_id:
        return {
            "valid": False,
            "case": "DIFFERENT_CENTER",
            "message": f"Barcode {raw_barcode} belongs to a different processing center.",
            "barcode": raw_barcode,
            "sample_id": sample["id"],
        }

    # Check status
    if sample.get("status") in ("received", "verified", "processing", "report_ready", "completed"):
        return {
            "valid": False,
            "case": "ALREADY_RECEIVED",
            "message": f"Sample with barcode {raw_barcode} is already received/processing.",
            "barcode": raw_barcode,
            "sample_id": sample["id"],
            "status": sample.get("status"),
            "received_at": sample.get("received_at"),
        }

    if sample.get("status") not in ("collected", "in_transit", "handover_requested"):
        return {
            "valid": False,
            "case": "INVALID_STATUS",
            "message": f"Sample status is '{sample.get('status')}'. Must be collected/in_transit before receipt.",
            "barcode": raw_barcode,
            "sample_id": sample["id"],
            "status": sample.get("status"),
        }

    # Retrieve patient & booking context
    patient_name = "Patient"
    if sample.get("patient_id"):
        u = _first(supabase.table("users").select("full_name").eq("id", sample["patient_id"]).limit(1).execute())
        patient_name = u.get("full_name", "Patient")

    expected = sample.get("expected_tube_type_code", "")
    tube_info = {}
    if expected:
        t = _first(supabase.table("tube_types").select("name, cap_colour").eq("code", expected).limit(1).execute())
        tube_info = t

    return {
        "valid": True,
        "case": "VALID_INCOMING",
        "message": "Barcode Scanned Successfully at Intake Desk",
        "barcode": raw_barcode,
        "sample_id": sample["id"],
        "booking_id": sample.get("booking_id"),
        "patient_id": sample.get("patient_id"),
        "patient_name": patient_name,
        "expected_tube_code": expected,
        "expected_tube_name": tube_info.get("name", expected),
        "expected_cap_colour": tube_info.get("cap_colour", ""),
        "status": sample.get("status"),
        "collected_at": sample.get("collected_at"),
        "allowed_actions": ["confirm_receipt", "scan_again"],
    }


class ConfirmSampleReceiptRequest(BaseModel):
    sample_id: str
    barcode: str
    rescan_barcode: Optional[str] = None
    notes: Optional[str] = None


@router.post("/confirm-sample-receipt")
@router.post("/confirm-pc-receipt")
async def confirm_sample_receipt(
    body: ConfirmSampleReceiptRequest,
    staff: dict = Depends(get_current_pc_staff),
):
    """
    Explicit confirmation of receipt by processing center staff.
    Updates sample status to 'received', sets received_at/received_by,
    and appends an immutable event to sample_events custody log.
    """
    centre_id = staff["processing_center_id"]
    raw_barcode = (body.barcode or "").strip().upper()

    if body.rescan_barcode:
        rescan_clean = body.rescan_barcode.strip().upper()
        if rescan_clean != raw_barcode:
            raise HTTPException(400, "Rescanned barcode does not match verified barcode.")

    rows = _rows(
        supabase.table("samples")
        .select("id, status, processing_center_id, barcode")
        .eq("id", body.sample_id)
        .limit(1)
        .execute()
    )
    if not rows:
        raise HTTPException(404, "Sample not found.")
    sample = rows[0]

    if sample.get("processing_center_id") != centre_id:
        raise HTTPException(403, "This sample does not belong to your centre.")

    if sample.get("status") in ("received", "verified", "processing", "completed"):
        # Idempotent response
        return {
            "success": True,
            "message": "Sample receipt confirmed.",
            "sample_id": sample["id"],
            "barcode": raw_barcode,
            "status": sample.get("status"),
        }

    try:
        validate_sample_transition(sample.get("status"), "received")
    except ValueError as e:
        raise HTTPException(409, detail=str(e))

    now_ts = _now_iso()
    supabase.table("samples").update({
        "status": "received",
        "received_at": now_ts,
        "received_by": staff["user_id"],
    }).eq("id", body.sample_id).execute()

    _log_event(
        body.sample_id,
        "received",
        staff["user_id"],
        centre_id,
        body.notes or f"Sample receipt confirmed with barcode {raw_barcode}",
    )

    return {
        "success": True,
        "message": "Sample receipt confirmed at processing centre.",
        "sample_id": body.sample_id,
        "barcode": raw_barcode,
        "status": "received",
        "received_at": now_ts,
    }


# ─── Receive ──────────────────────────────────────────────────────────────

class ReceiveRequest(BaseModel):
    barcode: Optional[str] = None


@router.post("/samples/{sample_id}/receive")
async def receive_sample(
    sample_id: str,
    body: Optional[ReceiveRequest] = None,
    staff: dict = Depends(get_current_pc_staff),
):
    """Mark a sample as received at the centre."""
    centre_id = staff["processing_center_id"]
    rows = _rows(
        supabase.table("samples")
        .select("id, status, processing_center_id, barcode")
        .eq("id", sample_id)
        .limit(1)
        .execute()
    )
    if not rows:
        raise HTTPException(404, "Sample not found.")
    sample = rows[0]

    if sample.get("processing_center_id") != centre_id:
        raise HTTPException(403, "This sample does not belong to your centre.")
    try:
        validate_sample_transition(sample.get("status"), "received")
    except ValueError as e:
        raise HTTPException(409, detail=str(e))

    supabase.table("samples").update({
        "status": "received",
        "received_at": _now_iso(),
        "received_by": staff["user_id"],
    }).eq("id", sample_id).execute()

    _log_event(sample_id, "received", staff["user_id"], centre_id,
               "Sample received at processing centre")
    return {"success": True, "message": "Sample received."}



# ─── 5-point verification ─────────────────────────────────────────────────

class VerifyRequest(BaseModel):
    tube_received: bool = True
    barcode_match: bool = True
    tube_type_correct: bool = True
    label_present: bool = True
    quality_acceptable: bool = True


@router.post("/samples/{sample_id}/verify")
async def verify_sample(
    sample_id: str,
    body: VerifyRequest,
    staff: dict = Depends(get_current_pc_staff),
):
    """5-point quality check. All five must pass for verification."""
    centre_id = staff["processing_center_id"]

    rows = _rows(
        supabase.table("samples")
        .select("id, status, processing_center_id, phlebotomist_user_id, booking_id, barcode")
        .eq("id", sample_id)
        .limit(1)
        .execute()
    )
    if not rows:
        raise HTTPException(404, "Sample not found.")
    sample = rows[0]

    if sample.get("processing_center_id") != centre_id:
        raise HTTPException(403, "This sample does not belong to your centre.")

    now = _now_iso()
    if sample.get("status") in ("collected", "in_transit", "handover_requested"):
        # Auto-record intake receipt from phlebotomist courier delivery
        supabase.table("samples").update({
            "status": "received",
            "received_at": now,
            "received_by": staff["user_id"],
        }).eq("id", sample_id).execute()
        _log_event(sample_id, "received", staff["user_id"], centre_id,
                   "Specimen physically received at processing centre intake desk from phlebotomist collection")
        sample["status"] = "received"

    try:
        validate_sample_transition(sample.get("status"), "verified")
    except ValueError as e:
        raise HTTPException(409, detail=str(e))


    checks = body.model_dump()
    all_pass = all(checks.values())

    if not all_pass:
        failed = [k for k, v in checks.items() if not v]
        raise HTTPException(
            400,
            f"All five checks must pass for verification. Failed: {', '.join(failed)}"
        )

    now = _now_iso()
    verification = {
        **checks,
        "verified_by": staff["user_id"],
        "verified_at": now,
    }

    supabase.table("samples").update({
        "status": "verified",
        "verification": verification,
        "verified_at": now,
        "verified_by": staff["user_id"],
    }).eq("id", sample_id).execute()

    _log_event(sample_id, "verified", staff["user_id"], centre_id,
               "5-point verification passed")

    # Pay the collector for a tube that passed QC (part-time per-collection
    # rate; salaried full-timers accrue 0) and settle any doorstep upsell
    # incentive on this booking. Only the centre-handover path did this, so
    # every collector routed through a processing centre earned nothing.
    # Idempotent per sample; never blocks verification.
    if sample.get("phlebotomist_user_id"):
        try:
            from app.services.samples import SampleService
            SampleService._credit_for_accepted(
                sample["phlebotomist_user_id"], [sample_id], {sample_id: sample}, staff["user_id"],
            )
        except Exception as e:
            logger.error(f"collector credit failed for verified sample {sample_id}: {e}")

    # P2.4: Per-centre lab connector routing — read the centre's configured
    # connector type instead of hardcoding MOCDOC for all centres.
    centre_connector = ConnectorType.MOCDOC.value  # default
    try:
        centre_row = _first(
            supabase.table("processing_centers")
            .select("lab_connector_type")
            .eq("id", centre_id)
            .limit(1)
            .execute()
        )
        if centre_row and centre_row.get("lab_connector_type"):
            centre_connector = centre_row["lab_connector_type"]
    except Exception:
        pass  # Fall back to default MOCDOC if column doesn't exist yet

    report_job_id, is_new = create_canonical_report_job_for_sample(
        sample_id, connector_type=centre_connector, return_is_new=True
    )
    if report_job_id and is_new and supabase:
        job_rows = _rows(
            supabase.table("report_jobs").select("*").eq("id", report_job_id).limit(1).execute()
        )
        if job_rows:
            job = job_rows[0]
            try:
                await submit_report_job_to_mediassist(
                    report_job_id=report_job_id,
                    patient_id=job.get("patient_id") or "",
                    booking_id=job.get("booking_id"),
                    sample_id=sample_id,
                    processing_center_id=centre_id,
                    barcode=job.get("barcode"),
                    connector_type=job.get("connector_type") or ConnectorType.MOCDOC.value,
                    idempotency_key=job.get("idempotency_key"),
                    correlation_id=job.get("correlation_id"),
                    db=supabase,
                )
            except Exception as exc:
                logger.error(f"Outbound MediAssist submission error for verified sample {sample_id}: {exc}")

    return {"success": True, "status": "verified", "message": "Sample verified.", "verification": verification}


# ─── Rejection ────────────────────────────────────────────────────────────

class RejectRequest(BaseModel):
    rejection_code: str
    notes: str = ""


@router.post("/samples/{sample_id}/reject")
async def reject_sample(
    sample_id: str,
    body: RejectRequest,
    staff: dict = Depends(get_current_pc_staff),
):
    """Reject a sample with a standard rejection code."""
    centre_id = staff["processing_center_id"]

    if body.rejection_code not in REJECTION_CODES:
        raise HTTPException(
            400, f"Invalid rejection_code. Must be one of: {', '.join(sorted(REJECTION_CODES))}"
        )

    rows = _rows(
        supabase.table("samples")
        .select("id, status, processing_center_id")
        .eq("id", sample_id)
        .limit(1)
        .execute()
    )
    if not rows:
        raise HTTPException(404, "Sample not found.")
    sample = rows[0]

    if sample.get("processing_center_id") != centre_id:
        raise HTTPException(403, "This sample does not belong to your centre.")
    try:
        validate_sample_transition(sample.get("status"), "rejected")
    except ValueError as e:
        raise HTTPException(409, detail=str(e))

    supabase.table("samples").update({
        "status": "rejected",
        "rejection_code": body.rejection_code,
    }).eq("id", sample_id).execute()

    _log_event(sample_id, "rejected", staff["user_id"], centre_id,
               f"Rejected: {body.rejection_code}. {body.notes}")
    return {"success": True, "message": f"Sample rejected: {body.rejection_code}."}


# ─── Batches ──────────────────────────────────────────────────────────────

class BatchSendRequest(BaseModel):
    courier_reference: str = ""
    notes: str = ""


@router.get("/batches")
async def list_batches(
    status: Optional[str] = Query(default=None),
    staff: dict = Depends(get_current_pc_staff),
):
    """List batches for this centre."""
    centre_id = staff["processing_center_id"]
    query = (
        supabase.table("sample_batches")
        .select("*")
        .eq("processing_center_id", centre_id)
        .order("created_at", desc=True)
    )
    if status:
        query = query.eq("status", status)
    batches = _rows(query.limit(100).execute())

    # Count samples per batch
    for b in batches:
        samples = _rows(
            supabase.table("samples")
            .select("id, barcode, status, expected_tube_type_code")
            .eq("batch_id", b["id"])
            .execute()
        )
        b["samples"] = samples
        b["actual_sample_count"] = len(samples)

    return {"batches": batches}


@router.post("/batches")
async def create_batch(staff: dict = Depends(get_current_pc_staff)):
    """Create a new batch. Auto-generates the batch code."""
    centre_id = staff["processing_center_id"]

    # Get centre code for the batch code
    centre = _first(
        supabase.table("processing_centers")
        .select("code")
        .eq("id", centre_id)
        .limit(1)
        .execute()
    )
    code = centre.get("code", "PC")
    today_str = date.today().isoformat()

    # Count existing batches for today to get sequence
    existing = _rows(
        supabase.table("sample_batches")
        .select("id")
        .eq("processing_center_id", centre_id)
        .ilike("batch_code", f"{code}/{today_str}%")
        .execute()
    )
    seq = len(existing) + 1
    batch_code = f"{code}/{today_str}/{seq:03d}"

    batch_id = str(uuid.uuid4())
    supabase.table("sample_batches").insert({
        "id": batch_id,
        "batch_code": batch_code,
        "processing_center_id": centre_id,
        "status": "open",
        "sample_count": 0,
        "created_by": staff["user_id"],
        "created_at": _now_iso(),
    }).execute()

    return {
        "success": True,
        "batch_id": batch_id,
        "batch_code": batch_code,
        "message": f"Batch {batch_code} created.",
    }


class AddSampleRequest(BaseModel):
    sample_id: str


@router.post("/batches/{batch_id}/add-sample")
async def add_sample_to_batch(
    batch_id: str,
    body: AddSampleRequest,
    staff: dict = Depends(get_current_pc_staff),
):
    """Add a verified sample to an open batch."""
    centre_id = staff["processing_center_id"]

    batch = _first(
        supabase.table("sample_batches")
        .select("id, status, processing_center_id, sample_count")
        .eq("id", batch_id)
        .limit(1)
        .execute()
    )
    if not batch:
        raise HTTPException(404, "Batch not found.")
    if batch.get("processing_center_id") != centre_id:
        raise HTTPException(403, "This batch does not belong to your centre.")
    if batch.get("status") != "open":
        raise HTTPException(409, f"Cannot add to a batch that is '{batch.get('status')}'.")

    sample = _first(
        supabase.table("samples")
        .select("id, status, processing_center_id, batch_id")
        .eq("id", body.sample_id)
        .limit(1)
        .execute()
    )
    if not sample:
        raise HTTPException(404, "Sample not found.")
    if sample.get("processing_center_id") != centre_id:
        raise HTTPException(403, "This sample does not belong to your centre.")
    if sample.get("status") != "verified":
        raise HTTPException(409, "Only verified samples may be added to a batch.")
    if sample.get("batch_id"):
        raise HTTPException(409, "This sample is already in a batch.")

    supabase.table("samples").update({
        "batch_id": batch_id,
        "status": "batched",
    }).eq("id", body.sample_id).execute()

    new_count = (batch.get("sample_count") or 0) + 1
    supabase.table("sample_batches").update({
        "sample_count": new_count,
    }).eq("id", batch_id).execute()

    _log_event(body.sample_id, "batched", staff["user_id"], centre_id,
               f"Added to batch {batch_id}")
    return {"success": True, "message": "Sample added to batch.", "sample_count": new_count}


@router.post("/batches/{batch_id}/seal")
async def seal_batch(
    batch_id: str,
    staff: dict = Depends(get_current_pc_staff),
):
    """Seal a batch. A sealed batch is immutable."""
    centre_id = staff["processing_center_id"]

    batch = _first(
        supabase.table("sample_batches")
        .select("id, status, processing_center_id, sample_count")
        .eq("id", batch_id)
        .limit(1)
        .execute()
    )
    if not batch:
        raise HTTPException(404, "Batch not found.")
    if batch.get("processing_center_id") != centre_id:
        raise HTTPException(403, "This batch does not belong to your centre.")
    if batch.get("status") != "open":
        raise HTTPException(409, f"Cannot seal a batch that is '{batch.get('status')}'.")
    if not batch.get("sample_count"):
        raise HTTPException(400, "Cannot seal an empty batch.")

    supabase.table("sample_batches").update({
        "status": "sealed",
        "sealed_at": _now_iso(),
    }).eq("id", batch_id).execute()

    return {"success": True, "message": "Batch sealed."}


@router.post("/batches/{batch_id}/send")
async def send_batch(
    batch_id: str,
    body: Optional[BatchSendRequest] = None,
    staff: dict = Depends(get_current_pc_staff),
):
    """Mark a sealed batch as sent to the reference lab."""
    centre_id = staff["processing_center_id"]
    body = body or BatchSendRequest()

    batch = _first(
        supabase.table("sample_batches")
        .select("id, status, processing_center_id")
        .eq("id", batch_id)
        .limit(1)
        .execute()
    )
    if not batch:
        raise HTTPException(404, "Batch not found.")
    if batch.get("processing_center_id") != centre_id:
        raise HTTPException(403, "This batch does not belong to your centre.")
    if batch.get("status") != "sealed":
        raise HTTPException(409, "Only sealed batches can be sent to the lab.")

    now = _now_iso()
    supabase.table("sample_batches").update({
        "status": "sent_to_lab",
        "sent_at": now,
        "sent_by": staff["user_id"],
        "courier_reference": body.courier_reference,
        "notes": body.notes,
    }).eq("id", batch_id).execute()

    # Transition all samples in this batch to sent_to_lab
    batch_samples = _rows(
        supabase.table("samples")
        .select("id")
        .eq("batch_id", batch_id)
        .execute()
    )
    sample_ids = [s["id"] for s in batch_samples]
    if sample_ids:
        supabase.table("samples").update({
            "status": "sent_to_lab",
            "sent_to_lab_at": now,
        }).in_("id", sample_ids).execute()

        for sid in sample_ids:
            _log_event(sid, "sent_to_lab", staff["user_id"], centre_id,
                       f"Sent to reference lab. Courier: {body.courier_reference}")

    return {
        "success": True,
        "message": f"Batch sent to lab. {len(sample_ids)} sample(s) transitioned.",
        "sample_count": len(sample_ids),
    }


# ─── Roster summary ──────────────────────────────────────────────────────

@router.get("/roster-summary")
async def roster_summary(
    date: Optional[str] = Query(default=None),
    staff: dict = Depends(get_current_pc_staff),
):
    """Roster summary for the dashboard — phlebos + job counts."""
    centre_id = staff["processing_center_id"]
    target_date = date or (datetime.now().date() + timedelta(days=1)).isoformat()

    # Roster entries for this date
    roster = _rows(
        supabase.table("phlebotomist_roster")
        .select("*")
        .eq("processing_center_id", centre_id)
        .eq("roster_date", target_date)
        .execute()
    )

    # All phlebos of this centre
    phlebos = _rows(
        supabase.table("phlebotomists")
        .select("user_id, base_lat, base_lng, base_pincode")
        .eq("processing_center_id", centre_id)
        .execute()
    )

    # Get user names
    phlebo_ids = [p["user_id"] for p in phlebos]
    user_map: Dict[str, str] = {}
    if phlebo_ids:
        users = _rows(
            supabase.table("users")
            .select("id, full_name, mobile")
            .in_("id", phlebo_ids)
            .execute()
        )
        user_map = {u["id"]: u for u in users}

    # Dispatch requests for this date, for THIS centre's collectors only.
    # Unscoped, the panel counted every centre's jobs nationally — a Vizag
    # supervisor reading Hyderabad's workload as their own.
    dispatch_query = (
        supabase.table("dispatch_requests")
        .select("id, assigned_provider_id, status, booking_id")
        .eq("scheduled_for", target_date)
    )
    if phlebo_ids:
        dispatch_query = dispatch_query.in_("assigned_provider_id", phlebo_ids)
    dispatches = _rows(dispatch_query.execute()) if phlebo_ids else []

    # Jobs of this centre that nobody holds. These have no assigned_provider_id
    # so the filter above cannot see them; they are scoped by the booking's
    # centre instead.
    try:
        centre_bookings = {
            b["id"] for b in _rows(
                supabase.table("bookings").select("id")
                .eq("processing_center_id", centre_id)
                .eq("collection_date", target_date).execute()
            )
        }
        if centre_bookings:
            dispatches += [
                d for d in _rows(
                    supabase.table("dispatch_requests")
                    .select("id, assigned_provider_id, status, booking_id")
                    .eq("scheduled_for", target_date)
                    .is_("assigned_provider_id", "null").execute()
                )
                if d.get("booking_id") in centre_bookings
            ]
    except Exception as e:
        logger.warning(f"Unassigned roster job lookup failed for {centre_id}: {e}")

    roster_map = {r["phlebotomist_user_id"]: r for r in roster}
    assigned_counts: Dict[str, int] = {}
    unassigned_jobs = []
    for d in dispatches:
        provider = d.get("assigned_provider_id")
        if provider:
            assigned_counts[provider] = assigned_counts.get(provider, 0) + 1
        if d.get("status") == "needs_manual_assignment":
            unassigned_jobs.append(d)

    phlebo_list = []
    for p in phlebos:
        uid = p["user_id"]
        user = user_map.get(uid, {})
        r = roster_map.get(uid)
        phlebo_list.append({
            "user_id": uid,
            "full_name": user.get("full_name", ""),
            "mobile": user.get("mobile", ""),
            "roster_status": r.get("status", "not_rostered") if r else "not_rostered",
            "max_jobs": r.get("max_jobs", 0) if r else 0,
            "assigned_jobs": assigned_counts.get(uid, 0),
        })

    return {
        "date": target_date,
        "phlebotomists": phlebo_list,
        "unassigned_jobs": unassigned_jobs,
        "total_dispatches": len(dispatches),
        "unassigned_count": len(unassigned_jobs),
    }


# ─── Manual assignment fallback ───────────────────────────────────────────
# Collectors are auto-assigned from the patient's location. These two
# endpoints cover only what auto-assignment could not place.

@router.get("/unassigned-collections")
async def unassigned_collections(
    date: Optional[str] = Query(default=None),
    staff: dict = Depends(get_current_pc_staff),
):
    """Home collections of this centre with no collector, nearest suggestions first."""
    from app.services.roster import manual_assignment_queue
    target_date = date or (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)).date().isoformat()
    items = manual_assignment_queue(staff["processing_center_id"], target_date)
    return {"date": target_date, "items": items, "count": len(items)}


class ManualAssignRequest(BaseModel):
    booking_id: str
    phlebotomist_user_id: str


@router.post("/assign-collection")
async def assign_collection(
    body: ManualAssignRequest,
    staff: dict = Depends(require_pc_admin),
):
    """Assign one of this centre's collectors to an unplaced home collection."""
    from app.services.roster import manual_assign
    try:
        result = await manual_assign(
            staff["processing_center_id"], body.booking_id,
            body.phlebotomist_user_id, staff["user_id"],
        )
    except LookupError as e:
        raise HTTPException(404, str(e))
    except PermissionError as e:
        raise HTTPException(403, str(e))
    except ValueError as e:
        raise HTTPException(409, str(e))
    try:
        from app.services.audit import AuditService
        AuditService.log(
            action="dispatch.manual_assigned", entity_type="booking",
            entity_id=body.booking_id, actor_id=staff["user_id"],
            details={"phlebotomist_user_id": body.phlebotomist_user_id,
                     "dispatch_id": result["dispatch_id"],
                     "processing_center_id": staff["processing_center_id"]},
        )
    except Exception as e:
        logger.error(f"audit log for manual assignment {body.booking_id} failed: {e}")
    return {"success": True, **result,
            "message": f"Assigned to {result.get('full_name') or 'the phlebotomist'}."}


# ─── PC Staff & Team Management (PC Admin Only) ──────────────────────────

class PCStaffCreateRequest(BaseModel):
    user_id: Optional[str] = None
    email: Optional[str] = None
    full_name: Optional[str] = None
    mobile: Optional[str] = None
    password: Optional[str] = None
    pc_role: str = "technician"


class PCStaffUpdateRequest(BaseModel):
    pc_role: Optional[str] = None
    is_active: Optional[bool] = None


@router.get("/staff")
async def list_pc_staff(staff: dict = Depends(get_current_pc_staff)):
    """List all staff, technicians, and bound field phlebotomists for this processing centre."""
    centre_id = staff["processing_center_id"]
    staff_rows = _rows(
        supabase.table("processing_center_staff")
        .select("*")
        .eq("processing_center_id", centre_id)
        .order("created_at", desc=False)
        .execute()
    )

    u_ids = [s["user_id"] for s in staff_rows if s.get("user_id")]
    u_map = {}
    phlebo_user_ids = set()
    if u_ids:
        try:
            u_rows = _rows(supabase.table("users").select("id, full_name, email, mobile, role").in_("id", u_ids).execute())
            u_map = {u["id"]: u for u in u_rows}
            p_rows = _rows(supabase.table("phlebotomists").select("user_id").in_("user_id", u_ids).execute())
            phlebo_user_ids = {p["user_id"] for p in p_rows}
        except Exception as e:
            logger.warning(f"Error fetching user profiles for PC staff: {e}")

    result = []
    for s in staff_rows:
        u = u_map.get(s["user_id"], {})
        sys_role = u.get("role") or ""
        is_phlebo = (s["user_id"] in phlebo_user_ids) or (sys_role == "phlebotomist")
        result.append({
            "id": s.get("id"),
            "user_id": s.get("user_id"),
            "full_name": u.get("full_name") or s.get("user_id", "")[:8],
            "email": u.get("email") or "",
            "mobile": u.get("mobile") or "",
            "pc_role": s.get("pc_role", "technician"),
            "prior_role": s.get("prior_role") or "",
            "system_role": sys_role,
            "is_phlebotomist": is_phlebo,
            "is_active": s.get("is_active", True),
            "created_at": s.get("created_at"),
        })

    # Also retrieve bound field phlebotomists for this processing center
    bound_phlebos = []
    try:
        raw_phlebos = _rows(
            supabase.table("phlebotomists")
            .select("*")
            .eq("processing_center_id", centre_id)
            .execute()
        )
        if raw_phlebos:
            p_uids = [p["user_id"] for p in raw_phlebos if p.get("user_id")]
            if p_uids:
                p_users = _rows(supabase.table("users").select("id, full_name, email, mobile").in_("id", p_uids).execute())
                pu_map = {u["id"]: u for u in p_users}
                for p in raw_phlebos:
                    pu = pu_map.get(p["user_id"], {})
                    bound_phlebos.append({
                        "user_id": p.get("user_id"),
                        "full_name": pu.get("full_name") or "Field Phlebotomist",
                        "email": pu.get("email") or "",
                        "mobile": pu.get("mobile") or "",
                        "on_duty": p.get("on_duty", False),
                        "verification_status": p.get("verification_status", "verified"),
                        "pc_status": p.get("pc_status") or "active",
                        "phleb_type": p.get("phleb_type") or "full_time",
                        "role": "phlebotomist",
                    })
    except Exception as e:
        logger.warning(f"Error fetching bound phlebotomists for centre {centre_id}: {e}")

    return {"staff": result, "phlebotomists": bound_phlebos}



@router.post("/staff")
async def create_pc_staff(
    payload: PCStaffCreateRequest,
    staff: dict = Depends(require_pc_admin),
):
    """Add or provision a technician/admin for this processing centre."""
    centre_id = staff["processing_center_id"]
    if payload.pc_role not in ("admin", "technician"):
        raise HTTPException(status_code=400, detail="pc_role must be admin or technician.")

    target_user_id = payload.user_id
    email = (payload.email or "").strip().lower()
    auto_created = False
    temp_password = (payload.password or "").strip() or "CallMedex@2026"
    from app.utils.security import hash_password

    if not target_user_id and not email:
        raise HTTPException(status_code=400, detail="Either user_id or email is required.")

    now_iso = _now_iso()
    password_updated = False
    full_name = (payload.full_name or "").strip()

    if not target_user_id and email:
        existing = _rows(supabase.table("users").select("id, role, full_name, email, password_hash").ilike("email", email).limit(1).execute())
        if existing:
            target_user_id = existing[0]["id"]
            prior_role = existing[0].get("role") or ""
            if not full_name:
                full_name = existing[0].get("full_name") or ""
            if payload.password and payload.password.strip():
                supabase.table("users").update({
                    "password_hash": hash_password(temp_password),
                    "updated_at": now_iso,
                }).eq("id", target_user_id).execute()
                password_updated = True
            elif not existing[0].get("password_hash") or prior_role != "processing_center":
                supabase.table("users").update({
                    "password_hash": hash_password(temp_password),
                    "updated_at": now_iso,
                }).eq("id", target_user_id).execute()
                password_updated = True
        else:
            # Auto-create user account for processing center staff (No MOU required)
            target_user_id = str(uuid.uuid4())
            full_name = full_name or email.split("@")[0].replace(".", " ").title()
            new_user = {
                "id": target_user_id,
                "email": email,
                "full_name": full_name,
                "mobile": payload.mobile or "",
                "role": "processing_center",
                "password_hash": hash_password(temp_password),
                "registration_status": "active",
                "is_active": True,
                "created_at": now_iso,
                "updated_at": now_iso,
            }
            supabase.table("users").insert(new_user).execute()
            auto_created = True
            password_updated = True
            prior_role = ""
    else:
        existing = _rows(supabase.table("users").select("id, role, full_name, email").eq("id", target_user_id).limit(1).execute())
        if not existing:
            raise HTTPException(status_code=404, detail="User not found.")
        prior_role = existing[0].get("role") or ""
        email = (existing[0].get("email") or "").strip().lower()
        if not full_name:
            full_name = existing[0].get("full_name") or ""
        if payload.password and payload.password.strip():
            supabase.table("users").update({
                "password_hash": hash_password(temp_password),
                "updated_at": now_iso,
            }).eq("id", target_user_id).execute()
            password_updated = True

    existing_staff = _rows(
        supabase.table("processing_center_staff")
        .select("id, is_active, prior_role")
        .eq("processing_center_id", centre_id)
        .eq("user_id", target_user_id)
        .limit(1)
        .execute()
    )
    if existing_staff:
        effective_prior = existing_staff[0].get("prior_role") or prior_role
        supabase.table("processing_center_staff").update({
            "pc_role": payload.pc_role,
            "is_active": True,
            "prior_role": effective_prior,
        }).eq("id", existing_staff[0]["id"]).execute()
    else:
        supabase.table("processing_center_staff").insert({
            "processing_center_id": centre_id,
            "user_id": target_user_id,
            "pc_role": payload.pc_role,
            "is_active": True,
            "prior_role": prior_role,
        }).execute()

    supabase.table("users").update({"role": "processing_center"}).eq("id", target_user_id).execute()

    return {
        "ok": True,
        "user_id": target_user_id,
        "email": email,
        "full_name": full_name,
        "pc_role": payload.pc_role,
        "auto_created": auto_created,
        "temporary_password": temp_password,
        "password_updated": password_updated,
        "message": f"Successfully added {payload.pc_role} account for {email}",
    }


@router.patch("/staff/{user_id}")
async def update_pc_staff(
    user_id: str,
    payload: PCStaffUpdateRequest,
    staff: dict = Depends(require_pc_admin),
):
    """Update role or active status of staff at this processing centre."""
    centre_id = staff["processing_center_id"]
    body = {k: v for k, v in payload.model_dump().items() if v is not None}
    if not body:
        return {"ok": True}
    if "pc_role" in body and body["pc_role"] not in ("admin", "technician"):
        raise HTTPException(status_code=400, detail="pc_role must be admin or technician.")

    updated = _rows(
        supabase.table("processing_center_staff")
        .update(body)
        .eq("processing_center_id", centre_id)
        .eq("user_id", user_id)
        .execute()
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Staff member not found at this centre.")
    return {"ok": True, "staff": updated[0]}


@router.delete("/staff/{user_id}")
async def remove_pc_staff(
    user_id: str,
    permanent: bool = False,
    staff: dict = Depends(require_pc_admin),
):
    """Deactivate or permanently remove a staff member from this processing centre."""
    centre_id = staff["processing_center_id"]
    if user_id == staff["user_id"]:
        raise HTTPException(status_code=400, detail="Cannot remove yourself from the centre.")

    staff_rows = _rows(
        supabase.table("processing_center_staff").select("id, prior_role, is_active")
        .eq("processing_center_id", centre_id).eq("user_id", user_id)
        .limit(1).execute()
    )
    if not staff_rows:
        raise HTTPException(status_code=404, detail="Staff member not found.")

    target_staff = staff_rows[0]
    prior_role = target_staff.get("prior_role") or ""

    # If permanent is requested, hard delete the row; otherwise deactivate it
    if permanent:
        supabase.table("processing_center_staff").delete() \
            .eq("processing_center_id", centre_id).eq("user_id", user_id).execute()
    else:
        supabase.table("processing_center_staff").update({"is_active": False}) \
            .eq("processing_center_id", centre_id).eq("user_id", user_id).execute()


    still_pc_staff = _rows(
        supabase.table("processing_center_staff").select("id")
        .eq("user_id", user_id).eq("is_active", True).limit(1).execute()
    )
    if not still_pc_staff and prior_role:
        supabase.table("users").update({"role": prior_role}).eq("id", user_id).execute()

    return {"ok": True, "message": "Staff member removed from centre."}


class PCStaffPasswordResetRequest(BaseModel):
    password: Optional[str] = None


class PhleboStatusUpdate(BaseModel):
    status: str = Field(..., pattern="^(active|paused|suspended)$")
    reason: Optional[str] = ""


def _centre_phlebo(centre_id: str, user_id: str) -> dict:
    rows = _rows(
        supabase.table("phlebotomists").select("*")
        .eq("user_id", user_id).eq("processing_center_id", centre_id).limit(1).execute()
    )
    if not rows:
        raise HTTPException(404, "This phlebotomist is not attached to your centre.")
    return rows[0]


def _release_unstarted_jobs(user_id: str) -> int:
    """Hand a held/removed collector's not-yet-started collections back to the
    centre's manual-assignment queue, so no patient waits on someone who will
    not come. Work already under way (en route, arrived, collected) stays."""
    today = (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)).date().isoformat()
    jobs = _rows(
        supabase.table("dispatch_requests").select("id, scheduled_for, status")
        .eq("assigned_provider_id", user_id)
        .in_("status", ["provider_accepted", "assigned"])
        .execute()
    )
    released = 0
    for j in jobs:
        if (j.get("scheduled_for") or today) < today:
            continue
        supabase.table("dispatch_requests").update({
            "status": "needs_manual_assignment",
            "assigned_provider_id": None,
            "updated_at": _now_iso(),
        }).eq("id", j["id"]).eq("assigned_provider_id", user_id).execute()
        released += 1
    return released


def _take_offline(user_id: str) -> None:
    supabase.table("phlebotomists").update({"on_duty": False}).eq("user_id", user_id).execute()
    try:
        supabase.table("provider_locations").update({"is_online": False}) \
            .eq("user_id", user_id).execute()
    except Exception as e:
        logger.warning(f"Could not take {user_id} offline in provider_locations: {e}")


@router.patch("/phlebotomists/{user_id}/status")
async def set_phlebotomist_status(
    user_id: str,
    body: PhleboStatusUpdate,
    staff: dict = Depends(require_pc_admin),
):
    """Pause, suspend or reactivate one of this centre's phlebotomists.

    paused / suspended: receives no new collections (live offers, rostering or
    manual assignment), is taken off duty, and their unstarted jobs go back to
    the centre's queue. active: eligible again."""
    centre_id = staff["processing_center_id"]
    _centre_phlebo(centre_id, user_id)
    try:
        supabase.table("phlebotomists").update({"pc_status": body.status}) \
            .eq("user_id", user_id).eq("processing_center_id", centre_id).execute()
    except Exception as e:
        logger.error(f"pc_status update failed (migration database/phlebotomist_pc_status.sql applied?): {e}")
        raise HTTPException(500, "Could not update the phlebotomist's status. Please try again.")
    released = 0
    if body.status != "active":
        _take_offline(user_id)
        released = _release_unstarted_jobs(user_id)
    try:
        from app.services.audit import AuditService
        AuditService.log(
            action=f"pc.phlebotomist_{body.status}", entity_type="phlebotomist",
            entity_id=user_id, actor_id=staff["user_id"],
            details={"processing_center_id": centre_id, "reason": body.reason or "",
                     "jobs_released": released},
        )
    except Exception:
        pass
    return {"success": True, "status": body.status, "jobs_released": released}


@router.delete("/phlebotomists/{user_id}")
async def remove_phlebotomist_from_centre(
    user_id: str,
    staff: dict = Depends(require_pc_admin),
):
    """Remove a phlebotomist from this centre. Their account and history are
    kept (records stay auditable); they simply stop receiving this centre's
    collections, and their unstarted jobs go back to the centre's queue."""
    centre_id = staff["processing_center_id"]
    _centre_phlebo(centre_id, user_id)
    _take_offline(user_id)
    released = _release_unstarted_jobs(user_id)
    supabase.table("phlebotomists").update({"processing_center_id": None}) \
        .eq("user_id", user_id).eq("processing_center_id", centre_id).execute()
    try:
        from app.services.audit import AuditService
        AuditService.log(
            action="pc.phlebotomist_removed", entity_type="phlebotomist",
            entity_id=user_id, actor_id=staff["user_id"],
            details={"processing_center_id": centre_id, "jobs_released": released},
        )
    except Exception:
        pass
    return {"success": True, "jobs_released": released}


@router.post("/staff/{user_id}/reset-password")
async def reset_pc_staff_password(
    user_id: str,
    payload: Optional[PCStaffPasswordResetRequest] = None,
    staff: dict = Depends(require_pc_admin),
):
    """PC Admin can reset password for staff/technicians at their processing centre."""
    centre_id = staff["processing_center_id"]
    staff_row = _rows(
        supabase.table("processing_center_staff")
        .select("id, pc_role, user_id")
        .eq("processing_center_id", centre_id)
        .eq("user_id", user_id)
        .limit(1)
        .execute()
    )
    if not staff_row:
        raise HTTPException(status_code=404, detail="Staff member not found in this processing centre.")

    u_rows = _rows(supabase.table("users").select("id, email, full_name, token_version").eq("id", user_id).limit(1).execute())
    if not u_rows:
        raise HTTPException(status_code=404, detail="User not found.")

    target_user = u_rows[0]
    custom_pass = payload.password if payload and payload.password else None
    new_password = (custom_pass or "").strip() or "CallMedex@2026"
    now_iso = _now_iso()
    new_token_version = (target_user.get("token_version") or 1) + 1

    from app.utils.security import hash_password
    supabase.table("users").update({
        "password_hash": hash_password(new_password),
        "token_version": new_token_version,
        "updated_at": now_iso,
    }).eq("id", user_id).execute()

    return {
        "ok": True,
        "user_id": user_id,
        "email": target_user.get("email"),
        "temporary_password": new_password,
        "message": f"Password reset to '{new_password}' for {target_user.get('email')}",
    }


# ─── Sample Lab Testing & Report Delivery ─────────────────────────────────

class DeliverReportRequest(BaseModel):
    report_url: str
    notes: Optional[str] = ""
    test_results: Optional[dict] = None
    clinical_summary: Optional[str] = ""


@router.post("/samples/{sample_id}/start-processing")
async def start_sample_processing(
    sample_id: str,
    staff: dict = Depends(get_current_pc_staff),
):
    """Move a verified sample into active laboratory processing/testing."""
    centre_id = staff["processing_center_id"]
    rows = _rows(
        supabase.table("samples")
        .select("id, status, processing_center_id, barcode")
        .eq("id", sample_id)
        .limit(1)
        .execute()
    )
    if not rows:
        raise HTTPException(404, "Sample not found.")
    sample = rows[0]

    if sample.get("processing_center_id") != centre_id:
        raise HTTPException(403, "This sample does not belong to your centre.")

    try:
        validate_sample_transition(sample.get("status"), "processing")
    except ValueError as e:
        raise HTTPException(409, detail=str(e))

    now = _now_iso()
    supabase.table("samples").update({
        "status": "processing",
        "processing_started_at": now,
        "processing_by": staff["user_id"],
    }).eq("id", sample_id).execute()

    _log_event(
        sample_id,
        "processing_started",
        staff["user_id"],
        centre_id,
        "Laboratory test analysis in progress at processing centre",
    )
    return {"success": True, "status": "processing", "message": "Sample testing started."}


REPORTABLE_STATUSES = ("received", "verified", "batched", "sent_to_lab", "processing", "report_ready")
REPORT_UPLOAD_EXTS = {"pdf", "jpg", "jpeg", "png"}
MAX_REPORT_BYTES = 10 * 1024 * 1024


def _validate_report_url_or_path(raw: str, centre_id: str) -> str:
    """Allow strictly either an https:// external LIMS URL or a private
    storage object path owned by this processing centre (`pc-{centre_id}/...`)."""
    cleaned = (raw or "").strip()
    if not cleaned:
        raise HTTPException(400, "report_url is required to deliver a laboratory report.")
    if any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        raise HTTPException(400, "Invalid report URL or path.")

    if "://" in cleaned:
        parsed = urlparse(cleaned)
        if parsed.scheme.lower() != "https" or not (parsed.hostname or "").strip():
            raise HTTPException(400, "External report links must use a valid https:// URL.")
        return cleaned

    # Opaque internal object path produced by StorageService.upload_document
    if ".." in cleaned or "\\" in cleaned or cleaned.startswith("/"):
        raise HTTPException(400, "Invalid report storage path.")
    expected_prefix = f"pc-{centre_id}/"
    if not cleaned.startswith(expected_prefix):
        raise HTTPException(400, "Report file path does not belong to your processing centre.")
    filename = cleaned[len(expected_prefix):]
    if not re.match(r"^[A-Za-z0-9_-]{1,80}\.(pdf|jpg|jpeg|png)$", filename, re.IGNORECASE):
        raise HTTPException(400, "Invalid report file path format.")
    return cleaned


@router.post("/samples/{sample_id}/upload-report")
async def upload_lab_report(
    sample_id: str,
    file: UploadFile = File(...),
    notes: str = Form(""),
    staff: dict = Depends(get_current_pc_staff),
):
    """Upload the finished report file (PDF/JPG/PNG) and publish it straight to
    the patient's dashboard. This is the report path while Kriya AI is paused."""
    ext = (file.filename or "").rsplit(".", 1)[-1].lower()
    if ext not in REPORT_UPLOAD_EXTS:
        raise HTTPException(400, "Upload a PDF, JPG or PNG report.")
    data = await file.read(MAX_REPORT_BYTES + 1)
    if not data:
        raise HTTPException(400, "The file is empty.")
    if len(data) > MAX_REPORT_BYTES:
        raise HTTPException(413, "Report file must be 10 MB or smaller.")

    # Check ownership/status before storing anything.
    rows = _rows(
        supabase.table("samples").select("id, status, processing_center_id")
        .eq("id", sample_id).limit(1).execute()
    )
    if not rows:
        raise HTTPException(404, "Sample not found.")
    if rows[0].get("processing_center_id") != staff["processing_center_id"]:
        raise HTTPException(403, "This sample does not belong to your centre.")
    if rows[0].get("status") not in REPORTABLE_STATUSES:
        raise HTTPException(409, f"Cannot publish a report for a sample that is '{rows[0].get('status')}'.")

    path = StorageService.upload_document(
        f"pc-{staff['processing_center_id']}", data, ext, bucket=settings.REPORTS_BUCKET
    )
    if not path:
        raise HTTPException(400, "Could not store the report. Check the file is a valid PDF or image.")

    result = await deliver_lab_report(
        sample_id, DeliverReportRequest(report_url=path, notes=notes), staff
    )
    result["report_url"] = StorageService.report_link(path)
    return result


@router.post("/samples/{sample_id}/deliver-report")
async def deliver_lab_report(
    sample_id: str,
    body: DeliverReportRequest,
    staff: dict = Depends(get_current_pc_staff),
):
    """Publish laboratory test report and notify the patient."""
    centre_id = staff["processing_center_id"]
    report_url = _validate_report_url_or_path(body.report_url, centre_id)

    rows = _rows(
        supabase.table("samples")
        .select("id, status, processing_center_id, barcode, patient_id, booking_id")
        .eq("id", sample_id)
        .limit(1)
        .execute()
    )
    if not rows:
        raise HTTPException(404, "Sample not found.")
    sample = rows[0]

    if sample.get("processing_center_id") != centre_id:
        raise HTTPException(403, "This sample does not belong to your centre.")

    # A report belongs to a tube the centre has actually checked in. The old
    # check swallowed its own error, so a report could be published against a
    # rejected or never-collected sample. report_ready → re-upload a correction.
    if sample.get("status") not in REPORTABLE_STATUSES:
        raise HTTPException(
            409, f"Cannot publish a report for a sample that is '{sample.get('status')}'."
        )
    now = _now_iso()

    supabase.table("samples").update({
        "status": "report_ready",
        "report_url": report_url,
        "report_status": "ready",
        "report_uploaded_at": now,
        "report_delivered_at": now,
        "delivered_by": staff["user_id"],
        "lab_notes": body.notes or "",
    }).eq("id", sample_id).execute()

    _log_event(
        sample_id,
        "report_uploaded",
        staff["user_id"],
        centre_id,
        f"Lab report delivered: {report_url}. Notes: {body.notes or 'None'}",
    )

    try:
        supabase.table("report_jobs").update({
            "status": "delivered",
            "source_document_path": report_url,
            "updated_at": now,
        }).eq("sample_id", sample_id).execute()
    except Exception as e:
        logger.warning(f"Could not update report_jobs for sample {sample_id}: {e}")

    # Sync parent booking status to 'completed' when every non-rejected/cancelled tube is done
    booking_id = sample.get("booking_id")
    if booking_id:
        try:
            sibs = _rows(
                supabase.table("samples")
                .select("id, status")
                .eq("booking_id", booking_id)
                .execute()
            )
            active_sibs = [
                s for s in sibs
                if str(s.get("status") or "").strip().lower() not in ("rejected", "cancelled")
            ]
            done_states = {"report_ready", "delivered", "completed"}
            if active_sibs and all(
                str(s.get("status") or "").strip().lower() in done_states for s in active_sibs
            ):
                b_rows = _rows(
                    supabase.table("bookings")
                    .select("id, status")
                    .eq("id", booking_id)
                    .limit(1)
                    .execute()
                )
                if b_rows and str(b_rows[0].get("status") or "").strip().lower() not in (
                    "completed", "cancelled", "slot_rejected", "expired"
                ):
                    supabase.table("bookings").update({
                        "status": "completed",
                        "updated_at": now,
                    }).eq("id", booking_id).execute()
        except Exception as bk_err:
            logger.warning(f"Could not sync booking {booking_id} completion on report delivery: {bk_err}")

    patient_id = sample.get("patient_id")
    if patient_id:
        try:
            from app.services.notification_engine import NotificationEngine
            from app.services.push import CHANNEL_APPOINTMENTS
            barcode = sample.get("barcode", "")
            await NotificationEngine.send_multi(
                user_id=patient_id,
                channels=["in_app", "push", "email"],
                title="Your Lab Report is Ready",
                body=f"Your laboratory diagnostic test report for sample {barcode} is ready to view in your CallMedex dashboard.",
                data={
                    "sample_id": sample_id,
                    "barcode": barcode,
                    "action_url": "/dashboard/patient/reports",
                    "channel_id": CHANNEL_APPOINTMENTS,
                },
            )
        except Exception as notif_err:
            logger.warning(f"Failed to notify patient of report delivery: {notif_err}")

    org_payout = None
    if booking_id:
        try:
            from app.services.wallet_accrual import accrue_lab_booking_completion
            org_payout = accrue_lab_booking_completion(
                booking_id,
                sample=sample,
                actor_id=staff["user_id"],
            )
        except Exception as acc_err:
            logger.error(f"Diagnostic org wallet accrual failed for PC report delivery {sample_id}: {acc_err}")

    out = {
        "success": True,
        "status": "report_ready",
        "sample_id": sample_id,
        "barcode": sample.get("barcode"),
        "report_url": StorageService.report_link(report_url),
        "message": "Report successfully published and delivered to patient.",
    }
    if org_payout is not None:
        out["payout"] = org_payout
    return out
