"""Focused checks for accounting database migrations."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import text


def test_journal_overload_migration_drops_store_only_signature():
    migration_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "e4f6a8c0d2b1_drop_stale_post_journal_overload.py"
    )
    spec = importlib.util.spec_from_file_location(
        "drop_stale_post_journal_overload", migration_path
    )
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    statements = []
    migration.op = SimpleNamespace(execute=statements.append)
    migration.upgrade()

    assert statements == [
        "DROP FUNCTION IF EXISTS "
        "fn_post_journal(uuid,uuid,text,jsonb,uuid,varchar,uuid)"
    ]


@pytest.mark.asyncio
async def test_invoice_receipt_migration_preflight_reports_duplicate_ar_records():
    from sqlalchemy.ext.asyncio import create_async_engine

    from app.core.config import settings

    migration_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "e8f4a1b7c9d2_invoice_paid_receipt_links.py"
    )
    spec = importlib.util.spec_from_file_location(
        "invoice_paid_receipt_links", migration_path
    )
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    tenant_id = "10000000-0000-0000-0000-000000000001"
    invoice_id = "20000000-0000-0000-0000-000000000001"
    receivable_ids = (
        "30000000-0000-0000-0000-000000000001",
        "30000000-0000-0000-0000-000000000002",
    )
    engine = create_async_engine(settings.database_url)
    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()
            try:
                await connection.execute(
                    text(
                        "CREATE TEMP TABLE accounts_receivable ("
                        "id UUID NOT NULL, tenant_id UUID NOT NULL, invoice_id UUID"
                        ") ON COMMIT DROP"
                    )
                )
                await connection.execute(
                    text(
                        "INSERT INTO accounts_receivable (id, tenant_id, invoice_id) "
                        "VALUES (:first_id, :tenant_id, :invoice_id), "
                        "(:second_id, :tenant_id, :invoice_id)"
                    ),
                    {
                        "first_id": receivable_ids[0],
                        "second_id": receivable_ids[1],
                        "tenant_id": tenant_id,
                        "invoice_id": invoice_id,
                    },
                )

                with pytest.raises(Exception) as exc_info:
                    await connection.execute(text(migration._PREFLIGHT_SQL))

                diagnostic = str(exc_info.value)
                assert tenant_id in diagnostic
                assert invoice_id in diagnostic
                assert all(receivable_id in diagnostic for receivable_id in receivable_ids)
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()