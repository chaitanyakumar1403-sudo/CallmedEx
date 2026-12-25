"""
Cashfree and PhonePe checkout, alongside the existing Razorpay flow.

Both gateways follow the same shape:
  1. create_order  -> a `payments` row (status=created) keyed by our own
     merchant order id in `receipt_number`, `payment_method` = gateway name.
  2. reconcile     -> asks the gateway itself for the order status (never the
     browser or the webhook body), checks the amount against our stored row,
     and captures exactly once (optimistic lock on status='created').
  3. webhooks      -> authenticate the sender, then call reconcile.

Each gateway is off until the Platform Admin turns it on in payment controls
AND its server keys are configured.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

import httpx

from app.config import settings
from app.database import supabase
from app.services.payment import PaymentService, _platform_fee_rate

logger = logging.getLogger(__name__)

GATEWAYS = ("cashfree", "phonepe")
_TIMEOUT = httpx.Timeout(20.0, connect=10.0)


class GatewayError(Exception):
    """A gateway call failed; the message is safe to show to the patient."""


# ─── Configuration ──────────────────────────────────────────────────────────

def _is_prod(env: str) -> bool:
    return (env or "").lower() == "production"


def cashfree_configured() -> bool:
    return bool(settings.CASHFREE_APP_ID and settings.CASHFREE_SECRET_KEY)


def phonepe_configured() -> bool:
    return bool(settings.PHONEPE_CLIENT_ID and settings.PHONEPE_CLIENT_SECRET)


def is_configured(gateway: str) -> bool:
    return {"cashfree": cashfree_configured, "phonepe": phonepe_configured}[gateway]()


def _cashfree_base() -> str:
    return "https://api.cashfree.com/pg" if _is_prod(settings.CASHFREE_ENV) else "https://sandbox.cashfree.com/pg"


def _cashfree_headers() -> Dict[str, str]:
    return {
        "x-client-id": settings.CASHFREE_APP_ID,
        "x-client-secret": settings.CASHFREE_SECRET_KEY,
        "x-api-version": "2023-08-01",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def _phonepe_urls() -> Dict[str, str]:
    if _is_prod(settings.PHONEPE_ENV):
        return {
            "auth": "https://api.phonepe.com/apis/identity-manager",
            "pg": "https://api.phonepe.com/apis/pg",
        }
    sandbox = "https://api-preprod.phonepe.com/apis/pg-sandbox"
    return {"auth": sandbox, "pg": sandbox}


_phonepe_token: Dict[str, Any] = {"token": None, "expires_at": 0}
_phonepe_lock = threading.Lock()


def _phonepe_auth_header() -> Dict[str, str]:
    """O-Bearer token, cached until a minute before PhonePe expires it."""
    with _phonepe_lock:
        if _phonepe_token["token"] and _phonepe_token["expires_at"] - 60 > time.time():
            return {"Authorization": f"O-Bearer {_phonepe_token['token']}"}
        try:
            r = httpx.post(
                f"{_phonepe_urls()['auth']}/v1/oauth/token",
                data={
                    "client_id": settings.PHONEPE_CLIENT_ID,
                    "client_version": settings.PHONEPE_CLIENT_VERSION,
                    "client_secret": settings.PHONEPE_CLIENT_SECRET,
                    "grant_type": "client_credentials",
                },
                timeout=_TIMEOUT,
            )
            r.raise_for_status()
            d = r.json()
        except Exception as e:
            logger.error(f"PhonePe auth failed: {e}")
            raise GatewayError("PhonePe is unavailable right now. Please try another payment option.")
        _phonepe_token["token"] = d.get("access_token")
        _phonepe_token["expires_at"] = float(d.get("expires_at") or (time.time() + 600))
        return {"Authorization": f"O-Bearer {_phonepe_token['token']}"}


# ─── Orders ─────────────────────────────────────────────────────────────────

def _patient_contact(patient_id: str) -> Dict[str, str]:
    if not supabase:
        return {}
    try:
        rows = (
            supabase.table("users").select("full_name, phone, email")
            .eq("id", patient_id).limit(1).execute()
        ).data or []
        return rows[0] if rows else {}
    except Exception:
        return {}


def _ten_digit_phone(raw: Optional[str]) -> Optional[str]:
    digits = "".join(ch for ch in str(raw or "") if ch.isdigit())
    return digits[-10:] if len(digits) >= 10 else None


def create_order(
    gateway: str,
    amount: float,
    booking_id: str,
    patient_id: str,
    provider_id: Optional[str],
    description: str,
) -> Dict[str, Any]:
    """Open a gateway order and record it. Returns what the browser needs."""
    if gateway not in GATEWAYS:
        raise GatewayError("Unsupported payment gateway.")
    if not is_configured(gateway):
        raise GatewayError(f"{gateway.title()} is not configured on the server.")

    merchant_order_id = f"cmx_{uuid.uuid4().hex[:24]}"
    return_url = f"{settings.FRONTEND_URL.rstrip('/')}/payment/return?gateway={gateway}&order_id={merchant_order_id}"
    notify_base = settings.CALLMEDEX_PUBLIC_BASE_URL.rstrip("/")
    contact = _patient_contact(patient_id)

    if gateway == "cashfree":
        phone = _ten_digit_phone(contact.get("phone"))
        if not phone:
            raise GatewayError("Add a valid 10-digit mobile number to your profile to pay online.")
        customer = {"customer_id": str(patient_id).replace("-", "")[:50], "customer_phone": phone}
        if contact.get("full_name"):
            customer["customer_name"] = str(contact["full_name"])[:100]
        if contact.get("email"):
            customer["customer_email"] = contact["email"]
        try:
            r = httpx.post(
                f"{_cashfree_base()}/orders",
                headers=_cashfree_headers(),
                json={
                    "order_id": merchant_order_id,
                    "order_amount": round(amount, 2),
                    "order_currency": "INR",
                    "customer_details": customer,
                    "order_meta": {
                        "return_url": return_url,
                        "notify_url": f"{notify_base}/api/payments/webhook/cashfree",
                    },
                    "order_note": (description or "CallMedex booking")[:200],
                    "order_tags": {"booking_id": booking_id},
                },
                timeout=_TIMEOUT,
            )
            if r.status_code >= 400:
                logger.error(f"Cashfree create order {r.status_code}: {r.text[:300]}")
                raise GatewayError("Cashfree could not start this payment. Please try again.")
            d = r.json()
        except httpx.HTTPError as e:
            logger.error(f"Cashfree create order failed: {e}")
            raise GatewayError("Cashfree is unavailable right now. Please try another payment option.")
        client_payload = {
            "payment_session_id": d.get("payment_session_id"),
            "mode": "production" if _is_prod(settings.CASHFREE_ENV) else "sandbox",
        }
    else:
        try:
            r = httpx.post(
                f"{_phonepe_urls()['pg']}/checkout/v2/pay",
                headers={**_phonepe_auth_header(), "Content-Type": "application/json"},
                json={
                    "merchantOrderId": merchant_order_id,
                    "amount": int(round(amount * 100)),
                    "expireAfter": 1200,
                    "metaInfo": {"udf1": booking_id},
                    "paymentFlow": {
                        "type": "PG_CHECKOUT",
                        "message": (description or "CallMedex booking")[:100],
                        "merchantUrls": {"redirectUrl": return_url},
                    },
                },
                timeout=_TIMEOUT,
            )
            if r.status_code >= 400:
                logger.error(f"PhonePe create order {r.status_code}: {r.text[:300]}")
                raise GatewayError("PhonePe could not start this payment. Please try again.")
            d = r.json()
        except httpx.HTTPError as e:
            logger.error(f"PhonePe create order failed: {e}")
            raise GatewayError("PhonePe is unavailable right now. Please try another payment option.")
        client_payload = {"redirect_url": d.get("redirectUrl")}

    if not any(client_payload.values()):
        raise GatewayError("The payment gateway returned an incomplete response.")

    platform_fee = round(amount * _platform_fee_rate(), 2)
    now = datetime.now(timezone.utc).isoformat()
    payment_id = str(uuid.uuid4())
    if supabase:
        # Without this row the payment could never be reconciled, so a failed
        # insert must stop checkout rather than take the patient's money.
        try:
            supabase.table("payments").insert({
                "id": payment_id,
                "booking_id": booking_id,
                "patient_id": patient_id,
                "provider_id": provider_id,
                "amount": amount,
                "platform_fee": platform_fee,
                "provider_payout": round(amount - platform_fee, 2),
                "currency": "INR",
                "status": "created",
                "payment_method": gateway,
                "description": description,
                "receipt_number": merchant_order_id,
                "created_at": now,
                "updated_at": now,
            }).execute()
        except Exception as e:
            logger.error(f"Could not record {gateway} order {merchant_order_id}: {e}")
            raise GatewayError("Could not start the payment. Please try again.")

    return {
        "gateway": gateway,
        "order_id": merchant_order_id,
        "payment_id": payment_id,
        "amount": amount,
        "currency": "INR",
        **client_payload,
    }


# ─── Status & capture ───────────────────────────────────────────────────────

def _fetch_status(gateway: str, order_id: str) -> Dict[str, Any]:
    """Normalised {paid, failed, amount (rupees), gateway_payment_id}."""
    try:
        if gateway == "cashfree":
            r = httpx.get(f"{_cashfree_base()}/orders/{order_id}", headers=_cashfree_headers(), timeout=_TIMEOUT)
            r.raise_for_status()
            d = r.json()
            status = str(d.get("order_status") or "").upper()
            txn_id = None
            if status == "PAID":
                try:
                    p = httpx.get(
                        f"{_cashfree_base()}/orders/{order_id}/payments",
                        headers=_cashfree_headers(), timeout=_TIMEOUT,
                    ).json()
                    ok = [x for x in (p or []) if str(x.get("payment_status")).upper() == "SUCCESS"]
                    txn_id = str(ok[0].get("cf_payment_id")) if ok else None
                except Exception:
                    pass
            return {
                "paid": status == "PAID",
                "failed": status in ("EXPIRED", "TERMINATED"),
                "amount": float(d.get("order_amount") or 0),
                "gateway_payment_id": txn_id,
            }

        r = httpx.get(
            f"{_phonepe_urls()['pg']}/checkout/v2/order/{order_id}/status",
            headers=_phonepe_auth_header(), timeout=_TIMEOUT,
        )
        r.raise_for_status()
        d = r.json()
        state = str(d.get("state") or "").upper()
        details = d.get("paymentDetails") or []
        txn_id = next(
            (x.get("transactionId") for x in details if str(x.get("state")).upper() == "COMPLETED"),
            None,
        )
        return {
            "paid": state == "COMPLETED",
            "failed": state == "FAILED",
            "amount": float(d.get("amount") or 0) / 100.0,
            "gateway_payment_id": txn_id or d.get("orderId"),
        }
    except GatewayError:
        raise
    except Exception as e:
        logger.error(f"{gateway} status check for {order_id} failed: {e}")
        raise GatewayError("Could not confirm the payment status. It will update automatically shortly.")


def reconcile(order_id: str, patient_id: Optional[str] = None) -> Dict[str, Any]:
    """Settle our record of `order_id` with what the gateway reports.

    patient_id, when given, restricts this to the patient's own payment (the
    browser path); webhooks pass None.
    """
    if not supabase:
        return {"verified": False, "status": "unknown", "error": "Payments are unavailable."}

    rows = (
        supabase.table("payments")
        .select("id, status, booking_id, amount, patient_id, payment_method, provider_id")
        .eq("receipt_number", order_id).limit(1).execute()
    ).data or []
    if not rows:
        return {"verified": False, "status": "not_found", "error": "Payment not found."}
    row = rows[0]
    if patient_id and str(row.get("patient_id")) != str(patient_id):
        return {"verified": False, "status": "not_found", "error": "Payment not found."}

    gateway = row.get("payment_method")
    if gateway not in GATEWAYS:
        return {"verified": False, "status": "not_found", "error": "Payment not found."}

    base = {"payment_id": row["id"], "booking_id": row.get("booking_id"), "amount": row.get("amount")}
    if row.get("status") in ("captured", "settled"):
        return {**base, "verified": True, "status": "captured", "duplicate": True}
    if row.get("status") != "created":
        return {**base, "verified": False, "status": row.get("status")}

    st = _fetch_status(gateway, order_id)
    now = datetime.now(timezone.utc).isoformat()

    if st["failed"]:
        supabase.table("payments").update({"status": "failed", "updated_at": now}) \
            .eq("id", row["id"]).eq("status", "created").execute()
        return {**base, "verified": False, "status": "failed", "error": "Payment failed or expired."}
    if not st["paid"]:
        return {**base, "verified": False, "status": "pending"}

    if not PaymentService.amounts_match(row.get("amount"), st["amount"]):
        logger.warning(f"{gateway} amount mismatch on {order_id}: stored={row.get('amount')} paid={st['amount']}")
        return {**base, "verified": False, "status": "amount_mismatch", "error": "Amount could not be confirmed."}

    update = {"status": "captured", "captured_at": now, "updated_at": now}
    if st.get("gateway_payment_id"):
        update["gateway_payment_id"] = st["gateway_payment_id"]
    try:
        res = supabase.table("payments").update(update).eq("id", row["id"]).eq("status", "created").execute()
    except Exception:
        # gateway_payment_id column missing (migration not applied yet): still capture.
        update.pop("gateway_payment_id", None)
        res = supabase.table("payments").update(update).eq("id", row["id"]).eq("status", "created").execute()

    if not res.data:  # someone else (webhook vs browser) captured it first
        return {**base, "verified": True, "status": "captured", "duplicate": True}

    PaymentService.finalize_capture(res.data[0])
    return {**base, "verified": True, "status": "captured"}


# ─── Webhook authentication ─────────────────────────────────────────────────

def cashfree_webhook_valid(raw_body: bytes, timestamp: Optional[str], signature: Optional[str]) -> bool:
    if not (settings.CASHFREE_SECRET_KEY and timestamp and signature):
        return False
    digest = hmac.new(
        settings.CASHFREE_SECRET_KEY.encode(),
        timestamp.encode() + raw_body,
        hashlib.sha256,
    ).digest()
    return hmac.compare_digest(base64.b64encode(digest).decode(), signature)


def phonepe_webhook_valid(authorization: Optional[str]) -> bool:
    user, pwd = settings.PHONEPE_WEBHOOK_USERNAME, settings.PHONEPE_WEBHOOK_PASSWORD
    if not (user and pwd and authorization):
        return False
    expected = hashlib.sha256(f"{user}:{pwd}".encode()).hexdigest()
    received = authorization.split(" ", 1)[-1].strip().lower()
    return hmac.compare_digest(expected, received)


# ─── Refunds ────────────────────────────────────────────────────────────────

def initiate_refund(
    gateway: str,
    order_id: str,
    refund_id: str,
    amount: float,
    reason: str = "",
) -> Dict[str, Any]:
    """Initiate a refund through Cashfree or PhonePe.

    Fails honestly (raises GatewayError) when gateway credentials are missing
    or the upstream gateway rejects the refund — never fakes success.
    """
    if gateway not in GATEWAYS:
        raise GatewayError(f"Unsupported refund gateway: {gateway}.")
    if not is_configured(gateway):
        raise GatewayError(f"{gateway.title()} is not configured on the server for refunds.")
    if not order_id:
        raise GatewayError(f"Missing original {gateway.title()} order ID for refund.")
    refund_amount = round(float(amount or 0), 2)
    if refund_amount <= 0:
        raise GatewayError("Refund amount must be greater than ₹0.")

    if gateway == "cashfree":
        try:
            r = httpx.post(
                f"{_cashfree_base()}/orders/{order_id}/refunds",
                headers=_cashfree_headers(),
                json={
                    "refund_amount": refund_amount,
                    "refund_id": refund_id,
                    "refund_note": (reason or "CallMedex booking cancellation")[:100],
                },
                timeout=_TIMEOUT,
            )
            if r.status_code >= 400:
                logger.error(f"Cashfree refund {r.status_code} for {order_id}: {r.text[:300]}")
                raise GatewayError(f"Cashfree rejected refund ({r.status_code}).")
            d = r.json()
            cf_status = str(d.get("refund_status") or "PENDING").upper()
            mapped = "completed" if cf_status == "SUCCESS" else ("failed" if cf_status in ("CANCELLED", "FAILED") else "processing")
            return {
                "gateway": "cashfree",
                "gateway_refund_id": str(d.get("cf_refund_id") or d.get("refund_id") or refund_id),
                "status": mapped,
                "raw_status": cf_status,
            }
        except GatewayError:
            raise
        except httpx.HTTPError as e:
            logger.error(f"Cashfree refund failed for {order_id}: {e}")
            raise GatewayError("Cashfree refund request failed due to a network error.")

    # PhonePe v2 refund
    try:
        r = httpx.post(
            f"{_phonepe_urls()['pg']}/payments/v2/refund",
            headers={**_phonepe_auth_header(), "Content-Type": "application/json"},
            json={
                "merchantRefundId": refund_id,
                "originalMerchantOrderId": order_id,
                "amount": int(round(refund_amount * 100)),
            },
            timeout=_TIMEOUT,
        )
        if r.status_code >= 400:
            logger.error(f"PhonePe refund {r.status_code} for {order_id}: {r.text[:300]}")
            raise GatewayError(f"PhonePe rejected refund ({r.status_code}).")
        d = r.json()
        pp_state = str(d.get("state") or "PENDING").upper()
        mapped = "completed" if pp_state == "COMPLETED" else ("failed" if pp_state == "FAILED" else "processing")
        return {
            "gateway": "phonepe",
            "gateway_refund_id": str(d.get("orderId") or d.get("merchantRefundId") or refund_id),
            "status": mapped,
            "raw_status": pp_state,
        }
    except GatewayError:
        raise
    except httpx.HTTPError as e:
        logger.error(f"PhonePe refund failed for {order_id}: {e}")
        raise GatewayError("PhonePe refund request failed due to a network error.")
