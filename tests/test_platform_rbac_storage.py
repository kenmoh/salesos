"""Platform RBAC persistence keeps its schema separate from tenant RBAC."""

import importlib.util
from pathlib import Path

from app.platform.models import (
    PlatformAdminRole,
    PlatformPermission,
    PlatformRole,
    PlatformRolePermission,
)


def _load_migration():
    migration_path = (
        Path(__file__).parents[1]
        / "alembic"
        / "versions"
        / "p7r8b9a1c2d3_add_platform_rbac.py"
    )
    spec = importlib.util.spec_from_file_location("platform_rbac_migration", migration_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_platform_rbac_models_use_isolated_tables_and_relational_constraints():
    assert PlatformRole.__tablename__ == "platform_roles"
    assert PlatformPermission.__tablename__ == "platform_permissions"
    assert PlatformRolePermission.__tablename__ == "platform_role_permissions"
    assert PlatformAdminRole.__tablename__ == "platform_admin_roles"

    role_unique_names = {
        constraint.name
        for constraint in PlatformRole.__table__.constraints
        if constraint.__class__.__name__ == "UniqueConstraint"
    }
    permission_unique_names = {
        constraint.name
        for constraint in PlatformPermission.__table__.constraints
        if constraint.__class__.__name__ == "UniqueConstraint"
    }
    assert "uq_platform_roles_name" in role_unique_names
    assert "uq_platform_permissions_key" in permission_unique_names
    assert "uq_platform_permissions_resource_action" in permission_unique_names

    role_permission_targets = {
        foreign_key.target_fullname
        for foreign_key in PlatformRolePermission.__table__.foreign_keys
    }
    admin_role_targets = {
        (foreign_key.parent.name, foreign_key.target_fullname, foreign_key.ondelete)
        for foreign_key in PlatformAdminRole.__table__.foreign_keys
    }
    assert role_permission_targets == {
        "platform_roles.id",
        "platform_permissions.id",
    }
    assert ("admin_id", "platform_admins.id", "CASCADE") in admin_role_targets
    assert ("role_id", "platform_roles.id", "RESTRICT") in admin_role_targets
    assert ("assigned_by", "platform_admins.id", "SET NULL") in admin_role_targets


def test_migration_seeds_scoped_permissions_and_legacy_role_grants():
    migration = _load_migration()
    permission_keys = {row[0] for row in migration.PERMISSION_CATALOG}

    assert all(key.startswith("platform:") for key in permission_keys)
    assert "platform:roles:manage" not in permission_keys
    assert {
        "platform:admins:create",
        "platform:admins:update",
        "platform:admins:block",
        "platform:admins:delete",
    } <= permission_keys
    assert set(migration.SYSTEM_ROLE_PERMISSIONS) == {
        "super_admin",
        "admin",
        "support",
        "readonly",
    }
    assert all(keys <= permission_keys for keys in migration.SYSTEM_ROLE_PERMISSIONS.values())
    assert migration.SYSTEM_ROLE_PERMISSIONS["readonly"] <= migration.SYSTEM_ROLE_PERMISSIONS[
        "support"
    ]
    assert migration.SYSTEM_ROLE_PERMISSIONS["support"] <= migration.SYSTEM_ROLE_PERMISSIONS[
        "admin"
    ]
    assert migration.SYSTEM_ROLE_PERMISSIONS["admin"] <= migration.SYSTEM_ROLE_PERMISSIONS[
        "super_admin"
    ]
    assert "platform:admins:password_reset" not in migration.SYSTEM_ROLE_PERMISSIONS["admin"]
    assert "platform:admins:block" in migration.SYSTEM_ROLE_PERMISSIONS["admin"]
    assert "platform:admins:delete" not in migration.SYSTEM_ROLE_PERMISSIONS["admin"]
    assert "platform:billing:manage" in migration.SYSTEM_ROLE_PERMISSIONS["admin"]
    assert "platform:billing:manage" not in migration.SYSTEM_ROLE_PERMISSIONS["support"]
    assert migration._legacy_role_name("support") == "support"
    assert migration._legacy_role_name("custom_role") == "custom_role"
    assert migration._legacy_role_name(None) == "legacy_unassigned"
    assert migration._role_names_for_migration(["admin", "custom_role", None]) == {
        "super_admin",
        "admin",
        "support",
        "readonly",
        "custom_role",
        "legacy_unassigned",
    }