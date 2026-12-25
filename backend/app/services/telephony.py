"""
Telephony Service — Next-Gen CallMedex
Masked calling (Twilio/Exotel) for privacy-protected communication.
Patients and providers never see each other's real phone numbers.
"""
import uuid
import logging
from datetime import datetime, timezone, timedelta
from typing import Optional
from app.database import supabase
from app.config import settings

logger = logging.getLogger(__name__)

# Session duration: virtual numbers remain active for the booking duration + buffer
DEFAULT_SESSION_HOURS = 4


class TelephonyService:
    """
    Abstract telephony service for masked calling.
    Supports Twilio and Exotel backends.
    In development mode, simulates number provisioning.
    """

    @staticmethod
    async def provision_masked_session(
        booking_id: str,
        patient_id: str,
        provider_id: str,
        dispatch_request_id: str = None,
        duration_hours: int = DEFAULT_SESSION_HOURS,
    ) -> dict:
        """
        Provision a masked communication session when a real telephony provider
        (Twilio/Exotel) is configured.

        Never fabricates a fake non-dialable phone number or claims privacy
        protection when no real telephony provider is wired.
        """
        is_prod = (getattr(settings, "APP_ENV", "") or "").strip().lower() == "production"
        exotel_configured = bool(getattr(settings, "EXOTEL_API_KEY", ""))
        twilio_configured = bool(getattr(settings, "TWILIO_ACCOUNT_SID", "") and getattr(settings, "TWILIO_AUTH_TOKEN", ""))

        if not exotel_configured and not twilio_configured:
            if is_prod:
                logger.error("Masked calling requested in production with no telephony provider configured.")
                raise RuntimeError("Masked calling service is unavailable. Telephony provider is not configured.")
            logger.info(
                f"Masked calling not configured (dev/staging): booking={booking_id} "
                f"(Patient: {patient_id} <-> Provider: {provider_id})"
            )
            return {
                "success": False,
                "available": False,
                "simulated": True,
                "session_id": None,
                "virtual_number": None,
                "expires_at": None,
                "message": "Masked calling is not configured in this environment. Use in-app chat or support.",
            }

        session_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(hours=duration_hours)
        telephony_provider = "exotel" if exotel_configured else "twilio"
        # Upstream Exotel/Twilio virtual-number provisioning API is not yet integrated.
        if is_prod:
            raise RuntimeError(f"Masked calling integration for '{telephony_provider}' is not yet activated.")

        return {
            "success": False,
            "available": False,
            "simulated": True,
            "session_id": session_id,
            "virtual_number": None,
            "expires_at": expires_at.isoformat(),
            "telephony_provider": telephony_provider,
            "message": f"Masked calling via {telephony_provider} is not yet activated in this environment.",
        }

    @staticmethod
    async def handle_incoming_call(
        virtual_number: str,
        caller_phone: str,
    ) -> dict:
        """
        Route an incoming call on a virtual number to the correct destination.
        - If caller is patient → route to provider.
        - If caller is provider → route to patient.
        """
        if not supabase:
            return {"success": False, "message": "Database not available"}

        # Find the active session for this virtual number
        result = (
            supabase.table("communication_sessions")
            .select("*")
            .eq("virtual_number", virtual_number)
            .eq("status", "active")
            .execute()
        )

        if not result.data:
            return {"success": False, "message": "No active session for this number"}

        session = result.data[0]

        # Determine who is calling and who should receive
        # In production, we'd look up the caller's user by phone number
        # For now, return the routing info
        return {
            "success": True,
            "session_id": session["id"],
            "patient_id": session["patient_id"],
            "provider_id": session["provider_id"],
            "message": "Call routed via masked number",
        }

    @staticmethod
    async def expire_session(session_id: str) -> dict:
        """Deactivate a masked communication session."""
        if not supabase:
            return {"success": True}

        try:
            supabase.table("communication_sessions").update({
                "status": "expired",
            }).eq("id", session_id).execute()
        except Exception as e:
            logger.error(f"Failed to expire session: {e}")

        return {"success": True, "message": "Session expired"}

    @staticmethod
    async def log_call(
        session_id: str,
        caller_id: str,
        receiver_id: str,
        direction: str,
        duration_seconds: int = 0,
        status: str = "completed",
    ) -> dict:
        """Log a call event for analytics and compliance."""
        call_log = {
            "id": str(uuid.uuid4()),
            "session_id": session_id,
            "caller_id": caller_id,
            "receiver_id": receiver_id,
            "direction": direction,
            "duration_seconds": duration_seconds,
            "status": status,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }

        if supabase:
            try:
                supabase.table("call_logs").insert(call_log).execute()
            except Exception as e:
                logger.warning(f"Failed to log call: {e}")

        return {"success": True, "call_log_id": call_log["id"]}
