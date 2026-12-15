"""drop the stale store-only fn_post_journal overload

The source-date migration added an eight-argument function without removing
the seven-argument store-aware version. Calls that name p_store_id match both
functions, so PostgreSQL cannot resolve expense journal posting.

Revision ID: e4f6a8c0d2b1
Revises: d1e2f3a4b5c6
"""

from alembic import op

revision = "e4f6a8c0d2b1"
down_revision = "d1e2f3a4b5c6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "DROP FUNCTION IF EXISTS "
        "fn_post_journal(uuid,uuid,text,jsonb,uuid,varchar,uuid)"
    )


def downgrade() -> None:
    raise NotImplementedError(
        "reverting would reintroduce the ambiguous fn_post_journal overload"
    )