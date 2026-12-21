"""Resolve and enforce persisted platform role grants."""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import HTTPException, status
from sqlalchemy import distinct, select

from app.platform.models import (
    PlatformAdminRole,
    PlatformPermission,
    PlatformRole,
    PlatformRolePermission,
)


def permission_for_platform_route(method: str, path: str) -> str | None:
    """Map a platform route to its resource/action grant."""
    method = method.upper()

    if (
        path.endswith("/audit-trail")
        or path in ("/platform/audit", "/platform/audit-log")
        or path.startswith("/platform/audit/")
        or path.endswith("/status-history")
    ):
        return "platform:audit:read"
    if path == "/platform/analytics" or path.startswith("/platform/analytics/"):
        return "platform:analytics:read"
    if path.startswith("/platform/export/"):
        return "platform:billing:read"
    if path.startswith("/platform/tenant-notes") or "/tenant-notes" in path:
        return "platform:tenant_notes:manage"
    if path.startswith("/platform/tenant-tags") or "/tenant-tags" in path:
        return "platform:tenant_tags:manage"
    if path.startswith("/platform/data-requests") or "/data-requests" in path:
        return "platform:data_requests:manage"
    if path.startswith("/platform/tenants/") and "/billing" in path:
        return "platform:billing:read" if method == "GET" else "platform:billing:manage"
    if path.startswith("/platform/tenants/") and "/impersonate" in path:
        return "platform:tenant_users:manage"
    if path.startswith("/platform/admins"):
        if path.endswith("/reset-password"):
            return "platform:admins:password_reset"
        if path.endswith("/revoke-sessions"):
            return "platform:admins:sessions_revoke"
        if path == "/platform/admins":
            return {
                "GET": "platform:admins:read",
                "POST": "platform:admins:create",
            }.get(method)
        if path.endswith("/roles"):
            return None
        if method == "GET":
            return "platform:admins:read"
        if method == "DELETE":
            return "platform:admins:delete"
        return None
    if path.startswith("/platform/tenants"):
        if any(segment in path for segment in ("/notes", "/tenant-notes")):
            return "platform:tenant_notes:manage"
        if any(segment in path for segment in ("/tags", "/tenant-tags")):
            return "platform:tenant_tags:manage"
        if "/data-requests" in path:
            return "platform:data_requests:manage"
        if any(segment in path for segment in ("/employees", "/users")):
            return (
                "platform:tenant_users:read"
                if method == "GET"
                else "platform:tenant_users:manage"
            )
        if path == "/platform/tenants":
            return {
                "GET": "platform:tenants:read",
                "POST": "platform:tenants:create",
            }.get(method)
        if path == "/platform/tenants/{tenant_id}":
            return {
                "GET": "platform:tenants:read",
                "PATCH": "platform:tenants:update",
                "DELETE": "platform:tenants:delete",
            }.get(method)
        return "platform:tenants:read" if method == "GET" else None
    if path.startswith("/platform/users"):
        return "platform:tenant_users:read" if method == "GET" else "platform:tenant_users:manage"
    if path.startswith("/platform/contact/"):
        return "platform:messages:read" if method == "GET" else "platform:messages:manage"
    if path.startswith("/platform/feedback"):
        return "platform:messages:read" if method == "GET" else "platform:messages:manage"
    if path.startswith("/platform/waitlist/"):
        return "platform:waitlist:read" if method == "GET" else "platform:waitlist:manage"
    if path.startswith("/platform/commissions") or path.startswith("/platform/fee-ledger"):
        return "platform:billing:read" if method == "GET" else "platform:billing:manage"
    if (
        path.startswith("/platform/subaccounts")
        or path.startswith("/platform/billing")
        or path.startswith("/platform/settings")
    ):
        return "platform:billing:read" if method == "GET" else "platform:billing:manage"
    return None


@dataclass(frozen=True)
class PlatformAccess:
    roles: tuple[str, ...]
    permissions: tuple[str, ...]

    @property
    def is_super_admin(self) -> bool:
        return "super_admin" in self.roles


def platform_identity_access(roles: tuple[str, ...], permissions: tuple[str, ...]) -> dict:
    role_names = list(roles)
    return {
        "role": "super_admin" if "super_admin" in role_names else (role_names[0] if role_names else ""),
        "roles": role_names,
        "permissions": list(permissions),
    }


async def resolve_platform_access(session, admin_id) -> PlatformAccess:
    """Return current roles and the union of their platform grants."""
    role_names = (
        await session.execute(
            select(distinct(PlatformRole.name))
            .join(PlatformAdminRole, PlatformAdminRole.role_id == PlatformRole.id)
            .where(PlatformAdminRole.admin_id == admin_id)
            .order_by(PlatformRole.name)
        )
    ).scalars().all()
    roles = tuple(sorted(set(role_names)))

    if "super_admin" in roles:
        permission_query = select(PlatformPermission.key).order_by(PlatformPermission.key)
    else:
        permission_query = (
            select(distinct(PlatformPermission.key))
            .join(
                PlatformRolePermission,
                PlatformRolePermission.permission_id == PlatformPermission.id,
            )
            .join(PlatformRole, PlatformRole.id == PlatformRolePermission.role_id)
            .join(PlatformAdminRole, PlatformAdminRole.role_id == PlatformRole.id)
            .where(PlatformAdminRole.admin_id == admin_id)
            .order_by(PlatformPermission.key)
        )
    permissions = (await session.execute(permission_query)).scalars().all()
    return PlatformAccess(roles=roles, permissions=tuple(permissions))


def assert_platform_permission(ctx, permission: str) -> None:
    """Raise 403 unless the current assignments grant ``permission``."""
    if not ctx.user.has_perm(permission):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            f"Permission denied: '{permission}'",
        )


def assert_super_admin(ctx) -> None:
    """Raise 403 unless the current account has the protected root role."""
    if not ctx.user.is_super_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Super admin required")
