import json
import logging
import secrets
from datetime import UTC, datetime, timedelta
from urllib.parse import quote
from uuid import UUID

from fastapi import Request
from jose import ExpiredSignatureError, JWTError
from sqlalchemy import select, update

from app.core.config import settings
from app.core.device import ClientDevice, client_ip, describe_request
from app.core.redis_client import cache_del, cache_get, cache_set
from app.core.security import (
    blacklist_token,
    create_access_token,
    create_refresh_token,
    decode_access_token,
    decode_refresh_token,
    generate_reset_token,
    generate_session_id,
    generate_totp_secret,
    get_totp_uri,
    hash_password,
    get_session,
    hash_token,
    revoke_all_sessions,
    revoke_session,
    seconds_until,
    single_sign_on_device,
    store_refresh_session,
    verify_password,
    verify_session_hash,
    verify_totp,
)
from app.identity.constants import (
    DELETED_USER_STATUS,
    OWNER_ROLE_NAME,
    USER_STATUS_CACHE_PREFIX,
)
from app.identity.models import User, Role, UserRole, Permission, RolePermission, AuthAuditLog
from app.identity.repository import log_auth_event
from app.notifications.service import send_email
from app.notifications.templates import render_password_reset_email
from app.platform.settings_values import get_support_email
from app.tenancy.models import Tenant

logger = logging.getLogger("storeflow.auth")

# Distinguishes "the caller omitted this field" from "the caller explicitly
# sent null/empty to clear it".
_UNSET = object()


class AuthError(Exception):
    def __init__(self, msg: str, code: str = "auth_error"):
        self.message = msg
        self.code = code
        super().__init__(msg)


class TotpRequired(Exception):
    pass


def _ip(req: Request) -> str:
    return client_ip(req)


def device_values(device: ClientDevice, now: datetime) -> dict:
    """The account columns that carry the last known device."""
    return {
        "last_device_type": device.device_type,
        "last_browser": device.browser,
        "last_seen_at": now,
        "last_user_agent": device.user_agent,
        "last_ip_address": device.ip_address,
    }


async def record_user_device(
    *,
    session,
    user_id: str,
    device: ClientDevice,
    mark_login: bool = False,
) -> None:
    """Stamp the device on the account row that already exists.

    One row per account: the columns are overwritten on every sign-in, so
    tracking devices never grows the table.
    """
    now = datetime.now(UTC)
    values = device_values(device, now)
    if mark_login:
        values["last_login_at"] = now
    await session.execute(
        update(User).where(User.id == UUID(user_id)).values(**values)
    )


async def _get_user_by_email(session, email: str) -> dict | None:
    """Find the live account that owns an email address.

    A soft deleted account is skipped on purpose. Its address is free, and
    another person may already be using it, so the deleted row must never
    answer a sign in or a password reset.
    """
    result = await session.execute(
        select(User).where(User.email == email, User.status != DELETED_USER_STATUS)
    )
    user = result.scalar_one_or_none()
    if not user:
        return None
    return {
        "user_id": str(user.id),
        "business_id": str(user.tenant_id),
        "email": user.email,
        "full_name": user.full_name,
        "password_hash": user.password_hash,
        "status": user.status,
        "totp_enabled": bool(user.totp_enabled),
        "totp_secret": user.totp_secret,
        "last_login_at": user.last_login_at.isoformat() if user.last_login_at else None,
        "last_device_type": user.last_device_type,
        "last_browser": user.last_browser,
        "last_seen_at": user.last_seen_at.isoformat() if user.last_seen_at else None,
        "last_ip_address": user.last_ip_address,
        "avatar_url": user.avatar_url,
        "store_id": str(user.store_id) if user.store_id else None,
    }


async def _get_perms(user_id: str, session) -> list[str]:
    key = f"sf:perms:{user_id}"
    cached = await cache_get(key)
    if cached:
        return json.loads(cached)
    result = await session.execute(
        select(Permission.name)
        .distinct()
        .join(RolePermission, RolePermission.permission_id == Permission.id)
        .join(UserRole, UserRole.role_id == RolePermission.role_id)
        .where(UserRole.user_id == UUID(user_id))
    )
    perms = [row[0] for row in result.all()]
    await cache_set(key, json.dumps(perms), 300)
    return perms


async def _get_role_names(user_id: str, session) -> list[str]:
    """Every role the user holds, highest ranked first.

    A user can hold several roles, and the permissions in the token are the
    union of all of them. Returning the list rather than one joined string is
    what lets a role check be a membership test; callers that need the display
    form join it themselves.
    """
    result = await session.execute(
        select(Role.name)
        .join(UserRole, UserRole.role_id == Role.id)
        .where(UserRole.user_id == UUID(user_id))
        .order_by(Role.rank.desc())
    )
    roles = [row[0] for row in result.all()]
    return roles or ["viewer"]


def role_claim(roles: list[str]) -> str:
    """The display form of the roles claim."""
    return ",".join(roles)


async def bust_perms(user_id: str):
    await cache_del(f"sf:perms:{user_id}")


# login response includes store_id for employee store filtering
async def login(*, session, email, password, totp_code, req, device_name=None):
    user = await _get_user_by_email(session, email)
    if not user:
        raise AuthError("Invalid email or password", "invalid_credentials")
    tenant_status = await session.scalar(
        select(Tenant.status).where(Tenant.id == user["business_id"])
    )
    if tenant_status in ("suspended", "cancelled"):
        raise AuthError(
            "Your business account is currently suspended. Contact support.",
            "tenant_suspended",
        )
    if not user.get("password_hash"):
        raise AuthError(
            "This account uses social login. Please sign in with Google or Apple.",
            "social_login_required",
        )
    if not verify_password(password, user["password_hash"]):
        await log_auth_event(
            session,
            AuthAuditLog(
                user_id=user["user_id"],
                tenant_id=user["business_id"],
                action="login_failed",
                ip_address=_ip(req),
                user_agent=req.headers.get("user-agent", ""),
                details=json.dumps({"reason": "invalid_password"}),
            ),
        )
        raise AuthError("Invalid email or password", "invalid_credentials")
    if user.get("totp_enabled"):
        if not totp_code:
            raise TotpRequired()
        if not verify_totp(user.get("totp_secret"), totp_code):
            await log_auth_event(
                session,
                AuthAuditLog(
                    user_id=user["user_id"],
                    tenant_id=user["business_id"],
                    action="login_failed",
                    ip_address=_ip(req),
                    user_agent=req.headers.get("user-agent", ""),
                    details=json.dumps({"reason": "invalid_totp"}),
                ),
            )
            raise AuthError("Invalid TOTP code", "invalid_totp")
    # The request session is anonymous, so the RLS GUCs are unset; the role
    # lookup below reads the tenant-scoped roles table and needs them pointed
    # at this user's tenant.
    from app.common.db.session import set_rls_context

    await set_rls_context(session, user["user_id"], user["business_id"], "")
    perms = await _get_perms(user["user_id"], session)
    role_names = await _get_role_names(user["user_id"], session)
    access, _ = create_access_token(
        user["user_id"], user["business_id"], role_claim(role_names), perms, roles=role_names
    )
    sid = generate_session_id()
    refresh, _ = create_refresh_token(user["user_id"], user["business_id"], sid)
    await single_sign_on_device(user["user_id"], sid)
    device = describe_request(req, device_name)
    await store_refresh_session(
        user["user_id"],
        sid,
        hash_token(refresh),
        {
            "device_name": device.label,
            "user_agent": req.headers.get("user-agent", ""),
            "ip_address": _ip(req),
        },
        settings.refresh_token_expire_days * 86400,
    )
    # Update last_login_at and the last known device on the same row.
    from app.common.bridge import _get_shared_engine
    from sqlalchemy.ext.asyncio import async_sessionmaker, AsyncSession
    engine = _get_shared_engine()
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)

    async with factory() as upd_session:
        async with upd_session.begin():
            await record_user_device(
                session=upd_session,
                user_id=user["user_id"],
                device=device,
                mark_login=True,
            )
    # Log successful login
    await log_auth_event(
        session,
        AuthAuditLog(
            user_id=user["user_id"],
            tenant_id=user["business_id"],
            action="login_success",
            ip_address=_ip(req),
            user_agent=req.headers.get("user-agent", ""),
        ),
    )
    return {"access_token": access, "refresh_token": refresh}, {
        "user_id": user["user_id"],
        "business_id": user["business_id"],
        "email": user["email"],
        "full_name": user["full_name"],
        "role": role_claim(role_names),
        "roles": role_names,
        "status": user.get("status", "active"),
        "permissions": perms,
        "totp_enabled": bool(user.get("totp_enabled")),
        "last_login_at": user.get("last_login_at"),
        "last_device_type": user.get("last_device_type"),
        "last_browser": user.get("last_browser"),
        "last_seen_at": user.get("last_seen_at"),
        "last_ip_address": user.get("last_ip_address"),
        "avatar_url": user.get("avatar_url"),
        "store_id": user.get("store_id"),
    }


async def refresh_tokens(*, session, raw_token, req):
    try:
        payload = decode_refresh_token(raw_token)
    except ExpiredSignatureError:
        raise AuthError("Refresh token expired", "token_expired")
    except JWTError:
        raise AuthError("Invalid refresh token", "invalid_token")
    old = await get_session(payload["sub"], payload["sid"])
    if not await verify_session_hash(payload["sid"], raw_token, payload["sub"]):
        await revoke_all_sessions(payload["sub"])
        raise AuthError("Token reuse detected. All sessions revoked.", "token_reuse")
    new_sid = generate_session_id()
    new_refresh, _ = create_refresh_token(payload["sub"], payload["bid"], new_sid)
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
    from app.common.db.session import set_rls_context

    await set_rls_context(session, payload["sub"], payload["bid"], "")
    perms = await _get_perms(payload["sub"], session)
    role_names = await _get_role_names(payload["sub"], session)
    new_access, _ = create_access_token(
            payload["sub"], payload["bid"], role_claim(role_names), perms, roles=role_names
        )
    return {"access_token": new_access, "refresh_token": new_refresh}


async def logout(*, session, access_token, raw_refresh, user_id, all_devices):
    try:
        payload = decode_access_token(access_token)
        await blacklist_token(
            payload["jti"], seconds_until(datetime.fromtimestamp(payload["exp"], UTC))
        )
    except JWTError:
        pass
    if all_devices:
        await revoke_all_sessions(user_id)
    else:
        try:
            await revoke_session(decode_refresh_token(raw_refresh)["sid"])
        except JWTError:
            pass
    await log_auth_event(
        session,
        AuthAuditLog(
            user_id=user_id,
            action="logout",
            details=json.dumps({"all_devices": all_devices}),
        ),
    )


async def change_password(*, session, user_id, cur_pw, new_pw, revoke_others, cur_sid, req):
    result = await session.execute(select(User).where(User.id == UUID(user_id)))
    user = result.scalar_one_or_none()
    if not user or not verify_password(cur_pw, user.password_hash):
        raise AuthError("Current password is incorrect", "invalid_password")
    user.password_hash = hash_password(new_pw)
    await session.flush()
    if revoke_others:
        await revoke_all_sessions(user_id)
    await bust_perms(user_id)
    await log_auth_event(
        session,
        AuthAuditLog(
            user_id=user_id,
            action="password_changed",
            ip_address=_ip(req),
            user_agent=req.headers.get("user-agent", ""),
            details=json.dumps({"revoked_other_sessions": revoke_others}),
        ),
    )


async def forgot_password(*, session, email, req):
    user = await _get_user_by_email(session, email)
    if not user:
        return
    from sqlalchemy import delete

    from app.identity.models import PasswordResetToken

    user_id = UUID(user["user_id"])

    # One live token per account. Issuing a new one retires the previous
    # links, so a leaked older email cannot be used after a fresh request.
    await session.execute(
        delete(PasswordResetToken).where(PasswordResetToken.user_id == user_id)
    )

    reset_token = generate_reset_token()
    token = PasswordResetToken(
        user_id=user_id,
        token_hash=hash_token(reset_token),
        expires_at=datetime.now(UTC) + timedelta(hours=2),
        ip_address=_ip(req),
    )
    session.add(token)
    await session.flush()
    await log_auth_event(
        session,
        AuthAuditLog(
            user_id=user["user_id"],
            tenant_id=user["business_id"],
            action="password_reset_requested",
            ip_address=_ip(req),
            user_agent=req.headers.get("user-agent", ""),
        ),
    )

    reset_url = (
        f"{settings.web_app_url.rstrip('/')}/auth"
        f"?mode=reset&token={quote(reset_token, safe='')}"
    )
    support_email = await get_support_email(session)
    try:
        sent = await send_email(
            to=user["email"],
            subject="Reset your StoreFlow password",
            html_body=render_password_reset_email(
                reset_url, reset_token, support_email=support_email
            ),
        )
        if not sent:
            # ERROR, not WARNING: this is the difference between a reset
            # request that works and one that silently never arrives.
            logger.error(
                "Password reset email was not sent for user %s "
                "(check RESEND_API_KEY / RESEND_FROM_EMAIL)",
                user["user_id"],
            )
    except Exception:
        # The token is already persisted; never turn a mail-provider hiccup
        # into an error that reveals whether the address exists.
        logger.exception("Password reset email failed for user %s", user["user_id"])


async def complete_reset(*, session, token, new_pw, req):
    from app.identity.models import PasswordResetToken

    result = await session.execute(
        select(PasswordResetToken).where(
            PasswordResetToken.token_hash == hash_token(token),
            PasswordResetToken.expires_at > datetime.now(UTC),
        )
    )
    prt = result.scalar_one_or_none()
    if not prt:
        return False
    user_result = await session.execute(select(User).where(User.id == prt.user_id))
    user = user_result.scalar_one_or_none()
    if not user:
        return False
    user.password_hash = hash_password(new_pw)
    await session.delete(prt)
    await session.flush()
    await bust_perms(str(user.id))
    # A reset is the owner saying "this password is compromised". Every
    # session that was opened with the old password has to go, otherwise the
    # stolen device stays signed in.
    await revoke_all_sessions(str(user.id))
    await log_auth_event(
        session,
        AuthAuditLog(
            user_id=str(user.id),
            tenant_id=str(user.tenant_id),
            action="password_reset_completed",
            ip_address=_ip(req),
            user_agent=req.headers.get("user-agent", ""),
        ),
    )
    return True


async def setup_totp(*, session, user_id, email):
    secret = generate_totp_secret()
    await cache_set(f"sf:totp_pending:{user_id}", secret, 600)
    return {"secret": secret, "qr_uri": get_totp_uri(secret, email)}


async def enable_totp(*, session, user_id, code):
    secret = await cache_get(f"sf:totp_pending:{user_id}")
    if not secret or not verify_totp(secret, code):
        raise AuthError("Invalid TOTP code", "invalid_totp")
    result = await session.execute(select(User).where(User.id == UUID(user_id)))
    user = result.scalar_one()
    user.totp_secret = secret
    user.totp_enabled = 1
    await session.flush()
    await cache_del(f"sf:totp_pending:{user_id}")


async def disable_totp(*, session, user_id, password, code):
    result = await session.execute(select(User).where(User.id == UUID(user_id)))
    user = result.scalar_one_or_none()
    if not user or not verify_password(password, user.password_hash):
        raise AuthError("Invalid password", "invalid_password")
    user.totp_secret = None
    user.totp_enabled = 0
    await session.flush()


async def create_employee(
    *, session, business_id, actor_id, email, full_name, phone, roles, password, store_id=None, req
):
    from app.core.security import hash_password as hp
    from app.identity.models import User as IdUser

    existing = await session.execute(
        select(IdUser).where(
            IdUser.email == email,
            IdUser.status != DELETED_USER_STATUS,
        )
    )
    if existing.scalar_one_or_none():
        raise AuthError("A user with this email already exists", "duplicate_email")

    from app.billing.limits import (
        STAFF_FEATURE_KEY,
        count_tenant_users,
        enforce_limit,
    )

    used = await count_tenant_users(business_id, session)
    await enforce_limit(business_id, STAFF_FEATURE_KEY, "user", used, session)

    user = IdUser(
        tenant_id=UUID(business_id),
        email=email,
        password_hash=hp(password or secrets.token_urlsafe(16)),
        full_name=full_name,
        phone=phone,
        status="active",
        store_id=UUID(store_id) if store_id else None,
    )
    session.add(user)
    await session.flush()

    role_names = [name for name in (roles or ["viewer"]) if name]
    seen: set[str] = set()
    for role_name in role_names:
        if role_name in seen:
            continue
        seen.add(role_name)
        role_result = await session.execute(
            select(Role).where(
                Role.name == role_name,
                (Role.tenant_id == UUID(business_id)) | (Role.tenant_id.is_(None)),
            )
        )
        role_obj = role_result.scalar_one_or_none()
        if role_obj:
            ur = UserRole(
                user_id=user.id, role_id=role_obj.id, assigned_by=UUID(actor_id) if actor_id else None
            )
            session.add(ur)
            await session.flush()

    return {
        "id": str(user.id),
        "user_id": str(user.id),
        "email": user.email,
        "full_name": user.full_name,
        "roles": list(seen),
        "store_id": str(user.store_id) if user.store_id else None,
    }


async def update_employee(
    *,
    session,
    business_id: str,
    user_id: str,
    full_name=_UNSET,
    phone=_UNSET,
    email=_UNSET,
    store_id=_UNSET,
    roles=_UNSET,
):
    from sqlalchemy import delete

    from app.identity.models import User as IdUser

    result = await session.execute(
        select(IdUser).where(IdUser.id == UUID(user_id), IdUser.tenant_id == UUID(business_id))
    )
    user = result.scalar_one_or_none()
    if not user:
        raise AuthError("Employee not found", "not_found")
    if user.status == DELETED_USER_STATUS:
        raise AuthError("This employee has been deleted", "employee_deleted")

    if email is not _UNSET and email and email != user.email:
        dup = await session.execute(
            select(IdUser).where(
                IdUser.email == email,
                IdUser.id != user.id,
                IdUser.status != DELETED_USER_STATUS,
            )
        )
        if dup.scalar_one_or_none():
            raise AuthError("A user with this email already exists", "duplicate_email")
        user.email = email

    if full_name is not _UNSET and full_name is not None:
        user.full_name = full_name
    if phone is not _UNSET:
        # An explicit null/empty string clears the phone number.
        user.phone = phone or None
    if store_id is not _UNSET:
        # An explicit null/empty string clears the store assignment.
        user.store_id = UUID(store_id) if store_id else None

    if roles is not _UNSET and roles is not None:
        role_names = [name for name in roles if name]
        await session.execute(delete(UserRole).where(UserRole.user_id == user.id))
        seen: set[str] = set()
        for role_name in role_names:
            if role_name in seen:
                continue
            seen.add(role_name)
            role_result = await session.execute(
                select(Role).where(
                    Role.name == role_name,
                    (Role.tenant_id == UUID(business_id)) | (Role.tenant_id.is_(None)),
                )
            )
            role_obj = role_result.scalar_one_or_none()
            if role_obj:
                session.add(UserRole(user_id=user.id, role_id=role_obj.id))
        await session.flush()

    role_rows = await session.execute(
        select(Role.name).join(UserRole, UserRole.role_id == Role.id).where(UserRole.user_id == user.id)
    )
    current_roles = [row[0] for row in role_rows.all()]

    await session.flush()
    return {
        "id": str(user.id),
        "user_id": str(user.id),
        "email": user.email,
        "full_name": user.full_name,
        "phone": user.phone,
        "roles": current_roles,
        "store_id": str(user.store_id) if user.store_id else None,
    }


async def delete_employee(*, session, business_id, user_id, actor_id=None):
    """Soft delete a tenant employee.

    The row stays, so sales, receipts and audit entries keep pointing at the
    person they recorded. The account loses every session, disappears from
    the live employee list, and releases its email address for a new
    employee to take.
    """
    from app.identity.models import User as IdUser

    result = await session.execute(
        select(IdUser).where(IdUser.id == UUID(user_id), IdUser.tenant_id == UUID(business_id))
    )
    user = result.scalar_one_or_none()
    if not user:
        raise AuthError("Employee not found", "not_found")
    if user.status == DELETED_USER_STATUS:
        raise AuthError("This employee is already deleted", "already_deleted")

    if actor_id and str(user.id) == str(actor_id):
        raise AuthError("You cannot delete your own account", "cannot_delete_self")

    if await _is_last_owner(session, business_id, user):
        raise AuthError(
            "You cannot delete the last owner of this business",
            "cannot_delete_last_owner",
        )

    user.status = DELETED_USER_STATUS
    user.deleted_at = datetime.now(UTC)
    await session.flush()

    # A removed employee must lose every device they were signed in on, and
    # the per request guard has to see the new status straight away rather
    # than when the cache entry expires.
    await revoke_all_sessions(str(user.id))
    await cache_set(
        f"{USER_STATUS_CACHE_PREFIX}{user.id}", DELETED_USER_STATUS, 300
    )

    await log_auth_event(
        session,
        AuthAuditLog(
            user_id=str(user.id),
            tenant_id=str(user.tenant_id),
            action="employee_deleted",
            details=json.dumps({"by": actor_id or "", "email": user.email}),
        ),
    )
    return {
        "deleted": True,
        "user_id": str(user.id),
        "deleted_at": user.deleted_at.isoformat(),
    }


async def restore_employee(*, session, business_id, user_id, actor_id=None):
    """Bring a soft deleted employee back.

    The account returns as active with the roles and the store it held, so
    a mistaken delete costs nothing. The address is the one thing that can
    block the restore: another live employee may already be using it.
    """
    from app.identity.models import User as IdUser

    result = await session.execute(
        select(IdUser).where(IdUser.id == UUID(user_id), IdUser.tenant_id == UUID(business_id))
    )
    user = result.scalar_one_or_none()
    if not user:
        raise AuthError("Employee not found", "not_found")
    if user.status != DELETED_USER_STATUS:
        raise AuthError("This employee is not deleted", "not_deleted")

    taken = await session.execute(
        select(IdUser).where(
            IdUser.email == user.email,
            IdUser.id != user.id,
            IdUser.status != DELETED_USER_STATUS,
        )
    )
    if taken.scalar_one_or_none():
        raise AuthError(
            "Another employee already uses this email address",
            "email_taken",
        )

    user.status = "active"
    user.deleted_at = None
    await session.flush()

    # Drop the cached status so the guard reads the live row again.
    await cache_del(f"{USER_STATUS_CACHE_PREFIX}{user.id}")

    await log_auth_event(
        session,
        AuthAuditLog(
            user_id=str(user.id),
            tenant_id=str(user.tenant_id),
            action="employee_restored",
            details=json.dumps({"by": actor_id or "", "email": user.email}),
        ),
    )

    # The account comes back with the roles it held and the store it was
    # assigned to, so the answer has to say so. The role rows were never
    # touched, they only need reading back. The employee list reads them the
    # same way, so the two answers agree.
    role_result = await session.execute(
        select(Role.name)
        .join(UserRole, UserRole.role_id == Role.id)
        .where(UserRole.user_id == user.id)
    )
    role_names = [row[0] for row in role_result.all() if row[0]]

    return {
        "id": str(user.id),
        "email": user.email,
        "full_name": user.full_name,
        "phone": user.phone,
        "role": ",".join(role_names),
        "roles": role_names,
        "store_id": str(user.store_id) if user.store_id else None,
        "status": user.status,
        "is_active": user.status == "active",
        "created_at": user.created_at.isoformat() if user.created_at else None,
        "deleted": False,
        "deleted_at": None,
    }


async def _is_last_owner(session, business_id, user) -> bool:
    """True when the employee is an owner and the only live owner left.

    Deleting the last owner would leave the business with nobody who can
    administer it, so the delete is refused instead.
    """
    from sqlalchemy import func

    from app.identity.models import User as IdUser

    is_owner = await session.execute(
        select(func.count())
        .select_from(UserRole)
        .join(Role, Role.id == UserRole.role_id)
        .where(UserRole.user_id == user.id, Role.name == OWNER_ROLE_NAME)
    )
    if not (is_owner.scalar() or 0):
        return False

    live_owners = await session.execute(
        select(func.count(func.distinct(IdUser.id)))
        .join(UserRole, UserRole.user_id == IdUser.id)
        .join(Role, Role.id == UserRole.role_id)
        .where(
            Role.name == OWNER_ROLE_NAME,
            IdUser.tenant_id == UUID(business_id),
            IdUser.status != DELETED_USER_STATUS,
        )
    )
    return (live_owners.scalar() or 0) <= 1


async def set_employee_status(*, session, business_id, user_id, status: str):
    from app.identity.models import User as IdUser

    result = await session.execute(
        select(IdUser).where(IdUser.id == UUID(user_id), IdUser.tenant_id == UUID(business_id))
    )
    user = result.scalar_one_or_none()
    if not user:
        raise AuthError("Employee not found", "not_found")
    if user.status == DELETED_USER_STATUS:
        raise AuthError("This employee has been deleted", "employee_deleted")

    user.status = status
    await session.flush()
    return {
        "user_id": str(user.id),
        "status": user.status,
    }


async def get_employee(*, session, business_id: str, user_id: str):
    """Fetch one tenant employee, or None when the id is not in this tenant."""
    from app.identity.models import User as IdUser

    result = await session.execute(
        select(IdUser).where(IdUser.id == UUID(user_id), IdUser.tenant_id == UUID(business_id))
    )
    user = result.scalar_one_or_none()
    if not user:
        return None
    return {
        "user_id": str(user.id),
        "email": user.email,
        "full_name": user.full_name,
        "status": user.status,
    }


async def login_with_social(*, session, id_token: str, provider: str, req):
    """Verify a social provider ID token and issue JWT tokens.

    For Google: verifies the ID token using google-auth library.
    For Apple: verifies the identity token (JWT) using its header kid.

    Finds existing user by provider+provider_id or email, or creates
    a new user + tenant via create_tenant if no match exists.
    """
    from app.core.config import settings

    payload = None

    if provider == "google":
        try:
            from google.oauth2 import id_token as google_id_token
            from google.auth.transport import requests as google_requests

            # Native clients (Android/iOS) sign in with their own client ID,
            # so the token audience is matched against the configured set.
            allowed = [
                client_id
                for client_id in (
                    settings.google_client_id,
                    settings.google_android_client_id,
                    settings.google_ios_client_id,
                )
                if client_id
            ]

            payload = google_id_token.verify_oauth2_token(
                id_token,
                google_requests.Request(),
            )
            if payload.get("aud") not in allowed:
                raise AuthError("Invalid Google ID token audience", "invalid_token")
        except AuthError:
            raise
        except Exception:
            raise AuthError("Invalid Google ID token", "invalid_token")

        provider_user_id = payload.get("sub", "")
        email = payload.get("email", "")
        full_name = payload.get("name", "")
        avatar_url = payload.get("picture", "")

    elif provider == "apple":
        try:
            from jose import jwt as jose_jwt

            unverified = jose_jwt.get_unverified_header(id_token)
            kid = unverified.get("kid", "")

            # Apple's public keys for verifying identity tokens
            apple_keys_url = "https://appleid.apple.com/auth/keys"
            import httpx

            async with httpx.AsyncClient() as client:
                keys_resp = await client.get(apple_keys_url)
                keys_data = keys_resp.json()

            key = None
            for k in keys_data.get("keys", []):
                if k.get("kid") == kid:
                    key = k
                    break

            if not key:
                raise AuthError("Apple signing key not found", "invalid_token")

            from jose import jwk, jwt as jose_jwt

            public_key = jwk.construct(key)
            payload = jose_jwt.decode(
                id_token,
                public_key,
                algorithms=["RS256"],
                audience=settings.apple_client_id,
                issuer="https://appleid.apple.com",
            )
        except AuthError:
            raise
        except Exception:
            raise AuthError("Invalid Apple ID token", "invalid_token")

        provider_user_id = payload.get("sub", "")
        email = payload.get("email", "")
        full_name = payload.get("name", "") or email.split("@")[0]
        avatar_url = ""

    else:
        raise AuthError(f"Unsupported provider: {provider}", "unsupported_provider")

    is_new_user = False

    if not email:
        raise AuthError("Email not available from social provider", "no_email")

    # Find existing user by provider + provider_id
    from app.identity.models import User as IdUser

    result = await session.execute(
        select(IdUser).where(
            IdUser.provider == provider,
            IdUser.provider_id == provider_user_id,
            IdUser.status != DELETED_USER_STATUS,
        )
    )
    user = result.scalar_one_or_none()

    if not user:
        # Try by email
        result = await session.execute(
            select(IdUser).where(
                IdUser.email == email,
                IdUser.status != DELETED_USER_STATUS,
            )
        )
        user = result.scalar_one_or_none()
        if user:
            # Link social account to existing user
            user.provider = provider
            user.provider_id = provider_user_id
            if avatar_url and not user.avatar_url:
                user.avatar_url = avatar_url
        else:
            # Create new user + tenant
            is_new_user = True

            from app.core.security import hash_password as hp

            import secrets as _secrets

            user = IdUser(
                tenant_id=None,  # Will be set by create_tenant
                email=email,
                password_hash=None,
                full_name=full_name or email.split("@")[0],
                status="active",
                provider=provider,
                provider_id=provider_user_id,
                avatar_url=avatar_url or None,
            )
            session.add(user)
            await session.flush()

            # Create a minimal tenant for the new user
            from app.common.bridge import create_tenant

            tenant_result = await create_tenant(
                business_name=f"{full_name or email.split('@')[0]}'s Business",
                business_email=email,
                owner_name=full_name or email.split("@")[0],
                owner_email=email,
                owner_phone=None,
                owner_password_hash=None,
                actor_id=None,
                correlation_id=None,
            )

            # Update user's tenant_id
            user.tenant_id = UUID(tenant_result["tenant_id"])

            # The request session is anonymous; point the RLS GUCs at the new
            # tenant so the roles lookup below can see its owner role.
            from app.common.db.session import set_rls_context

            await set_rls_context(session, str(user.id), str(user.tenant_id), "")

            # Assign default owner role
            from app.identity.models import Role, UserRole

            role_result = await session.execute(
                select(Role).where(
                    Role.name == "owner",
                    (Role.tenant_id == user.tenant_id) | (Role.tenant_id.is_(None)),
                )
            )
            role_obj = role_result.scalar_one_or_none()
            if role_obj:
                ur = UserRole(user_id=user.id, role_id=role_obj.id)
                session.add(ur)

    if user.tenant_id:
        from app.common.db.session import set_rls_context

        await set_rls_context(session, str(user.id), str(user.tenant_id), "")

    # Issue tokens
    perms = await _get_perms(str(user.id), session)
    role_names = await _get_role_names(str(user.id), session)
    access, _ = create_access_token(
        str(user.id), str(user.tenant_id), role_claim(role_names), perms, roles=role_names
    )
    sid = generate_session_id()
    refresh, _ = create_refresh_token(str(user.id), str(user.tenant_id), sid)
    device = describe_request(req)
    await store_refresh_session(
        str(user.id),
        sid,
        hash_token(refresh),
        {
            "device_name": device.label,
            "user_agent": req.headers.get("user-agent", ""),
            "ip_address": _ip(req),
        },
        settings.refresh_token_expire_days * 86400,
    )

    # Update last_login_at and the last known device on the same row.
    from app.common.bridge import _get_shared_engine
    from sqlalchemy.ext.asyncio import async_sessionmaker, AsyncSession as UpdSession

    engine = _get_shared_engine()
    factory = async_sessionmaker(bind=engine, class_=UpdSession, expire_on_commit=False)
    async with factory() as upd_session:
        async with upd_session.begin():
            await record_user_device(
                session=upd_session,
                user_id=str(user.id),
                device=device,
                mark_login=True,
            )

    # Audit log
    await log_auth_event(
        session,
        AuthAuditLog(
            user_id=str(user.id),
            tenant_id=str(user.tenant_id),
            action="login_success",
            ip_address=_ip(req),
            user_agent=req.headers.get("user-agent", ""),
            details=json.dumps({"provider": provider}),
        ),
    )

    return {"access_token": access, "refresh_token": refresh}, {
        "user_id": str(user.id),
        "business_id": str(user.tenant_id),
        "email": user.email,
        "full_name": user.full_name,
        "role": role_claim(role_names),
        "roles": role_names,
        "status": user.status,
        "permissions": perms,
        "totp_enabled": bool(user.totp_enabled),
        "last_login_at": user.last_login_at.isoformat() if user.last_login_at else None,
        "last_device_type": user.last_device_type,
        "last_browser": user.last_browser,
        "last_seen_at": user.last_seen_at.isoformat() if user.last_seen_at else None,
        "last_ip_address": user.last_ip_address,
        "avatar_url": user.avatar_url,
        "store_id": str(user.store_id) if user.store_id else None,
    }, is_new_user


DELETE_ACL_ROLE = "owner"


async def delete_own_account(
    *,
    session,
    user_id: str,
    business_id: str,
    role_names: list[str],
    password: str,
    req,
    jti: str | None = None,
    token_ttl: int | None = None,
):
    """Permanently delete the tenant owner's business and all its data.

    Only the owner may call this. When the owner registered with an email
    account, the password must be supplied as confirmation (social-only
    accounts confirm by being authenticated).

    The sweep walks every mapped table that owns a ``tenant_id`` column,
    deleting tenant-scoped rows child-first (so foreign keys are satisfied
    as we go), then removes the tenant row itself. Refresh sessions and the
    caller's access token are revoked afterwards.
    """
    from app.common.db.session import set_rls_context
    from app.core.security import verify_password
    from app.identity.models import User as IdUser
    from app.tenancy.models import Tenant

    from app.common.tenant_sweep import sweep_tenant_data

    if DELETE_ACL_ROLE not in role_names:
        raise AuthError(
            "Only the business owner can delete the account",
            "not_owner",
        )

    result = await session.execute(select(IdUser).where(IdUser.id == UUID(user_id)))
    user = result.scalar_one_or_none()
    if not user:
        raise AuthError("Account not found", "not_found")

    if user.password_hash:
        if not password:
            raise AuthError(
                "Confirm your password to delete the account", "password_required"
            )
        if not verify_password(password, user.password_hash):
            raise AuthError("Incorrect password", "invalid_password")

    # Capture the tenant's user ids so their cached refresh sessions can be
    # revoked after the rows are gone.
    member_result = await session.execute(
        select(IdUser.id).where(IdUser.tenant_id == UUID(business_id))
    )
    member_ids = [str(uid) for uid in member_result.scalars().all()]

    await set_rls_context(session, user_id, business_id, DELETE_ACL_ROLE)

    # Delete tenant-scoped rows child-first across every mapped table that
    # carries tenant_id, then drop the tenant record itself.
    await sweep_tenant_data(session, business_id)

    # Write the deletion audit entry after the sweep so it survives.
    await log_auth_event(
        session,
        AuthAuditLog(
            user_id=str(user.id),
            tenant_id=business_id,
            action="account_deleted",
            ip_address=_ip(req),
            user_agent=req.headers.get("user-agent", ""),
            details=json.dumps({"email": user.email}),
        ),
    )

    # Revoke refresh sessions for every member and blacklist the caller's
    # access token. Cache revocation is safe to run before the transaction
    # commits — if the DB write fails the users simply re-register sessions.
    for uid in member_ids:
        await revoke_all_sessions(uid)
    if jti:
        await blacklist_token(jti, token_ttl or 0)
