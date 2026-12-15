"""normalize recognized VAT tax accounts"""

from typing import Sequence, Union

from alembic import op


revision: str = "f1a2b3c4d5e6"
down_revision: Union[str, None] = "e8f4a1b7c9d2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        UPDATE taxes
        SET account_code = '2300'
        WHERE regexp_replace(lower(name), '[^a-z]', '', 'g')
              IN ('vat', 'valueaddedtax', 'vatpayable')
          AND account_code IS DISTINCT FROM '2300'
        """
    )
    op.execute(
        """
        UPDATE taxes
        SET account_code = '2400'
        WHERE account_code IS NULL
        """
    )


def downgrade() -> None:
    pass