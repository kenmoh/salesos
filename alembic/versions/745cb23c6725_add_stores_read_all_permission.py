"""Add permission to read all tenant stores.

Revision ID: 745cb23c6725
Revises: z0a1b2c3d4e5
"""

from alembic import op
import sqlalchemy as sa


revision = "745cb23c6725"
down_revision = "z0a1b2c3d4e5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    conn.execute(
        sa.text(
            "INSERT INTO permissions (id, name, description) "
            "VALUES (gen_random_uuid(), 'stores:read_all', "
            "'View all stores in the tenant') "
            "ON CONFLICT (name) DO UPDATE "
            "SET description = EXCLUDED.description"
        )
    )
    permission_id = conn.execute(
        sa.text("SELECT id FROM permissions WHERE name = 'stores:read_all'")
    ).scalar_one()

    owner_roles = conn.execute(
        sa.text("SELECT id FROM roles WHERE name = 'owner'")
    ).scalars().all()
    for role_id in owner_roles:
        conn.execute(
            sa.text(
                "INSERT INTO role_permissions (role_id, permission_id) "
                "VALUES (:role_id, :permission_id) ON CONFLICT DO NOTHING"
            ),
            {"role_id": role_id, "permission_id": permission_id},
        )


def downgrade() -> None:
    conn = op.get_bind()
    permission_id = conn.execute(
        sa.text("SELECT id FROM permissions WHERE name = 'stores:read_all'")
    ).scalar_one_or_none()
    if permission_id is not None:
        conn.execute(
            sa.text("DELETE FROM role_permissions WHERE permission_id = :permission_id"),
            {"permission_id": permission_id},
        )
        conn.execute(
            sa.text("DELETE FROM permissions WHERE id = :permission_id"),
            {"permission_id": permission_id},
        )
