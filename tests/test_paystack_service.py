import hashlib
import hmac
import json
import time
from decimal import Decimal

import httpx
import pytest

from app.common import paystack_service


@pytest.mark.asyncio
async def test_initialize_transaction_uses_minor_units_and_enabled_channels(monkeypatch):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "status": True,
                "data": {
                    "authorization_url": "https://checkout.paystack.com/example",
                    "reference": "SF-BILL-123",
                },
            },
        )

    monkeypatch.setattr(
        paystack_service,
        "_client",
        lambda: httpx.AsyncClient(
            base_url="https://api.paystack.co",
            headers={"Authorization": "Bearer test-secret"},
            transport=httpx.MockTransport(handler),
        ),
    )
    result = await paystack_service.create_payment_link(
        amount=Decimal("125.50"),
        tx_ref="SF-BILL-123",
        customer_email="owner@example.com",
        callback_url="https://example.com/callback",
        meta={"type": "wallet_funding"},
    )

    request = requests[0]
    payload = json.loads(request.content)
    assert request.method == "POST"
    assert request.url.path == "/transaction/initialize"
    assert request.headers["Authorization"] == "Bearer test-secret"
    assert payload == {
        "email": "owner@example.com",
        "amount": 12550,
        "currency": "NGN",
        "reference": "SF-BILL-123",
        "callback_url": "https://example.com/callback",
        "metadata": {"type": "wallet_funding"},
    }
    assert "channels" not in payload
    assert result == {
        "link": "https://checkout.paystack.com/example",
        "tx_ref": "SF-BILL-123",
    }


def test_paystack_amount_rejects_non_kobo_values():
    with pytest.raises(paystack_service.PaystackError):
        paystack_service.amount_to_minor_units(Decimal("12.345"))

    with pytest.raises(paystack_service.PaystackError):
        paystack_service.amount_to_minor_units(Decimal("0"))


@pytest.mark.asyncio
async def test_verify_transaction_returns_verified_paystack_data(monkeypatch):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "status": True,
                "data": {
                    "status": "success",
                    "reference": "SF-BILL-123",
                    "amount": 12550,
                    "currency": "NGN",
                },
            },
        )

    monkeypatch.setattr(
        paystack_service,
        "_client",
        lambda: httpx.AsyncClient(
            base_url="https://api.paystack.co",
            transport=httpx.MockTransport(handler),
        ),
    )
    result = await paystack_service.verify_transaction(reference="SF-BILL-123")

    assert requests[0].method == "GET"
    assert requests[0].url.path == "/transaction/verify/SF-BILL-123"
    assert result["reference"] == "SF-BILL-123"
    assert result["amount"] == 12550


def test_verify_webhook_signature_accepts_timestamped_rotation_signatures(monkeypatch):
    monkeypatch.setattr(
        paystack_service.settings,
        "paystack_webhook_signing_secret",
        "whsec-test",
    )
    body = b'{"event":"charge.success"}'
    timestamp = str(int(time.time()))
    digest = hmac.new(
        b"whsec-test", f"{timestamp}.".encode() + body, hashlib.sha512
    ).hexdigest()
    signature = (
        f"t={timestamp},v1=whk_old:{'0' * 128},"
        f"v1=whk_current:{digest},ignored=value"
    )

    assert paystack_service.verify_webhook_signature(body, signature)


def test_verify_webhook_signature_rejects_stale_and_malformed_signatures(monkeypatch):
    monkeypatch.setattr(
        paystack_service.settings,
        "paystack_webhook_signing_secret",
        "whsec-test",
    )
    body = b'{"event":"charge.success"}'
    stale_timestamp = str(int(time.time()) - 301)
    stale_digest = hmac.new(
        b"whsec-test", f"{stale_timestamp}.".encode() + body, hashlib.sha512
    ).hexdigest()

    assert not paystack_service.verify_webhook_signature(body, "invalid")
    assert not paystack_service.verify_webhook_signature(
        body, f"t={stale_timestamp},v1=whk_old:{stale_digest}"
    )
    assert not paystack_service.verify_webhook_signature(
        body, f"t={int(time.time())},t={int(time.time())},v1=whk_test:{'0' * 128}"
    )
    monkeypatch.setattr(
        paystack_service.settings, "paystack_webhook_signing_secret", ""
    )
    monkeypatch.setattr(paystack_service.settings, "paystack_secret_key", "")
    assert not paystack_service.verify_webhook_signature(body, "invalid", "invalid")


def test_verify_webhook_signature_accepts_deprecated_api_secret_header(monkeypatch):
    monkeypatch.setattr(paystack_service.settings, "paystack_secret_key", "test-secret")
    body = b'{"event":"charge.success"}'
    signature = hmac.new(
        b"test-secret", body, hashlib.sha512
    ).hexdigest()

    assert paystack_service.verify_webhook_signature(body, "", signature)
    monkeypatch.setattr(paystack_service.settings, "paystack_secret_key", "")
    assert not paystack_service.verify_webhook_signature(body, "a" * 128)