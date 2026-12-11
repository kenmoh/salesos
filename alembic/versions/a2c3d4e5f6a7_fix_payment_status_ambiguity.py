"""Resolve status output variable conflicts in payment functions.

Revision ID: a2c3d4e5f6a7
Revises: f9e8d7c6b5a4
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "a2c3d4e5f6a7"
down_revision: Union[str, None] = "f9e8d7c6b5a4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _rewrite_payment_functions(*, downgrade: bool) -> None:
    connection = op.get_bind()
    for function_name in ("fn_record_ar_payment", "fn_record_ap_payment"):
        signature = (
            f"{function_name}(uuid, uuid, numeric, text, text, "
            "uuid, text, text, uuid)"
        )
        definition = connection.execute(
            sa.text(
                "SELECT pg_get_functiondef(CAST(:signature AS regprocedure))"
            ),
            {"signature": signature},
        ).scalar_one()

        if downgrade:
            old_from = (
                "    FROM chart_of_accounts AS coa\n"
                "    WHERE coa.tenant_id = p_tenant_id AND coa.code = "
            )
            new_from = (
                "    FROM chart_of_accounts\n"
                "    WHERE tenant_id = p_tenant_id AND code = "
            )
            old_status = " AND coa.status = 'active'"
            new_status = " AND status = 'active'"
        else:
            old_from = (
                "    FROM chart_of_accounts\n"
                "    WHERE tenant_id = p_tenant_id AND code = "
            )
            new_from = (
                "    FROM chart_of_accounts AS coa\n"
                "    WHERE coa.tenant_id = p_tenant_id AND coa.code = "
            )
            old_status = " AND status = 'active'"
            new_status = " AND coa.status = 'active'"

        if definition.count(old_from) != 2 or definition.count(old_status) != 2:
            raise RuntimeError(
                f"Unexpected {function_name} definition, cannot qualify status"
            )
        definition = definition.replace(old_from, new_from)
        definition = definition.replace(old_status, new_status)
        connection.exec_driver_sql(definition)


def upgrade() -> None:
    _rewrite_payment_functions(downgrade=False)


def downgrade() -> None:
    _rewrite_payment_functions(downgrade=True)