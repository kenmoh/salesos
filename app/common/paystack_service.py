"""Paystack payment gateway integration service."""

import hashlib
import hmac
import re
import time
from decimal import Decimal, InvalidOperation
from urllib.parse import quote

import httpx

from app.core.config import settings

_shared_client: httpx.AsyncClient | None = None


class PaystackError(Exception):
    """Error returned when a Paystack request cannot be completed."""

    def __init__(self, message: str, code: str = "paystack_error"):
        self.message = message
        self.code = code
        super().__init__(message)


def _client() -> httpx.AsyncClient:
    global _shared_client
    if _shared_client is None or _shared_client.is_closed:
        _shared_client = httpx.AsyncClient(
            base_url=settings.paystack_base_url,
            headers={
                "Authorization": f"Bearer {settings.paystack_secret_key}",
                "Content-Type": "application/json",
            },
            timeout=30,
        )
    return _shared_client


def amount_to_minor_units(naira: Decimal) -> int:
    """Convert a NGN amount to Paystack's integer kobo representation."""
    try:
        amount = Decimal(str(naira))
    except (InvalidOperation, ValueError) as exc:
        raise PaystackError("Payment amount must be a valid decimal") from exc

    minor_units = amount * 100
    if (
        not amount.is_finite()
        or amount <= 0
        or minor_units != minor_units.to_integral_value()
    ):
        raise PaystackError("Payment amount must be positive and no more than two decimals")
    return int(minor_units)


async def create_payment_link(
    *,
    amount: Decimal,
    tx_ref: str,
    customer_email: str,
    callback_url: str | None = None,
    meta: dict | None = None,
) -> dict:
    """Create a hosted Paystack checkout link."""
    payload = {
        "email": customer_email,
        "amount": amount_to_minor_units(amount),
        "currency": "NGN",
        "reference": tx_ref,
        "callback_url": callback_url or settings.app_callback_url,
        "metadata": meta or {},
    }

    async with _client() as client:
        try:
            response = await client.post("/transaction/initialize", json=payload)
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise PaystackError("Paystack checkout initialization failed") from exc

    transaction = data.get("data") if isinstance(data, dict) else None
    if (
        not isinstance(data, dict)
        or data.get("status") is not True
        or not isinstance(transaction, dict)
        or not transaction.get("authorization_url")
        or transaction.get("reference") != tx_ref
    ):
        message = (
            data.get("message", "Invalid Paystack initialization response")
            if isinstance(data, dict)
            else "Invalid Paystack initialization response"
        )
        raise PaystackError(f"Paystack checkout initialization failed: {message}")

    return {"link": transaction["authorization_url"], "tx_ref": tx_ref}


async def verify_transaction(*, reference: str) -> dict:
    """Fetch a transaction from Paystack using its reference."""
    async with _client() as client:
        try:
            response = await client.get(
                f"/transaction/verify/{quote(reference, safe='')}"
            )
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise PaystackError("Paystack transaction verification failed") from exc

    transaction = data.get("data") if isinstance(data, dict) else None
    if (
        not isinstance(data, dict)
        or data.get("status") is not True
        or not isinstance(transaction, dict)
    ):
        message = (
            data.get("message", "Invalid Paystack verification response")
            if isinstance(data, dict)
            else "Invalid Paystack verification response"
        )
        raise PaystackError(f"Paystack transaction verification failed: {message}")
    return transaction


def verify_webhook_signature(
    body: bytes,
    signature: str,
    legacy_signature: str = "",
) -> bool:
    """Verify current and deprecated Paystack webhook signatures."""
    signing_secret = (settings.paystack_webhook_signing_secret or "").strip()
    signature = (signature or "").strip()
    if signing_secret and signature:
        timestamp = None
        signatures = []
        for field in signature.split(","):
            key, separator, value = field.strip().partition("=")
            if not separator:
                continue
            if key == "t":
                if timestamp is not None:
                    timestamp = None
                    signatures = []
                    break
                timestamp = value
            elif key == "v1":
                signatures.append(value)

        if timestamp and timestamp.isdigit() and signatures:
            timestamp_value = int(timestamp)
            if abs(int(time.time()) - timestamp_value) <= 300:
                expected = hmac.new(
                    signing_secret.encode(),
                    f"{timestamp}.".encode() + body,
                    hashlib.sha512,
                ).hexdigest()
                for value in signatures:
                    key_id, separator, digest = value.partition(":")
                    if (
                        separator
                        and key_id.startswith("whk_")
                        and re.fullmatch(r"[0-9a-f]{128}", digest)
                        and hmac.compare_digest(expected, digest)
                    ):
                        return True

    secret_key = (settings.paystack_secret_key or "").strip()
    legacy_signature = (legacy_signature or "").strip()
    if secret_key and re.fullmatch(r"[0-9a-f]{128}", legacy_signature):
        expected = hmac.new(secret_key.encode(), body, hashlib.sha512).hexdigest()
        return hmac.compare_digest(expected, legacy_signature)
    return False