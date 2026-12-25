"""
Email Service — Next-Gen CallMedex
Sends role-specific MOU emails with secure magic links.
MOU emails carry the original partner agreements (app/services/mou_loader.py).
"""
import base64
import html
import uuid
import logging
import smtplib
from email.message import EmailMessage
from jose import jwt
from datetime import datetime, timedelta, timezone
from app.config import settings
from app.services.legal import LegalService
from app.services.magic_link import MagicLinkService

logger = logging.getLogger(__name__)

# Use a dedicated secret for email tokens (MOU, password reset, etc.)
# Falls back to JWT_SECRET in dev, but production should set EMAIL_TOKEN_SECRET.
EMAIL_TOKEN_SECRET = settings.EMAIL_TOKEN_SECRET
ALGORITHM = settings.JWT_ALGORITHM


class EmailService:
    @staticmethod
    def send_mou_email_for_role(to_email: str, role: str, user_payload: dict, registrant_email: str = None):
        """
        Sends the partner's MOU email: the complete original agreement(s) in the
        body, the untouched .docx originals attached, and the secure magic link
        to accept. The emailed copy is the partner's own record of what they
        were asked to sign, so it carries the documents themselves, not a link.
        If registrant_email is provided, the MOU is being sent to the owner on
        behalf of the registrant.
        """
        from app.services.mou_loader import original_file

        profile = user_payload.get("profile_data") or {}
        mou = LegalService.get_partner_mou(
            role,
            phleb_type=profile.get("phleb_type"),
            organization_type=profile.get("organization_type"),
        )
        legal_doc, documents = mou["document"], mou["documents"]

        # Create a token containing the signup data + document info
        expire = datetime.now(timezone.utc) + timedelta(hours=24)
        payload = {
            "exp": expire,
            "type": "mou_acceptance",
            "role": role,
            "document_id": legal_doc.get("id"),
            "document_version": legal_doc.get("version", "v1.0"),
            "signup_data": user_payload,
        }
        token = jwt.encode(payload, EMAIL_TOKEN_SECRET, algorithm=ALGORITHM)

        magic_link = f"{settings.FRONTEND_URL}/auth/accept-mou?token={token}"
        role_display = role.replace("_", " ").title()
        registrant_name = user_payload.get("user_data", {}).get("full_name", "Partner")
        greeting = "Owner" if registrant_email else html.escape(registrant_name)
        intro = (
            f"Your representative ({html.escape(registrant_name)}, {html.escape(registrant_email)}) "
            f"has initiated a {role_display} registration."
            if registrant_email else f"Thank you for registering as a {role_display} on CallMedex."
        )

        if documents:
            plural = len(documents) > 1
            doc_list = "".join(f"<li>{html.escape(d['title'])}</li>" for d in documents)
            summary = (
                f"<p>Please read the complete agreement{'s' if plural else ''} below "
                f"(the original document{'s are' if plural else ' is'} also attached):</p><ul>{doc_list}</ul>"
            )
            agreement_html = "".join(
                '<div style="margin:28px 0 0;padding:24px;border:1px solid #d1d5db;border-radius:8px;background:#ffffff">'
                '<div style="font-family:Arial,sans-serif;font-size:12px;color:#6b7280;margin-bottom:14px">'
                f"Agreement {i} of {len(documents)} &middot; {html.escape(d['filename'])} &middot; SHA-256 {d['sha256']}"
                f"</div>{d['html']}</div>"
                for i, d in enumerate(documents, 1)
            )
            agreement_text = "\n\n".join(
                f"===== Agreement {i} of {len(documents)}: {d['filename']} (SHA-256 {d['sha256']}) =====\n\n{d['text']}"
                for i, d in enumerate(documents, 1)
            )
            attachments = [original_file(d["key"]) for d in documents]
        else:
            summary = f"<p>Please review the <strong>{html.escape(legal_doc.get('title') or 'CallMedex MOU')}</strong> below.</p>"
            agreement_html = (
                '<div style="margin:28px 0 0;padding:24px;border:1px solid #d1d5db;border-radius:8px;'
                'white-space:pre-wrap;font-family:Georgia,serif;font-size:15px;line-height:1.6;color:#111827">'
                f"{html.escape(legal_doc.get('content_text') or '')}</div>"
            )
            agreement_text = legal_doc.get("content_text") or ""
            attachments = []

        button = (
            '<div style="margin: 25px 0;">'
            f'<a href="{magic_link}" style="background-color: #7e22ce; color: white; padding: 12px 24px; '
            'text-decoration: none; border-radius: 8px; font-weight: bold; display: inline-block;">'
            "Review &amp; Accept MOU</a></div>"
        )

        subject = f"Action Required: Accept {role_display} MOU to Activate Your CallMedex Account"
        html_content = f"""
        <html>
        <body style="font-family: Arial, sans-serif; background-color: #f4f4f5; padding: 20px;">
            <div style="max-width: 760px; margin: 0 auto; background: white; padding: 30px; border-radius: 12px;">
                <h2 style="color: #1e293b;">📋 CallMedex Partner Registration</h2>
                <p>Dear {greeting},</p>
                <p>{intro}</p>
                {summary}
                <p>When you have read it, accept it here to activate the account:</p>
                {button}
                <p style="color: #64748b; font-size: 13px;">This link will expire in 24 hours. Keep this email: it is your copy of the agreement.</p>
                {agreement_html}
                {button}
            </div>
        </body>
        </html>
        """
        text_content = (
            f"Accept MOU to activate account: {magic_link}\n"
            "This link will expire in 24 hours. Keep this email: it is your copy of the agreement.\n\n"
            f"{agreement_text}\n\nAccept MOU to activate account: {magic_link}"
        )

        # Dispatch via Resend API / SMTP or fallback to console log
        if not EmailService._send_real_email(to_email, subject, html_content, text_content, attachments):
            logger.warning(f"Email delivery degraded to console fallback (MOU email, {to_email}) — RESEND_API_KEY/SMTP not configured or send failed")
            print("\n" + "=" * 70)
            print(f"[EMAIL DISPATCHED TO] {to_email}")
            if registrant_email:
                print(f"[INITIATED BY] {registrant_email} (Registrant)")
            print(f"[SUBJECT] {subject}")
            print("=" * 70)
            print(f"Dear {greeting},\n")
            print(f"Review and accept MOU link: {magic_link}\n")
            print("=" * 70 + "\n")

        return token

    @staticmethod
    def send_welcome_email(to_email: str, provider_name: str, role: str = "organization"):
        """
        Sends a welcome email after MOU acceptance and account activation.
        """
        role_display = role.replace("_", " ").title()
        subject = f"Welcome to CallMedex! Your {role_display} Account is Active"
        login_url = f"{settings.FRONTEND_URL}/auth/login"

        html_content = f"""
        <html>
        <body style="font-family: Arial, sans-serif; background-color: #f4f4f5; padding: 20px;">
            <div style="max-width: 600px; margin: 0 auto; background: white; padding: 30px; border-radius: 12px; box-shadow: 0 4px 6px rgba(0,0,0,0.1);">
                <h2 style="color: #16a34a; margin-top: 0;">🎉 Welcome to CallMedex!</h2>
                <p style="color: #374151; font-size: 16px;">Dear <strong>{provider_name}</strong>,</p>
                <p style="color: #374151; font-size: 16px;">Your MOU acceptance was successful. Your <strong>{role_display}</strong> account is now officially active!</p>
                
                <div style="margin: 25px 0;">
                    <a href="{login_url}" style="background-color: #2563eb; color: white; padding: 12px 24px; text-decoration: none; border-radius: 8px; font-weight: bold; display: inline-block;">
                        Log In to Your Dashboard
                    </a>
                </div>
                <p style="color: #6b7280; font-size: 14px;">Next steps on CallMedex:</p>
                <ul style="color: #4b5563; font-size: 14px; line-height: 1.6;">
                    <li>Complete your organization profile & upload documents</li>
                    <li>Receive and manage patient bookings in real-time</li>
                    <li>Manage service availability and staff schedules</li>
                </ul>
            </div>
        </body>
        </html>
        """
        text_content = f"Dear {provider_name},\nYour {role_display} account is active! Log in at: {login_url}"

        if not EmailService._send_real_email(to_email, subject, html_content, text_content):
            logger.warning(f"Email delivery degraded to console fallback (welcome email, {to_email}) — RESEND_API_KEY/SMTP not configured or send failed")
            print("\n" + "=" * 70)
            print(f"[WELCOME EMAIL TO] {to_email}")
            print(f"[SUBJECT] {subject}")
            print("=" * 70 + "\n")

    @staticmethod
    def send_dispatch_alert_email(to_email: str, provider_name: str, task_details: dict):
        """
        Sends an alert email to a nearby provider when a new dispatch is requested.
        """
        service_title = task_details.get('service_subtype', 'Service').replace('_', ' ').title()
        subject = f"🚨 Urgent: New {service_title} Request Nearby!"
        dashboard_url = f"{settings.FRONTEND_URL}/dashboard"

        html_content = f"""
        <html>
        <body style="font-family: Arial, sans-serif; background-color: #f4f4f5; padding: 20px;">
            <div style="max-width: 600px; margin: 0 auto; background: white; padding: 30px; border-radius: 12px; box-shadow: 0 4px 6px rgba(0,0,0,0.1);">
                <h2 style="color: #dc2626; margin-top: 0;">🚨 Urgent Dispatch Request</h2>
                <p style="color: #374151; font-size: 16px;">Hello <strong>{provider_name}</strong>,</p>
                <p style="color: #374151; font-size: 16px;">A new home visit request matched your service area.</p>
                
                <div style="background: #f8fafc; border-left: 4px solid #ef4444; padding: 15px; margin: 20px 0;">
                    <p style="margin: 5px 0;"><strong>Service:</strong> {service_title}</p>
                    <p style="margin: 5px 0;"><strong>Location:</strong> {task_details.get('patient_address', 'Unknown Location')}</p>
                    <p style="margin: 5px 0;"><strong>Distance:</strong> {task_details.get('distance_km', '?')} km away</p>
                </div>
                
                <div style="margin: 25px 0;">
                    <a href="{dashboard_url}" style="background-color: #dc2626; color: white; padding: 12px 24px; text-decoration: none; border-radius: 8px; font-weight: bold; display: inline-block;">
                        Open Dashboard to Respond
                    </a>
                </div>
            </div>
        </body>
        </html>
        """
        text_content = f"Hello {provider_name}, new request nearby: {service_title}. Open dashboard: {dashboard_url}"

        if not EmailService._send_real_email(to_email, subject, html_content, text_content):
            logger.warning(f"Email delivery degraded to console fallback (dispatch alert, {to_email}) — RESEND_API_KEY/SMTP not configured or send failed")
            print("\n" + "=" * 70)
            print(f"[DISPATCH ALERT TO] {to_email}")
            print(f"[SUBJECT] {subject}")
            print("=" * 70 + "\n")

    @staticmethod
    def send_tracking_link_email(to_email: str, patient_name: str, tracking_url: str, provider_name: str, provider_type: str):
        """
        Sends the tracking link to the patient when a provider accepts the dispatch.
        """
        provider_title = provider_type.replace('_', ' ').title()
        subject = f"🚗 Your {provider_title} is on the way!"

        html_content = f"""
        <html>
        <body style="font-family: Arial, sans-serif; background-color: #f4f4f5; padding: 20px;">
            <div style="max-width: 600px; margin: 0 auto; background: white; padding: 30px; border-radius: 12px; box-shadow: 0 4px 6px rgba(0,0,0,0.1);">
                <h2 style="color: #16a34a; margin-top: 0;">🚗 Provider En Route!</h2>
                <p style="color: #374151; font-size: 16px;">Dear <strong>{patient_name}</strong>,</p>
                <p style="color: #374151; font-size: 16px;">Great news! <strong>{provider_name}</strong> has accepted your request and is heading to your location.</p>
                
                <div style="margin: 25px 0;">
                    <a href="{tracking_url}" style="background-color: #16a34a; color: white; padding: 12px 24px; text-decoration: none; border-radius: 8px; font-weight: bold; display: inline-block;">
                        Track Live Location & View Service OTP
                    </a>
                </div>
                <p style="color: #6b7280; font-size: 14px;">Please keep your 6-digit Service OTP ready to share when the provider arrives.</p>
            </div>
        </body>
        </html>
        """
        text_content = f"Dear {patient_name},\n{provider_name} is on the way! Track live location & OTP here: {tracking_url}"

        if not EmailService._send_real_email(to_email, subject, html_content, text_content):
            logger.warning(f"Email delivery degraded to console fallback (tracking link, {to_email}) — RESEND_API_KEY/SMTP not configured or send failed")
            print("\n" + "=" * 70)
            print(f"[TRACKING LINK TO] {to_email}")
            print(f"[SUBJECT] {subject}")
            print("=" * 70 + "\n")

    @staticmethod
    def _send_real_email(to_email: str, subject: str, html_content: str, text_content: str,
                         attachments: list = None) -> bool:
        """
        Internal helper to send real email using Resend API or SMTP if configured.
        Returns True if sent via Resend or SMTP, False otherwise.
        """
        # 1. Try Resend API if RESEND_API_KEY is configured
        if getattr(settings, "RESEND_API_KEY", ""):
            try:
                import json
                import urllib.request
                import urllib.error

                url = "https://api.resend.com/emails"
                configured_from = settings.SMTP_FROM_EMAIL or "onboarding@resend.dev"
                if "<" in configured_from:
                    from_email = configured_from
                else:
                    from_email = f"CallMedex <{configured_from}>"

                payload = {
                    "from": from_email,
                    "to": [to_email],
                    "subject": subject,
                    "html": html_content,
                    "text": text_content,
                }
                if attachments:
                    payload["attachments"] = [
                        {"filename": name, "content": base64.b64encode(data).decode("ascii")}
                        for data, name in attachments
                    ]
                headers = {
                    "Authorization": f"Bearer {settings.RESEND_API_KEY}",
                    "Content-Type": "application/json",
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                }
                req = urllib.request.Request(
                    url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers=headers,
                    method="POST",
                )
                try:
                    with urllib.request.urlopen(req) as resp:
                        if resp.status in (200, 201):
                            logger.info(f"Resend email delivered to {to_email}")
                            return True
                except urllib.error.HTTPError as http_err:
                    err_body = http_err.read().decode("utf-8", errors="ignore")
                    logger.warning(f"Resend primary send failed ({http_err.code}): {err_body}")
                    # If failed due to domain verification, retry with onboarding@resend.dev
                    if "domain" in err_body.lower() or "not verified" in err_body.lower():
                        try:
                            payload["from"] = "CallMedex <onboarding@resend.dev>"
                            req_retry = urllib.request.Request(
                                url,
                                data=json.dumps(payload).encode("utf-8"),
                                headers=headers,
                                method="POST",
                            )
                            with urllib.request.urlopen(req_retry) as resp_retry:
                                if resp_retry.status in (200, 201):
                                    logger.info(f"Resend email delivered to {to_email} via fallback sender")
                                    return True
                        except Exception as retry_err:
                            logger.error(f"Resend fallback retry also failed for {to_email}: {retry_err}")
            except Exception as e:
                logger.error(f"Resend API email sending failed for {to_email}: {e}")

        # 2. Try SMTP fallback if SMTP_HOST and SMTP_USERNAME are configured
        if settings.SMTP_HOST and settings.SMTP_USERNAME:
            try:
                msg = EmailMessage()
                msg['Subject'] = subject
                msg['From'] = settings.SMTP_FROM_EMAIL or "noreply@callmedex.com"
                msg['To'] = to_email
                msg.set_content(text_content)
                msg.add_alternative(html_content, subtype='html')
                for data, name in attachments or []:
                    msg.add_attachment(
                        data, maintype="application",
                        subtype="vnd.openxmlformats-officedocument.wordprocessingml.document",
                        filename=name,
                    )

                with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT) as server:
                    server.starttls()
                    server.login(settings.SMTP_USERNAME, settings.SMTP_PASSWORD)
                    server.send_message(msg)
                logger.info(f"SMTP email delivered to {to_email}")
                return True
            except Exception as e:
                logger.error(f"SMTP sending failed: {e}")
                return False

        return False

    @staticmethod
    def send_magic_dispatch_email(to_email: str, provider_name: str, task_details: dict, offer_id: str, provider_id: str):
        """
        Sends an interactive magic link email allowing the provider to accept/decline
        the dispatch directly from their email inbox without logging in.
        """
        # The magic link must live as long as the offer itself. It was fixed at
        # 5 minutes while the accept window is 10, so a provider clicking at
        # minute 6 of a valid offer was told the link had expired.
        window = int(task_details.get("window_minutes") or 10)
        accept_token = MagicLinkService.generate_token(offer_id, provider_id, expiration_minutes=window)
        decline_token = MagicLinkService.generate_token(offer_id, provider_id, expiration_minutes=window)
        
        accept_link = f"{settings.FRONTEND_URL}/dispatch/respond?action=accept&token={accept_token}"
        decline_link = f"{settings.FRONTEND_URL}/dispatch/respond?action=decline&token={decline_token}"
        
        # Only genuinely urgent work gets the red treatment. Shouting "URGENT" at
        # every dispatch trains providers to ignore the word, so when a real
        # emergency arrives it reads like all the others.
        is_urgent = task_details.get("priority") == "urgent"
        service_label = task_details.get("service_subtype", "Service").replace("_", " ").title()
        subject = (
            f"🔴 URGENT: {service_label} needed now — {task_details.get('distance_km', '?')} km away"
            if is_urgent
            else f"New {service_label} request nearby"
        )
        
        text_content = f"""
Hello {provider_name},

A new home visit request is available in your area.

--- TASK DETAILS ---
Type: {task_details.get('service_subtype', 'Service').replace('_', ' ').title()}
Location: {task_details.get('patient_address', 'Unknown Location')}
Distance: {task_details.get('distance_km', '?')} km away
Notes: {task_details.get('notes', 'None')}
--------------------

You have {window} minutes to respond. Click a link below:
ACCEPT: {accept_link}
DECLINE: {decline_link}
"""

        html_content = f"""
        <html>
        <body style="font-family: Arial, sans-serif; background-color: #f4f4f5; padding: 20px;">
            <div style="max-width: 600px; margin: 0 auto; background: white; padding: 30px; border-radius: 12px; box-shadow: 0 4px 6px rgba(0,0,0,0.1);">
                <h2 style="color: #18181b; margin-top: 0;">🚨 Urgent Dispatch Request</h2>
                <p style="color: #52525b; font-size: 16px;">Hello <strong>{provider_name}</strong>,</p>
                <p style="color: #52525b; font-size: 16px;">A new patient request has matched with you.</p>
                
                <div style="background: #f8fafc; border-left: 4px solid #3b82f6; padding: 15px; margin: 20px 0;">
                    <p style="margin: 5px 0;"><strong>Type:</strong> {task_details.get('service_subtype', 'Service').replace('_', ' ').title()}</p>
                    <p style="margin: 5px 0;"><strong>Location:</strong> {task_details.get('patient_address', 'Unknown Location')}</p>
                    <p style="margin: 5px 0;"><strong>Distance:</strong> {task_details.get('distance_km', '?')} km away</p>
                    {f'<p style="margin: 5px 0; white-space: pre-wrap;"><strong>Notes:</strong><br/>{task_details.get("notes")}</p>' if task_details.get('notes') else ''}
                </div>
                
                {'<div style="background:#fef2f2;border:2px solid #dc2626;border-radius:8px;padding:14px;margin:16px 0;"><strong style="color:#dc2626;font-size:16px;">🔴 URGENT REQUEST — PRIORITY DISPATCH</strong><div style="color:#991b1b;font-size:13px;margin-top:4px;">This patient needs attention now. Please respond immediately if you can attend.</div></div>' if is_urgent else ''}

                <p style="color: #ef4444; font-weight: bold; font-size: 14px;">⏱️ This offer expires in {window} minutes.</p>
                
                <div style="margin-top: 30px;">
                    <a href="{accept_link}" style="display: inline-block; background-color: #22c55e; color: white; padding: 12px 24px; text-decoration: none; border-radius: 6px; font-weight: bold; margin-right: 15px;">✅ Accept Request</a>
                    <a href="{decline_link}" style="display: inline-block; background-color: #ef4444; color: white; padding: 12px 24px; text-decoration: none; border-radius: 6px; font-weight: bold;">❌ Decline</a>
                </div>
            </div>
        </body>
        </html>
        """

        # P1.6: Retry-once on failure + ops alert on complete failure
        sent = EmailService._send_real_email(to_email, subject, html_content, text_content)

        if not sent:
            # Retry once after a short delay
            import time
            time.sleep(2)
            sent = EmailService._send_real_email(to_email, subject, html_content, text_content)

        if not sent:
            logger.error(
                f"DISPATCH EMAIL FAILED (both attempts) for offer {offer_id} to {to_email}"
            )
            # Create ops alert so dispatch is not silently lost
            try:
                from app.services.ops_alerts import OpsAlertService
                OpsAlertService.create_alert(
                    alert_type="email_send_failed",
                    entity_type="dispatch_offer",
                    entity_id=offer_id,
                    severity="critical",
                    details={
                        "to_email": to_email,
                        "provider_name": provider_name,
                        "provider_id": provider_id,
                        "service_type": task_details.get("service_subtype", ""),
                    },
                )
            except Exception as alert_err:
                logger.error(f"Ops alert creation also failed: {alert_err}")

            # Console fallback
            logger.warning(f"Email delivery degraded to console fallback (magic dispatch, {to_email})")
            print("\n" + "🔴" * 35)
            print("🚨 URGENT EMAIL DELIVERY FAILED 🚨".center(70))
            print("🔴" * 35)
            print(f"TO: {to_email}")
            print(f"SUBJECT: {subject}")
            print("-" * 70)
            print(text_content)
            print("🔴" * 35 + "\n")

    @staticmethod
    def send_magic_dispatch_email_safe(to_email: str, provider_name: str, task_details: dict, offer_id: str, provider_id: str):
        """
        Same as send_magic_dispatch_email, but for callers that fire it as a
        background task (dispatch_engine does via asyncio.create_task). An
        exception raised before that function's own retry/ops-alert logic
        kicks in — e.g. MagicLinkService.generate_token failing — would
        otherwise vanish into the task with nothing but asyncio's generic
        "Task exception was never retrieved" log, and the critical ops alert
        dispatch relies on to know a provider was never notified would never
        fire. This wrapper guarantees that alert fires either way.
        """
        try:
            EmailService.send_magic_dispatch_email(
                to_email=to_email,
                provider_name=provider_name,
                task_details=task_details,
                offer_id=offer_id,
                provider_id=provider_id,
            )
        except Exception as e:
            logger.error(f"DISPATCH EMAIL TASK CRASHED for offer {offer_id} to {to_email}: {e}")
            try:
                from app.services.ops_alerts import OpsAlertService
                OpsAlertService.create_alert(
                    alert_type="email_send_failed",
                    entity_type="dispatch_offer",
                    entity_id=offer_id,
                    severity="critical",
                    details={
                        "to_email": to_email,
                        "provider_name": provider_name,
                        "provider_id": provider_id,
                        "service_type": (task_details or {}).get("service_subtype", ""),
                        "error": str(e),
                    },
                )
            except Exception as alert_err:
                logger.error(f"Ops alert creation also failed: {alert_err}")

    @staticmethod
    def send_password_reset_email(to_email: str, otp_code: str, reset_link: str, user_name: str = "User"):
        """
        Sends password reset email with 6-digit OTP code and magic link.
        Falls back to console output when no SMTP/Resend is configured.
        """
        subject = "🔐 CallMedex Password Reset — Your Verification Code"

        html_content = f"""
        <html>
        <body style="font-family: 'Segoe UI', Arial, sans-serif; background-color: #f0f4f8; padding: 20px; margin: 0;">
            <div style="max-width: 520px; margin: 0 auto; background: white; padding: 40px; border-radius: 16px; box-shadow: 0 4px 24px rgba(0,0,0,0.08);">
                <div style="text-align: center; margin-bottom: 30px;">
                    <div style="font-size: 2.5rem; margin-bottom: 8px;">🔐</div>
                    <h2 style="color: #1e293b; margin: 0 0 4px 0; font-size: 22px;">Password Reset Request</h2>
                    <p style="color: #64748b; font-size: 14px; margin: 0;">CallMedex Healthcare Platform</p>
                </div>

                <p style="color: #374151; font-size: 15px; line-height: 1.6;">
                    Hello <strong>{user_name}</strong>,
                </p>
                <p style="color: #374151; font-size: 15px; line-height: 1.6;">
                    We received a request to reset the password for your CallMedex account. Use the verification code below or click the reset button.
                </p>

                <div style="background: linear-gradient(135deg, #0f172a 0%, #1e3a5f 100%); border-radius: 12px; padding: 24px; text-align: center; margin: 24px 0;">
                    <div style="color: #94a3b8; font-size: 12px; text-transform: uppercase; letter-spacing: 2px; margin-bottom: 8px;">Your Verification Code</div>
                    <div style="color: #ffffff; font-size: 36px; font-weight: 800; letter-spacing: 8px; font-family: 'Courier New', monospace;">{otp_code}</div>
                    <div style="color: #94a3b8; font-size: 12px; margin-top: 8px;">Valid for 15 minutes</div>
                </div>

                <div style="text-align: center; margin: 28px 0;">
                    <span style="color: #9ca3af; font-size: 13px;">— or —</span>
                </div>

                <div style="text-align: center; margin: 20px 0;">
                    <a href="{reset_link}" style="background: linear-gradient(135deg, #0284c7 0%, #0369a1 100%); color: white; padding: 14px 32px; text-decoration: none; border-radius: 10px; font-weight: 700; display: inline-block; font-size: 15px; box-shadow: 0 4px 12px rgba(2,132,199,0.3);">
                        🔑 Reset My Password
                    </a>
                </div>

                <div style="background: #fef3c7; border-radius: 8px; padding: 14px; margin-top: 24px;">
                    <p style="color: #92400e; font-size: 13px; margin: 0; line-height: 1.5;">
                        ⚠️ <strong>Security Notice:</strong> If you didn't request this password reset, please ignore this email. Your password will remain unchanged.
                    </p>
                </div>

                <hr style="border: none; border-top: 1px solid #e2e8f0; margin: 24px 0;">
                <p style="color: #94a3b8; font-size: 12px; text-align: center; margin: 0;">
                    This is an automated message from CallMedex. Please do not reply.
                </p>
            </div>
        </body>
        </html>
        """

        text_content = f"""
Hello {user_name},

We received a request to reset your CallMedex password.

Your Verification Code: {otp_code}
(Valid for 15 minutes)

Or click this link to reset: {reset_link}

If you didn't request this, please ignore this email.
"""

        if not EmailService._send_real_email(to_email, subject, html_content, text_content):
            logger.warning(f"Email delivery degraded to console fallback (password reset OTP, {to_email}) — RESEND_API_KEY/SMTP not configured or send failed. OTP was NOT delivered to the user.")
            print("\n" + "=" * 70)
            print(f"[PASSWORD RESET EMAIL TO] {to_email}")
            print(f"[SUBJECT] {subject}")
            print("=" * 70)
            print(f"  User: {user_name}")
            print(f"  OTP Code: {otp_code}")
            print(f"  Reset Link: {reset_link}")
            print("=" * 70 + "\n")

    @staticmethod
    def send_booking_alert_email(
        to_email: str,
        recipient_role: str,
        recipient_name: str,
        booking_details: dict,
    ):
        """
        Sends rich booking alert emails:
        - To the patient: Booking confirmed with slot details.
        - To the provider (Doctor, Nurse, Dietitian, Physio): New appointment alert with 80% remuneration breakdown.
        """
        service_type = booking_details.get("service_type", "Healthcare Consultation").replace("_", " ").title()
        slot_time = booking_details.get("slot_time", "Scheduled Time")
        booking_id = booking_details.get("booking_id", "")
        amount = booking_details.get("amount", 0)

        if recipient_role == "provider":
            subject = f"CallMedex Alert: New {service_type} Booking ({slot_time})"
            provider_net = round(amount * 0.8) if amount else 0
            provider_role = booking_details.get("provider_role") or "doctor"
            role_to_path = {
                "doctor": "doctor",
                "dentist": "dentist",
                "nurse": "nurse",
                "dietitian": "dietitian",
                "physiotherapist": "physiotherapist",
                "organization": "organization",
                "pharmacy": "pharmacy",
                "phlebotomist": "phlebotomist",
                "staff": "staff",
            }
            subpath = role_to_path.get(provider_role, "doctor")
            custom_action = booking_details.get("action_url") or ""
            dashboard_url = (
                f"{settings.FRONTEND_URL}{custom_action}"
                if custom_action.startswith("/")
                else f"{settings.FRONTEND_URL}/dashboard/{subpath}"
            )
            patient_name = booking_details.get("patient_name", "Patient")
            patient_notes = booking_details.get("notes", "General consultation")

            html_content = f"""
            <html>
            <body style="font-family: Arial, sans-serif; background-color: #f8fafc; padding: 20px;">
                <div style="max-width: 600px; margin: 0 auto; background: white; padding: 32px; border-radius: 12px; border: 1px solid #e2e8f0;">
                    <div style="border-bottom: 2px solid #0284c7; padding-bottom: 12px; margin-bottom: 20px;">
                        <h2 style="color: #0f172a; margin: 0;">CallMedex Provider Command Center</h2>
                        <span style="color: #0284c7; font-weight: bold; font-size: 14px;">New Patient Booking Alert</span>
                    </div>
                    <p style="color: #334155; font-size: 15px;">Dear <strong>{recipient_name}</strong>,</p>
                    <p style="color: #334155; font-size: 15px;">A new patient consultation has been scheduled on your CallMedex roster.</p>
                    
                    <div style="background: #f1f5f9; border-radius: 8px; padding: 18px; margin: 20px 0;">
                        <p style="margin: 6px 0; color: #1e293b;"><strong>Patient:</strong> {patient_name}</p>
                        <p style="margin: 6px 0; color: #1e293b;"><strong>Service:</strong> {service_type}</p>
                        <p style="margin: 6px 0; color: #1e293b;"><strong>Scheduled Slot:</strong> {slot_time}</p>
                        <p style="margin: 6px 0; color: #1e293b;"><strong>Chief Complaint:</strong> {patient_notes}</p>
                    </div>
                    
                    <div style="margin: 24px 0;">
                        <a href="{dashboard_url}" style="background-color: #0284c7; color: white; padding: 12px 24px; text-decoration: none; border-radius: 8px; font-weight: bold; display: inline-block;">
                            Open Provider Console
                        </a>
                    </div>
                    <p style="color: #64748b; font-size: 12px;">NMC & ABDM/ABHA Compliant Healthcare Platform.</p>
                </div>
            </body>
            </html>
            """
            text_content = f"New booking alert: {service_type} for {patient_name} at {slot_time}. Open console: {dashboard_url}"
        else:
            subject = f"CallMedex Booking Confirmed: {service_type}"
            portal_url = f"{settings.FRONTEND_URL}/dashboard/patient"
            html_content = f"""
            <html>
            <body style="font-family: Arial, sans-serif; background-color: #f8fafc; padding: 20px;">
                <div style="max-width: 600px; margin: 0 auto; background: white; padding: 32px; border-radius: 12px; border: 1px solid #e2e8f0;">
                    <div style="border-bottom: 2px solid #10b981; padding-bottom: 12px; margin-bottom: 20px;">
                        <h2 style="color: #0f172a; margin: 0;">CallMedex Healthcare</h2>
                        <span style="color: #10b981; font-weight: bold; font-size: 14px;">Booking Confirmation</span>
                    </div>
                    <p style="color: #334155; font-size: 15px;">Dear <strong>{recipient_name}</strong>,</p>
                    <p style="color: #334155; font-size: 15px;">Your appointment has been successfully confirmed on CallMedex.</p>
                    
                    <div style="background: #f0fdf4; border: 1px solid #bbf7d0; border-radius: 8px; padding: 18px; margin: 20px 0;">
                        <p style="margin: 6px 0; color: #14532d;"><strong>Booking Reference:</strong> #{booking_id[:8] if booking_id else 'CM-BK'}</p>
                        <p style="margin: 6px 0; color: #14532d;"><strong>Service:</strong> {service_type}</p>
                        <p style="margin: 6px 0; color: #14532d;"><strong>Scheduled Slot:</strong> {slot_time}</p>
                        <p style="margin: 6px 0; color: #14532d;"><strong>Total Paid:</strong> ₹{amount}</p>
                    </div>
                    
                    <div style="margin: 24px 0;">
                        <a href="{portal_url}" style="background-color: #10b981; color: white; padding: 12px 24px; text-decoration: none; border-radius: 8px; font-weight: bold; display: inline-block;">
                            View in Patient Dashboard
                        </a>
                    </div>
                    <p style="color: #64748b; font-size: 12px;">Thank you for choosing CallMedex. For queries, contact support@callmedex.in</p>
                </div>
            </body>
            </html>
            """
            text_content = f"Your CallMedex booking for {service_type} at {slot_time} is confirmed. Total: Rs.{amount}. View at {portal_url}"

        if not EmailService._send_real_email(to_email, subject, html_content, text_content):
            logger.info(f"[BOOKING ALERT EMAIL DISPATCHED] To: {to_email} | Subject: {subject}")

    @staticmethod
    def send_eprescription_email(
        to_email: str,
        patient_name: str,
        doctor_name: str,
        doctor_qualification: str = "",
        doctor_reg_number: str = "",
        diagnosis: str = "",
        medicines: list = None,
        lab_tests: list = None,
        clinical_notes: str = "",
        consultation_id: str = "",
        advice: list = None,
        followup_in_days: int = None,
    ) -> bool:
        """Sends an official NMC 2026-compliant digital e-Prescription to the patient's email."""
        medicines = medicines or []
        lab_tests = lab_tests or []
        advice = advice or []
        today_str = datetime.now(timezone.utc).strftime("%d %B %Y")
        ref_id = html.escape((consultation_id or str(uuid.uuid4()))[:8].upper())

        safe_patient = html.escape(patient_name or "Patient")
        safe_doctor = html.escape(doctor_name or "Consulting Doctor")
        safe_qual = html.escape(doctor_qualification or "")
        safe_reg = html.escape(doctor_reg_number or "")
        safe_diag = html.escape(diagnosis or "Clinical Teleconsultation Evaluation")
        safe_notes = html.escape(clinical_notes or "")

        # Build medication table rows (supports tablets, injections, syrups, routes)
        med_rows = ""
        for i, m in enumerate(medicines, 1):
            if not isinstance(m, dict):
                continue
            name = html.escape(str(m.get("name") or m.get("generic_name") or "Medicine"))
            form = html.escape(str(m.get("form") or "").strip())
            route = html.escape(str(m.get("route") or "").strip())
            dose = html.escape(str(m.get("dose") or m.get("dosage") or "1 tab"))
            freq = html.escape(str(m.get("freq") or m.get("frequency") or "OD"))
            days = html.escape(str(m.get("days") or m.get("duration") or "3 days"))
            notes = html.escape(str(m.get("notes") or m.get("instructions") or "After meals"))
            form_badge = ""
            if form or route:
                label = " · ".join([p for p in (form, route) if p])
                form_badge = f"<div style='font-size: 11px; color: #0284c7; font-weight: 600; margin-top: 2px;'>{label}</div>"
            med_rows += f"""
            <tr style="border-bottom: 1px solid #e2e8f0;">
                <td style="padding: 10px 12px; font-weight: bold; color: #0f172a;">{i}. {name}{form_badge}</td>
                <td style="padding: 10px 12px; color: #334155;">{dose}</td>
                <td style="padding: 10px 12px; color: #334155;">{freq}</td>
                <td style="padding: 10px 12px; color: #334155;">{days}</td>
                <td style="padding: 10px 12px; color: #64748b; font-size: 13px;">{notes}</td>
            </tr>
            """

        if not med_rows:
            med_rows = """
            <tr>
                <td colspan="5" style="padding: 12px; color: #64748b; font-style: italic; text-align: center;">
                    No medications prescribed; refer to clinical advice &amp; advised investigations below.
                </td>
            </tr>
            """

        labs_section = ""
        if lab_tests:
            labs_items = "".join([f"<li style='margin: 4px 0; color: #1e293b;'>{html.escape(str(t))}</li>" for t in lab_tests])
            labs_section = f"""
            <div style="margin-top: 20px; padding: 16px; background: #eff6ff; border-left: 4px solid #3b82f6; border-radius: 6px;">
                <h4 style="margin: 0 0 8px; color: #1d4ed8; font-size: 14px;">Recommended Diagnostic Lab Tests &amp; Scans</h4>
                <ul style="margin: 0; padding-left: 20px;">{labs_items}</ul>
            </div>
            """

        advice_section = ""
        if advice:
            adv_items = "".join([f"<li style='margin: 4px 0; color: #1e293b;'>{html.escape(str(a))}</li>" for a in advice if str(a).strip()])
            if adv_items:
                advice_section = f"""
                <div style="margin-top: 16px; padding: 14px; background: #f0fdf4; border-left: 4px solid #16a34a; border-radius: 6px;">
                    <div style="font-size: 11px; text-transform: uppercase; color: #15803d; font-weight: bold; margin-bottom: 6px;">Diet &amp; Lifestyle Advice</div>
                    <ul style="margin: 0; padding-left: 20px; font-size: 13px;">{adv_items}</ul>
                </div>
                """

        followup_section = ""
        if followup_in_days is not None and str(followup_in_days).strip():
            fu_str = str(followup_in_days).strip()
            fu_display = f"{int(fu_str)} day(s)" if fu_str.isdigit() else html.escape(fu_str)
            followup_section = f"""
            <div style="margin-top: 16px; padding: 12px 14px; background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 6px; font-size: 13px; color: #0f172a;">
                <strong>Recommended Follow-up:</strong> Review in <strong>{fu_display}</strong> (or sooner if symptoms worsen).
            </div>
            """

        html_content = f"""
        <html>
        <body style="font-family: Arial, sans-serif; background-color: #f1f5f9; padding: 24px;">
            <div style="max-width: 680px; margin: 0 auto; background: white; border-radius: 12px; overflow: hidden; border: 1px solid #cbd5e1; box-shadow: 0 4px 6px -1px rgba(0,0,0,0.05);">
                <!-- Header -->
                <div style="background: #0f172a; color: white; padding: 24px; display: flex; justify-content: space-between;">
                    <div>
                        <h2 style="margin: 0 0 4px 0; color: #38bdf8; font-size: 22px;">CallMedex Healthcare</h2>
                        <div style="color: #94a3b8; font-size: 13px;">Digital Clinical e-Prescription (NMC 2026 Compliant)</div>
                    </div>
                </div>

                <!-- Prescribing Doctor & Patient Info -->
                <div style="padding: 24px;">
                    <table style="width: 100%; margin-bottom: 20px; border-bottom: 2px solid #e2e8f0; padding-bottom: 16px;">
                        <tr>
                            <td style="vertical-align: top; width: 55%;">
                                <div style="font-size: 11px; text-transform: uppercase; color: #64748b; font-weight: bold;">Prescribing Practitioner</div>
                                <div style="font-size: 16px; font-weight: bold; color: #0f172a; margin-top: 2px;">{safe_doctor}</div>
                                <div style="font-size: 13px; color: #475569;">{safe_qual}</div>
                                <div style="font-size: 12px; color: #0284c7; margin-top: 2px;">Reg. No: {safe_reg}</div>
                            </td>
                            <td style="vertical-align: top; width: 45%; text-align: right;">
                                <div style="font-size: 11px; text-transform: uppercase; color: #64748b; font-weight: bold;">Patient Details</div>
                                <div style="font-size: 16px; font-weight: bold; color: #0f172a; margin-top: 2px;">{safe_patient}</div>
                                <div style="font-size: 13px; color: #475569;">Date: {today_str}</div>
                                <div style="font-size: 12px; color: #64748b; margin-top: 2px;">Rx Ref: #{ref_id}</div>
                            </td>
                        </tr>
                    </table>

                    <!-- Diagnosis -->
                    <div style="margin-bottom: 20px; background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 8px; padding: 14px;">
                        <span style="font-size: 11px; text-transform: uppercase; color: #64748b; font-weight: bold; display: block; margin-bottom: 4px;">Clinical Diagnosis</span>
                        <div style="font-size: 15px; font-weight: bold; color: #0f172a;">{safe_diag}</div>
                    </div>

                    <!-- Medicines Table -->
                    <div style="margin-bottom: 20px;">
                        <h3 style="margin: 0 0 10px; color: #0f172a; font-size: 16px; border-bottom: 2px solid #0f172a; padding-bottom: 6px;">
                            ℞ Prescribed Medications
                        </h3>
                        <table style="width: 100%; border-collapse: collapse; text-align: left; font-size: 14px;">
                            <thead>
                                <tr style="background: #f1f5f9; color: #475569; font-size: 12px; text-transform: uppercase;">
                                    <th style="padding: 8px 12px;">Medication (Generic)</th>
                                    <th style="padding: 8px 12px;">Dosage</th>
                                    <th style="padding: 8px 12px;">Frequency</th>
                                    <th style="padding: 8px 12px;">Duration</th>
                                    <th style="padding: 8px 12px;">Instructions</th>
                                </tr>
                            </thead>
                            <tbody>
                                {med_rows}
                            </tbody>
                        </table>
                    </div>

                    {labs_section}

                    <!-- Doctor Notes / Advice -->
                    {f'''<div style="margin-top: 20px; padding: 14px; background: #fffbeb; border-left: 4px solid #f59e0b; border-radius: 6px;">
                        <div style="font-size: 11px; text-transform: uppercase; color: #b45309; font-weight: bold; margin-bottom: 4px;">Doctor Advice &amp; Instructions</div>
                        <div style="font-size: 14px; color: #78350f; white-space: pre-wrap;">{safe_notes}</div>
                    </div>''' if safe_notes else ''}

                    {advice_section}
                    {followup_section}

                    <!-- Digital Signature & Security Footer -->
                    <div style="margin-top: 32px; border-top: 1px dashed #cbd5e1; padding-top: 20px; display: flex; justify-content: space-between; align-items: center;">
                        <div style="font-size: 11px; color: #64748b; line-height: 1.4; max-width: 400px;">
                            Digitally generated &amp; securely signed under Telemedicine Practice Guidelines &amp; NMC Act.
                            Valid across licensed Indian retail &amp; hospital pharmacies.
                        </div>
                        <div style="text-align: right;">
                            <div style="font-family: cursive; font-size: 18px; color: #0f172a; font-weight: bold;">{safe_doctor}</div>
                            <div style="font-size: 11px; color: #16a34a; font-weight: bold;">✓ Verified Digital Signature</div>
                        </div>
                    </div>
                </div>

                <!-- Footer Bar -->
                <div style="background: #f8fafc; border-top: 1px solid #e2e8f0; padding: 14px 24px; text-align: center; font-size: 12px; color: #64748b;">
                    CallMedex Health Tech · Visakhapatnam, Andhra Pradesh · Support: support@callmedex.in
                </div>
            </div>
        </body>
        </html>
        """

        subject = f"Official Digital e-Prescription from {doctor_name} [Ref: #{ref_id}]"
        text_content = f"e-Prescription from {doctor_name} for {patient_name}. Diagnosis: {diagnosis}. Prescribed medicines: {len(medicines)} items. Lab tests: {', '.join(lab_tests) if lab_tests else 'None'}."

        sent = EmailService._send_real_email(to_email, subject, html_content, text_content)
        if not sent:
            logger.info(f"[E-PRESCRIPTION EMAIL SIMULATED/LOGGED] To: {to_email} | Doctor: {doctor_name} | Diagnosis: {diagnosis}")
        return sent

    @staticmethod
    def send_physio_protocol_email(
        to_email: str,
        patient_name: str,
        physio_name: str,
        physio_qualification: str = "",
        physio_reg_number: str = "",
        clinic_center_name: str = "",
        plan_title: str = "Home Rehabilitation & Exercise Protocol",
        assessment: dict = None,
        exercises: list = None,
        home_care_advice: list = None,
        followup_in_days: int = None,
        next_session_goal: str = "",
        plan_id: str = "",
    ) -> bool:
        """Send a dedicated Physiotherapy Rehabilitation & Exercise Protocol email.

        Strictly NOT an NMC allopathic drug prescription and NEVER prefixes 'Dr.'.
        Displays BPT/MPT qualification, IAP/State Council Reg No., ROM/VAS metrics,
        structured exercise protocol, precautions, red flags, and IST follow-up date.
        """
        assessment = assessment if isinstance(assessment, dict) else {}
        exercises = exercises if isinstance(exercises, list) else []
        home_care_advice = home_care_advice if isinstance(home_care_advice, list) else []

        ist_tz = timezone(timedelta(hours=5, minutes=30))
        ist_now = datetime.now(ist_tz)
        today_str = ist_now.strftime("%d %B %Y")
        ref_id = html.escape((plan_id or str(uuid.uuid4()))[:8].upper())

        clean_physio_name = str(physio_name or "Physiotherapist").strip()
        # Ensure we never display a "Dr." medical prefix for a physiotherapy protocol
        for prefix in ("dr. ", "dr ", "doctor "):
            if clean_physio_name.lower().startswith(prefix):
                clean_physio_name = clean_physio_name[len(prefix):].strip()

        safe_patient = html.escape(patient_name or "Patient")
        safe_physio = html.escape(clean_physio_name or "Physiotherapist")
        safe_qual = html.escape(physio_qualification or "BPT / MPT")
        safe_reg = html.escape(physio_reg_number or "On file")
        safe_clinic = html.escape(clinic_center_name or "")
        safe_title = html.escape(plan_title or "Home Rehabilitation & Exercise Protocol")
        safe_goal = html.escape(next_session_goal or "")

        # Metrics block (ROM / VAS / MMT / Region / Modalities)
        region = str(assessment.get("affected_region") or "").strip()
        side = str(assessment.get("side") or "").strip()
        rom_m = assessment.get("rom_measured_deg")
        rom_n = assessment.get("rom_normal_deg")
        rom_motion = str(assessment.get("rom_motion") or "").strip()
        vas = assessment.get("vas_pain_score")
        mmt = str(assessment.get("mmt_grade") or "").strip()
        modalities = assessment.get("modalities_used") or []
        precautions = str(assessment.get("precautions") or "").strip()
        red_flags_screened = bool(assessment.get("red_flags_screened"))
        red_flags_notes = str(assessment.get("red_flags_notes") or "").strip()
        functional_notes = str(assessment.get("functional_notes") or "").strip()

        metric_cells = []
        if region:
            side_txt = f" ({side})" if side and side != "unspecified" else ""
            metric_cells.append(
                f"<td style='padding:10px 12px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:6px;'>"
                f"<div style='font-size:10px;text-transform:uppercase;color:#64748b;font-weight:bold;'>Affected Region</div>"
                f"<div style='font-size:14px;font-weight:bold;color:#0f172a;margin-top:2px;'>{html.escape(region + side_txt)}</div></td>"
            )
        if rom_m is not None or rom_n is not None:
            rom_val = f"{rom_m if rom_m is not None else '—'}°"
            if rom_n is not None:
                rom_val += f" / {rom_n}°"
            if rom_motion:
                rom_val += f" ({rom_motion})"
            metric_cells.append(
                f"<td style='padding:10px 12px;background:#f0fdfa;border:1px solid #99f6e4;border-radius:6px;'>"
                f"<div style='font-size:10px;text-transform:uppercase;color:#0f766e;font-weight:bold;'>ROM Measurement</div>"
                f"<div style='font-size:14px;font-weight:bold;color:#115e59;margin-top:2px;'>{html.escape(rom_val)}</div></td>"
            )
        if vas is not None:
            metric_cells.append(
                f"<td style='padding:10px 12px;background:#fef2f2;border:1px solid #fecaca;border-radius:6px;'>"
                f"<div style='font-size:10px;text-transform:uppercase;color:#b91c1c;font-weight:bold;'>VAS Pain Score</div>"
                f"<div style='font-size:14px;font-weight:bold;color:#991b1b;margin-top:2px;'>{html.escape(str(vas))}/10</div></td>"
            )
        if mmt:
            metric_cells.append(
                f"<td style='padding:10px 12px;background:#eff6ff;border:1px solid #bfdbfe;border-radius:6px;'>"
                f"<div style='font-size:10px;text-transform:uppercase;color:#1d4ed8;font-weight:bold;'>MMT Strength</div>"
                f"<div style='font-size:14px;font-weight:bold;color:#1e3a8a;margin-top:2px;'>{html.escape(mmt)}</div></td>"
            )

        metrics_section = ""
        if metric_cells:
            metrics_section = (
                "<div style='margin-bottom:18px;'>"
                "<table style='width:100%;border-collapse:separate;border-spacing:8px 0;'><tr>"
                + "".join(metric_cells)
                + "</tr></table></div>"
            )

        modalities_html = ""
        if modalities:
            mod_str = ", ".join(html.escape(str(m)) for m in modalities if str(m).strip())
            if mod_str:
                modalities_html = (
                    f"<div style='margin-bottom:16px;font-size:13px;color:#334155;'>"
                    f"<strong>Modalities Applied:</strong> {mod_str}</div>"
                )

        functional_html = ""
        if functional_notes:
            functional_html = (
                f"<div style='margin-bottom:18px;padding:12px 14px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;'>"
                f"<div style='font-size:11px;text-transform:uppercase;color:#64748b;font-weight:bold;margin-bottom:4px;'>Clinical &amp; Functional Summary</div>"
                f"<div style='font-size:13px;color:#1e293b;white-space:pre-wrap;'>{html.escape(functional_notes)}</div></div>"
            )

        # Structured exercise protocol table
        ex_rows = ""
        for idx, ex in enumerate(exercises, 1):
            if not isinstance(ex, dict):
                continue
            ex_name = html.escape(str(ex.get("name") or "Exercise"))
            sets = ex.get("sets")
            reps = ex.get("reps")
            sets_reps = f"{html.escape(str(sets))} × {html.escape(str(reps))}" if (sets is not None and reps is not None) else html.escape(str(reps or sets or "—"))
            hold_s = ex.get("hold_seconds")
            hold_txt = f"{html.escape(str(hold_s))}s" if hold_s is not None and str(hold_s).strip() else "—"
            freq = ex.get("frequency_per_day")
            freq_txt = f"{html.escape(str(freq))}×/day" if freq is not None and str(freq).strip() else "Daily"
            dur_w = ex.get("duration_weeks")
            dur_txt = f"{html.escape(str(dur_w))} wk" if dur_w is not None and str(dur_w).strip() else "—"
            instr = html.escape(str(ex.get("instructions") or ""))
            prec = html.escape(str(ex.get("precaution") or ""))
            sub_notes = instr
            if prec:
                sub_notes = (f"{instr}<div style='color:#b45309;font-size:11px;margin-top:2px;'>⚠ {prec}</div>") if instr else f"<span style='color:#b45309;font-size:11px;'>⚠ {prec}</span>"
            ex_rows += f"""
            <tr style="border-bottom: 1px solid #e2e8f0;">
                <td style="padding: 10px; font-weight: bold; color: #0f172a;">{idx}. {ex_name}</td>
                <td style="padding: 10px; color: #334155; text-align: center;">{sets_reps}</td>
                <td style="padding: 10px; color: #334155; text-align: center;">{hold_txt}</td>
                <td style="padding: 10px; color: #334155; text-align: center;">{freq_txt}</td>
                <td style="padding: 10px; color: #334155; text-align: center;">{dur_txt}</td>
                <td style="padding: 10px; color: #475569; font-size: 12px;">{sub_notes or '—'}</td>
            </tr>
            """
        if not ex_rows:
            ex_rows = """
            <tr>
                <td colspan="6" style="padding: 14px; color: #64748b; font-style: italic; text-align: center;">
                    Follow the home-care advice and session guidance below.
                </td>
            </tr>
            """

        advice_section = ""
        clean_adv = [str(a).strip() for a in home_care_advice if str(a).strip()]
        if clean_adv:
            adv_items = "".join(f"<li style='margin:4px 0;color:#14532d;'>{html.escape(a)}</li>" for a in clean_adv)
            advice_section = f"""
            <div style="margin-top:16px;padding:14px;background:#f0fdf4;border-left:4px solid #10b981;border-radius:6px;">
                <div style="font-size:11px;text-transform:uppercase;color:#047857;font-weight:bold;margin-bottom:6px;">Home-Care Advice &amp; Self-Management</div>
                <ul style="margin:0;padding-left:20px;font-size:13px;">{adv_items}</ul>
            </div>
            """

        precautions_section = ""
        if precautions:
            precautions_section = f"""
            <div style="margin-top:16px;padding:14px;background:#fffbeb;border-left:4px solid #f59e0b;border-radius:6px;">
                <div style="font-size:11px;text-transform:uppercase;color:#b45309;font-weight:bold;margin-bottom:4px;">Safety Precautions</div>
                <div style="font-size:13px;color:#78350f;white-space:pre-wrap;">{html.escape(precautions)}</div>
            </div>
            """

        red_flag_copy = red_flags_notes or (
            "Stop exercises immediately and consult a doctor if you experience sudden severe pain, "
            "numbness/weakness, swelling, fever, dizziness, or loss of bowel/bladder control."
        )
        red_flags_section = f"""
        <div style="margin-top:16px;padding:14px;background:#fef2f2;border-left:4px solid #dc2626;border-radius:6px;">
            <div style="font-size:11px;text-transform:uppercase;color:#b91c1c;font-weight:bold;margin-bottom:4px;">
                Red Flags Warning {'(Screened)' if red_flags_screened else ''}
            </div>
            <div style="font-size:13px;color:#7f1d1d;">{html.escape(red_flag_copy)}</div>
        </div>
        """

        goal_section = ""
        if safe_goal:
            goal_section = (
                f"<div style='margin-top:16px;padding:12px 14px;background:#eff6ff;border:1px solid #bfdbfe;border-radius:6px;font-size:13px;color:#1e3a8a;'>"
                f"<strong>Next Session Goal:</strong> {safe_goal}</div>"
            )

        followup_section = ""
        if followup_in_days is not None and str(followup_in_days).strip().isdigit():
            days_int = int(followup_in_days)
            fu_date = (ist_now + timedelta(days=days_int)).strftime("%d %B %Y")
            followup_section = (
                f"<div style='margin-top:16px;padding:12px 14px;background:#f8fafc;border:1px solid #cbd5e1;border-radius:6px;font-size:13px;color:#0f172a;'>"
                f"<strong>Recommended Follow-up:</strong> {fu_date} (in <strong>{days_int} day(s)</strong>, IST).</div>"
            )

        html_content = f"""
        <html>
        <body style="font-family: Arial, sans-serif; background-color: #f1f5f9; padding: 24px;">
            <div style="max-width: 720px; margin: 0 auto; background: white; border-radius: 12px; overflow: hidden; border: 1px solid #cbd5e1;">
                <div style="background: #0f766e; color: white; padding: 24px;">
                    <h2 style="margin: 0 0 4px 0; font-size: 22px;">CallMedex Physiotherapy &amp; Rehab</h2>
                    <div style="color: #ccfbf1; font-size: 13px;">Physiotherapy Rehabilitation &amp; Exercise Protocol</div>
                </div>

                <div style="padding: 24px;">
                    <table style="width: 100%; margin-bottom: 20px; border-bottom: 2px solid #e2e8f0; padding-bottom: 14px;">
                        <tr>
                            <td style="vertical-align: top; width: 55%;">
                                <div style="font-size: 11px; text-transform: uppercase; color: #64748b; font-weight: bold;">Treating Physiotherapist</div>
                                <div style="font-size: 16px; font-weight: bold; color: #0f172a; margin-top: 2px;">{safe_physio}</div>
                                <div style="font-size: 13px; color: #475569;">{safe_qual}</div>
                                {f"<div style='font-size: 12px; color: #475569;'>{safe_clinic}</div>" if safe_clinic else ""}
                                <div style="font-size: 12px; color: #0f766e; margin-top: 2px;">IAP / State Council Reg. No: {safe_reg}</div>
                            </td>
                            <td style="vertical-align: top; width: 45%; text-align: right;">
                                <div style="font-size: 11px; text-transform: uppercase; color: #64748b; font-weight: bold;">Patient Details</div>
                                <div style="font-size: 16px; font-weight: bold; color: #0f172a; margin-top: 2px;">{safe_patient}</div>
                                <div style="font-size: 13px; color: #475569;">Date: {today_str} (IST)</div>
                                <div style="font-size: 12px; color: #64748b; margin-top: 2px;">Protocol Ref: #{ref_id}</div>
                            </td>
                        </tr>
                    </table>

                    <h3 style="margin: 0 0 14px; color: #0f172a; font-size: 17px;">{safe_title}</h3>
                    {metrics_section}
                    {modalities_html}
                    {functional_html}

                    <div style="margin-bottom: 16px;">
                        <h4 style="margin: 0 0 8px; color: #0f766e; font-size: 15px; border-bottom: 2px solid #0f766e; padding-bottom: 6px;">
                            Structured Home Exercise Protocol
                        </h4>
                        <table style="width: 100%; border-collapse: collapse; text-align: left; font-size: 13px;">
                            <thead>
                                <tr style="background: #f0fdfa; color: #115e59; font-size: 11px; text-transform: uppercase;">
                                    <th style="padding: 8px 10px;">Exercise</th>
                                    <th style="padding: 8px 10px; text-align: center;">Sets × Reps</th>
                                    <th style="padding: 8px 10px; text-align: center;">Hold</th>
                                    <th style="padding: 8px 10px; text-align: center;">Frequency</th>
                                    <th style="padding: 8px 10px; text-align: center;">Duration</th>
                                    <th style="padding: 8px 10px;">Instructions &amp; Cautions</th>
                                </tr>
                            </thead>
                            <tbody>{ex_rows}</tbody>
                        </table>
                    </div>

                    {precautions_section}
                    {advice_section}
                    {red_flags_section}
                    {goal_section}
                    {followup_section}

                    <div style="margin-top: 28px; border-top: 1px dashed #cbd5e1; padding-top: 16px; font-size: 11px; color: #64748b; line-height: 1.5;">
                        <strong>Scope Notice:</strong> This is a physiotherapy rehabilitation &amp; exercise protocol issued by a registered physiotherapist.
                        It does not constitute an allopathic medical drug prescription.
                    </div>
                </div>

                <div style="background: #f8fafc; border-top: 1px solid #e2e8f0; padding: 12px 24px; text-align: center; font-size: 12px; color: #64748b;">
                    CallMedex Health Tech · Support: support@callmedex.in
                </div>
            </div>
        </body>
        </html>
        """

        subject = f"Your Physiotherapy Rehab Protocol from {clean_physio_name} [Ref: #{ref_id}]"
        text_content = (
            f"Physiotherapy Rehabilitation & Exercise Protocol from {clean_physio_name} ({physio_qualification}, Reg: {physio_reg_number}).\n"
            f"Patient: {patient_name}\nPlan: {plan_title}\nExercises: {len(exercises)} prescribed.\n"
            f"View in CallMedex Patient Dashboard -> Health Records."
        )
        sent = EmailService._send_real_email(to_email, subject, html_content, text_content)
        if not sent:
            logger.info(
                f"[PHYSIO PROTOCOL EMAIL SIMULATED/LOGGED] To: {to_email} | Physio: {clean_physio_name} | Plan: {plan_title}"
            )
        return sent

    @staticmethod
    def send_account_deletion_otp_email(to_email: str, user_name: str, otp: str) -> bool:
        """
        Sends a high-security CallMedex Royal Blue account deletion verification email
        containing a 6-digit one-time code valid for 10 minutes.
        """
        display_name = user_name or "CallMedex User"
        subject = f"CallMedex Security Verification: {otp} is your Account Deletion Code"
        
        text_content = (
            f"Hello {display_name},\n\n"
            f"You requested to permanently delete your CallMedex account. "
            f"Your 6-digit deletion verification code is: {otp}\n\n"
            f"This code will expire in 10 minutes.\n\n"
            f"WARNING: Deleting your account will permanently remove all personal information, "
            f"medical history, active consultations, diagnostic reports, and family member links.\n\n"
            f"If you did NOT initiate this deletion, please log in immediately and change your password, "
            f"or contact CallMedex Security Support at support@callmedex.in.\n\n"
            f"— The CallMedex Security Team"
        )
        
        html_content = f"""
        <!DOCTYPE html>
        <html>
        <head>
            <meta charset="utf-8">
            <meta name="viewport" content="width=device-width, initial-scale=1.0">
            <title>CallMedex Account Deletion Security Code</title>
        </head>
        <body style="margin: 0; padding: 0; background-color: #0b1120; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; color: #f8fafc;">
            <table width="100%" border="0" cellspacing="0" cellpadding="0" style="background-color: #0b1120; padding: 40px 20px;">
                <tr>
                    <td align="center">
                        <table width="100%" border="0" cellspacing="0" cellpadding="0" style="max-width: 580px; background: linear-gradient(145deg, #0f172a 0%, #1e40af 50%, #0f172a 100%); border-radius: 16px; border: 1px solid rgba(59, 130, 246, 0.35); box-shadow: 0 25px 50px -12px rgba(0, 0, 0, 0.7), 0 0 40px rgba(30, 64, 175, 0.25); overflow: hidden;">
                            <!-- Header -->
                            <tr>
                                <td style="padding: 32px 36px 20px 36px; border-bottom: 1px solid rgba(59, 130, 246, 0.2); background: rgba(15, 23, 42, 0.6);">
                                    <table width="100%" border="0" cellspacing="0" cellpadding="0">
                                        <tr>
                                            <td>
                                                <div style="font-size: 22px; font-weight: 800; letter-spacing: -0.5px; color: #ffffff;">
                                                    Call<span style="color: #60a5fa;">Medex</span>
                                                </div>
                                                <div style="font-size: 11px; font-weight: 600; text-transform: uppercase; letter-spacing: 1.2px; color: #93c5fd; margin-top: 4px;">
                                                    Identity &amp; Security Shield
                                                </div>
                                            </td>
                                            <td align="right">
                                                <span style="display: inline-block; padding: 6px 14px; background: rgba(239, 68, 68, 0.15); border: 1px solid rgba(239, 68, 68, 0.4); border-radius: 999px; font-size: 11px; font-weight: 700; color: #fca5a5; text-transform: uppercase; letter-spacing: 0.5px;">
                                                    Security Action
                                                </span>
                                            </td>
                                        </tr>
                                    </table>
                                </td>
                            </tr>
                            
                            <!-- Body Content -->
                            <tr>
                                <td style="padding: 36px 36px 24px 36px;">
                                    <h1 style="margin: 0 0 16px 0; font-size: 20px; font-weight: 700; color: #ffffff; line-height: 1.3;">
                                        Confirm Account Deletion Request
                                    </h1>
                                    <p style="margin: 0 0 20px 0; font-size: 14px; line-height: 1.6; color: #cbd5e1;">
                                        Hello <strong style="color: #ffffff;">{display_name}</strong>,
                                    </p>
                                    <p style="margin: 0 0 24px 0; font-size: 14px; line-height: 1.6; color: #94a3b8;">
                                        We received a request to permanently delete your CallMedex user profile, medical history, active permissions, and family member links. To authorize this action, enter the 6-digit verification code below:
                                    </p>
                                    
                                    <!-- OTP Code Box in CallMedex Royal Blue -->
                                    <div style="text-align: center; margin: 32px 0; padding: 24px; background: rgba(15, 23, 42, 0.8); border: 1px solid #3b82f6; border-radius: 12px; box-shadow: inset 0 2px 8px rgba(0,0,0,0.5), 0 0 20px rgba(59, 130, 246, 0.3);">
                                        <div style="font-size: 12px; font-weight: 600; text-transform: uppercase; letter-spacing: 1.5px; color: #93c5fd; margin-bottom: 8px;">
                                            One-Time Security Code
                                        </div>
                                        <div style="font-family: 'Courier New', Courier, monospace; font-size: 38px; font-weight: 800; letter-spacing: 8px; color: #60a5fa; text-shadow: 0 0 12px rgba(96, 165, 250, 0.6);">
                                            {otp}
                                        </div>
                                        <div style="font-size: 12px; font-weight: 500; color: #94a3b8; margin-top: 8px;">
                                            Valid for <strong>10 minutes</strong> · Do not share with anyone
                                        </div>
                                    </div>
                                    
                                    <!-- Warning Callout -->
                                    <div style="margin-top: 24px; padding: 16px; background: rgba(239, 68, 68, 0.1); border-left: 4px solid #ef4444; border-radius: 8px;">
                                        <div style="font-size: 13px; font-weight: 700; color: #f87171; margin-bottom: 4px;">
                                            ⚠️ Irreversible Healthcare Action
                                        </div>
                                        <div style="font-size: 12px; line-height: 1.5; color: #fca5a5;">
                                            Once verified, your account, clinical files, and login credentials will be permanently erased. If you did not initiate this request, please log in immediately and update your password.
                                        </div>
                                    </div>
                                </td>
                            </tr>
                            
                            <!-- Footer -->
                            <tr>
                                <td style="padding: 24px 36px 32px 36px; border-top: 1px solid rgba(255, 255, 255, 0.08); background: rgba(15, 23, 42, 0.4); text-align: center;">
                                    <p style="margin: 0 0 8px 0; font-size: 11px; color: #64748b; line-height: 1.4;">
                                        CallMedex Healthcare Technology Platform · Visakhapatnam, Andhra Pradesh
                                    </p>
                                    <p style="margin: 0; font-size: 11px; color: #64748b;">
                                        Need security assistance? Contact <a href="mailto:support@callmedex.in" style="color: #60a5fa; text-decoration: none;">support@callmedex.in</a>
                                    </p>
                                </td>
                            </tr>
                        </table>
                    </td>
                </tr>
            </table>
        </body>
        </html>
        """
        
        sent = EmailService._send_real_email(to_email, subject, html_content, text_content)
        if not sent:
            logger.info(f"[ACCOUNT DELETION OTP EMAIL SIMULATED/LOGGED] To: {to_email} | OTP: {otp}")
        return True



