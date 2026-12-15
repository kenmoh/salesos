import json
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import insert, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from app.accounting.models import ChartOfAccount, Journal, JournalEntry
from app.core.config import settings
from app.sales.models import Sale, SaleItem
from app.stores.models import Store


@pytest.fixture
async def engine() -> AsyncEngine:
    engine = create_async_engine(settings.admin_database_url or settings.database_url)
    yield engine
    await engine.dispose()


async def _tenant_accounts(session, tenant_id):
    accounts = {
        code: uuid4()
        for code in ("2300", "2400", "1000")
    }
    for code, account_id in accounts.items():
        await session.execute(
            insert(ChartOfAccount).values(
                id=account_id,
                tenant_id=tenant_id,
                code=code,
                name={
                    "2300": "VAT Payable",
                    "2400": "Other Taxes Payable",
                    "1000": "Cash",
                }[code],
                account_type="asset" if code == "1000" else "liability",
                status="active",
            )
        )
    return accounts


async def _post_journal(
    session,
    tenant_id,
    store_id,
    reference_type,
    reference_id,
    entries,
):
    result = await session.execute(
        text(
            """
            SELECT fn_post_journal(
                :tenant_id, NULL, :description, CAST(:entries AS jsonb),
                :reference_id, :reference_type, :store_id, :accounting_date
            )
            """
        ),
        {
            "tenant_id": tenant_id,
            "description": reference_type,
            "entries": json.dumps(
                [
                    {
                        "account_id": str(account_id),
                        "debit": debit,
                        "credit": credit,
                        "description": description,
                    }
                    for account_id, debit, credit, description in entries
                ],
                default=str,
            ),
            "reference_id": reference_id,
            "reference_type": reference_type,
            "store_id": store_id,
            "accounting_date": date.today(),
        },
    )
    return result.scalar_one()


async def _sale_with_journal(
    session,
    tenant_id,
    accounts,
    store_id,
    tax_breakdown,
    tax_total,
):
    sale_id = uuid4()
    sale_number = f"VAT-{uuid4().hex[:8]}"
    sale = Sale(
        id=sale_id,
        tenant_id=tenant_id,
        sale_number=sale_number,
        status="completed",
        store_id=store_id,
        subtotal=1000,
        discount=0,
        tax=tax_total,
        total=1000 + tax_total,
        amount_paid=1000 + tax_total,
        created_at=datetime.now(UTC),
    )
    session.add(sale)
    session.add(
        SaleItem(
            id=uuid4(),
            sale_id=sale_id,
            product_id=uuid4(),
            product_name="Test item",
            qty=1,
            unit_price=1000,
            discount_pct=0,
            tax_breakdown=tax_breakdown,
            line_total=1000 + tax_total,
        )
    )
    await session.flush()
    journal_id = await _post_journal(
        session,
        tenant_id,
        store_id,
        "sale",
        sale_id,
        [
            (accounts["2400"], 0, tax_total, "Tax collected"),
            (accounts["1000"], tax_total, 0, "Sale proceeds"),
        ],
    )
    return sale, journal_id


@pytest.mark.asyncio
async def test_repair_is_source_verified_balanced_idempotent_and_tenant_scoped(
    engine: AsyncEngine,
):
    from scripts.reclassify_vat_payable import repair_tenant

    tenant_id, other_tenant_id = uuid4(), uuid4()
    store_id, other_store_id = uuid4(), uuid4()
    collection_snapshot = [
        {"name": "VAT", "rate": 10, "amount": 100, "account_code": "2400"},
        {
            "name": "Environmental levy",
            "rate": 5,
            "amount": 50,
            "account_code": "2400",
        },
    ]
    missing_snapshot = None
    try:
        make_session = async_sessionmaker(engine, expire_on_commit=False)
        async with make_session() as session:
            transaction = await session.begin()
            try:
                accounts = await _tenant_accounts(session, tenant_id)
                other_accounts = await _tenant_accounts(session, other_tenant_id)
                session.add_all(
                    [
                        Store(id=store_id, tenant_id=tenant_id, name="Main"),
                        Store(
                            id=other_store_id,
                            tenant_id=other_tenant_id,
                            name="Other tenant",
                        ),
                    ]
                )
                await session.flush()
                sale, source_journal_id = await _sale_with_journal(
                    session,
                    tenant_id,
                    accounts,
                    store_id,
                    collection_snapshot,
                    Decimal("150.00"),
                )
                ambiguous_sale, _ = await _sale_with_journal(
                    session,
                    tenant_id,
                    accounts,
                    store_id,
                    missing_snapshot,
                    Decimal("25.00"),
                )
                other_sale, _ = await _sale_with_journal(
                    session,
                    other_tenant_id,
                    other_accounts,
                    other_store_id,
                    collection_snapshot,
                    Decimal("150.00"),
                )
                remittance_id = await _post_journal(
                    session,
                    tenant_id,
                    store_id,
                    "tax_remittance",
                    None,
                    [
                        (accounts["2400"], 40, 0, "Tax remitted"),
                        (accounts["1000"], 0, 40, "Cash paid"),
                    ],
                )
                original_entries = list(
                    (
                        await session.execute(
                            select(JournalEntry).where(
                                JournalEntry.journal_id == source_journal_id
                            )
                        )
                    )
                    .scalars()
                    .all()
                )

                dry_run = await repair_tenant(session, tenant_id, apply=False)

                assert [(item.sale_id, item.amount) for item in dry_run.collections] == [
                    (sale.id, Decimal("100.00"))
                ]
                assert any(item.sale_id == ambiguous_sale.id for item in dry_run.ambiguous_sales)
                assert all(item.sale_id != other_sale.id for item in dry_run.collections)
                assert [(item.journal_id, item.amount) for item in dry_run.remittances] == [
                    (remittance_id, Decimal("40.00"))
                ]
                assert "no per tax VAT allocation" in dry_run.remittances[0].reason
                assert not dry_run.posted_journals
                assert (
                    await session.execute(
                        select(Journal.id).where(
                            Journal.tenant_id == tenant_id,
                            Journal.reference_type == "vat_collection_reclassification",
                        )
                    )
                ).scalar_one_or_none() is None

                applied = await repair_tenant(session, tenant_id, apply=True)

                assert len(applied.posted_journals) == 1
                correction = (
                    await session.execute(
                        select(Journal).where(
                            Journal.tenant_id == tenant_id,
                            Journal.reference_type == "vat_collection_reclassification",
                            Journal.reference_id == sale.id,
                        )
                    )
                ).scalar_one()
                correction_entries = list(
                    (
                        await session.execute(
                            select(JournalEntry).where(
                                JournalEntry.journal_id == correction.id
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                assert correction.status == "posted"
                assert correction.accounting_date == datetime.now(UTC).date()
                assert correction.store_id == store_id
                assert correction.reference_id == sale.id
                assert sum(Decimal(str(entry.debit)) for entry in correction_entries) == Decimal(
                    "100.00"
                )
                assert sum(Decimal(str(entry.credit)) for entry in correction_entries) == Decimal(
                    "100.00"
                )
                assert {
                    (entry.account_code, Decimal(str(entry.debit)), Decimal(str(entry.credit)))
                    for entry in correction_entries
                } == {
                    ("2400", Decimal("100.00"), Decimal("0.00")),
                    ("2300", Decimal("0.00"), Decimal("100.00")),
                }

                repeated = await repair_tenant(session, tenant_id, apply=True)

                assert not repeated.posted_journals
                assert sale.id in repeated.already_corrected
                assert (
                    await session.execute(
                        select(Journal.id).where(
                            Journal.tenant_id == tenant_id,
                            Journal.reference_type == "vat_remittance_reclassification",
                            Journal.reference_id == remittance_id,
                        )
                    )
                ).scalar_one_or_none() is None
                assert list(
                    (
                        await session.execute(
                            select(JournalEntry).where(
                                JournalEntry.journal_id == source_journal_id
                            )
                        )
                    )
                    .scalars()
                    .all()
                ) == original_entries
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()