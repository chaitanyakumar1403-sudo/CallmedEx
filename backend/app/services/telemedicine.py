"""
Phase 3: Telemedicine Engine (Video Consultations & E-Prescriptions)
NMC 2026 Compliant AI Pipeline.
Full implementation: room security, session management, AI transcription.
"""
import uuid
import json
import logging
import hashlib
import hmac
from datetime import datetime, timezone, timedelta
from typing import Dict, Any, Optional, List
import warnings
warnings.filterwarnings("ignore", category=FutureWarning, module="google.generativeai")
import google.generativeai as genai
from app.config import settings
from app.database import supabase
from app.utils.personas import is_test_persona

logger = logging.getLogger(__name__)

if settings.GEMINI_API_KEY:
    genai.configure(api_key=settings.GEMINI_API_KEY)

# Room auto-finalize timeout (minutes)
CONSULTATION_TIMEOUT_MINUTES = 45


class SupabaseFees:
    """Published online tariffs, keyed by doctor users.id."""

    @staticmethod
    def online_fees(doctor_ids: list) -> dict:
        ids = [i for i in dict.fromkeys(doctor_ids) if i]
        if not ids or not supabase:
            return {}
        try:
            rows = (
                supabase.table("consultation_fees")
                .select("doctor_id, amount")
                .in_("doctor_id", ids)
                .eq("fee_type", "online")
                .eq("is_active", True)
                .execute()
            ).data or []
            return {r["doctor_id"]: r["amount"] for r in rows}
        except Exception as e:
            logger.warning(f"online fee lookup failed: {e}")
            return {}


class TelemedicineService:
    """
    Full-featured telemedicine service:
    - Secure Jitsi room generation with token-based naming
    - Consultation lifecycle management
    - AI-powered transcript → e-prescription pipeline
    - Consultation history & analytics
    """

    # ──────────────────────────────────────────────────────────────────
    # Room Generation (Daily.co & Jitsi Fallback)
    # ──────────────────────────────────────────────────────────────────

    @staticmethod
    def _clean_room_name(seed: Optional[str] = None) -> str:
        raw = (seed or uuid.uuid4().hex).lower().replace("-", "")
        safe = "".join(ch for ch in raw if ch.isalnum())[:16] or uuid.uuid4().hex[:12]
        return f"cmx-{safe}"

    @staticmethod
    def _parse_slot_start(booking: dict) -> Optional[datetime]:
        ist_tz = timezone(timedelta(hours=5, minutes=30))
        slot_start = booking.get("slot_start") or ""
        if slot_start:
            try:
                clean_iso = str(slot_start).replace("Z", "+00:00")
                dt = datetime.fromisoformat(clean_iso)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=ist_tz)
                return dt.astimezone(timezone.utc)
            except Exception:
                pass
        slot_id = str(booking.get("slot_id") or "")
        if "|" in slot_id:
            parts = slot_id.split("|")
            if len(parts) >= 3 and len(parts[1]) == 10 and ":" in parts[2]:
                try:
                    dt = datetime.fromisoformat(f"{parts[1]}T{parts[2][:5]}:00")
                    return dt.replace(tzinfo=ist_tz).astimezone(timezone.utc)
                except Exception:
                    pass
        return None

    @staticmethod
    def get_booking_timing(
        booking: Optional[dict],
        testing_bypass_enabled: bool = False,
        provider_present: bool = False,
    ) -> dict:
        """Compute consultation slot window and countdown details in IST."""
        if not booking:
            return {
                "has_schedule": False,
                "window_status": "open",
                "can_join_now": True,
                "seconds_until_open": 0,
                "seconds_until_slot": 0,
                "slot_display_ist": "Immediate Consultation",
            }
        ist_tz = timezone(timedelta(hours=5, minutes=30))
        now_utc = datetime.now(timezone.utc)
        start_utc = TelemedicineService._parse_slot_start(booking)
        if not start_utc:
            return {
                "has_schedule": False,
                "window_status": "open",
                "can_join_now": True,
                "seconds_until_open": 0,
                "seconds_until_slot": 0,
                "slot_display_ist": str(booking.get("preferred_date") or booking.get("booking_date") or "Scheduled Slot"),
            }
        end_utc = start_utc + timedelta(minutes=30)
        if booking.get("slot_end"):
            try:
                parsed_end = datetime.fromisoformat(str(booking["slot_end"]).replace("Z", "+00:00"))
                if parsed_end.tzinfo is None:
                    parsed_end = parsed_end.replace(tzinfo=ist_tz)
                end_utc = parsed_end.astimezone(timezone.utc)
            except Exception:
                pass

        opens_at = start_utc - timedelta(minutes=15)
        closes_at = end_utc + timedelta(minutes=60)
        if now_utc < opens_at:
            window_status = "too_early"
        elif now_utc > closes_at:
            window_status = "expired"
        else:
            window_status = "open"

        start_ist = start_utc.astimezone(ist_tz)
        today_ist = now_utc.astimezone(ist_tz).date()
        if start_ist.date() == today_ist:
            day_prefix = "Today"
        elif start_ist.date() == today_ist + timedelta(days=1):
            day_prefix = "Tomorrow"
        else:
            day_prefix = start_ist.strftime("%d %b %Y")
        slot_display = f"{day_prefix}, {start_ist.strftime('%I:%M %p')} IST"

        can_join = (
            window_status == "open"
            or testing_bypass_enabled
            or provider_present
        )
        return {
            "has_schedule": True,
            "slot_start": start_utc.isoformat(),
            "slot_end": end_utc.isoformat(),
            "opens_at": opens_at.isoformat(),
            "slot_display_ist": slot_display,
            "window_status": window_status,
            "can_join_now": can_join,
            "early_testing_override": bool(window_status != "open" and can_join),
            "seconds_until_open": max(0, int((opens_at - now_utc).total_seconds())),
            "seconds_until_slot": max(0, int((start_utc - now_utc).total_seconds())),
        }

    @staticmethod
    async def generate_daily_room(
        consultation_id: str = None,
        room_name_override: Optional[str] = None,
    ) -> dict:
        """
        Creates (or idempotently fetches) a private video room using Daily.co REST API.
        Auto-expires after consultation window for security.
        """
        if not getattr(settings, "DAILY_API_KEY", "") or not str(settings.DAILY_API_KEY).strip():
            if getattr(settings, "APP_ENV", "development") == "production":
                raise ValueError("Daily.co API key is not configured for production telemedicine.")
            return TelemedicineService.generate_jitsi_room(consultation_id)

        daily_key = str(settings.DAILY_API_KEY).strip()
        import time

        room_name = (
            room_name_override
            if room_name_override and str(room_name_override).startswith("cmx-")
            else TelemedicineService._clean_room_name(consultation_id)
        )
        exp_time = int(time.time()) + (max(CONSULTATION_TIMEOUT_MINUTES, 60) * 60)

        payload = {
            "name": room_name,
            "privacy": "private",
            "properties": {
                "exp": exp_time,
                "enable_chat": True,
                "enable_screenshare": True,
                "enable_prejoin_ui": True,
                "start_video_off": False,
                "start_audio_off": False,
                "lang": "en",
            },
        }
        headers = {
            "Authorization": f"Bearer {daily_key}",
            "Content-Type": "application/json",
            "User-Agent": "CallMedex-Backend/1.0",
        }

        try:
            import httpx
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(
                    "https://api.daily.co/v1/rooms",
                    json=payload,
                    headers=headers,
                )
                if resp.status_code in (200, 201):
                    data = resp.json()
                    return {
                        "room_url": data.get("url"),
                        "room_name": data.get("name") or room_name,
                        "provider": "daily",
                    }
                # Room already exists on Daily (idempotent retry / shared join): fetch & refresh expiry
                if resp.status_code == 400 and "already exists" in resp.text.lower():
                    existing = await client.get(
                        f"https://api.daily.co/v1/rooms/{room_name}",
                        headers=headers,
                    )
                    if existing.status_code == 200:
                        await client.post(
                            f"https://api.daily.co/v1/rooms/{room_name}",
                            json={"properties": {"exp": exp_time}},
                            headers=headers,
                        )
                        edata = existing.json()
                        return {
                            "room_url": edata.get("url"),
                            "room_name": edata.get("name") or room_name,
                            "provider": "daily",
                        }
                if getattr(settings, "APP_ENV", "development") == "production":
                    raise RuntimeError(f"Daily.co API returned status {resp.status_code}: {resp.text}")
                logger.warning(f"Daily.co returned {resp.status_code}; falling back in non-production: {resp.text}")
        except Exception as e:
            if getattr(settings, "APP_ENV", "development") == "production":
                logger.error(f"Daily.co API room creation failed in production: {e}")
                raise RuntimeError(f"Daily.co video room creation failed: {e}")
            logger.warning(f"Daily.co API room creation failed, falling back to Jitsi in non-production: {e}")

        return TelemedicineService.generate_jitsi_room(consultation_id)

    @staticmethod
    async def generate_daily_meeting_token(room_name: str, user_name: str, is_doctor: bool) -> Optional[str]:
        """
        Generates a role-specific meeting token via Daily.co API.
        Doctors receive moderator privileges (owner/record/mute), patients receive attendee tokens.
        """
        daily_key = (getattr(settings, "DAILY_API_KEY", "") or "").strip()
        if not daily_key:
            return None

        import time

        exp_time = int(time.time()) + (max(CONSULTATION_TIMEOUT_MINUTES, 60) * 60)
        payload = {
            "properties": {
                "room_name": room_name,
                "is_owner": is_doctor,
                "user_name": (user_name or ("Doctor" if is_doctor else "Patient"))[:80],
                "exp": exp_time,
            }
        }

        try:
            import httpx
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(
                    "https://api.daily.co/v1/meeting-tokens",
                    json=payload,
                    headers={
                        "Authorization": f"Bearer {daily_key}",
                        "Content-Type": "application/json",
                        "User-Agent": "CallMedex-Backend/1.0",
                    },
                )
                if resp.status_code in (200, 201):
                    data = resp.json()
                    return data.get("token")
                logger.warning(f"Daily.co token endpoint returned {resp.status_code}: {resp.text}")
        except Exception as e:
            logger.error(f"Failed to generate Daily.co meeting token: {e}")

        return None

    @staticmethod
    async def ensure_room_active(consultation: dict) -> dict:
        """Verify existing room is active (upgrading to Daily.co if configured)."""
        room_url = consultation.get("video_room_url") or ""
        room_name = (
            consultation.get("video_room_name")
            or (room_url.rstrip("/").rsplit("/", 1)[-1].split("?")[0] if room_url else "")
        )
        cid = consultation.get("id") or ""
        daily_key = (getattr(settings, "DAILY_API_KEY", "") or "").strip()
        has_daily_key = bool(daily_key)
        provider = "daily" if "daily.co" in room_url else "jitsi"

        if not has_daily_key:
            return {"room_url": room_url, "room_name": room_name, "provider": provider}

        # Upgrade Jitsi room created earlier (before DAILY_API_KEY was configured) OR verify Daily room still exists
        needs_daily_create = provider != "daily"
        if not needs_daily_create and room_name:
            try:
                import httpx
                async with httpx.AsyncClient(timeout=10.0) as client:
                    chk = await client.get(
                        f"https://api.daily.co/v1/rooms/{room_name}",
                        headers={"Authorization": f"Bearer {daily_key}"},
                    )
                    if chk.status_code == 404:
                        needs_daily_create = True
            except Exception:
                pass

        if needs_daily_create:
            room_info = await TelemedicineService.generate_daily_room(
                consultation_id=cid or None,
                room_name_override=TelemedicineService._clean_room_name(consultation.get("booking_id") or cid),
            )
            if room_info.get("provider") == "daily" and supabase and cid:
                try:
                    supabase.table("consultations").update({
                        "video_room_url": room_info["room_url"],
                        "updated_at": datetime.now(timezone.utc).isoformat(),
                    }).eq("id", cid).execute()
                except Exception as e:
                    logger.warning(f"Failed to persist upgraded Daily room for {cid}: {e}")
            return room_info

        return {"room_url": room_url, "room_name": room_name, "provider": provider}

    @staticmethod
    def generate_jitsi_room(consultation_id: str = None) -> dict:
        """Fallback: Generates a secure Jitsi Meet room URL."""
        room_suffix = consultation_id[:12] if consultation_id else str(uuid.uuid4())[:12]
        room_hash = hashlib.sha256(
            f"callmedex-{room_suffix}-{settings.JWT_SECRET}".encode()
        ).hexdigest()[:16]
        room_name = f"CMX-{room_hash}"
        room_url = f"https://meet.jit.si/{room_name}"

        return {
            "room_url": room_url,
            "room_name": room_name,
            "provider": "jitsi",
        }

    @staticmethod
    async def generate_video_room(
        consultation_id: str = None,
        room_name_override: Optional[str] = None,
    ) -> dict:
        """Generates a video room (Daily.co with Jitsi fallback in non-production)."""
        return await TelemedicineService.generate_daily_room(
            consultation_id,
            room_name_override=room_name_override,
        )

    # ──────────────────────────────────────────────────────────────────
    # Consultation Lifecycle
    # ──────────────────────────────────────────────────────────────────

    @staticmethod
    async def get_consultation_by_booking(booking_id: str) -> Optional[dict]:
        """Find the latest active or waiting consultation for a booking_id."""
        if not supabase or not booking_id:
            return None
        try:
            res = (
                supabase.table("consultations")
                .select("*")
                .eq("booking_id", booking_id)
                .in_("status", ["scheduled", "waiting", "in_progress"])
                .order("created_at", desc=True)
                .limit(1)
                .execute()
            )
            return res.data[0] if res.data else None
        except Exception as e:
            logger.debug(f"get_consultation_by_booking lookup failed: {e}")
            return None

    @staticmethod
    def _normalize_doctor_user_id(doctor_id: str) -> str:
        """Normalize doctors.id -> users.id so doctor & patient always share the same doctor_id."""
        if not supabase or not doctor_id:
            return doctor_id
        try:
            u_res = supabase.table("users").select("id").eq("id", doctor_id).limit(1).execute()
            if u_res.data:
                return doctor_id
            d_res = supabase.table("doctors").select("user_id").eq("id", doctor_id).limit(1).execute()
            if d_res.data and d_res.data[0].get("user_id"):
                return d_res.data[0]["user_id"]
        except Exception:
            pass
        return doctor_id

    @staticmethod
    async def create_consultation(
        patient_id: str,
        doctor_id: str,
        booking_id: Optional[str] = None,
        notify_waiting: bool = True,
    ) -> dict:
        """
        Create or reuse a consultation session with video room.
        Guarantees one shared room per booking_id so doctor and patient meet together.
        Records NMC 2026 digital consent timestamp.
        """
        normalized_doctor_id = TelemedicineService._normalize_doctor_user_id(doctor_id)

        # Reuse active room for the same booking_id so patient and doctor join the exact same Daily room
        if booking_id and supabase:
            existing = await TelemedicineService.get_consultation_by_booking(booking_id)
            if existing:
                room_info = await TelemedicineService.ensure_room_active(existing)
                if notify_waiting:
                    import asyncio
                    asyncio.create_task(
                        TelemedicineService._notify_provider_waiting(
                            doctor_id=TelemedicineService._normalize_doctor_user_id(
                                existing.get("doctor_id") or normalized_doctor_id
                            ),
                            patient_id=existing.get("patient_id") or patient_id,
                            consultation_id=existing["id"],
                            booking_id=booking_id,
                        )
                    )
                return {
                    "consultation_id": existing["id"],
                    "video_url": room_info["room_url"],
                    "room_name": room_info["room_name"],
                    "provider": room_info["provider"],
                    "status": existing.get("status", "waiting"),
                    "reused": True,
                }

        consultation_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        deterministic_name = TelemedicineService._clean_room_name(booking_id or consultation_id)
        room_info = await TelemedicineService.generate_video_room(
            consultation_id,
            room_name_override=deterministic_name,
        )

        consultation_data = {
            "id": consultation_id,
            "patient_id": patient_id,
            "doctor_id": normalized_doctor_id,
            "booking_id": booking_id,
            "video_room_url": room_info["room_url"],
            "video_room_name": room_info["room_name"],
            "status": "waiting",  # waiting → in_progress → completed / cancelled
            "digital_consent_captured": True,
            "consent_timestamp": now,
            "started_at": None,
            "ended_at": None,
            "created_at": now,
            "updated_at": now,
        }

        if supabase:
            insert_payload = dict(consultation_data)
            last_err = None
            for _ in range(4):
                try:
                    supabase.table("consultations").insert(insert_payload).execute()
                    last_err = None
                    break
                except Exception as e:
                    last_err = e
                    msg = str(e)
                    low = msg.lower()
                    adapted = False
                    # 1. Legacy schema without video_room_name column (PGRST204)
                    if "video_room_name" in msg and "video_room_name" in insert_payload:
                        insert_payload.pop("video_room_name", None)
                        adapted = True
                    # 2. Check constraint before 'waiting' status was migrated (23514)
                    if ("status" in low or "23514" in low or "check constraint" in low) and insert_payload.get("status") == "waiting":
                        insert_payload["status"] = "scheduled"
                        adapted = True
                    # 3. FK pointing to doctors(id) instead of users(id) (23503)
                    if ("doctor_id" in low or "23503" in low or "foreign key" in low):
                        try:
                            d_res = supabase.table("doctors").select("id").eq("user_id", normalized_doctor_id).limit(1).execute()
                            if d_res.data and d_res.data[0].get("id") and d_res.data[0]["id"] != insert_payload.get("doctor_id"):
                                insert_payload["doctor_id"] = d_res.data[0]["id"]
                                adapted = True
                        except Exception:
                            pass
                    if not adapted:
                        break
            if last_err is not None:
                logger.error(f"Failed to create consultation after adaptation: {last_err}")
                raise RuntimeError("Could not create the consultation record") from last_err

        if notify_waiting:
            import asyncio
            asyncio.create_task(
                TelemedicineService._notify_provider_waiting(
                    doctor_id=normalized_doctor_id,
                    patient_id=patient_id,
                    consultation_id=consultation_id,
                    booking_id=booking_id,
                )
            )

        return {
            "consultation_id": consultation_id,
            "video_url": room_info["room_url"],
            "room_name": room_info["room_name"],
            "provider": room_info.get("provider", "daily" if "daily.co" in (room_info.get("room_url") or "") else "jitsi"),
            "status": "waiting",
            "reused": False,
        }

    @staticmethod
    async def _notify_provider_waiting(
        doctor_id: str,
        patient_id: str,
        consultation_id: str,
        booking_id: Optional[str] = None,
    ) -> None:
        """Tell the provider a patient is waiting in their consultation room.

        Best-effort: a notification failure must never sink a room that has
        already been created and handed to the patient.
        """
        if not supabase or not doctor_id:
            return
        try:
            patient_name = "A patient"
            rows = (
                supabase.table("users").select("full_name")
                .eq("id", patient_id).limit(1).execute()
            )
            if rows.data and rows.data[0].get("full_name"):
                patient_name = rows.data[0]["full_name"]

            from app.services.notification_engine import NotificationEngine
            from app.services.push import CHANNEL_APPOINTMENTS

            await NotificationEngine.send_multi(
                user_id=doctor_id,
                channels=["in_app", "push", "email"],
                title="Patient waiting in video consultation room",
                body=f"{patient_name} has joined your CallMedex video room and is waiting for you.",
                data={
                    "consultation_id": consultation_id,
                    "booking_id": booking_id or "",
                    "patient_id": patient_id,
                    "type": "telemed_patient_waiting",
                    "action_url": f"/dashboard/doctor/consult/{booking_id or consultation_id}",
                    "channel_id": CHANNEL_APPOINTMENTS,
                },
            )
        except Exception as e:
            logger.warning(
                f"Could not notify provider {doctor_id} of waiting consultation "
                f"{consultation_id}: {e}"
            )

    @staticmethod
    async def get_consultation(consultation_id: str) -> Optional[dict]:
        """Get consultation details by ID."""
        if not supabase:
            return None
        try:
            result = (
                supabase.table("consultations")
                .select("*")
                .eq("id", consultation_id)
                .execute()
            )
            return result.data[0] if result.data else None
        except Exception as e:
            logger.error(f"Failed to get consultation: {e}")
            return None

    @staticmethod
    async def join_room(consultation_id: str, user_id: str) -> dict:
        """
        Mark that a participant has joined the room.
        If both parties have joined, move status to in_progress.
        """
        now = datetime.now(timezone.utc).isoformat()
        consultation = await TelemedicineService.get_consultation(consultation_id)

        if not consultation:
            return {"success": False, "message": "Consultation not found"}

        if consultation["status"] == "completed":
            return {"success": False, "message": "Consultation already completed"}

        update_data = {"updated_at": now}

        # Move to in_progress if still waiting or scheduled
        if consultation.get("status") in ("waiting", "scheduled"):
            update_data["status"] = "in_progress"
            update_data["started_at"] = now

        if supabase:
            try:
                supabase.table("consultations").update(update_data).eq(
                    "id", consultation_id
                ).execute()
            except Exception as e:
                logger.warning(f"Failed to update consultation on join: {e}")

        return {
            "success": True,
            "consultation_id": consultation_id,
            "video_url": consultation.get("video_room_url"),
            "room_name": consultation.get("video_room_name"),
            "status": update_data.get("status", consultation["status"]),
        }

    @staticmethod
    async def end_consultation(consultation_id: str, ended_by: str) -> dict:
        """End a consultation and mark it for finalization."""
        now = datetime.now(timezone.utc).isoformat()

        if supabase:
            try:
                result = (
                    supabase.table("consultations")
                    .update({
                        "status": "ended",
                        "ended_at": now,
                        "ended_by": ended_by,
                        "updated_at": now,
                    })
                    .eq("id", consultation_id)
                    .in_("status", ["waiting", "in_progress"])
                    .execute()
                )
                if result.data:
                    # The visit happened. Left "confirmed", the stale-booking
                    # sweep cancels it overnight if the AI step never finishes.
                    bk_id = result.data[0].get("booking_id")
                    if bk_id:
                        try:
                            supabase.table("bookings").update({
                                "status": "completed",
                                "updated_at": now,
                            }).eq("id", bk_id).execute()
                        except Exception as bk_err:
                            logger.error(f"Consult ended but booking {bk_id} not completed: {bk_err}")
                    return {"success": True, "message": "Consultation ended"}
                return {"success": False, "message": "Consultation not found or already ended"}
            except Exception as e:
                logger.error(f"Failed to end consultation: {e}")
                return {"success": False, "message": str(e)}

        return {"success": True, "message": "Consultation ended"}

    # ──────────────────────────────────────────────────────────────────
    # History & Queries
    # ──────────────────────────────────────────────────────────────────

    @staticmethod
    async def get_consultation_history(
        user_id: str,
        role: str = "patient",
        limit: int = 20,
    ) -> List[dict]:
        """Get consultation history for a patient or doctor."""
        if not supabase:
            return []

        try:
            field = "patient_id" if role == "patient" else "doctor_id"
            result = (
                supabase.table("consultations")
                .select("*")
                .eq(field, user_id)
                .order("created_at", desc=True)
                .limit(limit)
                .execute()
            )
            return result.data or []
        except Exception as e:
            logger.error(f"Failed to get consultation history: {e}")
            return []

    @staticmethod
    async def get_active_consultations(doctor_id: str) -> List[dict]:
        """Get active/waiting consultations for a consulting provider enriched with patient info."""
        if not supabase:
            return []

        try:
            doc_ids = [doctor_id]
            try:
                d_res = supabase.table("doctors").select("id").eq("user_id", doctor_id).limit(1).execute()
                if getattr(d_res, "data", None) and isinstance(d_res.data, list) and d_res.data[0].get("id"):
                    doc_id_alt = d_res.data[0]["id"]
                    if doc_id_alt != doctor_id:
                        doc_ids.append(doc_id_alt)
            except Exception:
                pass

            q = supabase.table("consultations").select("*")
            if len(doc_ids) > 1:
                q = q.in_("doctor_id", doc_ids)
            else:
                q = q.eq("doctor_id", doctor_id)
            result = (
                q.in_("status", ["scheduled", "waiting", "in_progress"])
                .order("created_at", desc=True)
                .execute()
            )
            consultations = result.data or []
            if not consultations:
                return []

            # Enrich with patient demographics
            patient_ids = list({c["patient_id"] for c in consultations if c.get("patient_id")})
            patient_map = {}
            if patient_ids:
                try:
                    user_res = (
                        supabase.table("users")
                        .select("id, full_name, mobile, email, gender, date_of_birth, city")
                        .in_("id", patient_ids)
                        .execute()
                    )
                    patient_map = {u["id"]: u for u in (user_res.data or [])}
                except Exception as pe:
                    logger.warning(f"Failed to load patient profiles for active consults: {pe}")

            # Enrich with booking details if present
            booking_ids = list({c["booking_id"] for c in consultations if c.get("booking_id")})
            booking_map = {}
            if booking_ids:
                try:
                    bk_res = (
                        supabase.table("bookings")
                        .select("id, service_type, slot_start, notes, status")
                        .in_("id", booking_ids)
                        .execute()
                    )
                    booking_map = {b["id"]: b for b in (bk_res.data or [])}
                except Exception as be:
                    logger.warning(f"Failed to load bookings for active consults: {be}")

            # A consult nobody formally ended keeps its live status forever; once
            # its booking is closed the patient is no longer waiting.
            consultations = [
                c for c in consultations
                if (booking_map.get(c.get("booking_id")) or {}).get("status")
                not in ("cancelled", "completed", "expired", "no_show")
            ]

            now_utc = datetime.now(timezone.utc)
            for c in consultations:
                pid = c.get("patient_id")
                u = patient_map.get(pid) or {}
                c["patient_name"] = u.get("full_name") or "Patient"
                c["patient_mobile"] = u.get("mobile") or ""
                c["patient_email"] = u.get("email") or ""
                c["patient_gender"] = (u.get("gender") or "Unknown").capitalize()
                c["patient_city"] = u.get("city") or ""

                # Age calculation
                dob_str = u.get("date_of_birth")
                if dob_str:
                    try:
                        birth_year = int(str(dob_str)[:4])
                        c["patient_age"] = now_utc.year - birth_year
                    except Exception:
                        c["patient_age"] = None
                else:
                    c["patient_age"] = None

                # Booking & Notes
                b = booking_map.get(c.get("booking_id")) or {}
                c["service_type"] = b.get("service_type") or "Video Consultation"
                c["notes"] = c.get("chief_complaint") or c.get("notes") or b.get("notes") or "Clinical Teleconsultation"
                c["triage_level"] = c.get("priority") or "Standard"

                # Wait time calculation
                created_at_str = c.get("created_at")
                if created_at_str:
                    try:
                        ca = datetime.fromisoformat(str(created_at_str).replace("Z", "+00:00"))
                        if ca.tzinfo is None:
                            ca = ca.replace(tzinfo=timezone.utc)
                        c["elapsed_minutes"] = max(0, int((now_utc - ca).total_seconds() / 60))
                    except Exception:
                        c["elapsed_minutes"] = 0
                else:
                    c["elapsed_minutes"] = 0

            return consultations
        except Exception as e:
            logger.error(f"Failed to get active consultations: {e}")
            return []

    @staticmethod
    async def get_available_doctors(specialization: str = None) -> List[dict]:
        """Get list of doctors available for video consultation."""
        if not supabase:
            return []

        try:
            query = (
                supabase.table("doctors")
                .select("*, users!inner(id, full_name, email, mobile, city, district, state, owner_email, registrant_role)")
                .eq("verification_status", "verified")
            )

            result = query.limit(200 if specialization else 100).execute()
            rows = [d for d in (result.data or []) if not is_test_persona(d.get("users") or {})]

            # Semantic specialization matching using aliases
            if specialization:
                from app.routers.provider_management import matches_specialty
                rows = [d for d in rows if matches_specialty(d.get("specialization", ""), specialization)]

            from app.services import provider_modes
            published = provider_modes.resolve_modes([d.get("user_id") for d in rows])

            fees = SupabaseFees.online_fees([d.get("user_id") for d in rows])

            # Batch load presentation data (bio, fee justification, profile photo) from documents
            doc_user_ids = [d.get("user_id") for d in rows if d.get("user_id")]
            presentation_map: dict[str, dict[str, str]] = {}
            photo_map: dict[str, str] = {}
            if doc_user_ids:
                try:
                    pres_res = (
                        supabase.table("documents")
                        .select("user_id, document_type, file_url, verification_notes")
                        .in_("user_id", doc_user_ids)
                        .in_("document_type", ["provider_presentation", "profile_photo"])
                        .execute()
                    )
                    for row in (pres_res.data or []):
                        uid = row.get("user_id")
                        dtype = row.get("document_type")
                        if dtype == "profile_photo" and row.get("file_url"):
                            photo_map[uid] = row["file_url"]
                        elif dtype == "provider_presentation":
                            try:
                                notes = json.loads(row.get("verification_notes") or "{}")
                                presentation_map[uid] = {
                                    "bio": notes.get("bio", ""),
                                    "fee_justification": notes.get("fee_justification", ""),
                                    "profile_photo_url": notes.get("profile_photo_url", ""),
                                }
                            except Exception:
                                pass
                except Exception as e:
                    logger.warning(f"Could not load provider presentations for telemed: {e}")

            doctors = []
            for d in rows:
                uid = d.get("user_id")
                if not provider_modes.offers_mode(
                    published.get(uid, set()), d.get("consultation_mode"), "online"
                ):
                    continue
                user = d.get("users", {})
                pres = presentation_map.get(uid, {})
                photo_url = photo_map.get(uid) or pres.get("profile_photo_url") or ""
                doctors.append({
                    "doctor_id": user.get("id"),
                    "name": user.get("full_name", "Unknown"),
                    "specialization": d.get("specialization", ""),
                    "qualification": d.get("qualification", ""),
                    "experience_years": d.get("years_of_experience", 0),
                    "consultation_fee": fees.get(uid, d.get("consultation_fee", 0)),
                    "hospital_clinic_name": d.get("hospital_clinic_name", ""),
                    "bio": pres.get("bio") or d.get("bio") or "",
                    "fee_justification": pres.get("fee_justification") or d.get("fee_justification") or "",
                    "profile_photo_url": photo_url,
                    "languages": d.get("languages_spoken", ["English"]),
                    "city": user.get("city", ""),
                    "district": user.get("district", ""),
                    "state": user.get("state", ""),
                    "available": True,
                })
            return doctors
        except Exception as e:
            logger.error(f"Failed to get available doctors: {e}")
            return []

    # ──────────────────────────────────────────────────────────────────
    # AI Pipeline: Transcript → E-Prescription
    # ──────────────────────────────────────────────────────────────────

    @staticmethod
    async def process_consultation_transcript(transcript: str) -> Dict[str, Any]:
        """
        Uses Groq to parse the raw video transcript into a
        structured NMC-compliant e-prescription and summary.
        Optimized for Indian medical context.

        IMPORTANT: This method MUST NOT return fabricated medical data.
        If the AI pipeline is unavailable, it raises an error rather than
        silently generating a fake prescription — a fake prescription is
        a clinical liability and NMC violation.
        """
        if not settings.GROQ_API_KEY:
            logger.error("GROQ_API_KEY is not set — cannot process transcript.")
            raise RuntimeError(
                "E-Prescription generation is unavailable. The AI pipeline is not "
                "configured. Please contact your administrator."
            )

        if not transcript or not transcript.strip():
            raise ValueError("Cannot process an empty transcript.")

        try:
            from groq import Groq
            client = Groq(api_key=settings.GROQ_API_KEY)

            prompt = f"""You are a highly skilled AI Medical Scribe working in India.
            Read the following live transcript of a telemedicine consultation between a doctor and patient.

            Extract the following information strictly:
            1. A brief clinical summary of the patient's condition (2-3 sentences).
            2. Primary diagnosis with ICD-10 code if applicable.
            3. Prescribed medicines — MUST use generic names per Indian NMC 2026 mandate. Include:
               - generic_name, dosage, frequency, duration, route (oral/topical/IV/IM)
            4. Any investigations ordered.
            5. Lifestyle/diet advice given.
            6. Whether the doctor requested a follow-up, and in how many days.

            Transcript:
            {transcript}

            OUTPUT STRICTLY IN JSON FORMAT:
            {{
                "summary": "Brief clinical summary...",
                "diagnosis": "Primary diagnosis with ICD-10 code",
                "medicines": [
                    {{"generic_name": "Medicine Name", "dosage": "500mg", "frequency": "twice a day", "duration": "5 days", "route": "oral"}}
                ],
                "investigations": ["Investigation 1", "Investigation 2"],
                "advice": ["Advice 1", "Advice 2"],
                "requires_followup": true,
                "followup_in_days": 7,
                "generated_eprescription_url": ""
            }}"""

            # Run the blocking Groq call in a thread pool to avoid blocking the event loop
            import asyncio
            response = await asyncio.to_thread(
                lambda: client.chat.completions.create(
                    model="llama-3.3-70b-versatile",
                    response_format={"type": "json_object"},
                    messages=[
                        {"role": "system", "content": "You are a precise JSON output generator. Output only valid JSON."},
                        {"role": "user", "content": prompt}
                    ],
                    timeout=30.0,
                )
            )

            response_text = response.choices[0].message.content
            result = json.loads(response_text)

            # Validate the result has at minimum a diagnosis and summary
            if not result.get("diagnosis") or not result.get("summary"):
                raise ValueError("AI response missing required fields (diagnosis, summary)")

            return result

        except json.JSONDecodeError as e:
            logger.error(f"Failed to parse Groq response as JSON: {e}")
            raise RuntimeError(
                "E-Prescription generation failed: could not parse the AI output. "
                "The transcript must be reviewed manually."
            )
        except Exception as e:
            logger.error(f"Groq API Error in E-Prescription: {e}")
            raise RuntimeError(
                f"E-Prescription generation failed: {str(e)[:200]}. "
                "The transcript must be reviewed manually."
            )

    @staticmethod
    async def finalize_consultation(
        consultation_id: str,
        transcript: str,
    ) -> dict:
        """
        Finalize a consultation: run AI pipeline and store results.
        """
        # Run AI pipeline
        ai_output = await TelemedicineService.process_consultation_transcript(transcript)
        now = datetime.now(timezone.utc).isoformat()

        if supabase:
            try:
                update_data = {
                    "status": "completed",
                    "transcript_text": transcript,
                    "ai_summary": ai_output.get("summary", ""),
                    "ai_diagnosis": ai_output.get("diagnosis", ""),
                    "ai_medicines": ai_output.get("medicines", []),
                    "ai_investigations": ai_output.get("investigations", []),
                    "ai_advice": ai_output.get("advice", []),
                    "eprescription_url": ai_output.get("generated_eprescription_url", ""),
                    "requires_followup": ai_output.get("requires_followup", False),
                    "followup_in_days": ai_output.get("followup_in_days"),
                    "ended_at": now,
                    "updated_at": now,
                }
                supabase.table("consultations").update(update_data).eq(
                    "id", consultation_id
                ).execute()
                # Also mark any linked video booking completed cleanly
                c_row = (
                    supabase.table("consultations")
                    .select("booking_id")
                    .eq("id", consultation_id)
                    .limit(1)
                    .execute()
                )
                bk_id = c_row.data[0].get("booking_id") if c_row.data else None
                if bk_id:
                    supabase.table("bookings").update({
                        "status": "completed",
                        "updated_at": now,
                    }).eq("id", bk_id).execute()
            except Exception as e:
                logger.error(f"Failed to finalize consultation in DB: {e}")

        return {
            "success": True,
            "consultation_id": consultation_id,
            "ai_analysis": ai_output,
        }

    # ──────────────────────────────────────────────────────────────────
    # Pre-Intake & 1-Click Post-Consultation Action Hub
    # ──────────────────────────────────────────────────────────────────

    @staticmethod
    async def submit_pre_intake(
        consultation_id: str,
        symptoms: str,
        duration: str,
        pain_score: int,
        active_medications: str = "",
        allergies: str = "",
    ) -> dict:
        """
        Processes pre-call patient intake and generates a clinical note for the doctor.
        """
        now = datetime.now(timezone.utc).isoformat()
        intake_summary = f"Symptoms: {symptoms} ({duration}). Pain Score: {pain_score}/10. Meds: {active_medications or 'None'}. Allergies: {allergies or 'None'}."

        if supabase:
            try:
                supabase.table("consultations").update({
                    "transcript_text": f"[PRE-INTAKE] {intake_summary}",
                    "updated_at": now,
                }).eq("id", consultation_id).execute()
            except Exception as e:
                logger.warning(f"Failed to update pre-intake in DB: {e}")

        return {
            "success": True,
            "consultation_id": consultation_id,
            "intake_summary": intake_summary,
        }

    @staticmethod
    async def order_prescribed_actions(
        consultation_id: str,
        patient_id: str,
        action_type: str,  # 'pharmacy' or 'diagnostics'
        address: str = "Patient Default Address",
    ) -> dict:
        """
        1-Click Post-Consultation Dispatch:
        Routes prescribed medicines to pharmacy partner or dispatches phlebotomist for lab tests.
        """
        consultation = await TelemedicineService.get_consultation(consultation_id) or {}

        if action_type == "pharmacy":
            medicines = consultation.get("ai_medicines", [])
            med_text = ", ".join([m.get("generic_name", "") for m in medicines if isinstance(m, dict)])
            notes = f"Telemedicine E-Prescription Order ({consultation_id[:8]}): {med_text or 'Prescribed medications'}"
            provider_type = "pharmacy"
        else:
            investigations = consultation.get("ai_investigations", [])
            inv_text = ", ".join(investigations) if isinstance(investigations, list) else str(investigations)
            notes = f"Telemedicine Prescribed Lab Test ({consultation_id[:8]}): {inv_text or 'Diagnostic blood tests'}"
            provider_type = "phlebotomist"

        # This used to write a bare dispatch_requests row with status
        # "searching" and no coordinates: no candidate search, no offers, no
        # email, no push. Nobody was ever told, and the periodic sweep
        # cancelled it minutes later — while the patient had been told
        # "Successfully created". Go through the engine so the order actually
        # reaches a provider.
        lat, lng, resolved_address = TelemedicineService._resolve_patient_location(
            patient_id, address
        )
        if lat is None or lng is None:
            return {
                "success": False,
                "action_type": action_type,
                "message": (
                    "We could not pin your delivery address. Please set your "
                    "address on your profile, then reorder."
                ),
            }

        from app.services.dispatch_engine import UniversalDispatchEngine

        result = await UniversalDispatchEngine.create_dispatch(
            patient_id=patient_id,
            patient_lat=float(lat),
            patient_lng=float(lng),
            patient_address=resolved_address,
            provider_type=provider_type,
            service_subtype="teleconsult_followup",
            booking_id=consultation.get("booking_id"),
            notes=notes,
            priority="normal",
        )

        return {
            "success": True,
            "action_type": action_type,
            "dispatch_id": result["dispatch_id"],
            "providers_notified": result.get("all_candidates", 0),
            "message": result.get("message")
            or f"Successfully created 1-click {action_type} request.",
        }

    @staticmethod
    def _resolve_patient_location(patient_id: str, address: str):
        """Best coordinates we can get for a post-consultation order.

        `users` carries no lat/lng, so the address is geocoded. Returns
        (None, None, address) when it cannot be resolved — the caller then
        refuses rather than dispatching a provider to a guessed location.
        """
        stored_address, city = "", ""
        if supabase and patient_id:
            try:
                rows = (
                    supabase.table("users").select("address, city")
                    .eq("id", patient_id).limit(1).execute()
                )
                if rows.data:
                    stored_address = rows.data[0].get("address") or ""
                    city = rows.data[0].get("city") or ""
            except Exception as e:
                logger.warning(f"Could not read address for patient {patient_id}: {e}")

        # The router's default placeholder is not an address anyone can drive to.
        candidate = address if address and address != "Patient Default Address" else stored_address
        if not candidate and not city:
            return None, None, address

        try:
            from app.services.geocoding import geocode_address, GeocodingError
            try:
                lat, lng = geocode_address(address=candidate or city, city=city)
                return lat, lng, candidate or city
            except GeocodingError as e:
                logger.warning(
                    f"Post-consultation order for {patient_id}: geocoding "
                    f"{candidate!r} (city={city!r}) failed: {e}"
                )
        except Exception as e:
            logger.warning(f"Geocoding unavailable for patient {patient_id}: {e}")

        return None, None, candidate or address
