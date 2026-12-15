"""add invoice payment receipt links and AR invoice uniqueness"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "e8f4a1b7c9d2"
down_revision: Union[str, None] = "e4f6a8c0d2b1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_PREFLIGHT_SQL = """
DO $preflight$
DECLARE
    v_issues TEXT;
BEGIN
    SELECT string_agg(
        format(
            'tenant %s invoice %s has AR records [%s]',
            tenant_id, invoice_id, receivable_ids
        ),
        E'\\n' ORDER BY tenant_id, invoice_id
    )
    INTO v_issues
    FROM (
        SELECT
            tenant_id,
            invoice_id,
            string_agg(id::TEXT, ', ' ORDER BY id::TEXT) AS receivable_ids
        FROM accounts_receivable
        WHERE invoice_id IS NOT NULL
        GROUP BY tenant_id, invoice_id
        HAVING COUNT(*) > 1
    ) AS duplicates;

    IF v_issues IS NOT NULL THEN
        RAISE EXCEPTION
            'Cannot add AR invoice uniqueness; reconcile duplicate records first:%',
            E'\\n' || v_issues;
    END IF;
END
$preflight$;
"""


def upgrade() -> None:
    op.execute(_PREFLIGHT_SQL)
    op.add_column(
        "documents",
        sa.Column("source_invoice_id", sa.UUID(), nullable=True),
    )
    op.add_column(
        "documents",
        sa.Column("source_payment_id", sa.UUID(), nullable=True),
    )
    op.create_foreign_key(
        "fk_documents_source_invoice_id_documents",
        "documents",
        "documents",
        ["source_invoice_id"],
        ["id"],
        postgresql_not_valid=True,
    )
    op.create_foreign_key(
        "fk_documents_source_payment_id_ar_payments",
        "documents",
        "ar_payments",
        ["source_payment_id"],
        ["id"],
        postgresql_not_valid=True,
    )
    op.create_check_constraint(
        "ck_documents_receipt_sources",
        "documents",
        "(source_invoice_id IS NULL AND source_payment_id IS NULL) "
        "OR (source_invoice_id IS NOT NULL AND source_payment_id IS NOT NULL "
        "AND doc_type = 'receipt')",
        postgresql_not_valid=True,
    )
    op.execute(
        "ALTER TABLE documents VALIDATE CONSTRAINT "
        "fk_documents_source_invoice_id_documents"
    )
    op.execute(
        "ALTER TABLE documents VALIDATE CONSTRAINT "
        "fk_documents_source_payment_id_ar_payments"
    )
    op.execute(
        "ALTER TABLE documents VALIDATE CONSTRAINT ck_documents_receipt_sources"
    )

    with op.get_context().autocommit_block():
        op.create_index(
            "uq_documents_source_payment_id",
            "documents",
            ["source_payment_id"],
            unique=True,
            postgresql_concurrently=True,
        )
        op.create_index(
            "uq_accounts_receivable_tenant_invoice",
            "accounts_receivable",
            ["tenant_id", "invoice_id"],
            unique=True,
            postgresql_where=sa.text("invoice_id IS NOT NULL"),
            postgresql_concurrently=True,
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.drop_index(
            "uq_documents_source_payment_id",
            table_name="documents",
            postgresql_concurrently=True,
        )
        op.drop_index(
            "uq_accounts_receivable_tenant_invoice",
            table_name="accounts_receivable",
            postgresql_concurrently=True,
        )

    op.drop_constraint("ck_documents_receipt_sources", "documents", type_="check")
    op.drop_constraint(
        "fk_documents_source_payment_id_ar_payments", "documents", type_="foreignkey"
    )
    op.drop_constraint(
        "fk_documents_source_invoice_id_documents", "documents", type_="foreignkey"
    )
    op.drop_column("documents", "source_payment_id")
    op.drop_column("documents", "source_invoice_id")