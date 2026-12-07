from typing import Annotated, AsyncGenerator

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import ExpiredSignatureError, JWTError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import decode_access_token, is_token_blacklisted
from app.platform.access import permission_for_platform_route, resolve_platform_access
from app.platform.models import PlatformAdmin

bearer = HTTPBearer(auto_error=False)


class PlatformUserData:
    def __init__(self, payload: dict):
        self.admin_id = payload["sub"]
        self.role = payload.get("role", "")
        self.roles: list[str] = []
        self.permissions: list[str] = []
        self.is_super_admin = False
        self.jti = payload["jti"]
        self.exp = payload["exp"]

    def set_access(self, roles: list[str], permissions: list[str]) -> None:
        self.roles = roles
        self.permissions = permissions
        self.is_super_admin = "super_admin" in roles
        self.role = "super_admin" if self.is_super_admin else (roles[0] if roles else "")

    def has_perm(self, perm: str) -> bool:
        return self.is_super_admin or perm in self.permissions


class PlatformContext:
    def __init__(self, user: PlatformUserData, session: AsyncSession):
        self.user = user
        self.session = session


async def get_platform_context(
    request: Request,
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> AsyncGenerator[PlatformContext, None]:
    unauth = HTTPException(
        status.HTTP_401_UNAUTHORIZED,
        "Platform authentication required",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if not creds:
        raise unauth
    try:
        payload = decode_access_token(creds.credentials)
    except ExpiredSignatureError:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Token expired",
            headers={"WWW-Authenticate": "Bearer"},
        )
    except JWTError:
        raise unauth

    if payload.get("type") != "access" or payload.get("bid") != "platform":
        raise unauth
    if await is_token_blacklisted(payload.get("jti", "")):
        raise unauth

    user = PlatformUserData(payload)
    request.state.admin_id = user.admin_id

    from app.common.bridge import _get_shared_engine
    from sqlalchemy.ext.asyncio import async_sessionmaker
    engine = _get_shared_engine()
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        async with session.begin():
            result = await session.execute(
                select(PlatformAdmin).where(PlatformAdmin.id == user.admin_id)
            )
            admin = result.scalar_one_or_none()
            if not admin or admin.status != "active":
                raise HTTPException(
                    status.HTTP_403_FORBIDDEN, "Platform admin account is inactive or not found"
                )

            access = await resolve_platform_access(session, admin.id)
            user.set_access(list(access.roles), list(access.permissions))

            yield PlatformContext(user, session)


PlatformDep = Annotated[PlatformContext, Depends(get_platform_context)]


def require_platform_permission(perm: str):
    async def guard(ctx: PlatformDep, request: Request):
        required_permission = perm
        if perm == "platform:*":
            route = request.scope.get("route")
            route_path = getattr(route, "path", request.url.path)
            required_permission = permission_for_platform_route(request.method, route_path)
            if required_permission is None:
                if ctx.user.is_super_admin or (
                    request.method == "PATCH" and route_path == "/platform/admins/{admin_id}"
                ):
                    return
                raise HTTPException(
                    status.HTTP_403_FORBIDDEN,
                    "No platform permission is configured for this endpoint",
                )
        if not ctx.user.has_perm(required_permission):
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                f"Permission denied: '{required_permission}'",
            )

    guard.required_permission = perm
    return guard
