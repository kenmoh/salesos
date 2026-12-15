"""Database contracts for linked automatic invoice receipts."""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import create_async_engine

from app.accounting.models import AccountReceivable
from app.core.config import settings
from app.documents.models import Document


def test_document_receipt_links_are_nullable_foreign_keys_and_unique_per_payment():
    table = Document.__table__

    assert table.c.source_invoice_id.nullable
    assert table.c.source_payment_id.nullable
    assert {foreign_key.target_fullname for foreign_key in table.foreign_keys} == {
        "documents.id",
        "ar_payments.id",
    }

    payment_index = next(
        index
        for index in table.indexes
        if index.name == "uq_documents_source_payment_id"
    )
    assert payment_index.unique
    assert [column.name for column in payment_index.columns] == ["source_payment_id"]

    receipt_check = next(
        constraint
        for constraint in table.constraints
        if constraint.name == "ck_documents_receipt_sources"
    )
    assert "source_invoice_id IS NULL" in str(receipt_check.sqltext)
    assert "source_payment_id IS NULL" in str(receipt_check.sqltext)
    assert "doc_type = 'receipt'" in str(receipt_check.sqltext)


def test_invoice_ar_index_is_tenant_scoped_and_partial():
    index = next(
        index
        for index in AccountReceivable.__table__.indexes
        if index.name == "uq_accounts_receivable_tenant_invoice"
    )

    assert index.unique
    assert [column.name for column in index.columns] == ["tenant_id", "invoice_id"]
    assert "invoice_id IS NOT NULL" in str(
        index.dialect_options["postgresql"]["where"]
    )


@pytest.mark.parametrize("mismatched_record", ["invoice", "receivable", "payment"])
async def test_receipt_creation_rejects_cross_tenant_source_records(mismatched_record):
    from app.worker.handlers.documents import _create_invoice_payment_receipt

    tenant_id = uuid4()
    other_tenant_id = uuid4()
    invoice = SimpleNamespace(id=uuid4(), tenant_id=tenant_id, created_by=None)
    ar = SimpleNamespace(
        id=uuid4(), tenant_id=tenant_id, invoice_id=invoice.id
    )
    payment = SimpleNamespace(
        id=uuid4(), tenant_id=tenant_id, ar_id=ar.id
    )
    if mismatched_record == "invoice":
        invoice.tenant_id = other_tenant_id
    elif mismatched_record == "receivable":
        ar.tenant_id = other_tenant_id
    else:
        payment.tenant_id = other_tenant_id

    with pytest.raises(ValueError):
        await _create_invoice_payment_receipt(
            None,
            None,
            invoice,
            ar,
            payment,
            tenant_id,
        )


async def test_receipt_links_and_unique_indexes_are_live_in_database():
    engine = create_async_engine(settings.database_url)
    try:
        async with engine.connect() as connection:
            document_columns = await connection.run_sync(
                lambda sync_connection: inspect(sync_connection).get_columns("documents")
            )
            document_foreign_keys = await connection.run_sync(
                lambda sync_connection: inspect(sync_connection).get_foreign_keys(
                    "documents"
                )
            )
            document_indexes = await connection.run_sync(
                lambda sync_connection: inspect(sync_connection).get_indexes("documents")
            )
            receivable_indexes = await connection.run_sync(
                lambda sync_connection: inspect(sync_connection).get_indexes(
                    "accounts_receivable"
                )
            )
    finally:
        await engine.dispose()

    columns = {column["name"]: column for column in document_columns}
    assert columns["source_invoice_id"]["nullable"]
    assert columns["source_payment_id"]["nullable"]

    foreign_keys = {
        (foreign_key["constrained_columns"][0], foreign_key["referred_table"])
        for foreign_key in document_foreign_keys
        if foreign_key["constrained_columns"][0]
        in {"source_invoice_id", "source_payment_id"}
    }
    assert foreign_keys == {
        ("source_invoice_id", "documents"),
        ("source_payment_id", "ar_payments"),
    }

    indexes = {index["name"]: index for index in document_indexes}
    assert indexes["uq_documents_source_payment_id"]["unique"]
    ar_indexes = {index["name"]: index for index in receivable_indexes}
    assert ar_indexes["uq_accounts_receivable_tenant_invoice"]["unique"]