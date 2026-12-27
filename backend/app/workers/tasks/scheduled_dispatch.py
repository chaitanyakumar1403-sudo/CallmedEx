"""
Same-day / near-term scheduled dispatch trigger.

Advance rostering (roster.py, run_advance_roster_for_all_centres) only ever
assigns TOMORROW's bookings, from a single evening pass. A booking made for
LATER THE SAME DAY — or for tomorrow but made after that evening's pass has
already run — falls into neither bucket: it isn't immediate (bookings.py
only live-dispatches on_demand|/reorder| slot bookings; commit d139443
deliberately stopped every other scheduled booking from firing a live ping
the instant it's booked, hours before the phlebotomist is actually needed),
and it isn't picked up by the roster pass either. Without this task, such a
booking would never reach a phlebotomist at all.

This runs frequently and fires a live dispatch for any CONFIRMED home
collection booking whose slot is now close enough to need a provider, and
that has no dispatch_requests row yet for any reason (roster pass didn't
cover it, booking was made too late in the day for it, etc).
"""
import asyncio
import logging
from datetime import datetime, timedelta, timezone

from app.workers.celery_app import celery_app
from app.database import supabase
from app.utils.db_helpers import _rows
from app.services.ops_alerts import OpsAlertService

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))

# How far ahead of the appointment to summon a phlebotomist. Long enough for
# realistic travel time, short enough that a booking for "later tonight"
# still doesn't page a provider hours before they're needed — the exact
# behaviour commit d139443 was written to stop at booking time.
LOOKAHEAD_MINUTES = 90
# Catches bookings this task missed a run for (worker downtime, deploy gap),
# without reaching back so far that a days-old stale row gets paged out of
# nowhere — that belongs to manual/ops follow-up instead.
GRACE_MINUTES = 180


@celery_app.task(
    name="app.workers.tasks.scheduled_dispatch.trigger_dispatch_for_upcoming_bookings",
    bind=True,
)
def trigger_dispatch_for_upcoming_bookings(self):
    if not supabase:
        logger.warning("trigger_dispatch_for_upcoming_bookings: DB unavailable, skipping")
        return {"checked": 0, "dispatched": 0}

    now_ist = datetime.now(IST)
    window_start = (now_ist - timedelta(minutes=GRACE_MINUTES)).strftime("%Y-%m-%dT%H:%M:%S+05:30")
    window_end = (now_ist + timedelta(minutes=LOOKAHEAD_MINUTES)).strftime("%Y-%m-%dT%H:%M:%S+05:30")

    try:
        candidates = _rows(
            supabase.table("bookings")
            .select(
                "id, patient_id, collection_lat, collection_lng, collection_city, "
                "collection_district, notes, selected_tests, processing_center_id, "
                "slot_start, slot_id"
            )
            .eq("booking_kind", "home_collection")
            .eq("status", "confirmed")
            .gte("slot_start", window_start)
            .lte("slot_start", window_end)
            .execute()
        )
    except Exception as e:
        logger.error(f"trigger_dispatch_for_upcoming_bookings: query failed: {e}")
        return {"checked": 0, "dispatched": 0}

    if not candidates:
        return {"checked": 0, "dispatched": 0}

    # on_demand|/reorder| bookings already get their dispatch attempt (plus
    # a dedicated retry queue on failure) at booking time in bookings.py —
    # re-triggering them here would race that retry path and could create a
    # second, duplicate dispatch_requests row for the same booking.
    candidates = [
        c for c in candidates
        if not str(c.get("slot_id") or "").startswith(("on_demand|", "reorder|"))
    ]
    if not candidates:
        return {"checked": 0, "dispatched": 0}

    booking_ids = [c["id"] for c in candidates]
    try:
        existing = _rows(
            supabase.table("dispatch_requests")
            .select("booking_id, status")
            .in_("booking_id", booking_ids)
            .execute()
        )
        # An advance job every rostered collector declined is parked as
        # needs_manual_assignment — and nothing manually assigns it. It must
        # not count as "dispatched", or the booking is never offered live and
        # the patient waits for a collector nobody is sending. Once the live
        # dispatch below exists, that row blocks re-dispatch as usual.
        already_dispatched = {
            r["booking_id"] for r in existing
            if r.get("booking_id") and r.get("status") != "needs_manual_assignment"
        }
    except Exception as e:
        logger.error(f"trigger_dispatch_for_upcoming_bookings: dispatch_requests check failed: {e}")
        already_dispatched = set()

    from app.services.dispatch_engine import UniversalDispatchEngine
    from app.services.roster import ensure_collection_coords

    dispatched = 0
    for booking in candidates:
        if booking["id"] in already_dispatched:
            continue

        if not ensure_collection_coords(booking):
            logger.warning(f"Booking {booking['id']} due for dispatch but has no coordinates; skipping.")
            OpsAlertService.create_alert(
                alert_type="scheduled_dispatch_missing_coordinates",
                entity_type="booking",
                entity_id=booking["id"],
                severity="warning",
                details={"slot_start": booking.get("slot_start")},
            )
            continue
        lat, lng = booking["collection_lat"], booking["collection_lng"]

        notes_raw = booking.get("notes") or ""
        address = (
            notes_raw.split("Collection address:")[-1].strip()
            if "Collection address:" in notes_raw
            else ", ".join(filter(None, [booking.get("collection_city"), booking.get("collection_district")]))
        )

        try:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                loop.run_until_complete(
                    UniversalDispatchEngine.create_dispatch(
                        patient_id=booking.get("patient_id"),
                        patient_lat=float(lat),
                        patient_lng=float(lng),
                        patient_address=address,
                        provider_type="phlebotomist",
                        service_subtype="home_collection",
                        booking_id=booking["id"],
                        notes=f"Home collection: {', '.join((booking.get('selected_tests') or [])[:3])}",
                        priority="normal",
                        processing_center_id=booking.get("processing_center_id"),
                    )
                )
            finally:
                loop.close()
            dispatched += 1
        except Exception as e:
            logger.error(f"Failed to trigger scheduled dispatch for booking {booking['id']}: {e}")
            OpsAlertService.create_alert(
                alert_type="scheduled_dispatch_failed",
                entity_type="booking",
                entity_id=booking["id"],
                severity="critical",
                details={"error": str(e), "slot_start": booking.get("slot_start")},
            )

    logger.info(
        f"trigger_dispatch_for_upcoming_bookings: {len(candidates)} candidates, "
        f"{dispatched} dispatched"
    )

    nurse_dispatched = _trigger_upcoming_nurse_dispatches(window_start, window_end)
    return {"checked": len(candidates), "dispatched": dispatched, "nurse_dispatched": nurse_dispatched}


def _trigger_upcoming_nurse_dispatches(window_start: str, window_end: str) -> int:
    """Safety net for scheduled nursing visits due within LOOKAHEAD_MINUTES.

    If a scheduled nursing visit (booked earlier today or for tomorrow) is
    within 90 minutes and still has no accepted nurse (no dispatch row yet, or
    previous advance offers expired unanswered), broadcast a city-wide urgent
    Nurse Radar so the patient is never stranded.
    """
    if not supabase:
        return 0
    try:
        nurse_bookings = _rows(
            supabase.table("bookings")
            .select(
                "id, patient_id, service_subtype, collection_lat, collection_lng, "
                "collection_city, collection_district, collection_address, notes, "
                "slot_start, slot_id, priority, series_id, payment_method, payment_status, status"
            )
            .eq("service_type", "nurse_visit")
            .eq("status", "confirmed")
            .gte("slot_start", window_start)
            .lte("slot_start", window_end)
            .execute()
        )
    except Exception as e:
        logger.debug(f"_trigger_upcoming_nurse_dispatches query skipped: {e}")
        return 0

    if not nurse_bookings:
        return 0

    from app.services.nurse_dispatch import (
        NurseDispatchService,
        extract_address_details_from_notes,
        get_nursing_catalog,
        resolve_nursing_service,
    )
    from app.services.payment_controls import is_booking_payment_access_allowed
    from app.services.roster import ensure_collection_coords

    dispatched = 0
    for b in nurse_bookings:
        b_id = b["id"]
        try:
            pay_ok, _ = is_booking_payment_access_allowed(b)
            if not pay_ok:
                continue

            existing = _rows(
                supabase.table("dispatch_requests")
                .select("id, status, assignment_mode, created_at")
                .eq("booking_id", b_id)
                .execute()
            )
            # Already accepted/in-flight/completed OR an active urgent radar search/offer already exists -> skip
            if any(
                r.get("status") in ("provider_accepted", "en_route", "arrived", "in_progress", "completed")
                or (r.get("assignment_mode") == "urgent" and r.get("status") in ("searching", "provider_notified"))
                for r in existing
            ):
                continue

            if not ensure_collection_coords(b):
                continue

            svc = resolve_nursing_service(b.get("service_subtype")) or get_nursing_catalog()[0]
            addr = b.get("collection_address") or ", ".join(filter(None, [b.get("collection_city"), b.get("collection_district")]))
            addr_details = extract_address_details_from_notes(b.get("notes"))
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                loop.run_until_complete(
                    NurseDispatchService.dispatch_bookings(
                        created_bookings=[b],
                        patient_id=b.get("patient_id"),
                        svc=svc,
                        patient_lat=float(b["collection_lat"]),
                        patient_lng=float(b["collection_lng"]),
                        patient_address=addr,
                        address_details=addr_details,
                        city=b.get("collection_city") or "",
                        district=b.get("collection_district") or "",
                        is_first_urgent=True,
                    )
                )
            finally:
                loop.close()
            dispatched += 1
        except Exception as e:
            logger.warning(f"Failed 90m safety nurse radar for booking {b_id}: {e}")
    return dispatched
