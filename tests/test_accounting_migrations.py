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


def test_profit_and_loss_migration_returns_account_type_and_scopes_posted_journals():
    migration_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "f2a4c6e8b0d1_accounting_profit_loss.py"
    )
    spec = importlib.util.spec_from_file_location(
        "accounting_profit_loss", migration_path
    )
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    statements = []
    migration.op = SimpleNamespace(execute=statements.append)
    migration.upgrade()

    assert statements[0] == (
        "DROP FUNCTION IF EXISTS fn_profit_and_loss(uuid,text,text,uuid)"
    )
    function_sql = statements[1]
    assert "account_type VARCHAR" in function_sql
    assert "SELECT c.id, c.code, c.name, c.account_type" in function_sql
    assert "je.tenant_id = p_tenant_id" in function_sql
    assert "j.tenant_id = p_tenant_id" in function_sql
    assert "j.status = 'posted'" in function_sql
    assert "j.accounting_date BETWEEN p_from::DATE AND p_to::DATE" in function_sql
    assert "p_store_id IS NULL OR j.store_id = p_store_id" in function_sql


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


@pytest.mark.asyncio
async def test_vat_tax_migration_normalizes_tax_accounts_only(monkeypatch):
    from sqlalchemy.ext.asyncio import create_async_engine

    from app.core.config import settings

    migration_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "f1a2b3c4d5e6_normalize_vat_tax_accounts.py"
    )
    spec = importlib.util.spec_from_file_location("normalize_vat_tax_accounts", migration_path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    statements = []
    monkeypatch.setattr(migration, "op", SimpleNamespace(execute=statements.append))
    migration.upgrade()

    assert len(statements) == 2
    assert all("UPDATE taxes" in statement for statement in statements)

    engine = create_async_engine(settings.admin_database_url or settings.database_url)
    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()
            try:
                await connection.execute(
                    text(
                        "CREATE TEMP TABLE taxes "
                        "(name TEXT NOT NULL, account_code VARCHAR(10)) ON COMMIT DROP"
                    )
                )
                await connection.execute(
                    text(
                        "INSERT INTO taxes (name, account_code) VALUES "
                        "('VAT', NULL), ('Value Added Tax', '2400'), "
                        "('VAT Payable', '2100'), ('Environmental levy', NULL), "
                        "('Withholding', '2100')"
                    )
                )
                for statement in statements:
                    await connection.execute(text(statement))

                rows = (
                    await connection.execute(
                        text("SELECT name, account_code FROM taxes ORDER BY name")
                    )
                ).all()

                assert rows == [
                    ("Environmental levy", "2400"),
                    ("VAT", "2300"),
                    ("VAT Payable", "2300"),
                    ("Value Added Tax", "2300"),
                    ("Withholding", "2100"),
                ]
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()