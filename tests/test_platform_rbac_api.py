"""Platform role management and account deletion safeguards."""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.core.platform_deps import PlatformUserData
from app.platform.access import PlatformAccess
from app.platform.models import (
    PlatformPermission,
    PlatformRole,
    PlatformRolePermission,
)
from app.platform.management import remove_tenant_tag
from app.platform.routes import (
    PlatformRoleCreateRequest,
    PlatformRolePermissionsRequest,
    PlatformRoleUpdateRequest,
    _replace_platform_admin_roles,
    create_platform_role,
    delete_admin,
    delete_platform_role,
    require_super_admin,
    replace_platform_role_permissions,
    update_platform_role,
)


def _context(admin_id=None, roles=("super_admin",), permissions=()):
    user = PlatformUserData(
        {
            "sub": str(admin_id or uuid4()),
            "role": roles[0] if roles else "",
            "perms": [],
            "jti": "test-jti",
            "exp": 1,
        }
    )
    user.set_access(list(roles), list(permissions))
    session = MagicMock()
    session.add = MagicMock()
    session.add_all = MagicMock()
    session.flush = AsyncMock()
    session.delete = AsyncMock()
    return MagicMock(user=user, session=session)


def test_role_management_rejects_non_super_admin():
    ctx = _context(roles=("admin",), permissions=("platform:admins:create",))

    with pytest.raises(HTTPException) as error:
        require_super_admin(ctx)

    assert error.value.status_code == 403


@pytest.mark.asyncio
async def test_tag_removal_uses_granted_permission_instead_of_fixed_role():
    ctx = _context(
        roles=("readonly",), permissions=("platform:tenant_tags:manage",)
    )
    result = MagicMock()
    result.scalar_one_or_none.return_value = MagicMock()
    ctx.session.execute = AsyncMock(return_value=result)

    with patch("app.platform.audit.log_platform_audit", new_callable=AsyncMock):
        await remove_tenant_tag("tenant-id", "priority", MagicMock(), ctx)

    ctx.session.delete.assert_awaited_once()


@pytest.mark.asyncio
async def test_custom_role_creation_is_audited_and_not_system_role():
    ctx = _context()
    ctx.session.scalar = AsyncMock(return_value=None)

    with patch("app.platform.audit.log_platform_audit", new_callable=AsyncMock) as audit:
        await create_platform_role(
            PlatformRoleCreateRequest(name="tenant operations", description="Support tenants"),
            ctx,
        )

    created = ctx.session.add.call_args.args[0]
    assert created.name == "tenant operations"
    assert not created.is_system
    audit.assert_awaited_once()


@pytest.mark.asyncio
async def test_system_role_cannot_be_renamed():
    ctx = _context()
    role = PlatformRole(name="admin", description="Built in", is_system=True)
    role.id = uuid4()
    ctx.session.get = AsyncMock(return_value=role)

    with pytest.raises(HTTPException) as error:
        await update_platform_role(
            str(role.id), PlatformRoleUpdateRequest(name="custom admin"), ctx
        )

    assert error.value.status_code == 400
    assert role.name == "admin"


@pytest.mark.asyncio
async def test_assigned_custom_role_cannot_be_deleted():
    ctx = _context()
    role = PlatformRole(name="tenant operations", description=None, is_system=False)
    role.id = uuid4()
    ctx.session.get = AsyncMock(return_value=role)
    query_result = MagicMock()
    query_result.scalar.return_value = 1
    ctx.session.execute = AsyncMock(return_value=query_result)

    with pytest.raises(HTTPException) as error:
        await delete_platform_role(str(role.id), ctx)

    assert error.value.status_code == 409
    assert not ctx.session.delete.await_count


@pytest.mark.asyncio
async def test_super_admin_role_cannot_be_assigned_to_an_account():
    ctx = _context()
    admin = MagicMock(id=uuid4())

    with pytest.raises(HTTPException) as error:
        await _replace_platform_admin_roles(ctx, admin, ["super_admin"])

    assert error.value.status_code == 400


@pytest.mark.asyncio
async def test_multiple_role_assignment_records_actor_and_union_inputs():
    target_id = uuid4()
    actor_id = uuid4()
    ctx = _context(admin_id=actor_id)
    admin = MagicMock(id=target_id)
    admin.role = "readonly"
    admin_role = MagicMock(id=uuid4(), name="admin")
    support_role = MagicMock(id=uuid4(), name="support")
    old_assignment = MagicMock(role_id=uuid4())
    roles_result = MagicMock()
    roles_result.scalars.return_value.all.return_value = [admin_role, support_role]
    assignments_result = MagicMock()
    assignments_result.scalars.return_value.all.return_value = [old_assignment]
    ctx.session.execute = AsyncMock(side_effect=[roles_result, assignments_result])

    with (
        patch(
            "app.platform.routes.resolve_platform_access",
            AsyncMock(return_value=PlatformAccess(roles=("readonly",), permissions=())),
        ),
        patch("app.platform.audit.log_platform_audit", new_callable=AsyncMock) as audit,
    ):
        assigned = await _replace_platform_admin_roles(ctx, admin, ["support", "admin"])

    assert assigned == ["admin", "support"]
    assert admin.role == "admin"
    ctx.session.delete.assert_awaited_once_with(old_assignment)
    assignments = ctx.session.add_all.call_args.args[0]
    assert {assignment.role_id for assignment in assignments} == {
        admin_role.id,
        support_role.id,
    }
    assert all(assignment.assigned_by == actor_id for assignment in assignments)
    audit.assert_awaited_once()


@pytest.mark.asyncio
async def test_permission_replacement_preserves_existing_grants_and_adds_new_grants():
    ctx = _context()
    role = PlatformRole(name="custom_ops", description=None, is_system=False)
    role.id = uuid4()
    read_permission = PlatformPermission(
        key="platform:tenants:read", resource="tenants", action="read"
    )
    read_permission.id = uuid4()
    message_permission = PlatformPermission(
        key="platform:messages:manage", resource="messages", action="manage"
    )
    message_permission.id = uuid4()
    existing_assignment = PlatformRolePermission(
        role_id=role.id, permission_id=read_permission.id
    )
    known_result = MagicMock()
    known_result.scalars.return_value.all.return_value = [
        "platform:tenants:read",
        "platform:messages:manage",
    ]
    existing_result = MagicMock()
    existing_result.scalars.return_value.all.return_value = [existing_assignment]
    current_permission_result = MagicMock()
    current_permission_result.all.return_value = [
        (read_permission.id, "platform:tenants:read")
    ]
    requested_result = MagicMock()
    requested_result.scalars.return_value.all.return_value = [
        read_permission,
        message_permission,
    ]
    ctx.session.execute = AsyncMock(
        side_effect=[known_result, existing_result, current_permission_result, requested_result]
    )
    ctx.session.get = AsyncMock(return_value=role)

    with patch("app.platform.audit.log_platform_audit", new_callable=AsyncMock) as audit:
        result = await replace_platform_role_permissions(
            str(role.id),
            PlatformRolePermissionsRequest(
                permissions=["platform:tenants:read", "platform:messages:manage"]
            ),
            ctx,
        )

    ctx.session.delete.assert_not_awaited()
    new_assignments = ctx.session.add_all.call_args.args[0]
    assert len(new_assignments) == 1
    assert new_assignments[0].permission_id == message_permission.id
    assert result["data"]["permissions"] == [
        "platform:messages:manage",
        "platform:tenants:read",
    ]
    audit.assert_awaited_once()


@pytest.mark.asyncio
async def test_platform_admin_delete_requires_grant():
    ctx = _context(roles=("readonly",), permissions=())
    ctx.session.execute = AsyncMock()

    with pytest.raises(HTTPException) as error:
        await delete_admin(str(uuid4()), ctx)

    assert error.value.status_code == 403
    ctx.session.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_platform_admin_with_delete_grant_can_delete_account():
    actor_id = uuid4()
    target_id = uuid4()
    ctx = _context(
        admin_id=actor_id,
        roles=("custom_ops",),
        permissions=("platform:admins:delete",),
    )
    target = MagicMock(id=target_id, email="blocked@sos.ng", status="disabled")
    query_result = MagicMock()
    query_result.scalar_one_or_none.return_value = target
    ctx.session.execute = AsyncMock(return_value=query_result)

    with (
        patch(
            "app.platform.routes.resolve_platform_access",
            AsyncMock(return_value=PlatformAccess(roles=("readonly",), permissions=())),
        ),
        patch("app.platform.audit.log_platform_audit", new_callable=AsyncMock) as audit,
        patch("app.core.security.revoke_all_sessions", new_callable=AsyncMock) as revoke,
    ):
        await delete_admin(str(target_id), ctx)

    ctx.session.delete.assert_awaited_once_with(target)
    revoke.assert_awaited_once_with(str(target_id))
    audit.assert_awaited_once()