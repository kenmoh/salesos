"""Add soft delete markers for employees and store products.

Revision ID: d1e2f3a4b5c6
Revises: b6c7d8e9f0a1
Create Date: 2026-12-13
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d1e2f3a4b5c6"
down_revision: str | None = "b6c7d8e9f0a1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Every marker is a nullable timestamp, so nothing is rewritten and the
    # columns can be added without a default.
    op.add_column(
        "users",
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "store_products",
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "stock_balances",
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )

    # The email rule changes from "one account per address, forever" to "one
    # live account per address". A deleted employee releases the address so
    # the same person can be added again later.
    #
    # The swap happens inside the migration transaction, so the database never
    # has a moment without an email index. A concurrent build is not used
    # here: this project runs Alembic over an asyncpg connection, where
    # CREATE INDEX CONCURRENTLY needs an autocommit block that the async
    # driver does not offer cleanly, and the users table is small enough for
    # the plain build to be quick.
    op.drop_index("ix_users_email", table_name="users")
    op.create_index("ix_users_email", "users", ["email"], unique=False)
    op.create_index(
        "uq_users_email_live",
        "users",
        ["email"],
        unique=True,
        postgresql_where=sa.text("status <> 'deleted'"),
    )


def downgrade() -> None:
    op.drop_index("uq_users_email_live", table_name="users")
    op.drop_index("ix_users_email", table_name="users")

    # A live row could be sitting on an address that a deleted row already
    # holds, so the plain unique index cannot be rebuilt blindly. Fold those
    # duplicates into the deleted row first, keeping the live account.
    op.execute(
        """
        UPDATE users AS live
        SET email = live.email || '+deleted-' || live.id::text
        WHERE live.status <> 'deleted'
          AND EXISTS (
              SELECT 1 FROM users AS dead
              WHERE dead.email = live.email
                AND dead.status = 'deleted'
                AND dead.id <> live.id
          )
        """
    )
    op.create_index("ix_users_email", "users", ["email"], unique=True)

    op.drop_column("stock_balances", "deleted_at")
    op.drop_column("store_products", "deleted_at")
    op.drop_column("users", "deleted_at")
