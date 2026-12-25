"""
Appointment Alert & Lifecycle Service — CallMedex
Provides automated day-of-appointment notifications, teleconsultation dispatch alerts,
and doctor/patient coordination pings.
"""
import uuid
import logging
from datetime import datetime, timezone, timedelta
from typing import Optional, Dict, Any, List

from app.database import supabase
from app.services.notification_engine import NotificationEngine

logger = logging.getLogger(__name__)


class AppointmentAlertService:
    """
    Central service for dispatching day-of-appointment alerts to patients and doctors,
    ensuring no scheduled consultation is forgotten.
    """

    @staticmethod
    def resolve_slot_datetime_ist(booking: dict) -> tuple[Optional[str], Optional[str]]:
        """
        Extract date (YYYY-MM-DD) and time (HH:MM) in IST (UTC+5:30) from a booking row.
        """
        slot_date = None
        slot_time = None

        slot_start = booking.get("slot_start") or ""
        if slot_start:
            try:
                # Handle ISO timestamps like 2026-09-10T12:00:00+00:00 or 2026-09-10T17:30:00+05:30
                clean_iso = slot_start.replace("Z", "+00:00")
                dt = datetime.fromisoformat(clean_iso)
                if dt.tzinfo is None:
                    # Treat naive as IST if from CallMedex slot builder
                    dt = dt.replace(tzinfo=timezone(timedelta(hours=5, minutes=30)))
                # Convert to IST
                ist_tz = timezone(timedelta(hours=5, minutes=30))
                dt_ist = dt.astimezone(ist_tz)
                slot_date = dt_ist.strftime("%Y-%m-%d")
                slot_time = dt_ist.strftime("%H:%M")
            except Exception as e:
                logger.debug(f"Could not parse slot_start {slot_start}: {e}")

        # Fallback 1: slot_id format: provider_id|date|time
        if (not slot_date or not slot_time) and booking.get("slot_id") and "|" in str(booking.get("slot_id")):
            parts = str(booking.get("slot_id")).split("|")
            if len(parts) >= 2 and len(parts[1]) == 10:
                slot_date = parts[1]
            if len(parts) >= 3 and ":" in parts[2]:
                slot_time = parts[2]

        # Fallback 2: preferred_date or booking_date
        if not slot_date:
            if booking.get("preferred_date"):
                slot_date = str(booking.get("preferred_date"))[:10]
            elif booking.get("booking_date"):
                slot_date = str(booking.get("booking_date"))[:10]

        if not slot_time and booking.get("slot_time"):
            slot_time = str(booking.get("slot_time"))[:5]

        return slot_date, slot_time

    @staticmethod
    def _resolve_slot_utc(booking: dict) -> Optional[datetime]:
        ist_tz = timezone(timedelta(hours=5, minutes=30))
        slot_start = booking.get("slot_start") or ""
        if slot_start:
            try:
                dt = datetime.fromisoformat(str(slot_start).replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=ist_tz)
                return dt.astimezone(timezone.utc)
            except Exception:
                pass
        slot_date, slot_time = AppointmentAlertService.resolve_slot_datetime_ist(booking)
        if slot_date and slot_time:
            try:
                dt = datetime.fromisoformat(f"{slot_date}T{slot_time[:5]}:00")
                return dt.replace(tzinfo=ist_tz).astimezone(timezone.utc)
            except Exception:
                pass
        return None

    @staticmethod
    def _has_stage_notification(user_id: Optional[str], booking_id: str, stage: str) -> bool:
        """Check idempotently whether a reminder stage was already delivered for this user + booking."""
        if not supabase or not user_id or not booking_id:
            return False
        try:
            res = (
                supabase.table("notifications")
                .select("id, data")
                .eq("user_id", user_id)
                .execute()
            )
            for row in (res.data or []):
                payload = row.get("data") or {}
                if payload.get("booking_id") == booking_id and payload.get("reminder_stage") == stage:
                    return True
        except Exception:
            pass
        return False

    @classmethod
    async def run_appointment_alerts_pass(cls, target_date_ist: Optional[str] = None) -> Dict[str, Any]:
        """
        Scan confirmed appointments scheduled for today (IST) and dispatch:
          1. Day-of-appointment digest (`reminder_sent` flag) to patient & provider.
          2. Time-to-time pre-consultation reminders (~60m before and ~15m before start)
             idempotently tracked via notification metadata for teleconsultations.
        """
        if not supabase:
            return {"status": "skipped", "reason": "No database connection", "sent_count": 0}

        now_utc = datetime.now(timezone.utc)
        ist_now = now_utc + timedelta(hours=5, minutes=30)
        today_ist_str = target_date_ist or ist_now.strftime("%Y-%m-%d")
        now_iso = now_utc.isoformat()

        try:
            # Query all confirmed bookings (filter today & pending stages in Python for mock + DB parity)
            res = (
                supabase.table("bookings")
                .select("*")
                .eq("status", "confirmed")
                .execute()
            )
            candidates = res.data or []
            if not candidates:
                return {"status": "success", "sent_count": 0, "date": today_ist_str}

            sent_count = 0
            for b in candidates:
                b_id = b.get("id")
                if not b_id:
                    continue

                slot_date, slot_time = cls.resolve_slot_datetime_ist(b)
                if not slot_date or slot_date != today_ist_str:
                    # Not scheduled for today
                    continue

                slot_utc = cls._resolve_slot_utc(b)
                minutes_until = (
                    int((slot_utc - now_utc).total_seconds() // 60)
                    if slot_utc is not None
                    else None
                )
                is_home_col = (b.get("booking_kind") == "home_collection") or (b.get("service_type") in ("lab_test", "home_collection"))
                is_video = (
                    (b.get("service_type") == "video_consult")
                    or (b.get("consultation_mode") in ("video", "online"))
                )
                needs_day_of = not bool(b.get("reminder_sent"))

                stage_60m = (
                    is_video
                    and not needs_day_of
                    and minutes_until is not None
                    and 16 < minutes_until <= 65
                )
                stage_15m = (
                    is_video
                    and minutes_until is not None
                    and -5 <= minutes_until <= 16
                )

                if not (needs_day_of or stage_60m or stage_15m):
                    continue

                display_time = f"{slot_time} IST" if slot_time else "today"
                svc_raw = (b.get("service_type") or "consultation").lower()
                c_mode = (b.get("consultation_mode") or "").lower()
                service_title = svc_raw.replace("_", " ").title()

                patient_id = b.get("patient_id")
                provider_id = b.get("provider_id")

                # 1. Resolve Patient Info
                patient_name = "Patient"
                patient_email = None
                if patient_id:
                    try:
                        p_res = supabase.table("users").select("id, full_name, email").eq("id", patient_id).limit(1).execute()
                        if p_res.data:
                            patient_name = p_res.data[0].get("full_name") or "Patient"
                            patient_email = p_res.data[0].get("email")
                    except Exception as p_err:
                        logger.debug(f"Patient lookup error: {p_err}")

                # 2. Resolve Provider Info (role-aware across users, doctors, physiotherapists, dietitians)
                provider_role = (
                    "physiotherapist"
                    if svc_raw == "physiotherapy" or (b.get("provider_type") or "").lower() == "physiotherapist"
                    else (b.get("provider_type") or "doctor").lower()
                )
                provider_name = ""
                doctor_user_id = provider_id
                doctor_email = None
                if provider_id:
                    try:
                        d_res = supabase.table("users").select("id, full_name, email, role").eq("id", provider_id).limit(1).execute()
                        if d_res.data:
                            provider_name = d_res.data[0].get("full_name") or ""
                            doctor_email = d_res.data[0].get("email")
                            u_role = (d_res.data[0].get("role") or "").lower()
                            if u_role in ("doctor", "physiotherapist", "dietitian", "nurse", "phlebotomist"):
                                provider_role = u_role
                        else:
                            lookup_tables = (
                                (("physiotherapists", "physiotherapist"), ("doctors", "doctor"), ("dietitians", "dietitian"))
                                if provider_role == "physiotherapist"
                                else (("doctors", "doctor"), ("physiotherapists", "physiotherapist"), ("dietitians", "dietitian"))
                            )
                            for tbl, tbl_role in lookup_tables:
                                try:
                                    prof_entry = supabase.table(tbl).select("id, user_id").eq("id", provider_id).limit(1).execute()
                                    if prof_entry.data and prof_entry.data[0].get("user_id"):
                                        doctor_user_id = prof_entry.data[0]["user_id"]
                                        provider_role = tbl_role
                                        u_entry = supabase.table("users").select("id, full_name, email, role").eq("id", doctor_user_id).limit(1).execute()
                                        if u_entry.data:
                                            provider_name = u_entry.data[0].get("full_name") or ""
                                            doctor_email = u_entry.data[0].get("email")
                                        break
                                except Exception:
                                    pass
                    except Exception as d_err:
                        logger.debug(f"Provider lookup error: {d_err}")

                is_physio = (provider_role == "physiotherapist") or (svc_raw == "physiotherapy")
                if not provider_name:
                    provider_name = (
                        "CallMedex Physiotherapist"
                        if is_physio
                        else ("CallMedex Dietitian" if provider_role == "dietitian" else "Dr. CallMedex Consultant")
                    )

                if is_physio:
                    display_provider_name = provider_name
                    for pfx in ("dr. ", "dr "):
                        if display_provider_name.lower().startswith(pfx):
                            display_provider_name = display_provider_name[len(pfx):].strip()
                    provider_role_label = "Physiotherapist"
                    session_label = (
                        "Tele-Rehab Video Session"
                        if is_video
                        else ("Physiotherapy Home Visit" if c_mode == "home_visit" else "Physiotherapy Clinic Session")
                    )
                    patient_action = (
                        f"/consultation/{doctor_user_id or provider_id}?booking_id={b_id}&name={display_provider_name}"
                        if is_video
                        else "/dashboard/patient"
                    )
                    doctor_action = f"/dashboard/physiotherapist/consult/{b_id}" if is_video else "/dashboard/physiotherapist"
                elif provider_role == "dietitian":
                    display_provider_name = provider_name
                    provider_role_label = "Dietitian"
                    session_label = "Nutrition Video Consult" if is_video else service_title
                    patient_action = "/dashboard/patient" if is_home_col else f"/consultation/{doctor_user_id or provider_id}?booking_id={b_id}&name={display_provider_name}"
                    doctor_action = "/dashboard/phlebotomist" if is_home_col else f"/dashboard/dietitian/consult/{b_id}"
                else:
                    if not provider_name.lower().startswith("dr.") and not provider_name.lower().startswith("dr "):
                        display_provider_name = f"Dr. {provider_name}"
                    else:
                        display_provider_name = provider_name
                    provider_role_label = "Doctor"
                    session_label = "Video Consult" if is_video else "Appointment"
                    patient_action = "/dashboard/patient" if is_home_col else f"/consultation/{doctor_user_id or provider_id}?booking_id={b_id}&name={provider_name}"
                    doctor_action = "/dashboard/phlebotomist" if is_home_col else f"/dashboard/doctor/consult/{b_id}"

                booking_alerted = False

                # 3 & 4. Day-Of Alert (fires once per appointment day)
                if needs_day_of:
                    if patient_id:
                        if is_home_col:
                            p_title = f"Doorstep Sample Collection Today at {display_time}"
                            p_body = (
                                f"Your home sample collection is scheduled for today at {display_time}. "
                                f"Our certified phlebotomist will arrive at your registered address. Please fast as instructed."
                            )
                        elif is_physio and not is_video:
                            p_title = f"{session_label} Today at {display_time}"
                            p_body = (
                                f"Your {session_label} with {display_provider_name} is scheduled for today at {display_time}. "
                                f"{'Please keep your arrival OTP ready when the physiotherapist arrives.' if c_mode == 'home_visit' else 'Please arrive 10 minutes early at the clinic.'}"
                            )
                        else:
                            p_title = f"{session_label} Today: {display_provider_name} at {display_time}"
                            p_body = (
                                f"Your {session_label if is_physio else service_title} with {display_provider_name} is scheduled for today at {display_time}. "
                                f"Open your {'tele-rehab video' if is_physio else 'consultation'} room up to 15 minutes before the slot."
                            )
                        try:
                            await NotificationEngine.send_multi(
                                user_id=patient_id,
                                channels=["in_app", "push"],
                                title=p_title,
                                body=p_body,
                                data={
                                    "booking_id": b_id,
                                    "type": "appointment_day_alert",
                                    "reminder_stage": "day_of",
                                    "provider_id": doctor_user_id or provider_id,
                                    "provider_role": provider_role,
                                    "doctor_name": display_provider_name,
                                    "slot_time": slot_time,
                                    "action_url": patient_action,
                                }
                            )
                            booking_alerted = True
                        except Exception as p_notify_err:
                            logger.warning(f"Failed to alert patient for booking {b_id}: {p_notify_err}")

                    if doctor_user_id:
                        if is_home_col:
                            d_title = f"Doorstep Collection Today: {patient_name} at {display_time}"
                            d_body = (
                                f"Home sample collection scheduled for {patient_name} today at {display_time}. "
                                f"Check your advance collection schedule for sample requirements."
                            )
                        elif is_physio:
                            d_title = f"{session_label} Today: {patient_name} at {display_time}"
                            d_body = (
                                f"{session_label} scheduled with {patient_name} today at {display_time}. "
                                f"{'Open your tele-rehab video room when ready.' if is_video else 'Check your Physiotherapy Console for patient details.'}"
                            )
                        else:
                            d_title = f"{session_label} Today: {patient_name} at {display_time}"
                            d_body = (
                                f"{service_title} scheduled with {patient_name} today at {display_time}. "
                                f"Open your video exam room and e-Prescription cockpit when ready."
                            )
                        try:
                            await NotificationEngine.send_multi(
                                user_id=doctor_user_id,
                                channels=["in_app", "push"],
                                title=d_title,
                                body=d_body,
                                data={
                                    "booking_id": b_id,
                                    "type": "provider_appointment_alert",
                                    "reminder_stage": "day_of",
                                    "patient_id": patient_id,
                                    "patient_name": patient_name,
                                    "provider_role": provider_role,
                                    "slot_time": slot_time,
                                    "action_url": doctor_action,
                                }
                            )
                            booking_alerted = True
                        except Exception as d_notify_err:
                            logger.warning(f"Failed to alert provider for booking {b_id}: {d_notify_err}")

                    try:
                        supabase.table("bookings").update({
                            "reminder_sent": True,
                            "reminder_sent_at": now_iso,
                            "updated_at": now_iso,
                        }).eq("id", b_id).execute()
                    except Exception as up_err:
                        logger.warning(f"Could not update reminder_sent for {b_id}: {up_err}")

                # 5. Time-sensitive pre-consultation reminders (60m & 15m before slot)
                for stage_name, active_flag, mins_label in (
                    ("60m_before", stage_60m, f"in ~{minutes_until} mins" if minutes_until is not None else "in 1 hour"),
                    ("15m_before", stage_15m, "starting now" if (minutes_until is not None and minutes_until <= 2) else f"in {minutes_until} mins"),
                ):
                    if not active_flag:
                        continue
                    channels = ["in_app", "push", "email"] if stage_name == "15m_before" else ["in_app", "push"]

                    if patient_id and not cls._has_stage_notification(patient_id, b_id, stage_name):
                        try:
                            await NotificationEngine.send_multi(
                                user_id=patient_id,
                                channels=channels,
                                title=(
                                    f"Tele-Rehab Reminder: Session {mins_label} ({display_time})"
                                    if is_physio
                                    else f"Reminder: Consultation {mins_label} ({display_time})"
                                ),
                                body=(
                                    f"Your {'tele-rehab video session' if is_physio else ('video consultation' if is_video else service_title)} "
                                    f"with {display_provider_name} is {mins_label}. Keep your mic & camera ready."
                                ),
                                data={
                                    "booking_id": b_id,
                                    "type": f"telemed_reminder_{stage_name}",
                                    "reminder_stage": stage_name,
                                    "provider_role": provider_role,
                                    "slot_time": slot_time,
                                    "action_url": patient_action,
                                },
                            )
                            booking_alerted = True
                        except Exception as r_err:
                            logger.warning(f"Patient {stage_name} reminder failed for {b_id}: {r_err}")

                    if doctor_user_id and not cls._has_stage_notification(doctor_user_id, b_id, stage_name):
                        try:
                            await NotificationEngine.send_multi(
                                user_id=doctor_user_id,
                                channels=channels,
                                title=f"{provider_role_label} Reminder: {patient_name} {mins_label} ({display_time})",
                                body=(
                                    f"Your scheduled {'tele-rehab video session' if is_physio else ('video consultation' if is_video else service_title)} "
                                    f"with {patient_name} at {display_time} is {mins_label}. "
                                    f"{'Open your tele-rehab room to connect.' if is_physio else 'Open exam room to connect.'}"
                                ),
                                data={
                                    "booking_id": b_id,
                                    "type": f"provider_reminder_{stage_name}",
                                    "reminder_stage": stage_name,
                                    "patient_id": patient_id,
                                    "patient_name": patient_name,
                                    "provider_role": provider_role,
                                    "slot_time": slot_time,
                                    "action_url": doctor_action,
                                },
                            )
                            booking_alerted = True
                        except Exception as r_err:
                            logger.warning(f"{provider_role_label} {stage_name} reminder failed for {b_id}: {r_err}")

                if booking_alerted:
                    sent_count += 1

            logger.info(f"Appointment alert pass completed for {today_ist_str}: {sent_count} booking(s) alerted.")
            return {"status": "success", "sent_count": sent_count, "date": today_ist_str}

        except Exception as e:
            logger.error(f"run_appointment_alerts_pass failed: {e}")
            return {"status": "error", "error": str(e), "sent_count": 0}

    @classmethod
    async def send_consultation_ready_ping(cls, booking_id: str, sender_user_id: str, sender_role: str) -> Dict[str, Any]:
        """
        Allow either doctor or patient to ping the other party when entering
        the exam / waiting room to expedite teleconsultation start.
        """
        if not supabase:
            return {"success": False, "error": "Database offline"}

        try:
            b_res = supabase.table("bookings").select("*").eq("id", booking_id).limit(1).execute()
            if not b_res.data:
                return {"success": False, "error": "Booking not found"}
            b = b_res.data[0]

            patient_id = b.get("patient_id")
            provider_id = b.get("provider_id")

            # Resolve provider user id if provider_id is from a role profile table
            is_physio = (b.get("service_type") or "").lower() == "physiotherapy" or (b.get("provider_type") or "").lower() == "physiotherapist"
            doctor_user_id = provider_id
            if provider_id:
                try:
                    u_chk = supabase.table("users").select("id, role").eq("id", provider_id).limit(1).execute()
                    if u_chk.data:
                        if (u_chk.data[0].get("role") or "").lower() == "physiotherapist":
                            is_physio = True
                    else:
                        for tbl in (("physiotherapists", "doctors") if is_physio else ("doctors", "physiotherapists")):
                            try:
                                d_chk = supabase.table(tbl).select("user_id").eq("id", provider_id).limit(1).execute()
                                if d_chk.data and d_chk.data[0].get("user_id"):
                                    doctor_user_id = d_chk.data[0]["user_id"]
                                    if tbl == "physiotherapists":
                                        is_physio = True
                                    break
                            except Exception:
                                pass
                except Exception:
                    pass

            now_iso = datetime.now(timezone.utc).isoformat()

            if sender_role in ("doctor", "provider", "physiotherapist", "dietitian"):
                d_user = supabase.table("users").select("full_name").eq("id", sender_user_id).limit(1).execute()
                raw_name = d_user.data[0].get("full_name") if (d_user.data and d_user.data[0].get("full_name")) else ""
                if is_physio or sender_role == "physiotherapist":
                    prov_name = raw_name or "Your Physiotherapist"
                    title = f"🔔 {prov_name} is Waiting in Tele-Rehab Room"
                    body = f"{prov_name} is online and ready for your physiotherapy session. Tap here to join now!"
                else:
                    prov_name = f"Dr. {raw_name}" if raw_name else "Your Doctor"
                    title = f"🔔 {prov_name} is Waiting in Exam Room"
                    body = f"{prov_name} is online and ready for your consultation. Tap here to join now!"
                target_user = patient_id
                action_url = f"/consultation/{doctor_user_id or provider_id}?booking_id={booking_id}"
            else:
                pat_name = "Patient"
                p_user = supabase.table("users").select("full_name").eq("id", sender_user_id).limit(1).execute()
                if p_user.data and p_user.data[0].get("full_name"):
                    pat_name = p_user.data[0]["full_name"]

                title = f"🔔 {pat_name} has Joined the Consultation Room"
                body = (
                    f"{pat_name} is online and ready in the tele-rehab waiting room."
                    if is_physio
                    else f"{pat_name} is online and ready in the teleconsultation waiting lobby."
                )
                target_user = doctor_user_id
                action_url = (
                    f"/dashboard/physiotherapist/consult/{booking_id}"
                    if is_physio
                    else f"/dashboard/doctor/consult/{booking_id}"
                )

            if target_user:
                await NotificationEngine.send_multi(
                    user_id=target_user,
                    channels=["in_app", "push"],
                    title=title,
                    body=body,
                    data={
                        "booking_id": booking_id,
                        "type": "telemed_ready_ping",
                        "sender_id": sender_user_id,
                        "action_url": action_url,
                        "timestamp": now_iso
                    }
                )
                return {"success": True, "message": "Notification dispatched to other party"}
            else:
                return {"success": False, "error": "Target recipient could not be resolved"}

        except Exception as e:
            logger.error(f"send_consultation_ready_ping error: {e}")
            return {"success": False, "error": str(e)}
