"""
Dispatch background tasks.
Expires stale dispatch requests, auto-reassigns unaccepted tasks.
"""
import logging
import uuid
from datetime import datetime, timezone, timedelta
from app.workers.celery_app import celery_app
from app.database import supabase
from app.utils.db_helpers import _rows

logger = logging.getLogger(__name__)


@celery_app.task(name="app.workers.tasks.dispatch.expire_stale_dispatches", bind=True)
def expire_stale_dispatches(self):
    """
    Expire dispatch requests that have been waiting longer than the offer window
    without being accepted by any provider. Also triggers re-fan-out for
    individual expired offers before cancelling the whole dispatch.
    Runs every 5 minutes via Celery Beat.
    """
    if not supabase:
        return {"expired": 0}

    try:
        from app.services.dispatch_engine import DEFAULT_OFFER_WINDOW_MINUTES

        now = datetime.now(timezone.utc)

        # An offer already carries its own deadline in expires_at (offered_at +
        # the 10-minute window). Sweeping on `now - window` waited a SECOND
        # window before expiring it, so offers only died at ~20 minutes — long
        # after the dispatch itself had been cancelled below, which is why
        # re-fan-out never actually ran. Compare against now.
        _expire_individual_offers(now.isoformat())

        # Then expire dispatches with nothing left in flight. Keyed on
        # updated_at, not created_at: _try_re_fan_out stamps updated_at when it
        # issues a fresh round of offers, and keying on created_at cancelled
        # those brand-new offers in the very same sweep that created them.
        cutoff = (now - timedelta(minutes=DEFAULT_OFFER_WINDOW_MINUTES)).isoformat()
        ist_today = (now + timedelta(hours=5, minutes=30)).date().isoformat()

        # Fetch stale candidate dispatches first instead of blindly cancelling advance
        # scheduled visits (nurse, physiotherapist, etc.) whose offer window or
        # scheduled fallback hasn't fired yet.
        stale_candidates = _rows(
            supabase.table("dispatch_requests")
            .select("id, booking_id, patient_id, provider_type, assignment_mode, is_direct, scheduled_for, slot_time, updated_at")
            .in_("status", ["searching", "provider_notified"])
            .lte("updated_at", cutoff)
            .execute()
        )
        expired_count = 0
        for row in stale_candidates:
            sched_for = str(row.get("scheduled_for") or "")[:10]
            if row.get("assignment_mode") == "advance" and sched_for and sched_for >= ist_today:
                continue
            # Do not cancel if an active pending offer is still within its expires_at window
            try:
                still_live = _rows(
                    supabase.table("dispatch_offers")
                    .select("id")
                    .eq("dispatch_request_id", row["id"])
                    .eq("status", "pending")
                    .gt("expires_at", now.isoformat())
                    .limit(1)
                    .execute()
                )
                if still_live:
                    continue
            except Exception:
                pass
            cancelled = _rows(
                supabase.table("dispatch_requests")
                .update({"status": "cancelled", "cancel_reason": "No provider available in your area. Please try again."})
                .eq("id", row["id"])
                .in_("status", ["searching", "provider_notified"])
                .execute()
            )
            if cancelled:
                expired_count += 1
                _alert_no_provider(cancelled[0])

        # Also sweep accepted / en_route / arrived / in_progress dispatches whose
        # scheduled date or urgent window has expired with no collected samples,
        # plus any past-due unfulfilled bookings across the platform.
        try:
            from app.services.dispatch_engine import expire_stale_active_dispatches
            _, active_expired_ids = expire_stale_active_dispatches(sb=supabase)
            expired_count += len(active_expired_ids)
        except Exception as act_err:
            logger.warning(f"Active stale dispatch sweep error: {act_err}")

        expired_bookings = 0
        try:
            from app.routers.bookings import auto_expire_stale_bookings
            expired_bookings = auto_expire_stale_bookings()
        except Exception as b_err:
            logger.warning(f"Stale bookings sweep error: {b_err}")

        if expired_count > 0 or expired_bookings > 0:
            logger.info(
                f"Expired {expired_count} stale dispatch requests and {expired_bookings} stale bookings"
            )

        return {"expired": expired_count, "expired_bookings": expired_bookings}
    except Exception as e:
        logger.error(f"expire_stale_dispatches failed: {e}")
        return {"expired": 0, "error": str(e)}


def _alert_no_provider(dispatch: dict) -> None:
    """A dispatch just died without ever reaching a provider.

    Cancelling the row silently left the patient watching a tracking screen for
    someone who was never coming, and left ops with nothing to action. Tell
    both. Best-effort — a notification failure must not abort the sweep.
    """
    dispatch_id = dispatch.get("id")
    patient_id = dispatch.get("patient_id")

    # The sweep cancels the dispatch row with a raw table update, bypassing
    # UniversalDispatchEngine.update_status and therefore the booking-status
    # sync it carries. So the visit died while the booking stayed "confirmed":
    # the patient's dashboard still showed a confirmed, paid appointment that
    # no one was ever coming to, and no refund path was triggered.
    booking_id = dispatch.get("booking_id")
    refund_required = False
    refund_eligible_amount = 0.0
    refund_result = None
    if booking_id and supabase:
        now_iso = datetime.now(timezone.utc).isoformat()
        try:
            b_rows = _rows(
                supabase.table("bookings")
                .select("id, payment_status, total_price, final_amount, notes, status")
                .eq("id", booking_id).limit(1).execute()
            )
            pay_st = (b_rows[0].get("payment_status") or "").strip().lower() if b_rows else ""
            upd_payload = {"status": "cancelled", "updated_at": now_iso}
            if pay_st == "paid":
                refund_required = True
                refund_eligible_amount = float(b_rows[0].get("final_amount") or b_rows[0].get("total_price") or 0)
                upd_payload["notes"] = (
                    (b_rows[0].get("notes") or "")
                    + f"\n[Auto-Cancelled] No provider available. Refund eligible: ₹{refund_eligible_amount:.2f} (requires refund processing)."
                ).strip()
            supabase.table("bookings").update(upd_payload).eq("id", booking_id).execute()

            # Cancel orphaned pending_collection tubes and log canonical custody event.
            try:
                pending_samples = _rows(
                    supabase.table("samples")
                    .select("id, processing_center_id")
                    .eq("booking_id", booking_id)
                    .eq("status", "pending_collection")
                    .execute()
                )
                for s_row in pending_samples:
                    sid = s_row.get("id")
                    if not sid:
                        continue
                    supabase.table("samples").update({
                        "status": "cancelled",
                        "updated_at": now_iso,
                    }).eq("id", sid).eq("status", "pending_collection").execute()
                    try:
                        supabase.table("sample_events").insert({
                            "id": str(uuid.uuid4()),
                            "sample_id": sid,
                            "event": "cancelled",
                            "actor_role": "system",
                            "processing_center_id": s_row.get("processing_center_id"),
                            "location_label": "system",
                            "notes": "Auto-cancelled: no provider available before dispatch expiry.",
                            "created_at": now_iso,
                        }).execute()
                    except Exception as ev_err:
                        logger.error(
                            f"Failed to log cancel event for sample {sid} on dispatch {dispatch_id}: {ev_err}"
                        )
            except Exception as samp_err:
                logger.error(
                    f"Failed to cancel pending_collection samples for booking {booking_id} "
                    f"after dispatch {dispatch_id} expired: {samp_err}"
                )

            # Trigger idempotent refund (for 'paid') or cancelled_while_pending bank-check flag (for QR).
            if pay_st in ("paid", "qr_submitted_unverified"):
                try:
                    from app.services.payment import PaymentService
                    refund_result = PaymentService.initiate_refund(
                        booking_id=booking_id,
                        reason="Auto-cancelled: No provider available before dispatch expiry",
                        actor_role="system",
                        cancel_fee_override=0.0,
                    )
                except Exception as rf_err:
                    logger.error(
                        f"Auto-refund/QR-flag failed for booking {booking_id} after dispatch {dispatch_id} expired: {rf_err}"
                    )
                    refund_result = {"success": False, "error": str(rf_err)}
        except Exception as e:
            logger.error(
                f"Could not cancel booking {booking_id} after dispatch "
                f"{dispatch_id} expired: {e}"
            )

    try:
        from app.services.ops_alerts import OpsAlertService
        OpsAlertService.create_alert(
            alert_type="dispatch_no_provider",
            entity_type="dispatch_request",
            entity_id=dispatch_id,
            severity="critical",
            details={
                "patient_id": patient_id,
                "booking_id": dispatch.get("booking_id"),
                "provider_type": dispatch.get("provider_type"),
                "reason": "expired without any provider accepting",
                "refund_required": refund_required,
                "refund_eligible_amount": refund_eligible_amount,
                "refund_status": (refund_result or {}).get("status"),
            },
        )
    except Exception as e:
        logger.error(f"Ops alert for expired dispatch {dispatch_id} failed: {e}")

    if not patient_id:
        return
    try:
        import asyncio
        from app.services.notification_engine import NotificationEngine

        asyncio.run(
            NotificationEngine.send_multi(
                user_id=patient_id,
                channels=["in_app", "push"],
                title="We could not assign a provider",
                body=(
                    "No provider was available for your request. Our team has been "
                    "alerted and will call you — or you can rebook a different slot."
                ),
                data={"dispatch_id": dispatch_id, "status": "cancelled"},
            )
        )
    except Exception as e:
        logger.error(f"Patient notification for expired dispatch {dispatch_id} failed: {e}")


@celery_app.task(name="app.workers.tasks.dispatch.trigger_dispatch")
def trigger_dispatch_async(dispatch_id: str, service_type: str, patient_lat: float, patient_lng: float, radius_km: float = 10.0):
    """
    Async background dispatch: find and notify nearest available providers.
    Triggered immediately after a dispatch request is created.
    """
    if not supabase:
        return

    try:
        from app.services.dispatch_engine import (
            UniversalDispatchEngine,
            OFFER_EXPIRY_SECONDS,
        )
        import asyncio
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        candidates = loop.run_until_complete(
            UniversalDispatchEngine.find_nearby_providers(
                patient_lat,
                patient_lng,
                service_type,
                radius_km=radius_km,
            )
        )
        loop.close()

        if not candidates:
            logger.warning(f"No provider found for dispatch {dispatch_id}")
            return

        # Fan offers out to every candidate and let them accept, matching
        # UniversalDispatchEngine.create_dispatch. This task previously tried to
        # auto-assign the closest provider by writing a 'provider_id' column and
        # an 'assigned' status — neither exists on dispatch_requests, and the
        # engine deliberately stopped auto-assigning.
        now = datetime.now(timezone.utc)
        now_iso = now.isoformat()
        expires_at = (now + timedelta(seconds=OFFER_EXPIRY_SECONDS)).isoformat()

        # Build all offers first, then insert + notify
        offers_created = []
        for candidate in candidates:
            offer_id = str(uuid.uuid4())
            supabase.table("dispatch_offers").insert({
                "id": offer_id,
                "dispatch_request_id": dispatch_id,
                "provider_id": candidate["user_id"],
                "status": "pending",
                "distance_km": candidate["distance_km"],
                "offered_at": now_iso,
                "responded_at": None,
                "expires_at": expires_at,
            }).execute()
            offers_created.append((candidate, offer_id))

        # Bug 3 fix: Send magic-link dispatch email to each candidate.
        # Without this, offers were created in the DB but providers were
        # never told — the offers sat there until expiry.
        from app.services.email import EmailService
        from app.services.dispatch_engine import offer_window_minutes

        # Fetch dispatch details for the email content
        dispatch_row = _rows(
            supabase.table("dispatch_requests")
            .select("service_subtype, patient_address, notes, priority")
            .eq("id", dispatch_id).limit(1).execute()
        )
        d_info = dispatch_row[0] if dispatch_row else {}

        for candidate, offer_id in offers_created:
            provider_email = candidate.get("email")
            if provider_email:
                try:
                    EmailService.send_magic_dispatch_email_safe(
                        to_email=provider_email,
                        provider_name=candidate.get("name", "Provider"),
                        task_details={
                            "service_subtype": d_info.get("service_subtype", service_type),
                            "patient_address": d_info.get("patient_address", ""),
                            "distance_km": candidate["distance_km"],
                            "notes": d_info.get("notes", ""),
                            "priority": d_info.get("priority", "normal"),
                            "window_minutes": offer_window_minutes(),
                        },
                        offer_id=offer_id,
                        provider_id=candidate["user_id"],
                    )
                except Exception as email_err:
                    logger.error(
                        f"Dispatch {dispatch_id}: email send failed for "
                        f"provider {candidate['user_id']}: {email_err}"
                    )

        nearest = candidates[0]
        supabase.table("dispatch_requests").update({
            "status": "provider_notified",
            "estimated_distance_km": nearest["distance_km"],
            "estimated_eta_minutes": nearest["eta_minutes"],
            "updated_at": now_iso,
        }).eq("id", dispatch_id).execute()

        logger.info(f"Dispatch {dispatch_id} offered to {len(candidates)} provider(s) with email notifications")

    except Exception as e:
        logger.error(f"trigger_dispatch_async failed for {dispatch_id}: {e}")


# ─── P1.5: Re-Fan-Out on Decline/Expiry ─────────────────────────────────────

MAX_FAN_OUT_ROUNDS = 2
RADIUS_WIDEN_KM = 2.0


def _expire_individual_offers(cutoff_iso: str):
    """Expire individual pending offers past the cutoff and trigger re-fan-out.

    Called by the periodic sweep before whole-dispatch cancellation.
    """
    if not supabase:
        return

    try:
        expired_offers = _rows(
            supabase.table("dispatch_offers")
            .select("id, dispatch_request_id, provider_id")
            .eq("status", "pending")
            .lte("expires_at", cutoff_iso)
            .execute()
        )

        if not expired_offers:
            return

        # Mark them expired
        for offer in expired_offers:
            supabase.table("dispatch_offers").update({
                "status": "expired",
            }).eq("id", offer["id"]).execute()

        # Group by dispatch request for re-fan-out
        dispatch_ids = set(o["dispatch_request_id"] for o in expired_offers)
        for dispatch_id in dispatch_ids:
            _try_re_fan_out(dispatch_id)

    except Exception as e:
        logger.error(f"_expire_individual_offers error: {e}")


def _cancel_direct(dispatch_id: str) -> None:
    """Close a direct dispatch nobody answered and tell the patient.

    Delegates to the engine's own decline handler so the cancel reason, the
    booking rollback and the patient notification stay defined in one place.
    """
    try:
        import asyncio
        from app.services.dispatch_engine import UniversalDispatchEngine

        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(
                UniversalDispatchEngine._cancel_declined_direct(dispatch_id)
            )
        finally:
            loop.close()
        logger.info(
            f"Dispatch {dispatch_id}: direct offer expired unanswered — "
            "cancelled instead of re-offered."
        )
    except Exception as e:
        logger.error(f"Could not cancel unanswered direct dispatch {dispatch_id}: {e}")


def _try_re_fan_out(dispatch_id: str):
    """Attempt to find new providers for a dispatch whose offers expired/were rejected.

    - Widens radius by +2km each round
    - Excludes all previously declined/expired providers
    - After MAX_FAN_OUT_ROUNDS, creates an ops alert
    """
    if not supabase:
        return

    try:
        from app.services.dispatch_engine import UniversalDispatchEngine, OFFER_EXPIRY_SECONDS

        # Get current dispatch state
        dispatch_rows = _rows(
            supabase.table("dispatch_requests")
            .select("*")
            .eq("id", dispatch_id)
            .in_("status", ["searching", "provider_notified"])
            .limit(1)
            .execute()
        )
        if not dispatch_rows:
            return

        dispatch = dispatch_rows[0]

        # Explicit named-provider (`is_direct=True`) bookings must NEVER be
        # re-fanned to strangers — cancel cleanly and alert the patient.
        if dispatch.get("is_direct") is True:
            _cancel_direct(dispatch_id)
            return

        # Advance-mode nursing offers cascade through the nurse roster/city pool
        # before widening to an unscheduled live radar.
        if dispatch.get("provider_type") == "nurse" and dispatch.get("assignment_mode") == "advance":
            import asyncio
            from app.services.nurse_dispatch import NurseDispatchService
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                loop.run_until_complete(NurseDispatchService.reassign_nurse_dispatch(dispatch_id))
            finally:
                loop.close()
            return

        # Advance-mode auto-assigned physiotherapy offers cascade via PhysioDispatchService.
        if dispatch.get("provider_type") == "physiotherapist" and dispatch.get("assignment_mode") == "advance":
            import asyncio
            from app.services.physio_dispatch import PhysioDispatchService
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                loop.run_until_complete(PhysioDispatchService.reassign_physio_dispatch(dispatch_id))
            finally:
                loop.close()
            return

        fan_out_round = (dispatch.get("fan_out_round") or 0) + 1

        if fan_out_round > MAX_FAN_OUT_ROUNDS:
            # All rounds exhausted — alert ops
            from app.services.ops_alerts import OpsAlertService
            OpsAlertService.create_alert(
                alert_type="dispatch_no_provider",
                entity_type="dispatch_request",
                entity_id=dispatch_id,
                severity="critical",
                details={
                    "fan_out_rounds": fan_out_round - 1,
                    "patient_id": dispatch.get("patient_id"),
                    "booking_id": dispatch.get("booking_id"),
                },
            )
            logger.warning(f"Dispatch {dispatch_id}: all {MAX_FAN_OUT_ROUNDS} re-fan-out rounds exhausted")
            return

        # Collect all providers who already declined or expired
        previous_offers = _rows(
            supabase.table("dispatch_offers")
            .select("provider_id, distance_km")
            .eq("dispatch_request_id", dispatch_id)
            .in_("status", ["rejected", "expired", "declined"])
            .execute()
        )
        excluded_ids = [o["provider_id"] for o in previous_offers]

        # A direct dispatch is the one provider the patient chose by name and is
        # paying that person's published rate for. create_direct_dispatch is the
        # only path that offers with no distance, which is what identifies one.
        #
        # respond_to_offer._handle_decline already refuses to re-fan these, but
        # the expiry sweep reached here without that check — so a chosen
        # physiotherapist who simply did not answer within the window had their
        # booking handed to whoever else was nearby, at a rate that patient
        # never agreed to and from a provider they never picked. Close it and
        # tell the patient instead, exactly as the decline path does.
        if dispatch.get("is_direct") is None and previous_offers and all(
            o.get("distance_km") is None for o in previous_offers
        ):
            _cancel_direct(dispatch_id)
            return

        # Widen radius
        base_radius = dispatch.get("search_radius_km") or 10.0
        new_radius = base_radius + (RADIUS_WIDEN_KM * fan_out_round)

        patient_lat = dispatch.get("patient_lat") or dispatch.get("lat")
        patient_lng = dispatch.get("patient_lng") or dispatch.get("lng")
        # Use the dispatch's provider_type, not service_type — find_nearby_providers
        # validates against VALID_PROVIDER_TYPES {"nurse","phlebotomist","doctor",...}
        provider_type = dispatch.get("provider_type", "phlebotomist")

        if not patient_lat or not patient_lng:
            logger.error(f"Dispatch {dispatch_id} has no patient coordinates for re-fan-out")
            return

        import asyncio
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        candidates = loop.run_until_complete(
            UniversalDispatchEngine.find_nearby_providers(
                patient_lat, patient_lng, provider_type,
                radius_km=new_radius,
                # The engine parameter is `exclude_ids`, not `exclude_provider_ids`
                exclude_ids=excluded_ids,
            )
        )
        loop.close()

        if not candidates:
            logger.info(f"Dispatch {dispatch_id} re-fan-out round {fan_out_round}: no new providers at {new_radius}km")
            # Update round counter and try again next sweep
            supabase.table("dispatch_requests").update({
                "fan_out_round": fan_out_round,
                "declined_provider_ids": excluded_ids,
            }).eq("id", dispatch_id).execute()
            return

        # Create new offers
        now = datetime.now(timezone.utc)
        now_iso = now.isoformat()
        expires_at = (now + timedelta(seconds=OFFER_EXPIRY_SECONDS)).isoformat()

        offers_created = []
        for candidate in candidates:
            offer_id = str(uuid.uuid4())
            supabase.table("dispatch_offers").insert({
                "id": offer_id,
                "dispatch_request_id": dispatch_id,
                "provider_id": candidate["user_id"],
                "status": "pending",
                "distance_km": candidate["distance_km"],
                "offered_at": now_iso,
                "responded_at": None,
                "expires_at": expires_at,
            }).execute()
            offers_created.append((candidate, offer_id))

        # Bug 4 fix: Send email notifications to new candidates found in
        # the widened radius. Without this, re-fan-out created DB rows but
        # never actually told the providers, so the dispatch always expired.
        from app.services.email import EmailService
        from app.services.dispatch_engine import offer_window_minutes

        for candidate, offer_id in offers_created:
            provider_email = candidate.get("email")
            if provider_email:
                try:
                    EmailService.send_magic_dispatch_email_safe(
                        to_email=provider_email,
                        provider_name=candidate.get("name", "Provider"),
                        task_details={
                            "service_subtype": dispatch.get("service_subtype", ""),
                            "patient_address": dispatch.get("patient_address", ""),
                            "distance_km": candidate["distance_km"],
                            "notes": dispatch.get("notes", ""),
                            "priority": dispatch.get("priority", "normal"),
                            "window_minutes": offer_window_minutes(),
                        },
                        offer_id=offer_id,
                        provider_id=candidate["user_id"],
                    )
                except Exception as email_err:
                    logger.error(
                        f"Re-fan-out {dispatch_id}: email send failed for "
                        f"provider {candidate['user_id']}: {email_err}"
                    )

        # Update dispatch state
        supabase.table("dispatch_requests").update({
            "fan_out_round": fan_out_round,
            "declined_provider_ids": excluded_ids,
            "status": "provider_notified",
            "updated_at": now_iso,
        }).eq("id", dispatch_id).execute()

        logger.info(
            f"Dispatch {dispatch_id} re-fan-out round {fan_out_round}: "
            f"offered to {len(candidates)} new provider(s) at {new_radius}km radius "
            f"with email notifications"
        )

    except Exception as e:
        logger.error(f"_try_re_fan_out failed for {dispatch_id}: {e}")
