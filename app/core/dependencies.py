from typing import Annotated, AsyncGenerator
from uuid import UUID

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import ExpiredSignatureError, JWTError
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.redis_client import cache_get, cache_set
from app.core.security import decode_access_token, is_token_blacklisted
from app.common.db.session import clear_rls_context, set_rls_context
from app.common.db.engine import set_current_tenant, reset_current_tenant
from app.identity.constants import (
    DELETED_USER_STATUS,
    OWNER_RANK,
    ROLE_RANKS,
    UNKNOWN_ROLE_RANK,
    USER_STATUS_CACHE_PREFIX,
)
from app.identity.models import Role, UserRole

bearer = HTTPBearer(auto_error=False)

TENANT_BLOCKED_STATUSES = frozenset({"suspended", "cancelled"})


async def assert_tenant_active(business_id: str | None) -> None:
    """Reject requests from suspended or cancelled businesses.

    A platform suspend must bite even on tokens issued beforehand: this PK
    lookup runs once per authenticated tenant request, on a short-lived
    pooled session. Cancelled is treated as gone-for-good, same gate.
    """
    if not business_id or business_id == "platform":
        return

    from app.tenancy.models import Tenant

    factory = _get_session_factory()
    for attempt in range(2):
        try:
            async with factory() as s:
                tenant_status = await s.scalar(
                    select(Tenant.status).where(Tenant.id == business_id)
                )
            break
        except DBAPIError as exc:
            if attempt == 1 or not exc.connection_invalidated:
                raise
            # Stale pooled connection killed server-side by Neon; the read
            # is side-effect free, so retry once on a fresh checkout.

    if tenant_status is not None and tenant_status in TENANT_BLOCKED_STATUSES:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            {
                "code": "tenant_suspended",
                "message": (
                    "This business account is currently suspended. "
                    "Contact support to have it reactivated."
                ),
            },
        )


async def assert_user_not_deleted(user_id: str | None) -> None:
    """Reject requests from an employee who has been removed.

    A soft deleted account keeps its row and its history, but it must lose
    access at once, including through a token that was already issued. The
    account status is cached in Redis for five minutes and the key is busted
    the moment the status changes, so the guard costs one cache read on the
    hot path and one short database read on a miss.
    """
    if not user_id:
        return

    key = f"{USER_STATUS_CACHE_PREFIX}{user_id}"
    account_status = await cache_get(key)
    if account_status is None:
        from app.identity.models import User

        factory = _get_session_factory()
        for attempt in range(2):
            try:
                async with factory() as s:
                    account_status = await s.scalar(
                        select(User.status).where(User.id == UUID(user_id))
                    )
                break
            except DBAPIError as exc:
                if attempt == 1 or not exc.connection_invalidated:
                    raise
                # A stale pooled connection was killed server side. The read
                # has no side effects, so one retry on a fresh checkout.
        account_status = account_status or "unknown"
        await cache_set(key, account_status, 300)

    if account_status == DELETED_USER_STATUS:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            {
                "code": "account_deleted",
                "message": (
                    "This account has been removed. "
                    "Ask your administrator to restore it."
                ),
            },
        )


async def get_cached_role_rank(
    user_id: str, business_id: str, session: AsyncSession | None = None
) -> int:
    """Return the user's highest role rank, cached in Redis for 5 minutes.

    Pass ``session`` to reuse an existing one; otherwise a short-lived session
    is opened only on a cache miss. Tenant GUCs are always set — ``roles`` is
    FORCE ROW LEVEL SECURITY, so the lookup needs the user's business context.
    """
    key = f"sm:role_rank:{user_id}"
    cached = await cache_get(key)
    if cached is not None:
        return int(cached)

    async def _lookup(s: AsyncSession) -> int:
        result = await s.execute(
            select(Role.rank)
            .join(UserRole, UserRole.role_id == Role.id)
            .where(UserRole.user_id == UUID(user_id))
            .order_by(Role.rank.desc())
            .limit(1)
        )
        rank = result.scalar_one_or_none() or 0
        await cache_set(key, str(rank), 300)
        return rank

    if session is not None:
        return await _lookup(session)

    factory = _get_session_factory()
    for attempt in range(2):
        try:
            async with factory() as s:
                async with s.begin():
                    await set_rls_context(s, user_id, business_id, "")
                    return await _lookup(s)
        except DBAPIError as exc:
            if attempt == 1 or not exc.connection_invalidated:
                raise
            # Stale pooled connection killed server-side by Neon; the read
            # below is side-effect free, so retry once on a fresh checkout.


def _roles_from_payload(payload: dict) -> list[str]:
    """Read the roles a token grants.

    The ``roles`` claim is the source of truth, but tokens minted before it
    existed carry only the joined ``role`` string, and those are still valid
    until they expire. Splitting the string keeps a signed-in session working
    across a deploy instead of silently losing every role check.
    """
    roles = payload.get("roles")
    if isinstance(roles, list) and roles:
        return [str(role) for role in roles if role]
    return [role.strip() for role in str(payload.get("role", "")).split(",") if role.strip()]


def _require_tenant_business_id(business_id: str | None) -> None:
    try:
        UUID(business_id or "")
    except (AttributeError, TypeError, ValueError):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Tenant-scoped authentication required",
        ) from None


class TokenData:
    def __init__(self, payload: dict):
        self.user_id = payload["sub"]
        self.business_id = payload["bid"]
        # ``role`` stays the comma-joined string: it is what the login response
        # and the audit trail display, and changing its shape would invalidate
        # every client reading it. Membership checks go through ``roles``.
        self.role = payload["role"]
        self.roles: list[str] = _roles_from_payload(payload)
        self.permissions: list[str] = payload.get("perms", [])
        self.jti = payload["jti"]
        self.exp = payload["exp"]
        # Set on impersonation tokens. ``read_only`` lets the tenant guards
        # reject every non-read permission without a second token type.
        self.impersonated_by = payload.get("impersonated_by")
        self.read_only = bool(payload.get("read_only"))

    @property
    def primary_role(self) -> str:
        """The highest ranked role, for display."""
        return self.roles[0] if self.roles else self.role

    def has_perm(self, perm: str) -> bool:
        if perm not in self.permissions:
            return False
        if self.read_only and not perm.endswith((":read", ":view", ":list")):
            return False
        return True

    def has_role(self, *roles: str) -> bool:
        """True when the token holds any of ``roles``.

        A user can hold several roles at once, so this is a membership test
        rather than an equality check. Comparing the whole joined string meant
        every multi-role user failed every role check — a manager who was also a
        cashier was neither.
        """
        return any(role in roles for role in self.roles)

    async def min_role(self, session: AsyncSession | None = None, role: str = "") -> bool:
        max_rank = await get_cached_role_rank(self.user_id, self.business_id, session)
        return max_rank >= ROLE_RANKS.get(role, UNKNOWN_ROLE_RANK)


class TenantContext:
    """Per-request auth context.

    ``session`` is populated only when the route depends on
    ``DbTenantDep``/``get_tenant_db_context``. Session-less routes (the common
    case) never open a DB connection.
    """

    def __init__(self, user: TokenData, session: AsyncSession | None = None):
        self.user = user
        self.session = session


def _get_session_factory():
    """Return a session factory using the shared engine."""
    from app.common.bridge import _get_shared_engine
    from sqlalchemy.ext.asyncio import async_sessionmaker

    engine = _get_shared_engine()
    return async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    factory = _get_session_factory()
    async with factory() as session:
        async with session.begin():
            yield session


async def _authenticate(
    creds: HTTPAuthorizationCredentials | None,
    unauth: HTTPException,
) -> TokenData:
    """Shared token validation for both tenant dependencies."""
    if not creds:
        raise unauth
    try:
        payload = decode_access_token(creds.credentials)
    except ExpiredSignatureError:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "Token expired", headers={"WWW-Authenticate": "Bearer"}
        )
    except JWTError:
        raise unauth
    if payload.get("type") != "access" or await is_token_blacklisted(payload.get("jti", "")):
        raise unauth
    return TokenData(payload)


async def get_tenant_context(
    request: Request,
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> AsyncGenerator[TenantContext, None]:
    """Authenticate the request WITHOUT opening a DB session.

    Sets request.state (consumed by the audit middleware) and the tenant
    ContextVars (consumed by ServiceDatabase.session() when bridge code runs).
    Use ``DbTenantDep`` instead when the route body needs ``ctx.session``.
    """
    unauth = HTTPException(
        status.HTTP_401_UNAUTHORIZED,
        "Authentication required",
        headers={"WWW-Authenticate": "Bearer"},
    )
    user = await _authenticate(creds, unauth)
    _require_tenant_business_id(user.business_id)
    request.state.user_id = user.user_id
    request.state.business_id = user.business_id
    await assert_tenant_active(user.business_id)
    await assert_user_not_deleted(user.user_id)
    tokens = set_current_tenant(user.user_id, user.business_id, user.role)
    try:
        yield TenantContext(user)
    finally:
        reset_current_tenant(tokens)


async def get_tenant_db_context(
    request: Request,
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> AsyncGenerator[TenantContext, None]:
    """Same as ``get_tenant_context`` plus a request-scoped DB session.

    Mirrors the historical lifecycle exactly: session with an open transaction,
    tenant GUCs set (required by FORCE ROW LEVEL SECURITY), committed/closed
    after the response. Tenant GUCs are transaction-local, so no explicit
    clear step is needed.
    """
    unauth = HTTPException(
        status.HTTP_401_UNAUTHORIZED,
        "Authentication required",
        headers={"WWW-Authenticate": "Bearer"},
    )
    user = await _authenticate(creds, unauth)
    _require_tenant_business_id(user.business_id)
    request.state.user_id = user.user_id
    request.state.business_id = user.business_id
    await assert_tenant_active(user.business_id)
    await assert_user_not_deleted(user.user_id)
    tokens = set_current_tenant(user.user_id, user.business_id, user.role)
    try:
        factory = _get_session_factory()
        reached_route = False
        for attempt in range(2):
            try:
                async with factory() as session:
                    async with session.begin():
                        await set_rls_context(session, user.user_id, user.business_id, user.role)
                        reached_route = True
                        try:
                            yield TenantContext(user, session)
                        finally:
                            await clear_rls_context(session)
                break
            except DBAPIError as exc:
                if reached_route or attempt == 1 or not exc.connection_invalidated:
                    raise
                # set_config hit a pooled connection Neon had already closed
                # server-side, before the route ran. The pool discards the
                # dead connection, so retry once with a fresh session. Never
                # retried after yield: the route must not run twice.
                reached_route = False
                continue
    finally:
        reset_current_tenant(tokens)


TenantDep = Annotated[TenantContext, Depends(get_tenant_context)]
DbTenantDep = Annotated[TenantContext, Depends(get_tenant_db_context)]


async def _current_user(ctx: TenantDep) -> TokenData:
    return ctx.user


CurrentUser = Annotated[TokenData, Depends(_current_user)]


def require_permission(perm: str):
    async def guard(ctx: TenantDep):
        if not ctx.user.has_perm(perm):
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"Permission denied: '{perm}'")

    return guard


def require_role(*roles: str):
    async def guard(ctx: TenantDep):
        if not ctx.user.has_role(*roles):
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"Role required: {' or '.join(roles)}")

    return guard


def require_min_role(minimum: str):
    async def guard(ctx: TenantDep):
        if not await ctx.user.min_role(role=minimum):
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"Minimum role: {minimum} or higher")

    return guard


async def require_owner(ctx: TenantDep) -> TenantContext:
    max_rank = await get_cached_role_rank(ctx.user.user_id, ctx.user.business_id)
    if max_rank < OWNER_RANK:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Owner or higher required")
    return ctx


async def require_price_override_enabled(ctx: TenantDep) -> None:
    """Reject a non-zero line override unless the owner enabled the feature.

    The flag lives in the tenant settings (``allow_price_override``) and is
    toggled only by the owner, so every role may reprice once it is on.
    """
    from app.tenancy.settings import is_price_override_enabled

    if not await is_price_override_enabled(ctx.user.business_id):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Price overrides are disabled. Ask the business owner to enable them in settings.",
        )
