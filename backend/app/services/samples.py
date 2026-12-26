"""
Sample Lifecycle Service — CallMedex

Implements the physical chain of custody for home-collected specimens:

    collect (phlebotomist, at patient)
      -> in_transit
      -> handover_requested (phlebotomist submits a batch to a diagnostic centre)
      -> received | rejected   (centre verifies each tube individually)
      -> processing
      -> report_ready

Every transition appends to `sample_events` with actor, role, GPS and time. The
phlebotomist MOUs make the collector "fully responsible for the collected samples
from the time of collection until delivery to the designated processing center",
so the custody trail has to be reconstructible per tube, not per booking.

Payout policy, from the MOUs:
  - Part-time phlebotomists earn their per-collection rate (Rs150 default) only
    for samples the centre ACCEPTS. Rejected tubes pay nothing.
  - Full-time phlebotomists are salaried, so their rate is 0 and no credit fires.
"""
import logging
import random
import uuid
from datetime import datetime, timezone
from typing import Optional, List

from app.database import supabase
from app.routers.phlebo_stock import decrement_for_collection
from app.services.wallet import WalletService

logger = logging.getLogger(__name__)

# Statuses from which a phlebotomist may still submit a tube to a lab.
SUBMITTABLE = ("collected", "in_transit")

BARCODE_PREFIX = "CMX"

# ─── Physical Specimen Finite State Machine (FSM) ───────────────────────────
ALLOWED_SAMPLE_TRANSITIONS = {
    "pending_collection": {"collected", "cancelled"},
    "collected": {"in_transit", "handover_requested", "received", "cancelled"},
    "in_transit": {"handover_requested", "received", "cancelled"},
    "handover_requested": {"received", "rejected", "in_transit"},
    # report_ready straight from intake/QC/batch: a report delivered through
    # the lab connector (MediAssist/KriyaAI ← MocDoc) never passes through an
    # explicit "processing" write, so the tube would otherwise be stuck at
    # verified forever while the patient already holds the report.
    "received": {"verified", "rejected", "processing", "batched", "report_ready"},
    "verified": {"processing", "rejected", "batched", "report_ready"},
    # Batch handling (pc_operations: add-sample -> seal -> send) writes these
    # two statuses. They were absent from the FSM entirely, so any validated
    # transition out of a batched tube — a lab rejecting it after dispatch,
    # for instance — was refused as "Terminal".
    "batched": {"sent_to_lab", "processing", "rejected", "report_ready"},
    "sent_to_lab": {"received", "processing", "report_ready", "rejected"},
    "processing": {"report_ready", "delivered", "completed", "failed"},
    "report_ready": {"delivered", "completed"},
    "delivered": {"completed", "delivered"},  # delivered -> delivered allowed for corrected report versions
    "completed": set(),                       # terminal state
    "rejected": {"pending_collection", "collected"},
    "failed": {"pending_collection", "collected"},
    "cancelled": set(),                       # terminal state
}


def validate_sample_transition(current_status: str, target_status: str) -> None:
    """Enforce allowed FSM state transitions for physical specimens."""
    if not current_status or current_status == target_status:
        return
    allowed = ALLOWED_SAMPLE_TRANSITIONS.get(current_status, set())
    if target_status not in allowed:
        raise ValueError(
            f"Invalid sample state transition: '{current_status}' → '{target_status}'. "
            f"Allowed transitions from '{current_status}': {sorted(list(allowed)) or 'None (Terminal)'}"
        )


def _rows(result) -> List[dict]:
    """Coerce a Supabase response into a plain list of dicts.

    The client returns loosely-typed JSON, so normalising once here keeps every
    caller free of defensive `or []` / index guards.
    """
    data = getattr(result, "data", None) or []
    return [dict(r) for r in data if isinstance(r, dict)]


def _first(result) -> dict:
    """First row of a Supabase response, or {} when empty."""
    rows = _rows(result)
    return rows[0] if rows else {}


class SampleService:
    """Chain-of-custody operations for collected specimens."""

    # ── Barcode ───────────────────────────────────────────────────────────

    @staticmethod
    def generate_barcode(max_attempts: int = 6) -> str:
        """
        Mint a unique, human-readable barcode: CMX-260725-4F9C21.

        The date segment makes a tube identifiable at a glance during a manual
        lab reconciliation; the random tail avoids collisions. Uniqueness is
        enforced by the database, so a collision here is retried rather than
        trusted.
        """
        stamp = datetime.now(timezone.utc).strftime("%y%m%d")
        for _ in range(max_attempts):
            tail = "".join(random.choices("0123456789ABCDEF", k=6))
            candidate = f"{BARCODE_PREFIX}-{stamp}-{tail}"
            if not SampleService._barcode_exists(candidate):
                return candidate
        # Fall back to a UUID tail, which is effectively collision-free.
        return f"{BARCODE_PREFIX}-{stamp}-{uuid.uuid4().hex[:10].upper()}"

    @staticmethod
    def _barcode_exists(barcode: str) -> bool:
        if not supabase:
            return False
        try:
            found = _rows(
                supabase.table("samples")
                .select("id")
                .eq("barcode", barcode)
                .limit(1)
                .execute()
            )
            return bool(found)
        except Exception:
            return False

    # ── Custody log ───────────────────────────────────────────────────────

    @staticmethod
    def _log_event(
        sample_id: str,
        event: str,
        actor_id: Optional[str] = None,
        actor_role: str = "",
        lat: Optional[float] = None,
        lng: Optional[float] = None,
        photo_url: str = "",
        notes: str = "",
    ) -> None:
        """Append to the immutable custody log. Raises on failure to guarantee custody integrity."""
        if not supabase:
            return
        supabase.table("sample_events").insert({
            "id": str(uuid.uuid4()),
            "sample_id": sample_id,
            "event": event,
            "actor_id": actor_id,
            "actor_role": actor_role,
            "lat": lat,
            "lng": lng,
            "photo_url": photo_url,
            "notes": notes,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }).execute()

    # ── Helpers ───────────────────────────────────────────────────────────

    @staticmethod
    def _phlebo_profile(user_id: str) -> dict:
        """Phlebotomist row for the given user, or {} if absent."""
        if not supabase:
            return {}
        try:
            res = (
                supabase.table("phlebotomists")
                .select("*")
                .eq("user_id", user_id)
                .limit(1)
                .execute()
            )
            return _first(res)
        except Exception as e:
            logger.error(f"phlebo lookup failed for {user_id}: {e}")
            return {}

    @staticmethod
    def _org_display_name(org_user_id: str) -> str:
        """Diagnostic centre's trading name, for patient-facing messages."""
        if not supabase or not org_user_id:
            return "the diagnostic centre"
        try:
            res = (
                supabase.table("organizations")
                .select("organization_name")
                .eq("user_id", org_user_id)
                .limit(1)
                .execute()
            )
            row = _first(res)
            if row.get("organization_name"):
                return str(row["organization_name"])
        except Exception:
            pass
        try:
            row = _first(
                supabase.table("users").select("full_name").eq("id", org_user_id).limit(1).execute()
            )
            if row.get("full_name"):
                return str(row["full_name"])
        except Exception:
            pass
        return "the diagnostic centre"

    # ── Home lab ──────────────────────────────────────────────────────────

    @staticmethod
    def get_home_lab(phlebotomist_user_id: str) -> dict:
        """Where this collector submits their tubes at the end of a run.

        Two linkages exist and only one of them was ever read here. A
        collector attached to a CallMedex processing centre by an admin
        (`phlebotomists.processing_center_id`) had no `home_lab_org_user_id`
        at all, so this returned nulls, the dashboard fell back to a typed-in
        hub name, and `request_handover` refused the submission outright with
        "No destination diagnostic centre". The processing centre IS the
        destination in that model; report it.
        """
        profile = SampleService._phlebo_profile(phlebotomist_user_id)
        if not profile or not profile.get("processing_center_id"):
            try:
                from app.services.dispatch_engine import UniversalDispatchEngine
                UniversalDispatchEngine._ensure_processing_centre(phlebotomist_user_id)
                profile = SampleService._phlebo_profile(phlebotomist_user_id)
            except Exception as e:
                logger.warning(f"Could not auto-bind centre in get_home_lab: {e}")

        lab_id = profile.get("home_lab_org_user_id")
        centre = SampleService._processing_centre(profile.get("processing_center_id"))
        return {
            "home_lab_org_user_id": lab_id,
            "home_lab_name": SampleService._org_display_name(lab_id) if lab_id else None,
            "processing_center_id": centre.get("id"),
            "processing_center_name": centre.get("name"),
            "processing_center_code": centre.get("code"),
            "processing_center_city": centre.get("city"),
            "processing_center_address": centre.get("address"),
            # What the collector's UI should show as "submit to".
            "destination_kind": (
                "processing_center" if centre.get("id")
                else "organization" if lab_id
                else None
            ),
        }

    @staticmethod
    def _processing_centre(centre_id: Optional[str]) -> dict:
        """Public-safe fields of a processing centre, or {}. Never raises.

        Deliberately excludes partner_lab_name / partner_lab_reference — those
        are internal-only per the centre schema and must not reach a provider
        payload.
        """
        if not supabase or not centre_id:
            return {}
        try:
            return _first(
                supabase.table("processing_centers")
                .select("id, code, name, city, address, status")
                .eq("id", centre_id).limit(1).execute()
            )
        except Exception as e:
            logger.warning(f"processing centre lookup failed for {centre_id}: {e}")
            return {}

    @staticmethod
    def _authorise_collection(
        phlebotomist_user_id: str,
        claimed_patient_id: Optional[str],
        dispatch_request_id: Optional[str],
        allow_unlinked: bool = False,
    ) -> tuple:
        """
        Decide whether this collector may file a tube, and for which patient.

        Returns (allowed, patient_id, reason).

        The patient is taken from the dispatch record, never from the request
        body, so a tampered or mistaken patient_id cannot attach a specimen to
        someone else's health record. `allow_unlinked` is the admin escape hatch
        for back-office corrections and walk-ins.
        """
        if dispatch_request_id:
            dispatch = _first(
                supabase.table("dispatch_requests")
                .select("id, patient_id, booking_id, assigned_provider_id, status")
                .eq("id", dispatch_request_id)
                .limit(1)
                .execute()
            )
            if not dispatch:
                return False, None, "That dispatch does not exist."
            if dispatch.get("assigned_provider_id") != phlebotomist_user_id:
                return False, None, "That run is not assigned to you."

            if dispatch.get("booking_id"):
                bk = _first(
                    supabase.table("bookings")
                    .select("id, status, payment_status, payment_method")
                    .eq("id", dispatch["booking_id"])
                    .limit(1)
                    .execute()
                )
                if bk:
                    from app.services.payment_controls import is_booking_payment_access_allowed
                    ok, reason = is_booking_payment_access_allowed(bk)
                    if not ok:
                        return False, None, reason

            # A tube may only be filed once the patient has verified the
            # collector's OTP (dispatch status becomes "in_progress" only via
            # that check). Later tubes on the same run, or a resubmission
            # after the run is marked complete, are still fine — but nothing
            # earlier proves the collector actually arrived.
            collection_ready_statuses = {"in_progress", "completed", "sample_collected"}
            if dispatch.get("status") not in collection_ready_statuses:
                return False, None, (
                    "OTP verification is required before recording a collection. "
                    "Ask the patient for their code and verify it first."
                )

            true_patient = dispatch.get("patient_id")
            if claimed_patient_id and claimed_patient_id != true_patient:
                # Surface the mismatch rather than silently overriding it: a
                # disagreement here means the app sent the wrong run or the wrong
                # patient, and either way the collector should re-check.
                return False, None, (
                    "Patient does not match that run. Re-select the run and try again."
                )
            return True, true_patient, ""

        if allow_unlinked:
            if not claimed_patient_id:
                return False, None, "A patient is required."
            return True, claimed_patient_id, ""

        return False, None, (
            "Select the run this tube belongs to. Samples must be linked to a "
            "dispatch assigned to you."
        )

    # ── 1. Collection ─────────────────────────────────────────────────────

    @staticmethod
    async def collect(
        phlebotomist_user_id: str,
        patient_id: Optional[str] = None,
        booking_id: Optional[str] = None,
        dispatch_request_id: Optional[str] = None,
        barcode: Optional[str] = None,
        sample_type: str = "blood",
        container_type: str = "",
        test_names: Optional[List[str]] = None,
        lat: Optional[float] = None,
        lng: Optional[float] = None,
        photo_url: str = "",
        destination_org_user_id: Optional[str] = None,
        notes: str = "",
        allow_unlinked: bool = False,
    ) -> dict:
        """
        Register a tube collected at the patient's side.

        `barcode` may be supplied by a scanner; when absent one is minted. The
        destination defaults to the phlebotomist's home lab and may be overridden
        when the booking belongs to a different partner centre.

        The caller must reference a dispatch assigned to them, and the patient is
        derived from that dispatch rather than trusted from the request body.
        Without this, a collector could file a specimen — and in turn a lab report
        — against an arbitrary patient's ABHA-linked record.
        """
        if not supabase:
            return {"success": False, "message": "Database not configured"}

        allowed, patient_id, why = SampleService._authorise_collection(
            phlebotomist_user_id, patient_id, dispatch_request_id, allow_unlinked
        )
        if not allowed:
            return {"success": False, "message": why}

        profile = SampleService._phlebo_profile(phlebotomist_user_id)
        destination = destination_org_user_id or profile.get("home_lab_org_user_id")

        # P1-11: Populate processing_center_id from parent booking (falling back
        # to the collector's bound processing centre) and derive tube code when
        # possible so manually registered tubes appear cleanly in the PC queue.
        processing_center_id = None
        if booking_id:
            try:
                bk_row = _first(
                    supabase.table("bookings")
                    .select("processing_center_id")
                    .eq("id", booking_id)
                    .limit(1)
                    .execute()
                )
                processing_center_id = bk_row.get("processing_center_id")
            except Exception as e:
                logger.warning(f"Could not resolve booking processing_center_id for {booking_id}: {e}")
        if not processing_center_id:
            processing_center_id = profile.get("processing_center_id")

        expected_tube_type_code = SampleService._derive_tube_type_code(container_type)

        barcode = (barcode or "").strip().upper() or SampleService.generate_barcode()

        sample_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        record = {
            "id": sample_id,
            "barcode": barcode,
            "booking_id": booking_id,
            "dispatch_request_id": dispatch_request_id,
            "patient_id": patient_id,
            "phlebotomist_user_id": phlebotomist_user_id,
            "destination_org_user_id": destination,
            "processing_center_id": processing_center_id,
            "sample_type": sample_type,
            "container_type": container_type,
            "test_names": test_names or [],
            "status": "collected",
            "collected_at": now,
            "collection_lat": lat,
            "collection_lng": lng,
            "collection_photo_url": photo_url,
            "notes": notes,
        }
        if expected_tube_type_code:
            record["expected_tube_type_code"] = expected_tube_type_code
            record["tube_type_code"] = expected_tube_type_code

        try:
            supabase.table("samples").insert(record).execute()
        except Exception as e:
            if "23505" in str(e) or "duplicate key" in str(e).lower():
                return {
                    "success": False,
                    "message": f"Barcode {barcode} is already registered to another sample.",
                }
            # Fallback if derived expected_tube_type_code violates an FK in tube_types
            if expected_tube_type_code and ("tube_type_code" in str(e) or "23503" in str(e)):
                record.pop("expected_tube_type_code", None)
                record.pop("tube_type_code", None)
                supabase.table("samples").insert(record).execute()
            else:
                logger.error(f"sample collect failed: {e}")
                return {"success": False, "message": f"Failed to register sample: {e}"}

        SampleService._log_event(
            sample_id, "collected",
            actor_id=phlebotomist_user_id, actor_role="phlebotomist",
            lat=lat, lng=lng, photo_url=photo_url,
            notes=notes or f"Collected {sample_type}",
        )

        # Auto-decrement stock (best-effort, never blocks).
        # Per-tube decrement happens in the scan-tube path where the tube type
        # is known; here we only decrement per-collection consumables.
        decrement_for_collection(phlebotomist_user_id, "")

        return {
            "success": True,
            "message": f"Sample {barcode} registered.",
            "sample_id": sample_id,
            "barcode": barcode,
            "destination_org_user_id": destination,
            "processing_center_id": processing_center_id,
            "has_destination": bool(destination or processing_center_id),
        }

    @staticmethod
    def _derive_tube_type_code(container_type: Optional[str]) -> Optional[str]:
        """Match a free-text container description to an active tube_types.code if unique."""
        raw = (container_type or "").strip().lower()
        if not raw or not supabase:
            return None
        try:
            tube_rows = _rows(
                supabase.table("tube_types")
                .select("code, name, cap_colour")
                .eq("is_active", True)
                .execute()
            )
            for t in tube_rows:
                code = str(t.get("code") or "").strip().lower()
                if code and raw == code:
                    return t["code"]
            for t in tube_rows:
                code = str(t.get("code") or "").strip().lower()
                name = str(t.get("name") or "").strip().lower()
                if (code and code in raw) or (name and name in raw):
                    return t["code"]
            keyword_map = (
                ("edta", "edta"),
                ("lavender", "edta"),
                ("purple", "edta"),
                ("sst", "sst"),
                ("gold", "sst"),
                ("fluoride", "fluoride"),
                ("grey", "fluoride"),
                ("gray", "fluoride"),
                ("citrate", "citrate"),
                ("light blue", "citrate"),
                ("blue", "citrate"),
                ("urine", "urine"),
            )
            for kw, target in keyword_map:
                if kw in raw:
                    for t in tube_rows:
                        if target in str(t.get("code") or "").lower():
                            return t["code"]
        except Exception:
            pass
        return None

    # ── 2. Handover request ───────────────────────────────────────────────

    @staticmethod
    async def request_handover(
        phlebotomist_user_id: str,
        sample_ids: List[str],
        destination_org_user_id: Optional[str] = None,
        notes: str = "",
    ) -> dict:
        """
        Submit a batch of tubes to a diagnostic centre for verification.

        Only tubes the caller collected and that are still in hand may be
        submitted, so a tube cannot be handed over twice or by someone else.
        """
        if not supabase:
            return {"success": False, "message": "Database not configured"}
        if not sample_ids:
            return {"success": False, "message": "No samples selected"}

        # A collector posted to a CallMedex processing centre submits THERE.
        # `sample_handovers` addresses an organization user, which such a
        # collector does not have, so this used to dead-end at "No destination
        # diagnostic centre" and their whole day's run could not be filed.
        if not destination_org_user_id:
            profile = SampleService._phlebo_profile(phlebotomist_user_id)
            if profile.get("processing_center_id") and not profile.get("home_lab_org_user_id"):
                return SampleService.submit_run_to_centre(
                    phlebotomist_user_id, sample_ids=sample_ids, notes=notes,
                )

        try:
            owned = _rows(
                supabase.table("samples")
                .select("*")
                .eq("phlebotomist_user_id", phlebotomist_user_id)
                .in_("id", sample_ids)
                .in_("status", list(SUBMITTABLE))
                .execute()
            )
        except Exception as e:
            logger.error(f"handover lookup failed: {e}")
            return {"success": False, "message": f"Failed to read samples: {e}"}

        if not owned:
            return {
                "success": False,
                "message": "None of the selected samples are in your possession and awaiting handover.",
            }

        profile = SampleService._phlebo_profile(phlebotomist_user_id)
        destination = (
            destination_org_user_id
            or profile.get("home_lab_org_user_id")
            or next((s.get("destination_org_user_id") for s in owned if s.get("destination_org_user_id")), None)
        )
        if not destination:
            return {
                "success": False,
                "message": "No destination diagnostic centre. Set your linked lab or choose one for this handover.",
            }

        handover_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        accepted_ids = [s["id"] for s in owned]

        try:
            supabase.table("sample_handovers").insert({
                "id": handover_id,
                "phlebotomist_user_id": phlebotomist_user_id,
                "destination_org_user_id": destination,
                "status": "pending",
                "sample_count": len(accepted_ids),
                "requested_at": now,
                "notes": notes,
            }).execute()

            supabase.table("samples").update({
                "status": "handover_requested",
                "handover_id": handover_id,
                "destination_org_user_id": destination,
            }).in_("id", accepted_ids).execute()
        except Exception as e:
            logger.error(f"handover create failed: {e}")
            return {"success": False, "message": f"Failed to create handover: {e}"}

        for sid in accepted_ids:
            SampleService._log_event(
                sid, "handover_requested",
                actor_id=phlebotomist_user_id, actor_role="phlebotomist",
                notes=f"Submitted to {SampleService._org_display_name(destination)}",
            )

        skipped = [sid for sid in sample_ids if sid not in accepted_ids]
        return {
            "success": True,
            "handover_id": handover_id,
            "submitted_count": len(accepted_ids),
            "skipped_count": len(skipped),
            "destination_org_user_id": destination,
            "destination_name": SampleService._org_display_name(destination),
            "message": (
                f"{len(accepted_ids)} sample(s) submitted to "
                f"{SampleService._org_display_name(destination)} for verification."
            ),
        }

    # ── 3. Centre verifies ────────────────────────────────────────────────

    @staticmethod
    async def respond_to_handover(
        handover_id: str,
        responder_user_id: str,
        accepted_sample_ids: List[str],
        rejected: Optional[dict] = None,
        notes: str = "",
    ) -> dict:
        """
        Diagnostic centre accepts and/or rejects each tube in a handover.

        `rejected` maps sample_id -> reason. Accepting credits the collecting
        phlebotomist's wallet (part-time only); rejecting pays nothing, which is
        the MOU's deduction clause for contamination, leakage or delay.

        The patient is notified per accepted sample, naming the centre.
        """
        if not supabase:
            return {"success": False, "message": "Database not configured"}

        rejected = rejected or {}

        try:
            handovers = _rows(
                supabase.table("sample_handovers")
                .select("*")
                .eq("id", handover_id)
                .limit(1)
                .execute()
            )
        except Exception as e:
            return {"success": False, "message": f"Failed to read handover: {e}"}

        if not handovers:
            return {"success": False, "message": "Handover not found"}
        handover = handovers[0]

        if handover["destination_org_user_id"] != responder_user_id:
            return {"success": False, "message": "This handover was not sent to your centre."}
        if handover["status"] != "pending":
            return {"success": False, "message": f"Handover already {handover['status']}."}

        try:
            samples = _rows(
                supabase.table("samples")
                .select("*")
                .eq("handover_id", handover_id)
                .execute()
            )
        except Exception as e:
            return {"success": False, "message": f"Failed to read samples: {e}"}

        by_id = {s["id"]: s for s in samples}
        accepted = [sid for sid in accepted_sample_ids if sid in by_id]
        refused = [sid for sid in rejected if sid in by_id]

        # Anything the centre did not explicitly rule on stays with the batch
        # decision: silence on a tube means it was accepted alongside the rest.
        unaddressed = [sid for sid in by_id if sid not in accepted and sid not in refused]
        accepted.extend(unaddressed)

        now = datetime.now(timezone.utc).isoformat()
        centre_name = SampleService._org_display_name(responder_user_id)

        if accepted:
            try:
                supabase.table("samples").update({
                    "status": "received",
                    "received_at": now,
                    "received_by": responder_user_id,
                }).in_("id", accepted).execute()
            except Exception as e:
                logger.error(f"accept update failed: {e}")
                return {"success": False, "message": f"Failed to accept samples: {e}"}

        for sid in refused:
            reason = (rejected.get(sid) or "").strip() or "Rejected on inspection"
            try:
                supabase.table("samples").update({
                    "status": "rejected",
                    "rejection_reason": reason,
                    "received_by": responder_user_id,
                }).eq("id", sid).execute()
            except Exception as e:
                logger.error(f"reject update failed for {sid}: {e}")

        for sid in accepted:
            SampleService._log_event(
                sid, "received", actor_id=responder_user_id,
                actor_role="organization", notes=f"Accepted by {centre_name}",
            )
        for sid in refused:
            SampleService._log_event(
                sid, "rejected", actor_id=responder_user_id, actor_role="organization",
                notes=rejected.get(sid) or "Rejected on inspection",
            )

        status = (
            "accepted" if not refused
            else "rejected" if not accepted
            else "partially_accepted"
        )
        try:
            supabase.table("sample_handovers").update({
                "status": status,
                "accepted_count": len(accepted),
                "rejected_count": len(refused),
                "responded_at": now,
                "responded_by": responder_user_id,
                "rejection_reason": "; ".join(
                    f"{by_id[s]['barcode']}: {rejected[s]}" for s in refused
                )[:1000],
                "notes": notes or handover.get("notes", ""),
            }).eq("id", handover_id).execute()
        except Exception as e:
            logger.error(f"handover status update failed: {e}")

        payout = SampleService._credit_for_accepted(
            handover["phlebotomist_user_id"], accepted, by_id, responder_user_id
        )
        await SampleService._notify_patients_received(accepted, by_id, centre_name)
        SampleService._advance_dispatches(accepted, by_id)

        return {
            "success": True,
            "handover_id": handover_id,
            "status": status,
            "accepted_count": len(accepted),
            "rejected_count": len(refused),
            "payout": payout,
            "message": (
                f"{len(accepted)} sample(s) received"
                + (f", {len(refused)} rejected" if refused else "")
                + "."
            ),
        }

    # ── Payout, notification, dispatch closure ────────────────────────────

    @staticmethod
    def _credit_for_accepted(
        phlebotomist_user_id: str,
        accepted_ids: List[str],
        by_id: dict,
        responder_user_id: str,
    ) -> dict:
        """
        Credit the collecting phlebotomist for each accepted tube.

        Part-time phlebotomists carry a per-collection rate (Rs150 by default);
        full-time are salaried and carry 0, so `WalletService.credit` no-ops.
        Credits are keyed to the sample, so a retried acceptance cannot double-pay.

        Also settles any pending upsell incentives for the accepted bookings.
        Full-time phlebos still earn upsell incentives (they are sales incentives,
        not collection pay).
        """
        if not phlebotomist_user_id or not accepted_ids:
            return {"credited": 0, "amount": 0.0}

        profile = SampleService._phlebo_profile(phlebotomist_user_id)
        rate = float(profile.get("per_collection_rate") or 0.0)

        credited = 0
        per_collection_amt = 0.0
        if rate > 0:
            for sid in accepted_ids:
                sample = by_id.get(sid, {})
                result = WalletService.credit(
                    provider_user_id=phlebotomist_user_id,
                    amount=rate,
                    reason="collection_payout",
                    sample_id=sid,
                    booking_id=sample.get("booking_id"),
                    notes=f"Verified collection {sample.get('barcode', '')}",
                    created_by=responder_user_id,
                )
                if result.get("success") and not result.get("duplicate"):
                    credited += 1
            per_collection_amt = round(credited * rate, 2)

        # Settle upsell incentives — runs for both part-time and full-time.
        incentive_count = SampleService._settle_incentives_for_accepted(
            phlebotomist_user_id, accepted_ids, by_id, responder_user_id,
        )

        result = {
            "credited": credited,
            "rate": rate,
            "amount": per_collection_amt,
            "incentives_settled": incentive_count,
        }
        if rate <= 0:
            result["note"] = "Salaried phlebotomist — no per-collection accrual."
        return result

    @staticmethod
    def _settle_incentives_for_accepted(
        phlebotomist_user_id: str,
        accepted_ids: List[str],
        by_id: dict,
        responder_user_id: str,
    ) -> int:
        """
        Settle any pending incentive_ledger rows for the accepted samples' bookings.

        Looks up pending incentives linked to the same booking(s) and credits
        the phlebotomist's wallet. Idempotent: only processes rows where
        status = 'pending'; flips to 'credited' after settling.
        """
        if not supabase or not accepted_ids:
            return 0

        # Collect unique booking_ids from accepted samples.
        booking_ids = list({
            by_id[sid].get("booking_id") for sid in accepted_ids
            if by_id.get(sid, {}).get("booking_id")
        })
        if not booking_ids:
            return 0

        try:
            pending = _rows(
                supabase.table("incentive_ledger")
                .select("*")
                .in_("booking_id", booking_ids)
                .eq("provider_user_id", phlebotomist_user_id)
                .eq("status", "pending")
                .execute()
            )
        except Exception:
            logger.info("incentive_ledger table not available — skipping incentive settlement.")
            return 0

        if not pending:
            return 0

        settled = 0
        for entry in pending:
            reward = float(entry.get("reward_amount", 0))
            if reward <= 0:
                continue

            # Pick a sample_id from the accepted ones for this booking.
            booking_id = entry.get("booking_id")
            sample_id = None
            for sid in accepted_ids:
                if by_id.get(sid, {}).get("booking_id") == booking_id:
                    sample_id = sid
                    break

            # Credit the wallet. The unique index on (sample_id, reason) for
            # credits guards against double-pay on retry. Since multiple
            # incentives can share the same sample, we use the incentive_ledger
            # id as a pseudo-sample_id to keep the index unique per incentive.
            result = WalletService.credit(
                provider_user_id=phlebotomist_user_id,
                amount=reward,
                reason="incentive",
                sample_id=entry["id"],  # use incentive_ledger id as unique key
                booking_id=booking_id,
                notes=f"Upsell incentive — booking_test {entry.get('notes', '')}",
                created_by=responder_user_id,
            )
            if not result.get("success"):
                logger.error("Failed to credit incentive %s: %s", entry["id"], result.get("message"))
                continue

            # Flip status to credited (idempotent guard: only pending rows are fetched).
            try:
                supabase.table("incentive_ledger").update({
                    "status": "credited",
                    "credited_at": datetime.now(timezone.utc).isoformat(),
                    "wallet_transaction_id": result.get("transaction_id"),
                    "sample_id": sample_id,
                }).eq("id", entry["id"]).execute()
            except Exception as e:
                logger.error("Failed to update incentive_ledger %s: %s", entry["id"], e)
                continue

            settled += 1

        return settled

    @staticmethod
    async def _notify_patients_received(accepted_ids: List[str], by_id: dict, centre_name: str) -> None:
        """Tell each patient, by name of centre, that their sample arrived."""
        if not accepted_ids:
            return
        try:
            from app.services.notification_engine import NotificationEngine
        except Exception:
            return

        for sid in accepted_ids:
            sample = by_id.get(sid) or {}
            patient_id = sample.get("patient_id")
            if not patient_id:
                continue
            barcode = sample.get("barcode", "")
            try:
                await NotificationEngine.send(
                    user_id=patient_id,
                    channel="in_app",
                    title="Sample received by the lab",
                    body=(
                        f"{centre_name} has received your sample ({barcode}) and "
                        f"has begun processing. Your report will appear here once ready."
                    ),
                    data={"sample_id": sid, "barcode": barcode, "centre": centre_name},
                )
            except Exception as e:
                logger.error(f"patient notify failed for sample {sid}: {e}")

    @staticmethod
    def _advance_dispatches(accepted_ids: List[str], by_id: dict) -> None:
        """
        Close out the dispatch once its samples reach the lab.

        `samples_delivered_to_lab` already exists in the dispatch_requests status
        constraint but nothing wrote it until now.
        """
        if not supabase or not accepted_ids:
            return
        dispatch_ids = {
            by_id[sid].get("dispatch_request_id")
            for sid in accepted_ids
            if by_id.get(sid, {}).get("dispatch_request_id")
        }
        for did in dispatch_ids:
            try:
                supabase.table("dispatch_requests").update({
                    "status": "samples_delivered_to_lab",
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                }).eq("id", did).execute()
            except Exception as e:
                logger.error(f"dispatch advance failed for {did}: {e}")

    # ── 4. Report ─────────────────────────────────────────────────────────

    @staticmethod
    async def upload_report(
        sample_id: str,
        uploader_user_id: str,
        report_url: str,
        notes: str = "",
        processing_center_id: Optional[str] = None,
    ) -> dict:
        """Attach the finished report to a received sample and notify the patient.

        Ownership check: if *processing_center_id* is provided the sample's
        ``processing_center_id`` must match it (PC report-upload path); otherwise
        the sample's ``destination_org_user_id`` must match *uploader_user_id*
        (diagnostic centre path).  Both paths share the same status transition
        (``report_ready``) and patient notification.
        """
        if not supabase:
            return {"success": False, "message": "Database not configured"}

        try:
            rows = _rows(supabase.table("samples").select("*").eq("id", sample_id).limit(1).execute())
        except Exception as e:
            return {"success": False, "message": f"Failed to read sample: {e}"}
        if not rows:
            return {"success": False, "message": "Sample not found"}

        sample = rows[0]

        # Ownership: PC path or org path
        if processing_center_id:
            if sample.get("processing_center_id") != processing_center_id:
                return {"success": False, "message": "This sample does not belong to your processing centre."}
            # PC samples may be in verified/batched/sent_to_lab
            if sample.get("status") not in ("received", "processing", "verified", "batched", "sent_to_lab"):
                return {
                    "success": False,
                    "message": f"Cannot publish a report for a sample that is '{sample.get('status')}'.",
                }
        else:
            if sample.get("destination_org_user_id") != uploader_user_id:
                return {"success": False, "message": "This sample was not delivered to your centre."}
            if sample.get("status") not in ("received", "processing"):
                return {
                    "success": False,
                    "message": f"Cannot publish a report for a sample that is '{sample.get('status')}'.",
                }

        now = datetime.now(timezone.utc).isoformat()
        try:
            supabase.table("samples").update({
                "status": "report_ready",
                "report_url": report_url,
                "report_uploaded_at": now,
            }).eq("id", sample_id).execute()
        except Exception as e:
            return {"success": False, "message": f"Failed to save report: {e}"}

        SampleService._log_event(
            sample_id, "report_uploaded", actor_id=uploader_user_id,
            actor_role="organization", notes=notes or "Report published",
        )

        centre_name = SampleService._org_display_name(uploader_user_id)
        # If this is a processing-centre report upload, use the centre's
        # name from the processing_centers table instead of the staff
        # member's personal name.
        if processing_center_id:
            try:
                pc_rows = _rows(
                    supabase.table("processing_centers")
                    .select("name")
                    .eq("id", processing_center_id)
                    .limit(1)
                    .execute()
                )
                if pc_rows and pc_rows[0].get("name"):
                    centre_name = str(pc_rows[0]["name"])
            except Exception:
                pass  # fall through to the already-resolved centre_name
        try:
            from app.services.notification_engine import NotificationEngine
            from app.services.push import CHANNEL_APPOINTMENTS
            # The report is the whole point of the journey — an in-app row the
            # patient only sees if they happen to reopen the dashboard is not
            # delivery. Push and email it too.
            await NotificationEngine.send_multi(
                user_id=sample["patient_id"],
                channels=["in_app", "push", "email"],
                title="Your report is ready",
                body=f"{centre_name} has published your report for sample {sample.get('barcode', '')}.",
                data={
                    "sample_id": sample_id,
                    "report_url": report_url,
                    "channel_id": CHANNEL_APPOINTMENTS,
                },
            )
        except Exception as e:
            logger.error(f"report notify failed for {sample_id}: {e}")

        # Credit the receiving Diagnostic Organization ONCE per completed booking
        # (never double-credits the phlebotomist — collection_payout stays separate).
        org_payout = None
        if sample.get("booking_id"):
            try:
                from app.services.wallet_accrual import accrue_lab_booking_completion
                org_payout = accrue_lab_booking_completion(
                    sample.get("booking_id"),
                    sample=sample,
                    actor_id=uploader_user_id,
                )
            except Exception as acc_err:
                logger.error(f"Diagnostic org wallet accrual failed for sample {sample_id}: {acc_err}")

        out = {"success": True, "message": "Report published.", "sample_id": sample_id}
        if org_payout is not None:
            out["payout"] = org_payout
        return out

    # ── Reads ─────────────────────────────────────────────────────────────

    @staticmethod
    def list_for_phlebotomist(phlebotomist_user_id: str, statuses: Optional[List[str]] = None) -> list:
        """Tubes currently attributable to this phlebotomist."""
        if not supabase:
            return []
        try:
            query = (
                supabase.table("samples")
                .select("*")
                .eq("phlebotomist_user_id", phlebotomist_user_id)
                .order("collected_at", desc=True)
            )
            if statuses:
                query = query.in_("status", statuses)
            return _rows(query.limit(200).execute())
        except Exception as e:
            logger.error(f"list_for_phlebotomist failed: {e}")
            return []

    @staticmethod
    def list_incoming_handovers(org_user_id: str, status: str = "pending") -> list:
        """Handover batches awaiting this centre's verification, with their tubes."""
        if not supabase:
            return []
        try:
            handovers = _rows(
                supabase.table("sample_handovers")
                .select("*")
                .eq("destination_org_user_id", org_user_id)
                .eq("status", status)
                .order("requested_at", desc=True)
                .limit(100)
                .execute()
            )
        except Exception as e:
            logger.error(f"list_incoming_handovers failed: {e}")
            return []

        for h in handovers:
            try:
                h["samples"] = _rows(
                    supabase.table("samples")
                    .select("id, barcode, sample_type, container_type, test_names, collected_at, patient_id, status")
                    .eq("handover_id", h["id"])
                    .execute()
                )
            except Exception:
                h["samples"] = []
            try:
                h["phlebotomist"] = _first(
                    supabase.table("users")
                    .select("full_name, mobile")
                    .eq("id", h["phlebotomist_user_id"])
                    .limit(1)
                    .execute()
                )
            except Exception:
                h["phlebotomist"] = {}
        return handovers

    @staticmethod
    def get_custody_trail(sample_id: str) -> dict:
        """Full custody history for one tube — the patient-facing tracking view."""
        if not supabase:
            return {}
        try:
            rows = _rows(supabase.table("samples").select("*").eq("id", sample_id).limit(1).execute())
            if not rows:
                return {}
            sample = rows[0]
            sample["events"] = _rows(
                supabase.table("sample_events")
                .select("*")
                .eq("sample_id", sample_id)
                .order("created_at", desc=False)
                .execute()
            )
            if sample.get("destination_org_user_id"):
                sample["destination_name"] = SampleService._org_display_name(
                    sample["destination_org_user_id"]
                )
            return sample
        except Exception as e:
            logger.error(f"get_custody_trail failed for {sample_id}: {e}")
            return {}

    # ── Run submission to the processing centre ───────────────────────────
    @staticmethod
    def submit_run_to_centre(
        phlebotomist_user_id: str,
        sample_ids: Optional[List[str]] = None,
        notes: str = "",
    ) -> dict:
        """Mark this collector's tubes as in transit to their processing centre.

        This step did not exist. `collected` was written when the barcode was
        scanned at the doorstep and nothing ever moved it on, so the centre had
        no signal that a run was inbound — the tubes only appeared once someone
        happened to scan them at the intake desk. `in_transit` is already a
        legal FSM transition out of `collected` and is already accepted by
        `/api/pc/verify-incoming-barcode`, so this closes the loop without
        touching intake at all.

        Idempotent: tubes already in transit or already received are reported,
        not re-written.
        """
        if not supabase:
            return {"success": False, "message": "Database unavailable."}

        profile = SampleService._phlebo_profile(phlebotomist_user_id)
        centre_id = profile.get("processing_center_id")

        try:
            query = (
                supabase.table("samples")
                .select("id, status, barcode, processing_center_id")
                .eq("phlebotomist_user_id", phlebotomist_user_id)
                .eq("status", "collected")
            )
            if sample_ids:
                query = query.in_("id", sample_ids)
            owned = _rows(query.execute())
        except Exception as e:
            logger.error(f"submit_run lookup failed for {phlebotomist_user_id}: {e}")
            return {"success": False, "message": f"Could not read your samples: {e}"}

        if not owned:
            return {
                "success": False,
                "message": "No collected tubes are waiting in your possession.",
            }

        if not centre_id:
            # A collector the centre removed (or paused and unbound) mid-run
            # must still be able to return tubes already in hand to the centre
            # that provisioned them; otherwise those samples are stranded.
            tube_centres = {o.get("processing_center_id") for o in owned if o.get("processing_center_id")}
            if len(tube_centres) == 1:
                centre_id = tube_centres.pop()
            else:
                return {
                    "success": False,
                    "message": (
                        "You are not attached to a processing centre yet. "
                        "Ask your centre admin to add you before submitting a run."
                    ),
                }

        # A tube provisioned for another centre must not be walked into this
        # one — its booking, its report route and its billing all sit there.
        mismatched = [s for s in owned
                      if s.get("processing_center_id")
                      and s["processing_center_id"] != centre_id]
        movable = [s for s in owned if s not in mismatched]
        if not movable:
            # Name the tubes. "Hand those over elsewhere" without saying which
            # ones leaves the collector holding an unlabelled problem.
            return {
                "success": False,
                "message": (
                    "Every selected tube belongs to a different processing "
                    "centre. Hand those over at the centre that provisioned them."
                ),
                "submitted_count": 0,
                "submitted_sample_ids": [],
                "skipped_other_centre": [s["barcode"] for s in mismatched],
            }

        moved: List[str] = []
        for sample in movable:
            try:
                validate_sample_transition(sample.get("status", ""), "in_transit")
            except ValueError:
                continue
            try:
                # The .eq("status", "collected") guard makes a double-tap a
                # no-op rather than a second custody event on a tube the
                # centre has already received.
                supabase.table("samples").update(
                    {"status": "in_transit"}
                ).eq("id", sample["id"]).eq("status", "collected").execute()
            except Exception as e:
                logger.error(f"submit_run update failed for {sample['id']}: {e}")
                continue
            moved.append(sample["id"])
            try:
                SampleService._log_event(
                    sample["id"], "in_transit",
                    actor_id=phlebotomist_user_id, actor_role="phlebotomist",
                    notes=notes or "Run submitted to processing centre",
                )
            except Exception as e:
                # The tube has already moved; a lost custody line is a gap to
                # surface loudly, not a reason to abort the rest of the run.
                logger.error(f"custody event write failed for {sample['id']}: {e}")

        centre = SampleService._processing_centre(centre_id)

        # Tell the centre a run is inbound — the point of this step. Best
        # effort: the tubes have already moved and the intake scan works
        # without it.
        if moved:
            try:
                from app.services.roster import _notify_in_app
                collector = (_first(
                    supabase.table("users").select("full_name")
                    .eq("id", phlebotomist_user_id).limit(1).execute()
                ).get("full_name")) or "A phlebotomist"
                for staff in _rows(
                    supabase.table("processing_center_staff").select("user_id")
                    .eq("processing_center_id", centre_id).eq("is_active", True).execute()
                ):
                    _notify_in_app(
                        staff["user_id"],
                        "Sample run on its way",
                        f"{collector} submitted {len(moved)} tube(s). Scan them at intake to receive and verify.",
                        {"type": "run_submitted", "processing_center_id": centre_id,
                         "sample_ids": moved, "phlebotomist_user_id": phlebotomist_user_id},
                    )
            except Exception as e:
                logger.error(f"run-submitted notification failed for centre {centre_id}: {e}")

        return {
            "success": bool(moved),
            "message": (
                f"{len(moved)} tube(s) submitted to {centre.get('name') or 'your processing centre'}."
                if moved else "Nothing could be submitted — please retry."
            ),
            "submitted_count": len(moved),
            "submitted_sample_ids": moved,
            "skipped_other_centre": [s["barcode"] for s in mismatched],
            "processing_center_id": centre_id,
            "processing_center_name": centre.get("name"),
        }
