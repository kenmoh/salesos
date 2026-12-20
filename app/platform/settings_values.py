"""Helpers for reading typed values from ``platform_settings`` rows.

Platform settings are stored as JSON text so numbers, booleans and strings
round-trip consistently. These helpers decode them defensively and supply the
documented defaults for keys consumed by public and notification surfaces.
"""

from __future__ import annotations

import json
from typing import Any

DEFAULT_SUPPORT_EMAIL = "storeflow@servi-pal.com"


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


def decode_support_email(raw: Any) -> str:
    """Return the configured support email, or the platform default."""
    value = decode_setting_value(raw, None)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return DEFAULT_SUPPORT_EMAIL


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
        await get_platform_setting_value(session, "support_email", None)
    )
