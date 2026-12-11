from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stock_already_deducted", "expected_reserved"),
    [(True, Decimal("0")), (False, Decimal("2"))],
)
async def test_sale_created_reserves_stock_only_when_checkout_has_not_deducted_it(
    monkeypatch, stock_already_deducted, expected_reserved
):
    from app.common.events.envelope import EventEnvelope
    from app.inventory import repository
    from app.inventory.models import StockBalance
    from app.sales import repository as sales_repository
    from app.worker.handlers import inventory

    tenant_id = uuid4()
    store_id = uuid4()
    product_id = uuid4()
    sale_id = uuid4()
    balance = StockBalance(
        id=uuid4(),
        tenant_id=tenant_id,
        product_id=product_id,
        store_id=store_id,
        qty=Decimal("8"),
        reserved_qty=Decimal("0"),
        min_stock_level=Decimal("0"),
    )
    item = SimpleNamespace(product_id=product_id, qty=Decimal("2"))
    create_reservation = AsyncMock()
    monkeypatch.setattr(repository, "get_stock_balances_by_product", AsyncMock(return_value=[balance]))
    monkeypatch.setattr(repository, "create_reservation", create_reservation)
    monkeypatch.setattr(sales_repository, "get_sale_items", AsyncMock(return_value=[item]))
    monkeypatch.setattr("app.inventory.service.check_low_stock", MagicMock(return_value=None))

    session = MagicMock()
    session.execute = AsyncMock(
        return_value=MagicMock(first=MagicMock(return_value=("Big biro", Decimal("0"))))
    )
    session.add = MagicMock()
    session.flush = AsyncMock()
    envelope = EventEnvelope(
        event_type="sales.sale_created",
        tenant_id=tenant_id,
        payload={
            "sale_id": str(sale_id),
            "tenant_id": str(tenant_id),
            "store_id": str(store_id),
            "stock_already_deducted": stock_already_deducted,
        },
    )

    await inventory.handle_sale_created(envelope, session)

    assert balance.reserved_qty == expected_reserved
    assert create_reservation.await_count == (0 if stock_already_deducted else 1)


@pytest.mark.asyncio
async def test_sale_created_does_not_check_low_stock_against_another_store(monkeypatch):
    from app.common.events.envelope import EventEnvelope
    from app.inventory import repository
    from app.inventory.models import StockBalance
    from app.sales import repository as sales_repository
    from app.worker.handlers import inventory

    tenant_id = uuid4()
    store_id = uuid4()
    product_id = uuid4()
    other_store_balance = StockBalance(
        id=uuid4(),
        tenant_id=tenant_id,
        product_id=product_id,
        store_id=uuid4(),
        qty=Decimal("0"),
        reserved_qty=Decimal("0"),
        min_stock_level=Decimal("5"),
    )
    create_reservation = AsyncMock()
    check_low_stock = MagicMock(return_value=None)
    monkeypatch.setattr(
        repository,
        "get_stock_balances_by_product",
        AsyncMock(return_value=[other_store_balance]),
    )
    monkeypatch.setattr(repository, "create_reservation", create_reservation)
    monkeypatch.setattr(
        sales_repository,
        "get_sale_items",
        AsyncMock(return_value=[SimpleNamespace(product_id=product_id, qty=Decimal("1"))]),
    )
    monkeypatch.setattr("app.inventory.service.check_low_stock", check_low_stock)

    session = MagicMock()
    session.flush = AsyncMock()
    envelope = EventEnvelope(
        event_type="sales.sale_created",
        tenant_id=tenant_id,
        payload={
            "sale_id": str(uuid4()),
            "tenant_id": str(tenant_id),
            "store_id": str(store_id),
        },
    )

    await inventory.handle_sale_created(envelope, session)

    create_reservation.assert_not_awaited()
    check_low_stock.assert_not_called()