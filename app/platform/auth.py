from datetime import UTC, datetime
from uuid import UUID

from jose import ExpiredSignatureError, JWTError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.platform.access import platform_identity_access, resolve_platform_access
from app.core.config import settings
from app.core.device import describe_request
from app.core.security import (
    create_access_token,
    decode_access_token,
    generate_session_id,
    generate_totp_secret,
    get_session,
    get_totp_uri,
    hash_token,
    revoke_all_sessions,
    revoke_session,
    single_sign_on_device,
    store_refresh_session,
    verify_password,
    verify_totp,
    verify_session_hash,
)
from app.platform.models import PlatformAdmin


class PlatformAuthError(Exception):
    def __init__(self, msg: str, code: str = "auth_error"):
        self.message = msg
        self.code = code
        super().__init__(msg)


class PlatformTotpRequired(Exception):
    """Raised when a login needs a TOTP code the client did not send."""


async def _get_admin_by_email(session: AsyncSession, email: str) -> PlatformAdmin | None:
    result = await session.execute(select(PlatformAdmin).where(PlatformAdmin.email == email))
    return result.scalar_one_or_none()


async def platform_login(
    *, session: AsyncSession, email: str, password: str, req, totp_code: str | None = None
) -> dict:
    admin = await _get_admin_by_email(session, email)
    if not admin:
        raise PlatformAuthError("Invalid email or password")
    if admin.status != "active":
        raise PlatformAuthError("Account is disabled")
    if not verify_password(password, admin.password_hash):
        raise PlatformAuthError("Invalid email or password")
    if admin.totp_enabled:
        if not totp_code:
            raise PlatformTotpRequired()
        if not admin.totp_secret or not verify_totp(admin.totp_secret, totp_code):
            raise PlatformAuthError("Invalid TOTP code")

    access = await resolve_platform_access(session, admin.id)
    if not access.roles:
        raise PlatformAuthError("Platform admin has no assigned role")
    identity_access = platform_identity_access(access.roles, access.permissions)
    role_str = identity_access["role"]

    access_token, _ = create_access_token(str(admin.id), "platform", role_str, [])
    sid = generate_session_id()

    from app.core.security import create_refresh_token

    refresh_token, _ = create_refresh_token(str(admin.id), "platform", sid)
    await single_sign_on_device(str(admin.id), sid)
    device = describe_request(req)
    await store_refresh_session(
        str(admin.id),
        sid,
        hash_token(refresh_token),
        {
            "device_name": device.label,
            "user_agent": req.headers.get("user-agent", ""),
            "ip_address": device.ip_address,
        },
        settings.refresh_token_expire_days * 86400,
    )

    now = datetime.now(UTC)
    admin.last_login_at = now
    admin.last_device_type = device.device_type
    admin.last_browser = device.browser
    admin.last_seen_at = now
    admin.last_user_agent = device.user_agent
    admin.last_ip_address = device.ip_address
    await session.flush()

    return {
        "tokens": {"access_token": access_token, "refresh_token": refresh_token},
        "admin": {
            "id": str(admin.id),
            "email": admin.email,
            "full_name": admin.full_name,
            **identity_access,
            "totp_enabled": bool(admin.totp_enabled),
        },
    }


async def platform_totp_setup(*, session: AsyncSession, admin_id: str) -> dict:
    admin = (
        await session.execute(select(PlatformAdmin).where(PlatformAdmin.id == UUID(admin_id)))
    ).scalar_one()
    secret = generate_totp_secret()
    admin.totp_secret = secret
    admin.totp_enabled = False
    await session.flush()
    return {"provisioning_uri": get_totp_uri(secret, admin.email), "secret": secret}


async def platform_totp_enable(*, session: AsyncSession, admin_id: str, code: str) -> None:
    admin = (
        await session.execute(select(PlatformAdmin).where(PlatformAdmin.id == UUID(admin_id)))
    ).scalar_one()
    if not admin.totp_secret or not verify_totp(admin.totp_secret, code):
        raise PlatformAuthError("Invalid TOTP code", "invalid_totp")
    admin.totp_enabled = True
    await session.flush()


async def platform_totp_disable(
    *, session: AsyncSession, admin_id: str, password: str, code: str
) -> None:
    admin = (
        await session.execute(select(PlatformAdmin).where(PlatformAdmin.id == UUID(admin_id)))
    ).scalar_one()
    if not verify_password(password, admin.password_hash):
        raise PlatformAuthError("Invalid email or password")
    if not admin.totp_secret or not verify_totp(admin.totp_secret, code):
        raise PlatformAuthError("Invalid TOTP code", "invalid_totp")
    admin.totp_enabled = False
    admin.totp_secret = None
    await session.flush()


async def platform_refresh(*, session: AsyncSession, raw_token: str) -> dict:
    try:
        payload = decode_access_token(raw_token)
    except ExpiredSignatureError:
        raise PlatformAuthError("Refresh token expired")
    except JWTError:
        raise PlatformAuthError("Invalid refresh token")

    old = await get_session(payload["sub"], payload["sid"])
    if not await verify_session_hash(payload["sid"], raw_token, payload["sub"]):
        await revoke_all_sessions(payload["sub"])
        raise PlatformAuthError("Token reuse detected")

    from app.core.security import create_refresh_token, generate_session_id

    new_sid = generate_session_id()
    new_refresh, _ = create_refresh_token(payload["sub"], "platform", new_sid)
    await revoke_session(payload["sid"], payload["sub"])
    await store_refresh_session(
        payload["sub"],
        new_sid,
        hash_token(new_refresh),
        {
            "device_name": (old or {}).get("device_name"),
            "user_agent": (old or {}).get("user_agent"),
            "ip_address": (old or {}).get("ip_address"),
        },
        settings.refresh_token_expire_days * 86400,
        created_at=(old or {}).get("created_at"),
        last_active_at=datetime.now(UTC).isoformat(),
    )

    admin = await session.execute(
        select(PlatformAdmin).where(PlatformAdmin.id == UUID(payload["sub"]))
    )
    admin_obj = admin.scalar_one_or_none()
    access = await resolve_platform_access(session, admin_obj.id) if admin_obj else None
    identity_access = platform_identity_access(access.roles, access.permissions) if access else {}
    role_str = identity_access.get("role", "")

    new_access, _ = create_access_token(payload["sub"], "platform", role_str, [])
    return {"access_token": new_access, "refresh_token": new_refresh}
