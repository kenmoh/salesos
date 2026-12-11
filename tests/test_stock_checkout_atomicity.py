from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql


@pytest.mark.asyncio
async def test_stock_decrement_is_guarded_by_available_quantity_and_scope():
    from app.inventory import repository
    from app.inventory.models import StockBalance

    tenant_id = uuid4()
    store_id = uuid4()
    product_id = uuid4()
    session = MagicMock()
    session.execute = AsyncMock(
        return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=uuid4()))
    )

    available = await repository.decrement_stock_balance(
        session,
        tenant_id=tenant_id,
        store_id=store_id,
        product_id=product_id,
        qty=Decimal("2"),
    )

    statement = session.execute.await_args.args[0]
    sql = str(statement.compile(dialect=postgresql.dialect())).lower()
    assert statement.table.name == StockBalance.__tablename__
    assert "update stock_balances set qty=" in sql
    assert "stock_balances.qty - stock_balances.reserved_qty >=" in sql
    assert "stock_balances.tenant_id =" in sql
    assert "stock_balances.store_id =" in sql
    assert "stock_balances.product_id =" in sql
    assert available is None


@pytest.mark.asyncio
async def test_stock_decrement_returns_current_availability_when_guard_rejects():
    from app.inventory import repository

    session = MagicMock()
    session.execute = AsyncMock(
        side_effect=[
            MagicMock(scalar_one_or_none=MagicMock(return_value=None)),
            MagicMock(
                one_or_none=MagicMock(
                    return_value=SimpleNamespace(
                        qty=Decimal("3"), reserved_qty=Decimal("1")
                    )
                )
            ),
        ]
    )

    available = await repository.decrement_stock_balance(
        session,
        tenant_id=uuid4(),
        store_id=uuid4(),
        product_id=uuid4(),
        qty=Decimal("3"),
    )

    assert available == Decimal("2")
    assert session.execute.await_count == 2


@pytest.mark.asyncio
async def test_sale_stock_decrement_aggregates_duplicate_product_lines(monkeypatch):
    from app.common import bridge
    from app.inventory import repository

    tenant_id = uuid4()
    store_id = uuid4()
    product_id = uuid4()
    session = MagicMock()
    decrement = AsyncMock(return_value=None)
    get_sdb = MagicMock(side_effect=AssertionError("must reuse the sale session"))
    monkeypatch.setattr(repository, "decrement_stock_balance", decrement)
    monkeypatch.setattr(bridge, "_get_sdb", get_sdb)

    await bridge._deduct_stock_for_sale(
        session,
        business_id=str(tenant_id),
        store_id=str(store_id),
        sale_items=[
            SimpleNamespace(
                product_id=product_id,
                product_name="Big biro",
                qty=Decimal("1.25"),
            ),
            SimpleNamespace(
                product_id=product_id,
                product_name="Big biro",
                qty=Decimal("2.75"),
            ),
        ],
    )

    decrement.assert_awaited_once_with(
        session,
        tenant_id=tenant_id,
        store_id=store_id,
        product_id=product_id,
        qty=Decimal("4.00"),
    )
    get_sdb.assert_not_called()


@pytest.mark.asyncio
async def test_sale_stock_decrement_rejects_insufficient_available_quantity(monkeypatch):
    from app.common import bridge
    from app.inventory import repository

    product_id = uuid4()
    monkeypatch.setattr(
        repository,
        "decrement_stock_balance",
        AsyncMock(return_value=Decimal("1")),
    )

    with pytest.raises(ValueError, match="insufficient_stock:Cashew nuts:available_1"):
        await bridge._deduct_stock_for_sale(
            MagicMock(),
            business_id=str(uuid4()),
            store_id=str(uuid4()),
            sale_items=[
                SimpleNamespace(
                    product_id=product_id,
                    product_name="Cashew nuts",
                    qty=Decimal("2"),
                )
            ],
        )


def test_stock_balance_has_database_uniqueness_for_tenant_store_and_product():
    from app.inventory.models import StockBalance

    unique_constraints = [
        constraint
        for constraint in StockBalance.__table__.constraints
        if constraint.__class__.__name__ == "UniqueConstraint"
    ]

    assert any(
        constraint.name == "uq_stock_balance_tenant_store_product"
        and {column.name for column in constraint.columns}
        == {"tenant_id", "store_id", "product_id"}
        for constraint in unique_constraints
    )