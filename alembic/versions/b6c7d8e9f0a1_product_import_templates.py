"""Add product import template URL storage.

Revision ID: b6c7d8e9f0a1
Revises: a2c3d4e5f6a7
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "b6c7d8e9f0a1"
down_revision: str | None = "a2c3d4e5f6a7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "product_import_templates",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("format", sa.String(length=8), nullable=False),
        sa.Column("url", sa.String(length=2048), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "format IN ('csv', 'xlsx')",
            name="ck_product_import_templates_format",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("format", name="uq_product_import_templates_format"),
    )


def downgrade() -> None:
    op.drop_table("product_import_templates")