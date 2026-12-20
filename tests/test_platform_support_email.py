"""Public support-email setting and its consumers."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from app.contact import routes as contact_routes
from app.platform import routes as platform_routes
from app.platform.settings_values import (
    DEFAULT_CONTACT_ADDRESS,
    DEFAULT_CONTACT_PHONE,
    DEFAULT_CONTACT_WHATSAPP,
    DEFAULT_SUPPORT_EMAIL,
    decode_contact_value,
    decode_setting_value,
    decode_support_email,
    get_contact_settings,
    get_support_email,
)


def _scalar_result(value):
    result = MagicMock()
    result.scalar_one_or_none.return_value = value
    return result


def test_decode_support_email_handles_json_plain_legacy_and_missing_values():
    assert decode_support_email('"help@example.com"') == "help@example.com"
    assert decode_support_email("help@example.com") == "help@example.com"
    assert decode_support_email('""') == DEFAULT_SUPPORT_EMAIL
    assert decode_support_email(None) == DEFAULT_SUPPORT_EMAIL
    assert decode_support_email("not-a-string-object") == "not-a-string-object"


def test_decode_setting_value_parses_json_types():
    assert decode_setting_value("2000", 0) == 2000
    assert decode_setting_value("false", True) is False
    assert decode_setting_value(None, "fallback") == "fallback"


@pytest.mark.asyncio
async def test_get_support_email_reads_platform_setting():
    session = MagicMock()
    session.execute = AsyncMock(return_value=_scalar_result('"help@example.com"'))

    assert await get_support_email(session) == "help@example.com"


@pytest.mark.asyncio
async def test_public_contact_settings_returns_all_contact_channels(monkeypatch):
    monkeypatch.setattr(
        "app.platform.settings_values.get_contact_settings",
        AsyncMock(
            return_value={
                "support_email": "help@example.com",
                "whatsapp": "+234 800 111 2222",
                "phone": "+234 1 555 0000",
                "address": "12 Broad Street, Lagos",
            }
        ),
    )

    response = await contact_routes.public_contact_settings(db=MagicMock())

    assert response == {
        "message": "ok",
        "data": {
            "support_email": "help@example.com",
            "whatsapp": "+234 800 111 2222",
            "phone": "+234 1 555 0000",
            "address": "12 Broad Street, Lagos",
        },
    }


def test_decode_contact_value_falls_back_to_default():
    assert decode_contact_value('"+234 800 111 2222"', DEFAULT_CONTACT_WHATSAPP) == (
        "+234 800 111 2222"
    )
    assert decode_contact_value("+234 800 111 2222", DEFAULT_CONTACT_WHATSAPP) == (
        "+234 800 111 2222"
    )
    assert decode_contact_value('"  +234 800 111 2222  "', DEFAULT_CONTACT_WHATSAPP) == (
        "+234 800 111 2222"
    )
    assert decode_contact_value('""', DEFAULT_CONTACT_PHONE) == DEFAULT_CONTACT_PHONE
    assert decode_contact_value(None, DEFAULT_CONTACT_ADDRESS) == DEFAULT_CONTACT_ADDRESS


@pytest.mark.asyncio
async def test_get_contact_settings_reads_configured_values_and_defaults():
    result = MagicMock()
    result.all.return_value = [
        ("contact_whatsapp", '" +234 800 111 2222 "'),
        ("contact_address", "12 Broad Street, Lagos"),
    ]
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)

    assert await get_contact_settings(session) == {
        "support_email": DEFAULT_SUPPORT_EMAIL,
        "whatsapp": "+234 800 111 2222",
        "phone": DEFAULT_CONTACT_PHONE,
        "address": "12 Broad Street, Lagos",
    }


def test_public_contact_settings_route_is_registered():
    route = next(
        route
        for route in contact_routes.router.routes
        if route.endpoint is contact_routes.public_contact_settings
    )

    assert route.path == "/contact/settings"
    assert route.methods == {"GET"}


@pytest.mark.asyncio
async def test_update_platform_settings_accepts_json_encoded_support_email(monkeypatch):
    audit = AsyncMock()
    monkeypatch.setattr("app.platform.audit.log_platform_audit", audit)

    session = MagicMock()
    session.scalar = AsyncMock(return_value=None)
    session.add = MagicMock()
    session.flush = AsyncMock()
    ctx = SimpleNamespace(session=session, user=SimpleNamespace(admin_id="admin-1"))
    request = MagicMock()
    request.headers = {}
    request.client = None

    updated = await platform_routes.update_platform_settings(
        [
            platform_routes.PlatformSettingUpdate(
                key="support_email",
                value=json.dumps("help@example.com"),
                description="Public support email",
            )
        ],
        ctx,
        request,
    )

    assert len(updated) == 1
    assert updated[0].key == "support_email"
    assert updated[0].value == '"help@example.com"'
    session.flush.assert_awaited_once()
    audit.assert_awaited_once()


@pytest.mark.asyncio
async def test_update_platform_settings_rejects_unquoted_support_email():
    session = MagicMock()
    ctx = SimpleNamespace(session=session, user=SimpleNamespace(admin_id="admin-1"))
    request = MagicMock()

    with pytest.raises(HTTPException) as exc:
        await platform_routes.update_platform_settings(
            [
                platform_routes.PlatformSettingUpdate(
                    key="support_email",
                    value="help@example.com",
                    description="Public support email",
                )
            ],
            ctx,
            request,
        )

    assert exc.value.status_code == 400
    assert "valid JSON" in exc.value.detail
