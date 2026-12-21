"""Enforce feedback_report feedback_type is bug, feature, or others.

Adds a database CHECK constraint so the single FeedbackReport model only
ever stores feedback_type = 'bug', feedback_type = 'feature', or
feedback_type = 'others'. The Pydantic schema already types this as
Literal["bug", "feature", "others"]; this constrains it at the DB layer
too so bad data can never be written directly.

Revision ID: z0a1b2c3d4e5
Revises: f2a4c6e8b0d1
"""

from typing import Sequence, Union

from alembic import op

revision: str = "z0a1b2c3d4e5"
down_revision: Union[str, None] = "f2a4c6e8b0d1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_check_constraint(
        "ck_feedback_reports_feedback_type",
        "feedback_reports",
        "feedback_type IN ('bug', 'feature', 'others')",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_feedback_reports_feedback_type", "feedback_reports", type_="check"
    )
