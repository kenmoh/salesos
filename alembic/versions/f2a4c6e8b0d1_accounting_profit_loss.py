"""restore account type in the accounting profit and loss function"""

from typing import Sequence, Union

from alembic import op


revision: str = "f2a4c6e8b0d1"
down_revision: Union[str, None] = "f1a2b3c4d5e6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_PROFIT_AND_LOSS_FUNCTION = """
CREATE FUNCTION fn_profit_and_loss(
    p_tenant_id UUID,
    p_from TEXT,
    p_to TEXT,
    p_store_id UUID DEFAULT NULL
) RETURNS TABLE (
    account_id UUID,
    account_code VARCHAR,
    account_name VARCHAR,
    account_type VARCHAR,
    amount NUMERIC
) AS $$
BEGIN
    RETURN QUERY
    SELECT c.id, c.code, c.name, c.account_type,
           CASE
               WHEN c.account_type = 'revenue'
               THEN COALESCE(SUM(CASE WHEN j.id IS NOT NULL THEN je.credit ELSE 0 END), 0)
                    - COALESCE(SUM(CASE WHEN j.id IS NOT NULL THEN je.debit ELSE 0 END), 0)
               ELSE COALESCE(SUM(CASE WHEN j.id IS NOT NULL THEN je.debit ELSE 0 END), 0)
                    - COALESCE(SUM(CASE WHEN j.id IS NOT NULL THEN je.credit ELSE 0 END), 0)
           END AS amount
    FROM chart_of_accounts c
    LEFT JOIN journal_entries je
      ON je.account_id = c.id
     AND je.tenant_id = p_tenant_id
     AND je.status = 'posted'
    LEFT JOIN journals j
      ON j.id = je.journal_id
     AND j.tenant_id = p_tenant_id
     AND j.status = 'posted'
     AND j.accounting_date BETWEEN p_from::DATE AND p_to::DATE
     AND (p_store_id IS NULL OR j.store_id = p_store_id)
    WHERE c.tenant_id = p_tenant_id
      AND c.account_type IN ('revenue', 'expense')
    GROUP BY c.id, c.code, c.name, c.account_type
    HAVING CASE
               WHEN c.account_type = 'revenue'
               THEN COALESCE(SUM(CASE WHEN j.id IS NOT NULL THEN je.credit ELSE 0 END), 0)
                    - COALESCE(SUM(CASE WHEN j.id IS NOT NULL THEN je.debit ELSE 0 END), 0)
               ELSE COALESCE(SUM(CASE WHEN j.id IS NOT NULL THEN je.debit ELSE 0 END), 0)
                    - COALESCE(SUM(CASE WHEN j.id IS NOT NULL THEN je.credit ELSE 0 END), 0)
           END <> 0
    ORDER BY c.account_type, c.code;
END;
$$ LANGUAGE plpgsql;
"""


_PREVIOUS_PROFIT_AND_LOSS_FUNCTION = """
CREATE FUNCTION fn_profit_and_loss(
    p_tenant_id UUID,
    p_from TEXT,
    p_to TEXT,
    p_store_id UUID DEFAULT NULL
) RETURNS TABLE (
    account_id UUID,
    account_code VARCHAR,
    account_name VARCHAR,
    amount NUMERIC
) AS $$
BEGIN
    RETURN QUERY
    SELECT c.id, c.code, c.name,
           CASE
               WHEN c.account_type = 'revenue'
               THEN COALESCE(SUM(CASE WHEN j.id IS NOT NULL THEN je.credit ELSE 0 END), 0)
                    - COALESCE(SUM(CASE WHEN j.id IS NOT NULL THEN je.debit ELSE 0 END), 0)
               ELSE COALESCE(SUM(CASE WHEN j.id IS NOT NULL THEN je.debit ELSE 0 END), 0)
                    - COALESCE(SUM(CASE WHEN j.id IS NOT NULL THEN je.credit ELSE 0 END), 0)
           END AS amount
    FROM chart_of_accounts c
    LEFT JOIN journal_entries je
      ON je.account_id = c.id
     AND je.status = 'posted'
    LEFT JOIN journals j
      ON j.id = je.journal_id
     AND j.status = 'posted'
     AND j.accounting_date BETWEEN p_from::DATE AND p_to::DATE
     AND (p_store_id IS NULL OR j.store_id = p_store_id)
    WHERE c.tenant_id = p_tenant_id
      AND c.account_type IN ('revenue', 'expense')
    GROUP BY c.id, c.code, c.name, c.account_type
    HAVING CASE
               WHEN c.account_type = 'revenue'
               THEN COALESCE(SUM(CASE WHEN j.id IS NOT NULL THEN je.credit ELSE 0 END), 0)
                    - COALESCE(SUM(CASE WHEN j.id IS NOT NULL THEN je.debit ELSE 0 END), 0)
               ELSE COALESCE(SUM(CASE WHEN j.id IS NOT NULL THEN je.debit ELSE 0 END), 0)
                    - COALESCE(SUM(CASE WHEN j.id IS NOT NULL THEN je.credit ELSE 0 END), 0)
           END <> 0
    ORDER BY c.account_type, c.code;
END;
$$ LANGUAGE plpgsql;
"""


def upgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS fn_profit_and_loss(uuid,text,text,uuid)")
    op.execute(_PROFIT_AND_LOSS_FUNCTION)


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS fn_profit_and_loss(uuid,text,text,uuid)")
    op.execute(_PREVIOUS_PROFIT_AND_LOSS_FUNCTION)