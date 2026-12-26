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
    def _consultation_kind_for_role(provider_role: Optional[str]) -> str:
        role = (provider_role or "doctor").strip().lower()
        if role == "physiotherapist":
            return "physiotherapy"
        if role == "dietitian":
            return "dietetics"
        return "medical"

    @staticmethod
    def _resolve_provider_identity_and_role(
        provider_id: str,
        expected_role: Optional[str] = None,
    ) -> tuple[str, str]:
        """Resolve any provider user_id or role-profile id -> (users.id, provider_role).

        Checks `users`, `doctors`, `physiotherapists`, and `dietitians`.
        NEVER falls back to querying `doctors` when expected_role is explicitly
        a non-doctor role (e.g. 'physiotherapist' or 'dietitian').
        """
        exp = (expected_role or "").strip().lower()
        default_role = exp if exp in ("doctor", "physiotherapist", "dietitian", "nurse", "admin") else "doctor"
        if not supabase or not provider_id:
            return provider_id, default_role
        try:
            u_res = supabase.table("users").select("id, role").eq("id", provider_id).limit(1).execute()
            if getattr(u_res, "data", None) and isinstance(u_res.data, list) and u_res.data[0].get("id"):
                u_role = (u_res.data[0].get("role") or default_role).strip().lower()
                if u_role not in ("doctor", "physiotherapist", "dietitian", "nurse", "admin"):
                    u_role = default_role
                return u_res.data[0]["id"], u_role
        except Exception:
            pass

        lookup_order = (
            [(exp, {"physiotherapist": "physiotherapists", "dietitian": "dietitians", "doctor": "doctors"}[exp])]
            if exp in ("doctor", "physiotherapist", "dietitian")
            else [("doctors", "doctor"), ("physiotherapists", "physiotherapist"), ("dietitians", "dietitian")]
        )
        # Normalize tuple order to (table_name, role_name)
        normalized_order = [
            (item[1], item[0]) if item[0] in ("doctor", "physiotherapist", "dietitian") else item
            for item in lookup_order
        ]
        for table_name, role_name in normalized_order:
            try:
                p_res = supabase.table(table_name).select("user_id").eq("id", provider_id).limit(1).execute()
                if getattr(p_res, "data", None) and isinstance(p_res.data, list) and p_res.data[0].get("user_id"):
                    return p_res.data[0]["user_id"], role_name
            except Exception:
                pass
        return provider_id, default_role

    @staticmethod
    def _normalize_provider_user_id(provider_id: str, expected_role: Optional[str] = None) -> str:
        """Role-aware normalizer: resolves users.id, doctors.id, physiotherapists.id, dietitians.id -> users.id."""
        uid, _ = TelemedicineService._resolve_provider_identity_and_role(provider_id, expected_role=expected_role)
        return uid

    @staticmethod
    def _normalize_doctor_user_id(doctor_id: str) -> str:
        """Backward-compatible alias for _normalize_provider_user_id."""
        return TelemedicineService._normalize_provider_user_id(doctor_id)

    @staticmethod
    def _provider_profile_ids(user_id: str, role: Optional[str] = None) -> List[str]:
        """Return [user_id, ...profile_ids] so consultations stored under legacy profile IDs still match."""
        ids: List[str] = [user_id] if user_id else []
        if not supabase or not user_id:
            return ids
        norm_role = (role or "").strip().lower()
        if not norm_role:
            _, norm_role = TelemedicineService._resolve_provider_identity_and_role(user_id)
        table_map = {
            "doctor": ("doctors",),
            "physiotherapist": ("physiotherapists",),
            "dietitian": ("dietitians",),
        }
        tables = table_map.get(norm_role, ("doctors", "physiotherapists", "dietitians"))
        for table_name in tables:
            try:
                p_res = supabase.table(table_name).select("id").eq("user_id", user_id).limit(1).execute()
                if getattr(p_res, "data", None) and isinstance(p_res.data, list):
                    pid = p_res.data[0].get("id")
                    if pid and pid not in ids:
                        ids.append(pid)
            except Exception:
                pass
        return ids

    @staticmethod
    def _fetch_physio_consultation_records(
        consultation_id: Optional[str] = None,
        booking_id: Optional[str] = None,
    ) -> tuple[Optional[dict], Optional[dict], List[dict], List[dict]]:
        """Return (latest_assessment, latest_exercise_plan, all_assessments, all_plans) for a physio session."""
        if not supabase or (not consultation_id and not booking_id):
            return None, None, [], []
        assessments: List[dict] = []
        plans: List[dict] = []
        for table_name, bucket in (
            ("physio_assessments", assessments),
            ("physio_exercise_plans", plans),
        ):
            try:
                seen: set = set()
                if consultation_id:
                    r1 = (
                        supabase.table(table_name)
                        .select("*")
                        .eq("consultation_id", consultation_id)
                        .order("created_at", desc=True)
                        .execute()
                    )
                    for row in (getattr(r1, "data", None) or []):
                        if isinstance(row, dict) and row.get("id") not in seen:
                            seen.add(row.get("id"))
                            bucket.append(row)
                if booking_id:
                    r2 = (
                        supabase.table(table_name)
                        .select("*")
                        .eq("booking_id", booking_id)
                        .order("created_at", desc=True)
                        .execute()
                    )
                    for row in (getattr(r2, "data", None) or []):
                        if isinstance(row, dict) and row.get("id") not in seen:
                            seen.add(row.get("id"))
                            bucket.append(row)
            except Exception as e:
                logger.debug(f"Could not fetch {table_name} for consult={consultation_id}/booking={booking_id}: {e}")
        return (
            assessments[0] if assessments else None,
            plans[0] if plans else None,
            assessments,
            plans,
        )

    @staticmethod
    async def create_consultation(
        patient_id: str,
        doctor_id: str,
        booking_id: Optional[str] = None,
        notify_waiting: bool = True,
        provider_role: Optional[str] = None,
    ) -> dict:
        """
        Create or reuse a consultation session with video room.
        Guarantees one shared room per booking_id so provider and patient meet together.
        Records NMC 2026 digital consent timestamp and role-accurate provider_role / consultation_kind.
        """
        normalized_doctor_id, detected_role = TelemedicineService._resolve_provider_identity_and_role(
            doctor_id,
            expected_role=provider_role,
        )
        resolved_role = (provider_role or detected_role or "doctor").strip().lower()
        if resolved_role not in ("doctor", "physiotherapist", "dietitian", "nurse", "admin"):
            resolved_role = detected_role if detected_role in ("doctor", "physiotherapist", "dietitian", "nurse", "admin") else "doctor"
        consultation_kind = TelemedicineService._consultation_kind_for_role(resolved_role)

        # Reuse active room for the same booking_id so patient and provider join the exact same Daily room
        if booking_id and supabase:
            existing = await TelemedicineService.get_consultation_by_booking(booking_id)
            if existing:
                room_info = await TelemedicineService.ensure_room_active(existing)
                ex_role = (existing.get("provider_role") or resolved_role or "doctor").strip().lower()
                ex_kind = existing.get("consultation_kind") or TelemedicineService._consultation_kind_for_role(ex_role)
                if notify_waiting:
                    import asyncio
                    asyncio.create_task(
                        TelemedicineService._notify_provider_waiting(
                            doctor_id=TelemedicineService._normalize_provider_user_id(
                                existing.get("doctor_id") or normalized_doctor_id,
                                expected_role=ex_role,
                            ),
                            patient_id=existing.get("patient_id") or patient_id,
                            consultation_id=existing["id"],
                            booking_id=booking_id,
                            provider_role=ex_role,
                        )
                    )
                return {
                    "consultation_id": existing["id"],
                    "video_url": room_info["room_url"],
                    "room_name": room_info["room_name"],
                    "provider": room_info["provider"],
                    "provider_role": ex_role,
                    "consultation_kind": ex_kind,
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
            "provider_role": resolved_role,
            "consultation_kind": consultation_kind,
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
            for _ in range(6):
                try:
                    supabase.table("consultations").insert(insert_payload).execute()
                    last_err = None
                    break
                except Exception as e:
                    last_err = e
                    msg = str(e)
                    low = msg.lower()
                    adapted = False
                    # 1. Legacy schema without newer columns (PGRST204)
                    for opt_col in ("video_room_name", "provider_role", "consultation_kind"):
                        if opt_col in msg and opt_col in insert_payload:
                            insert_payload.pop(opt_col, None)
                            adapted = True
                    # 2. Check constraint before 'waiting' status was migrated (23514)
                    if ("status" in low or "23514" in low or "check constraint" in low) and insert_payload.get("status") == "waiting":
                        insert_payload["status"] = "scheduled"
                        adapted = True
                    # 3. FK pointing to doctors(id) instead of users(id) (23503) — DOCTORS ONLY!
                    # NEVER fall back to querying `doctors` for a physiotherapist or dietitian.
                    if resolved_role == "doctor" and ("doctor_id" in low or "23503" in low or "foreign key" in low):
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

            # Sync any pre-call patient intake already submitted for this booking
            if booking_id:
                try:
                    pre_intake = await TelemedicineService.get_intake_data(
                        booking_id=booking_id, consultation_id=None, patient_id=patient_id
                    )
                    if isinstance(pre_intake, dict) and pre_intake:
                        TelemedicineService._safe_update_consultation(
                            consultation_id,
                            {
                                "chief_complaint": pre_intake.get("symptoms") or "",
                                "intake_data": pre_intake,
                            },
                        )
                except Exception:
                    pass

        if notify_waiting:
            import asyncio
            asyncio.create_task(
                TelemedicineService._notify_provider_waiting(
                    doctor_id=normalized_doctor_id,
                    patient_id=patient_id,
                    consultation_id=consultation_id,
                    booking_id=booking_id,
                    provider_role=resolved_role,
                )
            )

        return {
            "consultation_id": consultation_id,
            "video_url": room_info["room_url"],
            "room_name": room_info["room_name"],
            "provider": room_info.get("provider", "daily" if "daily.co" in (room_info.get("room_url") or "") else "jitsi"),
            "provider_role": resolved_role,
            "consultation_kind": consultation_kind,
            "status": "waiting",
            "reused": False,
        }

    @staticmethod
    async def _notify_provider_waiting(
        doctor_id: str,
        patient_id: str,
        consultation_id: str,
        booking_id: Optional[str] = None,
        provider_role: Optional[str] = None,
    ) -> None:
        """Tell the provider a patient is waiting in their consultation room.

        Role-aware: sends physiotherapists to `/dashboard/physiotherapist/consult/{id}`
        with tele-rehab copy (never `/dashboard/doctor/consult/...`).
        """
        if not supabase or not doctor_id:
            return
        try:
            resolved_role = (provider_role or "").strip().lower()
            if not resolved_role:
                _, resolved_role = TelemedicineService._resolve_provider_identity_and_role(doctor_id)

            patient_name = "A patient"
            rows = (
                supabase.table("users").select("full_name")
                .eq("id", patient_id).limit(1).execute()
            )
            if rows.data and rows.data[0].get("full_name"):
                patient_name = rows.data[0]["full_name"]

            ref_id = booking_id or consultation_id
            if resolved_role == "physiotherapist":
                title = "Patient waiting in tele-rehab video room"
                body = f"{patient_name} has joined your CallMedex tele-rehab room and is waiting for you."
                action_url = f"/dashboard/physiotherapist/consult/{ref_id}"
            elif resolved_role == "dietitian":
                title = "Patient waiting in nutrition video room"
                body = f"{patient_name} has joined your CallMedex nutrition video room and is waiting for you."
                action_url = f"/dashboard/dietitian/consult/{ref_id}"
            else:
                title = "Patient waiting in video consultation room"
                body = f"{patient_name} has joined your CallMedex video room and is waiting for you."
                action_url = f"/dashboard/doctor/consult/{ref_id}"

            from app.services.notification_engine import NotificationEngine
            from app.services.push import CHANNEL_APPOINTMENTS

            await NotificationEngine.send_multi(
                user_id=doctor_id,
                channels=["in_app", "push", "email"],
                title=title,
                body=body,
                data={
                    "consultation_id": consultation_id,
                    "booking_id": booking_id or "",
                    "patient_id": patient_id,
                    "provider_role": resolved_role,
                    "type": "telemed_patient_waiting",
                    "action_url": action_url,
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
                            c_role = str(result.data[0].get("provider_role") or "").strip().lower()
                            c_kind = str(result.data[0].get("consultation_kind") or "").strip().lower()
                            doc_uid = result.data[0].get("doctor_id") or ""
                            if not c_role and doc_uid:
                                _, c_role = TelemedicineService._resolve_provider_identity_and_role(doc_uid)
                            if c_role != "physiotherapist" and c_kind != "physiotherapy":
                                from app.services.wallet_accrual import accrue_booking_completion
                                accrue_booking_completion(
                                    bk_id,
                                    actor_id=ended_by,
                                    reason_label="Video Consultation",
                                )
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
        """Get consultation history for a patient or provider (doctor/physiotherapist/dietitian)."""
        if not supabase:
            return []

        try:
            if role == "patient":
                result = (
                    supabase.table("consultations")
                    .select("*")
                    .eq("patient_id", user_id)
                    .order("created_at", desc=True)
                    .limit(limit)
                    .execute()
                )
            else:
                provider_ids = TelemedicineService._provider_profile_ids(user_id, role)
                q = supabase.table("consultations").select("*")
                if len(provider_ids) > 1:
                    q = q.in_("doctor_id", provider_ids)
                else:
                    q = q.eq("doctor_id", user_id)
                result = (
                    q.order("created_at", desc=True)
                    .limit(limit)
                    .execute()
                )
            rows = result.data or []
            if not rows:
                return []

            # Exclude consultations linked to cancelled/expired bookings
            booking_ids = list({c["booking_id"] for c in rows if c.get("booking_id")})
            if booking_ids:
                try:
                    bk_res = (
                        supabase.table("bookings")
                        .select("id, status")
                        .in_("id", booking_ids)
                        .execute()
                    )
                    bk_status = {b["id"]: (b.get("status") or "").lower() for b in (bk_res.data or [])}
                    rows = [
                        c for c in rows
                        if bk_status.get(c.get("booking_id")) not in ("cancelled", "expired", "no_show")
                    ]
                except Exception as be:
                    logger.debug(f"History booking filter skipped: {be}")
            return rows
        except Exception as e:
            logger.error(f"Failed to get consultation history: {e}")
            return []

    @staticmethod
    async def get_active_consultations(doctor_id: str) -> List[dict]:
        """Get active/waiting consultations for a consulting provider (doctor/physio/dietitian) enriched with patient info."""
        if not supabase:
            return []

        try:
            doc_ids = TelemedicineService._provider_profile_ids(doctor_id)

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
                c_role = (c.get("provider_role") or "").lower()
                c_kind = c.get("consultation_kind") or TelemedicineService._consultation_kind_for_role(c_role)
                c["provider_role"] = c_role or "doctor"
                c["consultation_kind"] = c_kind
                default_svc_label = (
                    "Tele-Rehab Video Consultation"
                    if c_kind == "physiotherapy"
                    else "Video Consultation"
                )
                c["service_type"] = b.get("service_type") or default_svc_label
                c["notes"] = c.get("chief_complaint") or c.get("notes") or b.get("notes") or default_svc_label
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
    def _normalize_medicine_item(m: Any) -> Optional[dict]:
        if not isinstance(m, dict):
            return None
        name = str(m.get("generic_name") or m.get("name") or "").strip()
        if not name:
            return None
        form = str(m.get("form") or "").strip() or "Tablet"
        route = str(m.get("route") or "").strip()
        if not route:
            fl = form.lower()
            if "inj" in fl:
                route = "IV / IM"
            elif "drop" in fl:
                route = "Topical / Drops"
            elif "inh" in fl or "rotacap" in fl:
                route = "Inhalation"
            elif "oint" in fl or "cream" in fl or "gel" in fl:
                route = "Topical"
            else:
                route = "Oral"
        dosage = str(m.get("dosage") or m.get("dose") or "1 unit").strip()
        frequency = str(m.get("frequency") or m.get("freq") or "OD").strip()
        duration = str(m.get("duration") or m.get("days") or "5 days").strip()
        instructions = str(m.get("instructions") or m.get("notes") or "After meals").strip()
        return {
            "generic_name": name,
            "name": name,
            "form": form,
            "route": route,
            "dosage": dosage,
            "dose": dosage,
            "frequency": frequency,
            "freq": frequency,
            "duration": duration,
            "days": duration,
            "instructions": instructions,
            "notes": instructions,
        }

    @staticmethod
    def _safe_update_consultation(consultation_id: str, update_data: dict) -> bool:
        """Update consultations row while gracefully stripping columns absent on legacy schemas."""
        if not supabase or not consultation_id:
            return False
        payload = dict(update_data)
        for _ in range(12):
            if not payload:
                return False
            try:
                supabase.table("consultations").update(payload).eq("id", consultation_id).execute()
                return True
            except Exception as e:
                msg = str(e)
                removed = False
                for col in list(payload.keys()):
                    if col in msg and ("PGRST204" in msg or "42703" in msg or "column" in msg.lower() or "schema cache" in msg.lower()):
                        payload.pop(col, None)
                        removed = True
                if not removed:
                    logger.error(f"Failed to update consultation {consultation_id}: {e}")
                    return False
        return False

    @staticmethod
    def _upsert_doc_record(
        user_id: str,
        document_type: str,
        file_url: str,
        file_name: str,
        payload_obj: dict,
        replace_existing: bool = True,
    ) -> Optional[str]:
        """Persist a structured JSON record in `documents` as a schema-safe ledger."""
        if not supabase or not user_id:
            return None
        now = datetime.now(timezone.utc).isoformat()
        notes_json = json.dumps(payload_obj, default=str)
        try:
            if replace_existing:
                existing = (
                    supabase.table("documents")
                    .select("id")
                    .eq("user_id", user_id)
                    .eq("document_type", document_type)
                    .eq("file_url", file_url)
                    .limit(1)
                    .execute()
                )
                if getattr(existing, "data", None) and isinstance(existing.data, list) and existing.data[0].get("id"):
                    doc_id = existing.data[0]["id"]
                    supabase.table("documents").update({
                        "file_name": file_name,
                        "verification_notes": notes_json,
                        "verification_status": "verified",
                        "verified_at": now,
                    }).eq("id", doc_id).execute()
                    return doc_id

            doc_id = str(uuid.uuid4())
            supabase.table("documents").insert({
                "id": doc_id,
                "user_id": user_id,
                "document_type": document_type,
                "file_url": file_url,
                "file_name": file_name,
                "verification_status": "verified",
                "verification_notes": notes_json,
                "verified_at": now,
                "uploaded_at": now,
            }).execute()
            return doc_id
        except Exception as e:
            logger.warning(f"Could not persist {document_type} document for {user_id}: {e}")
            return None

    @staticmethod
    def _extract_prescription_from_consultation(row: dict) -> Optional[dict]:
        """Normalize a consultations row (or prescription_json) into a unified e-Rx object."""
        if not isinstance(row, dict):
            return None
        pjson = row.get("prescription_json") if isinstance(row.get("prescription_json"), dict) else {}
        meds_raw = pjson.get("medicines") or row.get("ai_medicines") or []
        meds = [m for m in (TelemedicineService._normalize_medicine_item(x) for x in meds_raw) if m]
        labs = pjson.get("lab_tests") or row.get("ai_investigations") or []
        if not isinstance(labs, list):
            labs = []
        advice = pjson.get("advice") or row.get("ai_advice") or []
        if not isinstance(advice, list):
            advice = []
        diagnosis = str(pjson.get("diagnosis") or row.get("ai_diagnosis") or "").strip()
        summary = str(pjson.get("summary") or row.get("ai_summary") or "").strip()
        clinical_notes = str(pjson.get("clinical_notes") or row.get("clinical_notes") or "").strip()
        if not (diagnosis or meds or labs or summary or clinical_notes or row.get("status") == "completed"):
            return None
        p_role = (row.get("provider_role") or pjson.get("provider_role") or "").strip().lower()
        c_kind = (row.get("consultation_kind") or pjson.get("consultation_kind") or "").strip().lower()
        is_rehab = (p_role == "physiotherapist" or c_kind == "physiotherapy")
        if is_rehab and not (diagnosis or meds or labs or summary or clinical_notes):
            return None
        return {
            "id": row.get("id") or "",
            "consultation_id": row.get("id") or "",
            "booking_id": row.get("booking_id") or pjson.get("booking_id") or "",
            "patient_id": row.get("patient_id") or pjson.get("patient_id") or "",
            "doctor_id": row.get("doctor_id") or pjson.get("doctor_id") or "",
            "provider_role": p_role or "doctor",
            "consultation_kind": c_kind or TelemedicineService._consultation_kind_for_role(p_role or "doctor"),
            "is_rehab_plan": is_rehab,
            "doctor_name": pjson.get("doctor_name") or "",
            "doctor_qualification": pjson.get("doctor_qualification") or "",
            "doctor_reg_number": pjson.get("doctor_reg_number") or "",
            "patient_name": pjson.get("patient_name") or "",
            "patient_email": pjson.get("patient_email") or row.get("rx_sent_to_email") or "",
            "diagnosis": diagnosis,
            "summary": summary or clinical_notes or ("Tele-rehabilitation session completed." if is_rehab else "Clinical teleconsultation completed."),
            "clinical_notes": clinical_notes or summary,
            "medicines": [] if is_rehab else meds,
            "lab_tests": [] if is_rehab else [str(t) for t in labs if str(t).strip()],
            "investigations": [] if is_rehab else [str(t) for t in labs if str(t).strip()],
            "advice": [str(a) for a in advice if str(a).strip()],
            "requires_followup": bool(pjson.get("requires_followup", row.get("requires_followup", False))),
            "followup_in_days": pjson.get("followup_in_days") or row.get("followup_in_days"),
            "vitals_recorded": pjson.get("vitals_recorded") or row.get("vitals_recorded") or {},
            "rx_sent_at": row.get("rx_sent_at") or pjson.get("rx_sent_at"),
            "rx_sent_to_email": row.get("rx_sent_to_email") or pjson.get("rx_sent_to_email") or "",
            "created_at": row.get("ended_at") or row.get("updated_at") or row.get("created_at") or "",
            "status": row.get("status") or "completed",
        }

    @staticmethod
    async def parse_rx_draft(text: str) -> Dict[str, Any]:
        """Parse dictated or written clinical Rx notes into structured diagnosis, medicines (incl. injections), and lab tests."""
        clean_text = (text or "").strip()
        if not clean_text:
            return {
                "diagnosis": "",
                "medicines": [],
                "lab_tests": [],
                "clinical_notes": "",
                "advice": [],
                "followup_in_days": None,
                "parser": "empty",
            }

        if settings.GROQ_API_KEY:
            try:
                from groq import Groq
                import asyncio
                client = Groq(api_key=settings.GROQ_API_KEY)
                prompt = f"""You are an Indian clinical e-Prescription parser.
Convert the doctor's dictated or free-text prescription into structured JSON.
Support ALL dosage forms: Tablet, Capsule, Injection (IV/IM/SC), Syrup, Drops, Inhaler, Ointment, IV Fluid, Sachet.
Use generic names per NMC 2026 mandate where clear.

Doctor's input:
{clean_text}

OUTPUT STRICTLY IN JSON FORMAT:
{{
  "diagnosis": "Diagnosis with ICD-10 if applicable or empty string",
  "medicines": [
    {{
      "generic_name": "Medicine name & strength e.g. Ceftriaxone 1g",
      "form": "Tablet | Capsule | Injection | Syrup | Drops | Inhaler | Ointment | IV Fluid | Sachet",
      "route": "Oral | IV | IM | SC | Topical | Inhalation | Drops",
      "dosage": "e.g. 1 tab / 1 vial / 5ml",
      "frequency": "OD | BD | TID | QID | HS | Stat | SOS",
      "duration": "e.g. 5 days / Single dose",
      "instructions": "e.g. After meals / Slow IV over 15 mins"
    }}
  ],
  "lab_tests": ["Complete Blood Count (CBC)"],
  "clinical_notes": "Advice and clinical notes",
  "advice": ["Drink plenty of fluids"],
  "followup_in_days": 5
}}"""
                response = await asyncio.to_thread(
                    lambda: client.chat.completions.create(
                        model="llama-3.3-70b-versatile",
                        response_format={"type": "json_object"},
                        messages=[
                            {"role": "system", "content": "Output valid JSON only."},
                            {"role": "user", "content": prompt},
                        ],
                        timeout=20.0,
                    )
                )
                parsed = json.loads(response.choices[0].message.content)
                meds = [m for m in (TelemedicineService._normalize_medicine_item(x) for x in (parsed.get("medicines") or [])) if m]
                return {
                    "diagnosis": str(parsed.get("diagnosis") or "").strip(),
                    "medicines": meds,
                    "lab_tests": [str(t).strip() for t in (parsed.get("lab_tests") or []) if str(t).strip()],
                    "clinical_notes": str(parsed.get("clinical_notes") or "").strip(),
                    "advice": [str(a).strip() for a in (parsed.get("advice") or []) if str(a).strip()],
                    "followup_in_days": parsed.get("followup_in_days"),
                    "parser": "groq",
                }
            except Exception as e:
                logger.warning(f"Groq Rx draft parse failed, falling back to deterministic parser: {e}")

        # Deterministic Indian clinical Rx parser (works offline / without GROQ_API_KEY)
        import re
        diagnosis = ""
        medicines: List[dict] = []
        lab_tests: List[str] = []
        advice: List[str] = []
        notes_parts: List[str] = []
        followup_days: Optional[int] = None

        known_labs = [
            (r"\b(?:cbc|complete\s+blood\s+count)\b", "Complete Blood Count (CBC)"),
            (r"\b(?:cbp|complete\s+blood\s+picture)\b", "Complete Blood Picture (CBP)"),
            (r"\b(?:crp|c[\s\-]*reactive\s+protein)\b", "C-Reactive Protein (CRP)"),
            (r"\b(?:esr|erythrocyte\s+sedimentation\s+rate)\b", "Erythrocyte Sedimentation Rate (ESR)"),
            (r"\b(?:lft|liver\s+function\s+test)\b", "Liver Function Test (LFT)"),
            (r"\b(?:kft|kidney\s+function\s+test)\b", "Kidney Function Test (KFT)"),
            (r"\b(?:rft|renal\s+function\s+test)\b", "Renal Function Test (RFT)"),
            (r"\bhba1c\b", "HbA1c (Glycated Hemoglobin)"),
            (r"\b(?:fbs|fasting\s+blood\s+sugar)\b", "Fasting Blood Sugar (FBS)"),
            (r"\b(?:ppbs|post\s+prandial\s+blood\s+sugar)\b", "Post Prandial Blood Sugar (PPBS)"),
            (r"\b(?:rbs|random\s+blood\s+sugar)\b", "Random Blood Sugar (RBS)"),
            (r"\blipid\s+profile\b", "Lipid Profile"),
            (r"\bthyroid\s+profile\b", "Thyroid Profile (T3, T4, TSH)"),
            (r"\btsh\b", "Thyroid Stimulating Hormone (TSH)"),
            (r"\burine\s+routine\b", "Urine Routine & Microscopy"),
            (r"\bdengue(?:\s+ns1)?\b", "Dengue NS1 Antigen & IgM/IgG"),
            (r"\bwidal\b", "Widal Test (Typhoid)"),
            (r"\bmalaria(?:\s+parasite)?\b", "Malaria Parasite (MP)"),
            (r"\bvitamin\s+d\b", "25 Hydroxy Vitamin D"),
            (r"\bvitamin\s+b12\b", "Vitamin B12"),
            (r"\bserum\s+creatinine\b", "Serum Creatinine"),
            (r"\b(?:serum\s+)?electrolytes\b", "Serum Electrolytes"),
            (r"\becg\b", "ECG (12-Lead Resting)"),
            (r"\bchest\s+x[\-\s]?ray\b", "Chest X-Ray"),
            (r"\bx[\-\s]?ray\b", "X-Ray"),
            (r"\bultrasound(?:\s+scan)?\b", "Ultrasound Scan"),
            (r"\bmri\s+scan\b", "MRI Scan"),
            (r"\bct\s+scan\b", "CT Scan"),
        ]

        # Split lines, semicolons, AND continuous speech-to-text dictation before clinical markers
        marker_lookahead = (
            r"(?=(?:\b(?:tab\.?|tablet|cap\.?|capsule|inj\.?|injection|syp\.?|syrup|susp\.?|suspension|"
            r"drops?|oint\.?|ointment|cream|gel|inhaler|rotacap|respules?|iv\s+fluid|sachet|"
            r"diagnosis|dx|impression|labs?|tests?|investigations?|advice|follow[\s\-]*up)\b))"
        )
        segments = [s.strip() for s in re.split(r"[\n;]+", clean_text) if s.strip()]
        expanded: List[str] = []
        for seg in segments:
            # First split on comma before clinical markers
            comma_parts = re.split(r",\s*" + marker_lookahead, seg, flags=re.I)
            for cp in comma_parts:
                # Also split continuous dictated speech without commas before clinical markers
                sub_parts = re.split(
                    r"\s+(?=(?:(?:take|give|start|continue|rx)\s+)?(?:\b(?:tab\.?|tablet|cap\.?|capsule|inj\.?|injection|syp\.?|syrup|susp\.?|suspension|"
                    r"inhaler|rotacap|iv\s+fluid|sachet|labs?|investigations?|advice|notes?|follow[\s\-]*up)\b"
                    r"(?:\s*[:\-]|\s+[a-z0-9])))",
                    cp.strip(),
                    flags=re.I,
                )
                expanded.extend([p.strip(" ,") for p in sub_parts if p.strip(" ,")])

        form_patterns = [
            (r"^(?:(?:take|give|start|continue|rx)\s+)?(?:inj\.?|injection)\s+", "Injection", "IV / IM", "1 vial"),
            (r"^(?:(?:take|give|start|continue|rx)\s+)?(?:iv\s+fluid|infusion)\s+", "IV Fluid", "IV", "500 ml"),
            (r"^(?:(?:take|give|start|continue|rx)\s+)?(?:tab\.?|tablet)\s+", "Tablet", "Oral", "1 tablet"),
            (r"^(?:(?:take|give|start|continue|rx)\s+)?(?:cap\.?|capsule)\s+", "Capsule", "Oral", "1 capsule"),
            (r"^(?:(?:take|give|start|continue|rx)\s+)?(?:syp\.?|syrup|susp\.?|suspension)\s+", "Syrup", "Oral", "5 ml"),
            (r"^(?:(?:take|give|start|continue|rx)\s+)?(?:eye\s+drops?|ear\s+drops?|nasal\s+drops?|drops?)\s+", "Drops", "Drops", "2 drops"),
            (r"^(?:(?:take|give|start|continue|rx)\s+)?(?:inhaler|rotacap|respules?)\s+", "Inhaler", "Inhalation", "2 puffs"),
            (r"^(?:(?:take|give|start|continue|rx)\s+)?(?:oint\.?|ointment|cream|gel|lotion)\s+", "Ointment", "Topical", "Apply thin layer"),
            (r"^(?:(?:take|give|start|continue|rx)\s+)?(?:sachet|powder)\s+", "Sachet", "Oral", "1 sachet"),
        ]

        freq_map = [
            (r"\b(?:stat|single\s+dose)\b", "Stat (Single dose)"),
            (r"\b(?:od|once\s+(?:a\s+)?daily|once\s+a\s+day|1-0-0|0-0-1)\b", "OD (Once daily)"),
            (r"\b(?:bd|bid|twice\s+(?:a\s+)?daily|twice\s+a\s+day|1-0-1)\b", "BD (Twice daily)"),
            (r"\b(?:tid|tds|thrice\s+(?:a\s+)?daily|3\s+times\s+(?:a\s+)?day|1-1-1)\b", "TID (3 times daily)"),
            (r"\b(?:qid|4\s+times\s+(?:a\s+)?day|1-1-1-1)\b", "QID (4 times daily)"),
            (r"\b(?:hs|at\s+bedtime|at\s+night)\b", "HS (At bedtime)"),
            (r"\b(?:sos|as\s+needed|when\s+required)\b", "SOS (As needed)"),
        ]

        def _canonicalize_lab_item(raw_item: str) -> str:
            t = raw_item.strip(" .")
            if not t:
                return ""
            tl = t.lower()
            # Keep specific multi-word imaging/lab names (e.g. "CT Brain", "MRI Spine") intact
            specific_imaging = bool(re.match(r"^(?:ct|mri|x[\-\s]?ray|ultrasound|usg)\s+[a-z]{3,}", tl)) and not re.match(r"^(?:ct|mri|ultrasound)\s+scan$", tl)
            if not specific_imaging:
                for kw_pat, canonical in known_labs:
                    if re.fullmatch(kw_pat, tl):
                        return canonical
            return t

        for line in expanded:
            low = line.lower()

            m_diag = re.match(r"^(?:diagnosis|dx|impression)\s*[:\-]?\s*(.+)$", line, flags=re.I)
            if m_diag:
                diagnosis = m_diag.group(1).strip()
                continue

            m_fu = re.search(r"(?:follow[\s-]*up|review)\s+(?:in|after)\s+(\d+)\s*(day|days|week|weeks|month|months)", low)
            if m_fu:
                n = int(m_fu.group(1))
                unit = m_fu.group(2)
                followup_days = n * 7 if "week" in unit else n * 30 if "month" in unit else n
                advice.append(line)
                continue

            if re.match(r"^(?:labs?|tests?|investigations?|order)\s*[:\-]?\s*", low):
                body = re.sub(r"^(?:labs?|tests?|investigations?|order)\s*[:\-]?\s*", "", line, flags=re.I)
                for item in re.split(r"[,&]+|\band\b", body, flags=re.I):
                    canon = _canonicalize_lab_item(item)
                    if canon and canon not in lab_tests:
                        lab_tests.append(canon)
                continue

            if re.match(r"^(?:advice|instructions?|notes?|diet)\s*[:\-]?\s*", low):
                body = re.sub(r"^(?:advice|instructions?|notes?|diet)\s*[:\-]?\s*", "", line, flags=re.I).strip()
                if body:
                    advice.append(body)
                    notes_parts.append(body)
                continue

            # Check if line looks like a medication/injection
            matched_form = None
            cleaned = line
            for pat, f_name, f_route, f_dose in form_patterns:
                if re.match(pat, line, flags=re.I):
                    matched_form = (f_name, f_route, f_dose)
                    cleaned = re.sub(pat, "", line, count=1, flags=re.I).strip()
                    break

            has_med_cues = bool(matched_form) or bool(
                re.search(r"\b(?:\d+\s*(?:mg|mcg|g|gm|ml|iu)|od|bd|tid|qid|sos|stat|1-0-1|1-1-1)\b", low)
            )
            if has_med_cues:
                form_name, route_name, default_dose = matched_form or ("Tablet", "Oral", "1 tablet")
                if re.search(r"\biv\b", low):
                    route_name = "IV"
                    if not matched_form:
                        form_name = "Injection"
                        default_dose = "1 vial"
                elif re.search(r"\bim\b", low):
                    route_name = "IM"
                    if not matched_form:
                        form_name = "Injection"
                        default_dose = "1 ampoule"
                elif re.search(r"\bsc\b|subcutaneous", low):
                    route_name = "SC"
                    if not matched_form:
                        form_name = "Injection"
                        default_dose = "1 injection"

                freq_val = "OD (Once daily)"
                for fpat, flabel in freq_map:
                    if re.search(fpat, low):
                        freq_val = flabel
                        break

                dur_match = re.search(r"(?:for|x)\s*(\d+\s*(?:days?|weeks?|months?))|\b(\d+\s*(?:days?|weeks?|months?))\b", low)
                dur_val = (dur_match.group(1) or dur_match.group(2)).strip() if dur_match else ("Single dose" if "Stat" in freq_val else "5 days")

                instr = "After meals"
                for ipat, ilabel in [
                    (r"before\s+(?:meals?|food|breakfast)", "Before meals"),
                    (r"empty\s+stomach", "Empty stomach"),
                    (r"at\s+bedtime|before\s+sleep", "At bedtime"),
                    (r"slow\s+iv", "Slow IV infusion"),
                    (r"with\s+(?:meals?|food|water)", "With food"),
                ]:
                    if re.search(ipat, low):
                        instr = ilabel
                        break

                # Strip frequency/duration/instruction tokens to isolate clean generic drug + strength
                drug_name = re.sub(r"^(?:take|give|start|continue|rx)\s+", "", cleaned, flags=re.I)
                for strip_pat in [
                    r"\b(?:iv|im|sc)\b",
                    r"\b(?:od|bd|bid|tid|tds|qid|hs|stat|sos|once\s+(?:a\s+)?daily|once\s+a\s+day|twice\s+(?:a\s+)?daily|twice\s+a\s+day|thrice\s+(?:a\s+)?daily|3\s+times\s+(?:a\s+)?day|4\s+times\s+(?:a\s+)?day|single\s+dose|at\s+bedtime|at\s+night|as\s+needed|when\s+required|1-0-1|1-1-1|1-0-0|0-0-1|1-1-1-1)\b",
                    r"(?:for|x)\s*\d+\s*(?:days?|weeks?|months?)",
                    r"\b\d+\s*(?:days?|weeks?|months?)\b",
                    r"(?:after|before|with)\s+(?:meals?|food|breakfast)|empty\s+stomach|before\s+sleep|slow\s+iv(?:\s+infusion)?",
                ]:
                    drug_name = re.sub(strip_pat, "", drug_name, flags=re.I)
                drug_name = re.sub(r"\s{2,}", " ", drug_name).strip(" ,.-")
                if drug_name:
                    medicines.append({
                        "generic_name": drug_name,
                        "name": drug_name,
                        "form": form_name,
                        "route": route_name,
                        "dosage": default_dose,
                        "dose": default_dose,
                        "frequency": freq_val,
                        "freq": freq_val,
                        "duration": dur_val,
                        "days": dur_val,
                        "instructions": instr,
                        "notes": instr,
                    })
                continue

            # Otherwise check for lab keywords with strict word boundaries or treat as clinical note
            matched_lab_on_line = False
            for kw_pat, canonical in known_labs:
                if re.search(kw_pat, low):
                    if canonical not in lab_tests:
                        lab_tests.append(canonical)
                    matched_lab_on_line = True
            if not matched_lab_on_line:
                notes_parts.append(line)

        return {
            "diagnosis": diagnosis,
            "medicines": medicines,
            "lab_tests": lab_tests,
            "clinical_notes": "\n".join(notes_parts),
            "advice": advice,
            "followup_in_days": followup_days,
            "parser": "deterministic",
        }

    @staticmethod
    async def finalize_consultation(
        consultation_id: str,
        transcript: str,
        doctor_rx: Optional[dict] = None,
    ) -> dict:
        """
        Finalize a consultation:
        - Preserves doctor-authored structured diagnosis, medicines (including injections/routes),
          lab tests, clinical notes, vitals, and follow-up authoritatively.
        - Enriches summary via AI when GROQ_API_KEY is available and transcript is present,
          never discarding doctor inputs and never failing if doctor authored the Rx manually.
        - If no doctor_rx is supplied, runs the full AI transcript pipeline (raising RuntimeError
          if AI is unavailable, preserving existing error-handling contract).
        """
        doctor_rx = doctor_rx or {}
        now = datetime.now(timezone.utc).isoformat()
        consult_row = await TelemedicineService.get_consultation(consultation_id) or {}
        patient_id = consult_row.get("patient_id") or ""
        doctor_id = consult_row.get("doctor_id") or ""
        booking_id = consult_row.get("booking_id") or ""

        # Detect physiotherapy tele-rehab consultations: NEVER run allopathic NMC drug e-Rx pipeline!
        c_role = (consult_row.get("provider_role") or "").strip().lower()
        c_kind = (consult_row.get("consultation_kind") or "").strip().lower()
        if not c_role and doctor_id:
            _, c_role = TelemedicineService._resolve_provider_identity_and_role(doctor_id)
        if c_role == "physiotherapist" or c_kind == "physiotherapy":
            latest_assessment, latest_plan, all_assessments, all_plans = (
                TelemedicineService._fetch_physio_consultation_records(
                    consultation_id=consultation_id,
                    booking_id=booking_id or None,
                )
            )
            rehab_notes = str(doctor_rx.get("clinical_notes") or "").strip()
            if not rehab_notes and latest_assessment:
                rehab_notes = str(
                    latest_assessment.get("functional_notes")
                    or f"Tele-rehabilitation assessment for {latest_assessment.get('affected_region', 'patient')}."
                ).strip()
            if not rehab_notes and (transcript or "").strip():
                rehab_notes = transcript.strip()[:2000]
            if not rehab_notes:
                rehab_notes = "Tele-rehabilitation consultation completed."

            doc_advice = [str(a).strip() for a in (doctor_rx.get("advice") or []) if str(a).strip()]
            if not doc_advice and latest_plan and isinstance(latest_plan.get("home_care_advice"), list):
                doc_advice = [str(a).strip() for a in latest_plan["home_care_advice"] if str(a).strip()]

            fu_days = doctor_rx.get("followup_in_days")
            if fu_days is None and latest_plan:
                fu_days = latest_plan.get("followup_in_days")
            req_fu = bool(
                doctor_rx.get("requires_followup")
                if doctor_rx.get("requires_followup") is not None
                else (fu_days is not None)
            )
            assessment_ids = [a["id"] for a in all_assessments if a.get("id")]
            plan_ids = [p["id"] for p in all_plans if p.get("id")]

            rehab_summary_payload = {
                "kind": "physiotherapy",
                "provider_role": "physiotherapist",
                "consultation_kind": "physiotherapy",
                "consultation_id": consultation_id,
                "booking_id": booking_id,
                "patient_id": patient_id,
                "doctor_id": doctor_id,
                "summary": rehab_notes,
                "clinical_notes": rehab_notes,
                "medicines": [],
                "lab_tests": [],
                "investigations": [],
                "advice": doc_advice,
                "requires_followup": req_fu,
                "followup_in_days": fu_days,
                "assessment_ids": assessment_ids,
                "exercise_plan_ids": plan_ids,
                "finalized_at": now,
            }

            if supabase:
                try:
                    update_data = {
                        "status": "completed",
                        "provider_role": "physiotherapist",
                        "consultation_kind": "physiotherapy",
                        "transcript_text": transcript or "",
                        "ai_summary": rehab_notes,
                        "ai_diagnosis": "",
                        "ai_medicines": [],
                        "ai_investigations": [],
                        "ai_advice": doc_advice,
                        "clinical_notes": rehab_notes,
                        "requires_followup": req_fu,
                        "followup_in_days": fu_days,
                        "prescription_json": rehab_summary_payload,
                        "ended_at": now,
                        "updated_at": now,
                    }
                    TelemedicineService._safe_update_consultation(consultation_id, update_data)
                    if booking_id:
                        supabase.table("bookings").update({
                            "status": "completed",
                            "updated_at": now,
                        }).eq("id", booking_id).execute()
                except Exception as e:
                    logger.error(f"Failed to finalize tele-rehab consultation {consultation_id} in DB: {e}")

            return {
                "success": True,
                "consultation_id": consultation_id,
                "provider_role": "physiotherapist",
                "consultation_kind": "physiotherapy",
                "summary": rehab_notes,
                "assessment_ids": assessment_ids,
                "exercise_plan_ids": plan_ids,
                "physio_assessment": latest_assessment,
                "physio_exercise_plan": latest_plan,
                "ai_analysis": {
                    "summary": rehab_notes,
                    "diagnosis": "",
                    "medicines": [],
                    "investigations": [],
                    "lab_tests": [],
                    "advice": doc_advice,
                    "requires_followup": req_fu,
                    "followup_in_days": fu_days,
                },
                "prescription": None,
            }

        doc_diag = str(doctor_rx.get("diagnosis") or "").strip()
        doc_meds_raw = doctor_rx.get("medicines") or []
        doc_meds = [m for m in (TelemedicineService._normalize_medicine_item(x) for x in doc_meds_raw) if m]
        doc_labs = [str(t).strip() for t in (doctor_rx.get("lab_tests") or []) if str(t).strip()]
        doc_notes = str(doctor_rx.get("clinical_notes") or "").strip()
        doc_advice = [str(a).strip() for a in (doctor_rx.get("advice") or []) if str(a).strip()]
        doc_vitals = doctor_rx.get("vitals_recorded") if isinstance(doctor_rx.get("vitals_recorded"), dict) else {}
        doc_followup_days = doctor_rx.get("followup_in_days")
        doc_requires_followup = doctor_rx.get("requires_followup")

        has_doctor_authored = bool(doc_diag or doc_meds or doc_labs or doc_notes or doc_advice or doc_vitals)

        ai_output: Dict[str, Any] = {}
        if has_doctor_authored:
            # Optional AI summary enrichment when real transcript exists — never fail doctor finalize
            if settings.GROQ_API_KEY and transcript and len(transcript.strip()) > 20:
                try:
                    ai_output = await TelemedicineService.process_consultation_transcript(transcript)
                except Exception as e:
                    logger.info(f"Optional AI enrichment skipped for {consultation_id}: {e}")
                    ai_output = {}
            summary = doc_notes or ai_output.get("summary") or "Consultation completed and reviewed by attending clinician."
            ai_output = {
                "summary": summary,
                "diagnosis": doc_diag or ai_output.get("diagnosis") or "Clinical Teleconsultation",
                "medicines": doc_meds if doc_meds else (ai_output.get("medicines") or []),
                "investigations": doc_labs if doc_labs else (ai_output.get("investigations") or []),
                "lab_tests": doc_labs if doc_labs else (ai_output.get("investigations") or []),
                "advice": doc_advice if doc_advice else (ai_output.get("advice") or []),
                "requires_followup": bool(doc_requires_followup if doc_requires_followup is not None else (doc_followup_days is not None or ai_output.get("requires_followup", False))),
                "followup_in_days": doc_followup_days if doc_followup_days is not None else ai_output.get("followup_in_days"),
                "clinical_notes": doc_notes or summary,
                "vitals_recorded": doc_vitals,
                "generated_eprescription_url": ai_output.get("generated_eprescription_url", ""),
            }
        else:
            # Original AI-only path
            ai_output = await TelemedicineService.process_consultation_transcript(transcript)
            ai_output["lab_tests"] = ai_output.get("investigations") or []

        prescription_payload = {
            "id": consultation_id,
            "consultation_id": consultation_id,
            "booking_id": booking_id,
            "patient_id": patient_id,
            "doctor_id": doctor_id,
            "doctor_name": doctor_rx.get("doctor_name") or "",
            "doctor_qualification": doctor_rx.get("doctor_qualification") or "",
            "doctor_reg_number": doctor_rx.get("doctor_reg_number") or "",
            "patient_name": doctor_rx.get("patient_name") or "",
            "patient_email": doctor_rx.get("patient_email") or "",
            "diagnosis": ai_output.get("diagnosis", ""),
            "summary": ai_output.get("summary", ""),
            "clinical_notes": ai_output.get("clinical_notes") or ai_output.get("summary", ""),
            "medicines": ai_output.get("medicines", []),
            "lab_tests": ai_output.get("investigations", []),
            "advice": ai_output.get("advice", []),
            "requires_followup": bool(ai_output.get("requires_followup", False)),
            "followup_in_days": ai_output.get("followup_in_days"),
            "vitals_recorded": doc_vitals,
            "finalized_at": now,
            "created_at": now,
        }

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
                    "clinical_notes": ai_output.get("clinical_notes") or ai_output.get("summary", ""),
                    "vitals_recorded": doc_vitals,
                    "eprescription_url": ai_output.get("generated_eprescription_url", ""),
                    "requires_followup": ai_output.get("requires_followup", False),
                    "followup_in_days": ai_output.get("followup_in_days"),
                    "prescription_json": prescription_payload,
                    "ended_at": now,
                    "updated_at": now,
                }
                TelemedicineService._safe_update_consultation(consultation_id, update_data)

                if patient_id:
                    TelemedicineService._upsert_doc_record(
                        user_id=patient_id,
                        document_type="telemed_eprescription",
                        file_url=f"rx:{consultation_id}",
                        file_name=f"e-Rx {ai_output.get('diagnosis') or 'Teleconsultation'}",
                        payload_obj=prescription_payload,
                    )

                bk_id = booking_id
                if not bk_id:
                    c_row = (
                        supabase.table("consultations")
                        .select("booking_id")
                        .eq("id", consultation_id)
                        .limit(1)
                        .execute()
                    )
                    bk_id = c_row.data[0].get("booking_id") if getattr(c_row, "data", None) else None
                if bk_id:
                    supabase.table("bookings").update({
                        "status": "completed",
                        "updated_at": now,
                    }).eq("id", bk_id).execute()
                    from app.services.wallet_accrual import accrue_booking_completion
                    payout_summary = accrue_booking_completion(
                        bk_id,
                        actor_id=doctor_id or None,
                        reason_label=(
                            "Nutrition Consultation"
                            if c_role == "dietitian" or c_kind == "dietetics"
                            else "Video Consultation"
                        ),
                    )
            except Exception as e:
                logger.error(f"Failed to finalize consultation in DB: {e}")

        result_payload = {
            "success": True,
            "consultation_id": consultation_id,
            "ai_analysis": ai_output,
            "prescription": prescription_payload,
        }
        if "payout_summary" in locals():
            result_payload["payout"] = payout_summary
        return result_payload

    @staticmethod
    async def persist_sent_prescription(
        doctor_user_id: str,
        doctor_name: str,
        doctor_qualification: str,
        doctor_reg_number: str,
        patient_email: str,
        patient_name: str,
        diagnosis: str,
        medicines: list,
        lab_tests: list,
        clinical_notes: str,
        consultation_id: Optional[str] = None,
        booking_id: Optional[str] = None,
        advice: Optional[list] = None,
        requires_followup: Optional[bool] = None,
        followup_in_days: Optional[int] = None,
        vitals_recorded: Optional[dict] = None,
        email_sent: bool = True,
    ) -> dict:
        """Persist a sent e-prescription to consultations + documents ledger and notify patient."""
        now = datetime.now(timezone.utc).isoformat()
        norm_meds = [m for m in (TelemedicineService._normalize_medicine_item(x) for x in (medicines or [])) if m]
        clean_labs = [str(t).strip() for t in (lab_tests or []) if str(t).strip()]
        clean_advice = [str(a).strip() for a in (advice or []) if str(a).strip()]

        resolved_consult_id = (consultation_id or "").strip()
        resolved_booking_id = (booking_id or "").strip()
        resolved_patient_id = ""

        if supabase:
            # 1. Check if consultation_id is actually a booking_id (common from Doctor Dashboard e-Rx studio)
            if resolved_consult_id:
                try:
                    c_hit = supabase.table("consultations").select("id, patient_id, booking_id").eq("id", resolved_consult_id).limit(1).execute()
                    if getattr(c_hit, "data", None) and isinstance(c_hit.data, list) and c_hit.data[0].get("id"):
                        resolved_patient_id = c_hit.data[0].get("patient_id") or ""
                        resolved_booking_id = resolved_booking_id or c_hit.data[0].get("booking_id") or ""
                    else:
                        # Check if it's a booking_id
                        b_hit = supabase.table("bookings").select("id, patient_id").eq("id", resolved_consult_id).limit(1).execute()
                        if getattr(b_hit, "data", None) and isinstance(b_hit.data, list) and b_hit.data[0].get("id"):
                            resolved_booking_id = b_hit.data[0]["id"]
                            resolved_patient_id = b_hit.data[0].get("patient_id") or ""
                            existing_c = await TelemedicineService.get_consultation_by_booking(resolved_booking_id)
                            if not existing_c:
                                c_any = (
                                    supabase.table("consultations")
                                    .select("id")
                                    .eq("booking_id", resolved_booking_id)
                                    .order("created_at", desc=True)
                                    .limit(1)
                                    .execute()
                                )
                                existing_c = c_any.data[0] if getattr(c_any, "data", None) else None
                            resolved_consult_id = existing_c["id"] if existing_c else ""
                except Exception:
                    pass

            if not resolved_patient_id and resolved_booking_id:
                try:
                    b_hit = supabase.table("bookings").select("patient_id").eq("id", resolved_booking_id).limit(1).execute()
                    if getattr(b_hit, "data", None) and isinstance(b_hit.data, list) and b_hit.data[0].get("patient_id"):
                        resolved_patient_id = b_hit.data[0]["patient_id"]
                except Exception:
                    pass

            if not resolved_patient_id and patient_email:
                try:
                    u_hit = (
                        supabase.table("users")
                        .select("id, role")
                        .eq("email", patient_email.strip())
                        .limit(1)
                        .execute()
                    )
                    if getattr(u_hit, "data", None) and isinstance(u_hit.data, list) and u_hit.data[0].get("role") == "patient":
                        resolved_patient_id = u_hit.data[0]["id"]
                except Exception:
                    pass

        rx_ref_id = resolved_consult_id or resolved_booking_id or str(uuid.uuid4())
        prescription_payload = {
            "id": rx_ref_id,
            "consultation_id": resolved_consult_id or rx_ref_id,
            "booking_id": resolved_booking_id,
            "patient_id": resolved_patient_id,
            "doctor_id": doctor_user_id,
            "doctor_name": doctor_name,
            "doctor_qualification": doctor_qualification,
            "doctor_reg_number": doctor_reg_number,
            "patient_name": patient_name,
            "patient_email": patient_email,
            "diagnosis": diagnosis,
            "summary": clinical_notes or "Clinical teleconsultation completed.",
            "clinical_notes": clinical_notes,
            "medicines": norm_meds,
            "lab_tests": clean_labs,
            "investigations": clean_labs,
            "advice": clean_advice,
            "requires_followup": bool(requires_followup if requires_followup is not None else (followup_in_days is not None)),
            "followup_in_days": followup_in_days,
            "vitals_recorded": vitals_recorded or {},
            "rx_sent_at": now if email_sent else None,
            "rx_sent_to_email": patient_email if email_sent else "",
            "created_at": now,
            "status": "completed",
        }

        saved_to_ehr = False
        if supabase:
            if resolved_consult_id:
                update_payload = {
                    "status": "completed",
                    "ai_diagnosis": diagnosis,
                    "ai_summary": clinical_notes or "Clinical teleconsultation completed.",
                    "ai_medicines": norm_meds,
                    "ai_investigations": clean_labs,
                    "ai_advice": clean_advice,
                    "clinical_notes": clinical_notes,
                    "requires_followup": prescription_payload["requires_followup"],
                    "followup_in_days": followup_in_days,
                    "vitals_recorded": vitals_recorded or {},
                    "prescription_json": prescription_payload,
                    "updated_at": now,
                }
                if email_sent:
                    update_payload["rx_sent_at"] = now
                    update_payload["rx_sent_to_email"] = patient_email
                ok = TelemedicineService._safe_update_consultation(resolved_consult_id, update_payload)
                saved_to_ehr = saved_to_ehr or ok

            if resolved_patient_id:
                doc_id = TelemedicineService._upsert_doc_record(
                    user_id=resolved_patient_id,
                    document_type="telemed_eprescription",
                    file_url=f"rx:{rx_ref_id}",
                    file_name=f"e-Rx {diagnosis or 'Consultation'}",
                    payload_obj=prescription_payload,
                )
                saved_to_ehr = saved_to_ehr or bool(doc_id)

                try:
                    from app.services.notification_engine import NotificationEngine
                    await NotificationEngine.send_multi(
                        user_id=resolved_patient_id,
                        channels=["in_app"],
                        title=f"Digital e-Prescription from {doctor_name}",
                        body=f"Your signed e-Prescription ({len(norm_meds)} medication(s), {len(clean_labs)} test(s)) is ready in your Patient Dashboard.",
                        data={
                            "type": "eprescription_ready",
                            "consultation_id": resolved_consult_id or rx_ref_id,
                            "booking_id": resolved_booking_id,
                            "action_url": "/dashboard/patient",
                        },
                    )
                except Exception as notif_err:
                    logger.debug(f"Could not create e-Rx notification: {notif_err}")

        return {"saved_to_ehr": saved_to_ehr, "prescription_id": rx_ref_id, "prescription": prescription_payload}

    @staticmethod
    async def list_prescriptions(user_id: str, role: str = "patient", limit: int = 50) -> List[dict]:
        """Return all issued e-prescriptions for a patient or consulting provider."""
        if not supabase or not user_id:
            return []
        by_key: Dict[str, dict] = {}

        # 1. Read from consultations
        try:
            if role == "patient":
                res = (
                    supabase.table("consultations")
                    .select("*")
                    .eq("patient_id", user_id)
                    .order("created_at", desc=True)
                    .limit(limit)
                    .execute()
                )
            else:
                doc_ids = TelemedicineService._provider_profile_ids(user_id, role)
                q = supabase.table("consultations").select("*")
                q = q.in_("doctor_id", doc_ids) if len(doc_ids) > 1 else q.eq("doctor_id", user_id)
                res = q.order("created_at", desc=True).limit(limit).execute()

            for row in (getattr(res, "data", None) or []):
                rx = TelemedicineService._extract_prescription_from_consultation(row)
                if rx:
                    key = rx["consultation_id"] or rx["id"]
                    by_key[key] = rx
        except Exception as e:
            logger.warning(f"Failed reading prescriptions from consultations: {e}")

        # 2. Read from documents ledger (captures standalone e-Rx studio + legacy schema Rx)
        try:
            if role == "patient":
                dres = (
                    supabase.table("documents")
                    .select("*")
                    .eq("user_id", user_id)
                    .eq("document_type", "telemed_eprescription")
                    .order("uploaded_at", desc=True)
                    .limit(limit)
                    .execute()
                )
            else:
                dres = (
                    supabase.table("documents")
                    .select("*")
                    .eq("document_type", "telemed_eprescription")
                    .order("uploaded_at", desc=True)
                    .limit(limit * 2)
                    .execute()
                )
            for drow in (getattr(dres, "data", None) or []):
                try:
                    payload = json.loads(drow.get("verification_notes") or "{}")
                except Exception:
                    continue
                if not isinstance(payload, dict):
                    continue
                if role != "patient" and role != "admin" and payload.get("doctor_id") != user_id:
                    continue
                key = str(payload.get("consultation_id") or payload.get("id") or drow.get("id"))
                payload.setdefault("id", key)
                payload.setdefault("created_at", drow.get("uploaded_at"))
                if key not in by_key:
                    by_key[key] = payload
                else:
                    existing_rx = by_key[key]
                    existing_ts = str(existing_rx.get("rx_sent_at") or existing_rx.get("finalized_at") or existing_rx.get("created_at") or "")
                    doc_ts = str(payload.get("rx_sent_at") or payload.get("finalized_at") or payload.get("created_at") or "")
                    if doc_ts > existing_ts:
                        merged = {**existing_rx, **{k: v for k, v in payload.items() if v not in (None, "", [])}}
                        by_key[key] = merged
                    else:
                        merged = {**payload, **{k: v for k, v in existing_rx.items() if v not in (None, "", [])}}
                        by_key[key] = merged
        except Exception as e:
            logger.warning(f"Failed reading prescriptions from documents: {e}")

        items = list(by_key.values())

        # Enrich missing provider/patient display names & credentials role-aware
        resolved_pairs: Dict[str, tuple[str, str]] = {}
        for i in items:
            raw_did = i.get("doctor_id") or ""
            if raw_did:
                resolved_pairs[raw_did] = TelemedicineService._resolve_provider_identity_and_role(
                    raw_did,
                    expected_role=i.get("provider_role") or None,
                )
        doc_uids = list({uid for uid, p_role in resolved_pairs.values() if uid and p_role == "doctor"})
        physio_uids = list({uid for uid, p_role in resolved_pairs.values() if uid and p_role == "physiotherapist"})
        diet_uids = list({uid for uid, p_role in resolved_pairs.values() if uid and p_role == "dietitian"})
        pat_uids = list({i.get("patient_id") for i in items if i.get("patient_id") and not i.get("patient_name")})
        all_uids = [u for u in set(doc_uids + physio_uids + diet_uids + pat_uids) if u]
        user_map: Dict[str, dict] = {}
        doc_map: Dict[str, dict] = {}
        physio_map: Dict[str, dict] = {}
        diet_map: Dict[str, dict] = {}
        if all_uids:
            try:
                u_res = supabase.table("users").select("id, full_name, email, role").in_("id", all_uids).execute()
                user_map = {u["id"]: u for u in (getattr(u_res, "data", None) or []) if isinstance(u, dict)}
            except Exception:
                pass
        if doc_uids:
            try:
                dp_res = supabase.table("doctors").select("user_id, qualification, specialization, medical_license_number").in_("user_id", doc_uids).execute()
                doc_map = {d["user_id"]: d for d in (getattr(dp_res, "data", None) or []) if isinstance(d, dict)}
            except Exception:
                pass
        if physio_uids:
            try:
                pt_res = supabase.table("physiotherapists").select("user_id, qualification, specializations, physio_license_number, clinic_center_name").in_("user_id", physio_uids).execute()
                physio_map = {p["user_id"]: p for p in (getattr(pt_res, "data", None) or []) if isinstance(p, dict)}
            except Exception:
                pass
        if diet_uids:
            try:
                dt_res = supabase.table("dietitians").select("user_id, qualification, specializations, dietitian_license_number").in_("user_id", diet_uids).execute()
                diet_map = {d["user_id"]: d for d in (getattr(dt_res, "data", None) or []) if isinstance(d, dict)}
            except Exception:
                pass

        for item in items:
            raw_did = item.get("doctor_id") or ""
            duid, p_role = resolved_pairs.get(raw_did, (raw_did, (item.get("provider_role") or "doctor").lower()))
            if duid in user_map and user_map[duid].get("role"):
                u_r = str(user_map[duid]["role"]).lower()
                if u_r in ("doctor", "physiotherapist", "dietitian"):
                    p_role = u_r
            item["provider_role"] = p_role
            item["consultation_kind"] = TelemedicineService._consultation_kind_for_role(p_role)
            item["is_rehab_plan"] = (p_role == "physiotherapist")
            if p_role == "physiotherapist":
                if duid and not item.get("doctor_name") and duid in user_map:
                    item["doctor_name"] = user_map[duid].get("full_name") or "Physiotherapist"
                if duid and duid in physio_map:
                    pt = physio_map[duid]
                    if not item.get("doctor_qualification"):
                        item["doctor_qualification"] = pt.get("qualification") or ""
                    if not item.get("doctor_reg_number"):
                        item["doctor_reg_number"] = pt.get("physio_license_number") or ""
                    item["clinic_center_name"] = pt.get("clinic_center_name") or ""
            elif p_role == "dietitian":
                if duid and not item.get("doctor_name") and duid in user_map:
                    item["doctor_name"] = user_map[duid].get("full_name") or "Dietitian"
                if duid and duid in diet_map:
                    dt = diet_map[duid]
                    if not item.get("doctor_qualification"):
                        item["doctor_qualification"] = dt.get("qualification") or ""
                    if not item.get("doctor_reg_number"):
                        item["doctor_reg_number"] = dt.get("dietitian_license_number") or ""
            else:
                if duid and not item.get("doctor_name") and duid in user_map:
                    nm = user_map[duid].get("full_name") or "Doctor"
                    item["doctor_name"] = nm if nm.lower().startswith(("dr ", "dr.")) else f"Dr. {nm}"
                if duid and not item.get("doctor_qualification") and duid in doc_map:
                    item["doctor_qualification"] = doc_map[duid].get("qualification") or ""
                if duid and not item.get("doctor_reg_number") and duid in doc_map:
                    item["doctor_reg_number"] = doc_map[duid].get("medical_license_number") or ""
            pid = item.get("patient_id")
            if pid and not item.get("patient_name") and pid in user_map:
                item["patient_name"] = user_map[pid].get("full_name") or "Patient"
            if pid and not item.get("patient_email") and pid in user_map:
                item["patient_email"] = user_map[pid].get("email") or ""

        items.sort(key=lambda x: str(x.get("rx_sent_at") or x.get("created_at") or ""), reverse=True)
        return items[:limit]

    # ──────────────────────────────────────────────────────────────────
    # Pre-Intake, Patient Document Attachments & Real Patient EHR
    # ──────────────────────────────────────────────────────────────────

    @staticmethod
    async def submit_pre_intake(
        consultation_id: Optional[str] = None,
        symptoms: str = "",
        duration: str = "",
        pain_score: int = 5,
        active_medications: str = "",
        allergies: str = "",
        booking_id: Optional[str] = None,
        patient_id: Optional[str] = None,
        vitals: Optional[dict] = None,
    ) -> dict:
        """
        Save structured pre-call or in-call patient concerns, allergies, active medications,
        and self-reported vitals. Works both before and after consultation room creation.
        """
        now = datetime.now(timezone.utc).isoformat()
        vitals = vitals if isinstance(vitals, dict) else {}
        intake_obj = {
            "symptoms": (symptoms or "").strip(),
            "duration": (duration or "").strip(),
            "pain_score": int(pain_score or 5),
            "active_medications": (active_medications or "").strip(),
            "allergies": (allergies or "").strip(),
            "vitals": {k: str(v).strip() for k, v in vitals.items() if str(v or "").strip()},
            "updated_at": now,
        }
        intake_summary = (
            f"Symptoms: {intake_obj['symptoms'] or 'Not specified'}"
            f"{' (' + intake_obj['duration'] + ')' if intake_obj['duration'] else ''}. "
            f"Pain Score: {intake_obj['pain_score']}/10. "
            f"Meds: {intake_obj['active_medications'] or 'None'}. "
            f"Allergies: {intake_obj['allergies'] or 'None'}."
        )

        target_consult_id = consultation_id
        if not target_consult_id and booking_id:
            existing = await TelemedicineService.get_consultation_by_booking(booking_id)
            if existing:
                target_consult_id = existing["id"]
                patient_id = patient_id or existing.get("patient_id")
        elif target_consult_id and not booking_id:
            existing_c = await TelemedicineService.get_consultation(target_consult_id)
            if existing_c:
                booking_id = existing_c.get("booking_id") or booking_id
                patient_id = patient_id or existing_c.get("patient_id")

        if supabase:
            if target_consult_id:
                TelemedicineService._safe_update_consultation(
                    target_consult_id,
                    {
                        "chief_complaint": intake_obj["symptoms"],
                        "intake_data": intake_obj,
                        "updated_at": now,
                    },
                )
            if patient_id and (booking_id or target_consult_id):
                ref_key = f"intake:{booking_id or target_consult_id}"
                TelemedicineService._upsert_doc_record(
                    user_id=patient_id,
                    document_type="consultation_intake",
                    file_url=ref_key,
                    file_name="Consultation Pre-Intake",
                    payload_obj={
                        **intake_obj,
                        "booking_id": booking_id or "",
                        "consultation_id": target_consult_id or "",
                    },
                )

        return {
            "success": True,
            "consultation_id": target_consult_id or "",
            "booking_id": booking_id or "",
            "intake": intake_obj,
            "intake_summary": intake_summary,
        }

    @staticmethod
    async def get_intake_data(
        booking_id: Optional[str] = None,
        consultation_id: Optional[str] = None,
        patient_id: Optional[str] = None,
    ) -> Optional[dict]:
        """Load latest structured patient concerns & pre-intake for a booking or consultation."""
        if not supabase:
            return None
        if consultation_id:
            c = await TelemedicineService.get_consultation(consultation_id)
            if c:
                patient_id = patient_id or c.get("patient_id")
                booking_id = booking_id or c.get("booking_id")
                if isinstance(c.get("intake_data"), dict) and c["intake_data"]:
                    return c["intake_data"]

        if booking_id and not consultation_id:
            c = await TelemedicineService.get_consultation_by_booking(booking_id)
            if c:
                consultation_id = c["id"]
                patient_id = patient_id or c.get("patient_id")
                if isinstance(c.get("intake_data"), dict) and c["intake_data"]:
                    return c["intake_data"]

        keys = [f"intake:{k}" for k in (booking_id, consultation_id) if k]
        if keys:
            try:
                q = supabase.table("documents").select("*").eq("document_type", "consultation_intake")
                if patient_id:
                    q = q.eq("user_id", patient_id)
                res = q.in_("file_url", keys).order("uploaded_at", desc=True).limit(1).execute()
                rows = getattr(res, "data", None) or []
                if rows:
                    return json.loads(rows[0].get("verification_notes") or "{}")
            except Exception as e:
                logger.debug(f"Could not read intake from documents fallback: {e}")
        return None

    @staticmethod
    async def add_attachment(
        patient_id: str,
        uploaded_by: str,
        file_bytes: bytes,
        ext: str,
        mime_type: str,
        category: str = "other",
        title: str = "",
        notes: str = "",
        booking_id: Optional[str] = None,
        consultation_id: Optional[str] = None,
    ) -> dict:
        """Store a patient-uploaded prescription, lab report, or symptom photo in private storage."""
        import inspect
        from app.services.storage import StorageService

        if "content_type" in inspect.signature(StorageService.upload_document).parameters:
            file_path = StorageService.upload_document(
                patient_id, file_bytes, ext, bucket=settings.REPORTS_BUCKET, content_type=mime_type
            )
        else:
            file_path = StorageService.upload_document(
                patient_id, file_bytes, ext, bucket=settings.REPORTS_BUCKET
            )
        if not file_path:
            raise RuntimeError("Could not store uploaded file. Please check file format (JPG, PNG, WebP, or PDF).")

        if not consultation_id and booking_id:
            c = await TelemedicineService.get_consultation_by_booking(booking_id)
            if c:
                consultation_id = c["id"]

        att_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        clean_cat = category if category in ("prescription", "lab_report", "symptom_photo", "other") else "other"
        record = {
            "id": att_id,
            "consultation_id": consultation_id or None,
            "booking_id": booking_id or None,
            "patient_id": patient_id,
            "uploaded_by": uploaded_by,
            "category": clean_cat,
            "title": (title or f"Uploaded {clean_cat.replace('_', ' ').title()}")[:140],
            "notes": (notes or "")[:500],
            "file_path": file_path,
            "mime_type": mime_type,
            "file_size_bytes": len(file_bytes),
            "created_at": now,
        }

        persisted_primary = False
        if supabase:
            try:
                supabase.table("consultation_attachments").insert(record).execute()
                persisted_primary = True
            except Exception as e:
                logger.debug(f"consultation_attachments insert fallback to documents: {e}")

            if not persisted_primary:
                TelemedicineService._upsert_doc_record(
                    user_id=patient_id,
                    document_type="consultation_attachment",
                    file_url=file_path,
                    file_name=record["title"],
                    payload_obj=record,
                    replace_existing=False,
                )

        signed_url = StorageService.signed_url(file_path, expires=3600, bucket=settings.REPORTS_BUCKET)
        return {**record, "signed_url": signed_url}

    @staticmethod
    async def list_attachments(
        booking_id: Optional[str] = None,
        consultation_id: Optional[str] = None,
        patient_id: Optional[str] = None,
    ) -> List[dict]:
        """List all attachments for a booking or consultation with fresh signed URLs."""
        if not supabase:
            return []
        from app.services.storage import StorageService

        items_by_path: Dict[str, dict] = {}
        try:
            q = supabase.table("consultation_attachments").select("*")
            if booking_id and consultation_id:
                q = q.or_(f"booking_id.eq.{booking_id},consultation_id.eq.{consultation_id}")
            elif booking_id:
                q = q.eq("booking_id", booking_id)
            elif consultation_id:
                q = q.eq("consultation_id", consultation_id)
            elif patient_id:
                q = q.eq("patient_id", patient_id)
            res = q.order("created_at", desc=True).limit(50).execute()
            for row in (getattr(res, "data", None) or []):
                fp = row.get("file_path") or ""
                if fp:
                    items_by_path[fp] = dict(row)
        except Exception:
            pass

        # Also check documents fallback
        try:
            dq = supabase.table("documents").select("*").eq("document_type", "consultation_attachment")
            if patient_id:
                dq = dq.eq("user_id", patient_id)
            dres = dq.order("uploaded_at", desc=True).limit(60).execute()
            for drow in (getattr(dres, "data", None) or []):
                try:
                    meta = json.loads(drow.get("verification_notes") or "{}")
                except Exception:
                    continue
                if not isinstance(meta, dict):
                    continue
                if booking_id and meta.get("booking_id") != booking_id and (not consultation_id or meta.get("consultation_id") != consultation_id):
                    if consultation_id and meta.get("consultation_id") == consultation_id:
                        pass
                    else:
                        continue
                elif consultation_id and not booking_id and meta.get("consultation_id") != consultation_id:
                    continue
                fp = meta.get("file_path") or drow.get("file_url") or ""
                if fp and fp not in items_by_path:
                    items_by_path[fp] = {
                        "id": meta.get("id") or drow.get("id"),
                        "doc_row_id": drow.get("id"),
                        "consultation_id": meta.get("consultation_id"),
                        "booking_id": meta.get("booking_id"),
                        "patient_id": meta.get("patient_id") or drow.get("user_id"),
                        "uploaded_by": meta.get("uploaded_by"),
                        "category": meta.get("category") or "other",
                        "title": meta.get("title") or drow.get("file_name") or "Attachment",
                        "notes": meta.get("notes") or "",
                        "file_path": fp,
                        "mime_type": meta.get("mime_type") or "",
                        "file_size_bytes": meta.get("file_size_bytes") or 0,
                        "created_at": meta.get("created_at") or drow.get("uploaded_at"),
                    }
        except Exception:
            pass

        results = []
        for item in items_by_path.values():
            fp = item.get("file_path") or ""
            item["signed_url"] = StorageService.signed_url(fp, expires=3600, bucket=settings.REPORTS_BUCKET) if fp else ""
            results.append(item)
        results.sort(key=lambda x: str(x.get("created_at") or ""), reverse=True)
        return results

    @staticmethod
    async def delete_attachment(attachment_id: str, requester_id: str, is_admin: bool = False) -> bool:
        """Delete an attachment if owned by requester (or admin)."""
        if not supabase or not attachment_id:
            return False
        try:
            res = supabase.table("consultation_attachments").select("*").eq("id", attachment_id).limit(1).execute()
            rows = getattr(res, "data", None) or []
            if rows:
                row = rows[0]
                if not is_admin and requester_id not in (row.get("patient_id"), row.get("uploaded_by")):
                    raise PermissionError("Not authorized to delete this attachment")
                supabase.table("consultation_attachments").delete().eq("id", attachment_id).execute()
                return True
        except PermissionError:
            raise
        except Exception:
            pass

        # Fallback in documents
        try:
            dres = (
                supabase.table("documents")
                .select("*")
                .eq("document_type", "consultation_attachment")
                .order("uploaded_at", desc=True)
                .limit(500)
                .execute()
            )
            for drow in (getattr(dres, "data", None) or []):
                try:
                    meta = json.loads(drow.get("verification_notes") or "{}")
                except Exception:
                    meta = {}
                if drow.get("id") == attachment_id or meta.get("id") == attachment_id:
                    if not is_admin and requester_id not in (drow.get("user_id"), meta.get("uploaded_by")):
                        raise PermissionError("Not authorized to delete this attachment")
                    supabase.table("documents").delete().eq("id", drow["id"]).execute()
                    return True
        except PermissionError:
            raise
        except Exception:
            pass
        return False

    @staticmethod
    async def get_patient_ehr_summary(patient_id: str) -> dict:
        """Fetch real prior consultations, prescriptions, and lab reports for the consulting doctor."""
        if not supabase or not patient_id:
            return {"past_consultations": [], "lab_reports": [], "ai_analyses": []}

        past_rx = await TelemedicineService.list_prescriptions(patient_id, role="patient", limit=10)
        lab_reports = []
        try:
            from app.services.storage import StorageService
            sres = (
                supabase.table("samples")
                .select("id, barcode, test_names, report_url, report_status, report_uploaded_at, created_at")
                .eq("patient_id", patient_id)
                .order("created_at", desc=True)
                .limit(10)
                .execute()
            )
            for s in (getattr(sres, "data", None) or []):
                if s.get("report_url"):
                    lab_reports.append({
                        "id": s.get("id"),
                        "test_names": s.get("test_names") or ["Diagnostic Report"],
                        "barcode": s.get("barcode") or "",
                        "report_status": s.get("report_status") or "Verified",
                        "report_url": StorageService.report_link(s.get("report_url")),
                        "date": s.get("report_uploaded_at") or s.get("created_at") or "",
                    })
        except Exception:
            pass

        ai_analyses = []
        try:
            ares = (
                supabase.table("ai_report_analyses")
                .select("id, plain_language_summary, doctor_clinical_summary, abnormal_flags, created_at")
                .eq("patient_id", patient_id)
                .order("created_at", desc=True)
                .limit(5)
                .execute()
            )
            ai_analyses = getattr(ares, "data", None) or []
        except Exception:
            pass

        return {
            "past_consultations": past_rx,
            "lab_reports": lab_reports,
            "ai_analyses": ai_analyses,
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
        if (
            (consultation.get("provider_role") or "").lower() == "physiotherapist"
            or (consultation.get("consultation_kind") or "").lower() == "physiotherapy"
        ):
            raise PermissionError(
                "Physiotherapists issue rehabilitation & exercise protocols, not medical drug prescriptions."
            )
        extracted = TelemedicineService._extract_prescription_from_consultation(consultation) or {}

        if action_type == "pharmacy":
            medicines = extracted.get("medicines") or consultation.get("ai_medicines") or []
            med_text = ", ".join([
                f"{m.get('form', '')} {m.get('generic_name', '')}".strip()
                for m in medicines if isinstance(m, dict)
            ])
            notes = f"Telemedicine E-Prescription Order ({consultation_id[:8]}): {med_text or 'Prescribed medications'}"
            provider_type = "pharmacy"
        else:
            investigations = extracted.get("lab_tests") or consultation.get("ai_investigations") or []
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
