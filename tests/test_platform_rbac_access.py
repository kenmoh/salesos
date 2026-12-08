"""Platform permission resolution and endpoint policy coverage."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from app.core.platform_deps import PlatformUserData
from app.platform.access import (
    PlatformAccess,
    assert_platform_permission,
    assert_super_admin,
    platform_identity_access,
    permission_for_platform_route,
    resolve_platform_access,
)
from app.platform.routes import router


def _result(values):
    result = MagicMock()
    result.scalars.return_value.all.return_value = values
    return result


@pytest.mark.asyncio
async def test_resolve_platform_access_unions_permissions_from_assigned_roles():
    session = MagicMock()
    session.execute = AsyncMock(
        side_effect=[
            _result(["admin", "support"]),
            _result(["platform:tenants:read", "platform:messages:manage"]),
        ]
    )

    access = await resolve_platform_access(session, "admin-id")

    assert access.roles == ("admin", "support")
    assert access.permissions == ("platform:tenants:read", "platform:messages:manage")
    assert not access.is_super_admin


@pytest.mark.asyncio
async def test_super_admin_access_loads_entire_catalog():
    session = MagicMock()
    session.execute = AsyncMock(
        side_effect=[
            _result(["admin", "super_admin"]),
            _result(["platform:admins:delete", "platform:billing:manage"]),
        ]
    )

    access = await resolve_platform_access(session, "root-id")

    assert access.is_super_admin
    assert access.permissions == ("platform:admins:delete", "platform:billing:manage")


def test_platform_user_ignores_wildcard_from_token_and_uses_resolved_grants():
    user = PlatformUserData({"sub": "admin-id", "role": "admin", "perms": ["platform:*"], "jti": "jti", "exp": 1})

    assert not user.has_perm("platform:tenants:delete")
    user.set_access(["support", "custom"], ["platform:messages:manage"])
    assert user.roles == ["support", "custom"]
    assert user.has_perm("platform:messages:manage")
    assert not user.has_perm("platform:tenants:delete")


def test_identity_access_payload_is_consistent_for_login_and_auth_me():
    access = PlatformAccess(
        roles=("admin", "support"),
        permissions=("platform:admins:create", "platform:tenants:read"),
    )

    assert platform_identity_access(access.roles, access.permissions) == {
        "role": "admin",
        "roles": ["admin", "support"],
        "permissions": ["platform:admins:create", "platform:tenants:read"],
    }


def test_permission_assertions_apply_super_admin_override():
    user = PlatformUserData(
        {"sub": "admin-id", "role": "admin", "perms": [], "jti": "jti", "exp": 1}
    )
    user.set_access(["admin"], [])
    with pytest.raises(HTTPException) as error:
        assert_platform_permission(MagicMock(user=user), "platform:tenants:delete")
    assert error.value.status_code == 403

    user.set_access(["super_admin"], [])
    assert_platform_permission(MagicMock(user=user), "platform:tenants:delete")
    assert_super_admin(MagicMock(user=user))


def test_every_wildcard_guarded_route_maps_to_a_platform_permission():
    unmapped = []
    for route in router.routes:
        for dependency in route.dependencies:
            if getattr(dependency.dependency, "required_permission", None) != "platform:*":
                continue
            for method in route.methods:
                permission = permission_for_platform_route(method, route.path)
                if permission is None and not (
                    method == "PATCH" and route.path == "/platform/admins/{admin_id}"
                ):
                    unmapped.append(f"{method} {route.path}")
    assert unmapped == []


def test_platform_management_router_imports_with_grant_guards():
    from app.platform import management

    assert management.router.prefix == "/platform"