from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from app.inventory.models import StockBalance


@pytest.mark.asyncio
async def test_transfer_uses_destination_stores_product_id_for_incoming_stock():
    from app.common import bridge

    tenant_id, from_store_id, to_store_id = uuid4(), uuid4(), uuid4()
    from_product_id, to_product_id = uuid4(), uuid4()
    source_balance = StockBalance(
        id=uuid4(),
        tenant_id=tenant_id,
        product_id=from_product_id,
        store_id=from_store_id,
        qty=Decimal("10"),
        reserved_qty=Decimal("0"),
    )
    session = MagicMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    session.add = MagicMock()
    session.commit = AsyncMock()
    database = MagicMock()
    database.session.return_value = session

    get_stock_balance = AsyncMock(side_effect=[source_balance, None])
    upsert_stock_balance = AsyncMock()
    record_movement = AsyncMock()
    get_stores = AsyncMock(
        side_effect=[
            SimpleNamespace(id=from_store_id),
            SimpleNamespace(id=to_store_id),
        ]
    )

    with (
        patch.object(bridge, "_get_sdb", return_value=database),
        patch("app.stores.repository.get_store_with_tenant", get_stores),
        patch(
            "app.stores.repository.get_store_product",
            AsyncMock(return_value=SimpleNamespace(name="Widget")),
        ) as get_source_product,
        patch.object(
            bridge,
            "_resolve_destination_product",
            AsyncMock(return_value=to_product_id),
        ) as resolve_destination_product,
        patch("app.inventory.repository.get_stock_balance", get_stock_balance),
        patch("app.inventory.repository.create_stock_adjustment", AsyncMock()),
        patch("app.inventory.repository.upsert_stock_balance", upsert_stock_balance),
        patch.object(bridge, "_record_movement", record_movement),
        patch.object(bridge, "write_audit_event", AsyncMock()),
        patch.object(bridge.cache, "delete_pattern", AsyncMock()),
        patch.object(bridge, "scope_bump", AsyncMock()),
    ):
        result = await bridge.transfer_stock(
            tenant_id=str(tenant_id),
            product_id=str(from_product_id),
            from_store_id=str(from_store_id),
            to_store_id=str(to_store_id),
            qty=Decimal("4"),
        )

    get_source_product.assert_awaited_once_with(session, from_store_id, from_product_id)
    resolve_destination_product.assert_awaited_once_with(
        session,
        tenant_id,
        to_store_id,
        from_store_id,
        "Widget",
        from_product_id,
    )
    assert get_stock_balance.await_args_list[1].args[1] == to_product_id
    assert upsert_stock_balance.await_args_list[1].args[1].product_id == to_product_id
    assert record_movement.await_args_list[1].kwargs["product_id"] == to_product_id
    assert result["from_new_balance"] == 6
    assert result["to_new_balance"] == 4
