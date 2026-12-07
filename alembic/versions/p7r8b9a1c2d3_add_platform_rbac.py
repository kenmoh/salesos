"""Add normalized platform roles and permissions."""

from datetime import UTC, datetime
from typing import Sequence, Union
from uuid import NAMESPACE_URL, UUID, uuid5

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision: str = "p7r8b9a1c2d3"
down_revision: Union[str, None] = "f46a1dc9b20e"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


PERMISSION_CATALOG = (
    ("platform:tenants:read", "tenants", "read", "View platform tenant information"),
    ("platform:tenants:create", "tenants", "create", "Create platform tenants"),
    ("platform:tenants:update", "tenants", "update", "Update or change tenant status"),
    ("platform:tenants:delete", "tenants", "delete", "Delete platform tenants"),
    ("platform:tenant_users:read", "tenant_users", "read", "View tenant users"),
    ("platform:tenant_users:manage", "tenant_users", "manage", "Manage tenant users"),
    ("platform:tenant_notes:manage", "tenant_notes", "manage", "Manage tenant notes"),
    ("platform:tenant_tags:manage", "tenant_tags", "manage", "Manage tenant tags"),
    ("platform:data_requests:manage", "data_requests", "manage", "Manage tenant data requests"),
    ("platform:analytics:read", "analytics", "read", "View platform analytics"),
    ("platform:audit:read", "audit", "read", "View platform audit records"),
    ("platform:messages:read", "messages", "read", "View contact messages"),
    ("platform:messages:manage", "messages", "manage", "Update contact message status"),
    ("platform:waitlist:read", "waitlist", "read", "View waitlist signups"),
    ("platform:waitlist:manage", "waitlist", "manage", "Update waitlist signup status"),
    ("platform:billing:read", "billing", "read", "View billing and fee information"),
    ("platform:billing:manage", "billing", "manage", "Manage platform billing settings"),
    ("platform:admins:read", "admins", "read", "View platform administrator accounts"),
    ("platform:admins:create", "admins", "create", "Create platform administrator accounts"),
    ("platform:admins:update", "admins", "update", "Update platform administrator accounts"),
    ("platform:admins:block", "admins", "block", "Block or unblock platform administrator accounts"),
    ("platform:admins:delete", "admins", "delete", "Delete platform administrator accounts"),
    (
        "platform:admins:sessions_revoke",
        "admins",
        "sessions_revoke",
        "Revoke platform administrator sessions",
    ),
    (
        "platform:admins:password_reset",
        "admins",
        "password_reset",
        "Reset a platform administrator password",
    ),
)


SYSTEM_ROLE_PERMISSIONS = {
    "readonly": frozenset(
        {
            "platform:tenants:read",
            "platform:tenant_users:read",
            "platform:analytics:read",
            "platform:audit:read",
            "platform:messages:read",
            "platform:waitlist:read",
            "platform:billing:read",
            "platform:admins:read",
        }
    ),
    "support": frozenset(
        {
            "platform:tenants:read",
            "platform:tenant_users:read",
            "platform:tenant_users:manage",
            "platform:tenant_notes:manage",
            "platform:tenant_tags:manage",
            "platform:data_requests:manage",
            "platform:analytics:read",
            "platform:audit:read",
            "platform:messages:read",
            "platform:messages:manage",
            "platform:waitlist:read",
            "platform:waitlist:manage",
            "platform:billing:read",
            "platform:admins:read",
        }
    ),
    "admin": frozenset(
        {
            "platform:tenants:read",
            "platform:tenants:create",
            "platform:tenants:update",
            "platform:tenants:delete",
            "platform:tenant_users:read",
            "platform:tenant_users:manage",
            "platform:tenant_notes:manage",
            "platform:tenant_tags:manage",
            "platform:data_requests:manage",
            "platform:analytics:read",
            "platform:audit:read",
            "platform:messages:read",
            "platform:messages:manage",
            "platform:waitlist:read",
            "platform:waitlist:manage",
            "platform:billing:read",
            "platform:billing:manage",
            "platform:admins:read",
            "platform:admins:create",
            "platform:admins:update",
            "platform:admins:block",
            "platform:admins:sessions_revoke",
        }
    ),
    "super_admin": frozenset(row[0] for row in PERMISSION_CATALOG),
}


def _stable_id(kind: str, name: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"storeflow-platform-rbac:{kind}:{name}")


def _legacy_role_name(role_name: str | None) -> str:
    return role_name or "legacy_unassigned"


def _role_names_for_migration(legacy_roles: list[str | None]) -> set[str]:
    return set(SYSTEM_ROLE_PERMISSIONS) | {_legacy_role_name(role) for role in legacy_roles}


def upgrade() -> None:
    op.create_table(
        "platform_roles",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=50), nullable=False),
        sa.Column("description", sa.String(length=255), nullable=True),
        sa.Column("is_system", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name", name="uq_platform_roles_name"),
    )
    op.create_table(
        "platform_permissions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("key", sa.String(length=100), nullable=False),
        sa.Column("resource", sa.String(length=60), nullable=False),
        sa.Column("action", sa.String(length=40), nullable=False),
        sa.Column("description", sa.String(length=255), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("key", name="uq_platform_permissions_key"),
        sa.UniqueConstraint(
            "resource", "action", name="uq_platform_permissions_resource_action"
        ),
    )
    op.create_index(
        "ix_platform_permissions_resource", "platform_permissions", ["resource"], unique=False
    )
    op.create_table(
        "platform_role_permissions",
        sa.Column("role_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("permission_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["permission_id"], ["platform_permissions.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["role_id"], ["platform_roles.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("role_id", "permission_id"),
    )
    op.create_table(
        "platform_admin_roles",
        sa.Column("admin_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("role_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("assigned_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["admin_id"], ["platform_admins.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["assigned_by"], ["platform_admins.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["role_id"], ["platform_roles.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("admin_id", "role_id"),
    )
    op.create_index(
        "ix_platform_admin_roles_role_id", "platform_admin_roles", ["role_id"], unique=False
    )

    bind = op.get_bind()
    now = datetime.now(UTC)
    legacy_admins = bind.execute(sa.text("SELECT id, role FROM platform_admins ORDER BY id")).all()
    role_names = _role_names_for_migration([row.role for row in legacy_admins])

    role_table = sa.table(
        "platform_roles",
        sa.column("id", postgresql.UUID(as_uuid=True)),
        sa.column("name", sa.String()),
        sa.column("description", sa.String()),
        sa.column("is_system", sa.Boolean()),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("updated_at", sa.DateTime(timezone=True)),
    )
    role_ids = {name: _stable_id("role", name) for name in role_names}
    op.bulk_insert(
        role_table,
        [
            {
                "id": role_ids[name],
                "name": name,
                "description": (
                    f"Built-in {name.replace('_', ' ')} platform role"
                    if name in SYSTEM_ROLE_PERMISSIONS
                    else "Migrated from an existing platform administrator role"
                ),
                "is_system": name in SYSTEM_ROLE_PERMISSIONS,
                "created_at": now,
                "updated_at": now,
            }
            for name in sorted(role_names)
        ],
    )

    permission_table = sa.table(
        "platform_permissions",
        sa.column("id", postgresql.UUID(as_uuid=True)),
        sa.column("key", sa.String()),
        sa.column("resource", sa.String()),
        sa.column("action", sa.String()),
        sa.column("description", sa.String()),
    )
    permission_ids = {row[0]: _stable_id("permission", row[0]) for row in PERMISSION_CATALOG}
    op.bulk_insert(
        permission_table,
        [
            {
                "id": permission_ids[key],
                "key": key,
                "resource": resource,
                "action": action,
                "description": description,
            }
            for key, resource, action, description in PERMISSION_CATALOG
        ],
    )

    role_permission_table = sa.table(
        "platform_role_permissions",
        sa.column("role_id", postgresql.UUID(as_uuid=True)),
        sa.column("permission_id", postgresql.UUID(as_uuid=True)),
    )
    op.bulk_insert(
        role_permission_table,
        [
            {"role_id": role_ids[role], "permission_id": permission_ids[key]}
            for role, keys in SYSTEM_ROLE_PERMISSIONS.items()
            for key in sorted(keys)
        ],
    )

    admin_role_table = sa.table(
        "platform_admin_roles",
        sa.column("admin_id", postgresql.UUID(as_uuid=True)),
        sa.column("role_id", postgresql.UUID(as_uuid=True)),
        sa.column("assigned_by", postgresql.UUID(as_uuid=True)),
        sa.column("assigned_at", sa.DateTime(timezone=True)),
    )
    op.bulk_insert(
        admin_role_table,
        [
            {
                "admin_id": row.id,
                "role_id": role_ids[_legacy_role_name(row.role)],
                "assigned_by": None,
                "assigned_at": now,
            }
            for row in legacy_admins
        ],
    )


def downgrade() -> None:
    op.drop_index("ix_platform_admin_roles_role_id", table_name="platform_admin_roles")
    op.drop_table("platform_admin_roles")
    op.drop_table("platform_role_permissions")
    op.drop_index("ix_platform_permissions_resource", table_name="platform_permissions")
    op.drop_table("platform_permissions")
    op.drop_table("platform_roles")