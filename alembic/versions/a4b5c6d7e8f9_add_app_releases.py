"""Add app releases and their platform permissions.

Revision ID: a4b5c6d7e8f9
Revises: p7r8b9a1c2d3
Create Date: 2026-12-08
"""

from typing import Sequence, Union
from uuid import NAMESPACE_URL, UUID, uuid5

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a4b5c6d7e8f9"
down_revision: Union[str, None] = "p7r8b9a1c2d3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


RELEASE_PERMISSIONS = (
    ("platform:releases:read", "releases", "read", "View published mobile app releases"),
    (
        "platform:releases:manage",
        "releases",
        "manage",
        "Publish, edit, activate, and delete mobile app releases",
    ),
)


def _stable_id(kind: str, name: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"storeflow-platform-rbac:{kind}:{name}")


def upgrade() -> None:
    op.create_table(
        "app_releases",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("platform", sa.String(length=16), nullable=False),
        sa.Column("version_name", sa.String(length=32), nullable=False),
        sa.Column("version_code", sa.Integer(), nullable=False),
        sa.Column("minimum_version_code", sa.Integer(), nullable=False),
        sa.Column("release_notes", sa.Text(), nullable=True),
        sa.Column(
            "is_active", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "platform IN ('android', 'ios')", name="ck_app_releases_platform"
        ),
        sa.CheckConstraint("version_code >= 1", name="ck_app_releases_version_code"),
        sa.CheckConstraint(
            "minimum_version_code >= 1 AND minimum_version_code <= version_code",
            name="ck_app_releases_minimum_version_code",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["platform_admins.id"],
            name="fk_app_releases_created_by_platform_admins",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "platform", "version_code", name="uq_app_releases_platform_version_code"
        ),
    )
    op.create_index(
        "ix_app_releases_platform_is_active",
        "app_releases",
        ["platform", "is_active"],
    )
    op.create_index(
        "uq_app_releases_active_platform",
        "app_releases",
        ["platform"],
        unique=True,
        postgresql_where=sa.text("is_active"),
    )

    permission_table = sa.table(
        "platform_permissions",
        sa.column("id", postgresql.UUID(as_uuid=True)),
        sa.column("key", sa.String()),
        sa.column("resource", sa.String()),
        sa.column("action", sa.String()),
        sa.column("description", sa.String()),
    )
    permission_ids = {row[0]: _stable_id("permission", row[0]) for row in RELEASE_PERMISSIONS}
    conn = op.get_bind()
    conn.execute(
        permission_table.insert().values(
            [
                {
                    "id": permission_ids[key],
                    "key": key,
                    "resource": resource,
                    "action": action,
                    "description": description,
                }
                for key, resource, action, description in RELEASE_PERMISSIONS
            ]
        )
    )

    role_permission_table = sa.table(
        "platform_role_permissions",
        sa.column("role_id", postgresql.UUID(as_uuid=True)),
        sa.column("permission_id", postgresql.UUID(as_uuid=True)),
    )
    super_admin_id = (
        conn.execute(
            sa.text("SELECT id FROM platform_roles WHERE name = 'super_admin'")
        ).scalar()
    )
    if super_admin_id:
        conn.execute(
            role_permission_table.insert().values(
                [
                    {"role_id": super_admin_id, "permission_id": permission_ids[key]}
                    for key, _, _, _ in RELEASE_PERMISSIONS
                ]
            )
        )


def downgrade() -> None:
    conn = op.get_bind()
    keys = [row[0] for row in RELEASE_PERMISSIONS]
    permission_ids = [str(_stable_id("permission", key)) for key in keys]
    conn.execute(
        sa.text(
            "DELETE FROM platform_role_permissions WHERE permission_id = ANY(:ids)"
        ),
        {"ids": permission_ids},
    )
    conn.execute(
        sa.text("DELETE FROM platform_permissions WHERE key = ANY(:keys)"),
        {"keys": keys},
    )
    op.drop_index("uq_app_releases_active_platform", table_name="app_releases")
    op.drop_index("ix_app_releases_platform_is_active", table_name="app_releases")
    op.drop_table("app_releases")
