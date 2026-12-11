"""Enforce unique stock balances for each tenant, store, and product.

Revision ID: f9e8d7c6b5a4
Revises: a4b5c6d7e8f9
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "f9e8d7c6b5a4"
down_revision: Union[str, None] = "a4b5c6d7e8f9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


CONSTRAINT_NAME = "uq_stock_balance_tenant_store_product"


def upgrade() -> None:
    op.execute(
        sa.text(
            """
            DO $$
            BEGIN
                IF EXISTS (
                    SELECT 1
                    FROM stock_balances
                    GROUP BY tenant_id, store_id, product_id
                    HAVING COUNT(*) > 1
                ) THEN
                    RAISE EXCEPTION
                        'Cannot enforce unique stock balances: duplicate tenant, store, product rows require reconciliation';
                END IF;
            END
            $$;
            """
        )
    )
    op.create_unique_constraint(
        CONSTRAINT_NAME,
        "stock_balances",
        ["tenant_id", "store_id", "product_id"],
    )


def downgrade() -> None:
    op.drop_constraint(CONSTRAINT_NAME, "stock_balances", type_="unique")