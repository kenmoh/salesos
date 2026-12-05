"""classify default chart accounts for cash flow reporting"""

from typing import Sequence, Union

from alembic import op


revision: str = "f46a1dc9b20e"
down_revision: Union[str, None] = "e7b3c2a9f604"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_BACKFILL_SQL = """
UPDATE chart_of_accounts AS account
SET cash_flow_class = defaults.cash_flow_class
FROM (
    VALUES
        ('1000', 'asset', 'excluded'),
        ('1010', 'asset', 'excluded'),
        ('1100', 'asset', 'operating'),
        ('1200', 'asset', 'operating'),
        ('1300', 'asset', 'operating'),
        ('1500', 'asset', 'investing'),
        ('2000', 'liability', 'operating'),
        ('2100', 'liability', 'financing'),
        ('2200', 'liability', 'operating'),
        ('2300', 'liability', 'operating'),
        ('2400', 'liability', 'operating'),
        ('3000', 'equity', 'financing'),
        ('3100', 'equity', 'financing'),
        ('4000', 'revenue', 'operating'),
        ('4100', 'revenue', 'operating'),
        ('4200', 'revenue', 'operating'),
        ('5000', 'expense', 'operating'),
        ('5100', 'expense', 'operating'),
        ('5200', 'expense', 'operating'),
        ('5300', 'expense', 'operating'),
        ('5400', 'expense', 'operating'),
        ('5500', 'expense', 'operating'),
        ('5600', 'expense', 'operating'),
        ('5700', 'expense', 'operating'),
        ('5800', 'expense', 'operating'),
        ('5900', 'expense', 'operating')
) AS defaults(code, account_type, cash_flow_class)
WHERE account.code = defaults.code
  AND account.account_type = defaults.account_type
  AND account.cash_flow_class IS NULL;
"""


def upgrade() -> None:
    op.execute(_BACKFILL_SQL)


def downgrade() -> None:
    # Keep classifications intact because users may edit them after backfill.
    pass