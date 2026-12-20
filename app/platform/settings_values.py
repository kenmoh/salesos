"""Helpers for reading typed values from ``platform_settings`` rows.

Platform settings are stored as JSON text so numbers, booleans and strings
round-trip consistently. These helpers decode them defensively and supply the
documented defaults for keys consumed by public and notification surfaces.
"""

from __future__ import annotations

import json
from typing import Any

SUPPORT_EMAIL_KEY = "support_email"
CONTACT_WHATSAPP_KEY = "contact_whatsapp"
CONTACT_PHONE_KEY = "contact_phone"
CONTACT_ADDRESS_KEY = "contact_address"

DEFAULT_SUPPORT_EMAIL = "storeflow@servi-pal.com"
DEFAULT_CONTACT_WHATSAPP = "+234 800 STOREFLOW"
DEFAULT_CONTACT_PHONE = "+234 1 700 8899"
DEFAULT_CONTACT_ADDRESS = "Greenwood Estate, Abijo GRA, Lagos"

PUBLIC_CONTACT_KEYS = (
    SUPPORT_EMAIL_KEY,
    CONTACT_WHATSAPP_KEY,
    CONTACT_PHONE_KEY,
    CONTACT_ADDRESS_KEY,
)


def decode_setting_value(raw: Any, default: Any = None) -> Any:
    """Decode a stored JSON setting, falling back to the default when empty."""
    if raw is None:
        return default
    if not isinstance(raw, str):
        return default
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        value = raw
    if value is None or value == "":
        return default
    return value


def decode_contact_value(raw: Any, default: str) -> str:
    """Return a configured contact detail string, or its platform default."""
    value = decode_setting_value(raw, None)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return default


def decode_support_email(raw: Any) -> str:
    """Return the configured support email, or the platform default."""
    return decode_contact_value(raw, DEFAULT_SUPPORT_EMAIL)


async def get_platform_setting_value(session, key: str, default: Any = None) -> Any:
    from sqlalchemy import select

    from app.platform.models import PlatformSetting

    result = await session.execute(
        select(PlatformSetting.value).where(PlatformSetting.key == key)
    )
    return decode_setting_value(result.scalar_one_or_none(), default)


async def get_support_email(session) -> str:
    """Read the platform-wide support email from ``platform_settings``."""
    return decode_support_email(
        await get_platform_setting_value(session, SUPPORT_EMAIL_KEY, None)
    )


async def get_contact_settings(session) -> dict[str, str]:
    """Read the public contact channels from ``platform_settings`` in one query."""
    from sqlalchemy import select

    from app.platform.models import PlatformSetting

    result = await session.execute(
        select(PlatformSetting.key, PlatformSetting.value).where(
            PlatformSetting.key.in_(PUBLIC_CONTACT_KEYS)
        )
    )
    values = {key: value for key, value in result.all()}
    return {
        "support_email": decode_support_email(values.get(SUPPORT_EMAIL_KEY)),
        "whatsapp": decode_contact_value(
            values.get(CONTACT_WHATSAPP_KEY), DEFAULT_CONTACT_WHATSAPP
        ),
        "phone": decode_contact_value(
            values.get(CONTACT_PHONE_KEY), DEFAULT_CONTACT_PHONE
        ),
        "address": decode_contact_value(
            values.get(CONTACT_ADDRESS_KEY), DEFAULT_CONTACT_ADDRESS
        ),
    }
