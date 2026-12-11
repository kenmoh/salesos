"""Inventory event handlers.

This module handles inventory-related events from the RabbitMQ
message bus. Events are processed idempotently using the inbox pattern.

Handlers:
    - handle_sale_created: Reserves stock for sale items
    - handle_sale_voided: Releases reservations for voided sales
    - handle_product_created: Stub for future product sync
"""

from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.events.envelope import EventEnvelope


async def handle_sale_created(envelope: EventEnvelope, session: AsyncSession) -> None:
    """Handle sale created event by reserving stock when needed.

    Reserves each item's quantity unless checkout already deducted it, then
    checks the store balance for low stock conditions.

    Args:
        envelope: Event envelope with sale details in payload.
        session: Database session for inventory operations.
    """
    sale_id = envelope.payload.get("sale_id")
    tenant_id = envelope.payload.get("tenant_id") or (
        str(envelope.tenant_id) if envelope.tenant_id else None
    )
    store_id = envelope.payload.get("store_id")
    if not sale_id or not tenant_id:
        return

    from app.catalog.models import Product
    from app.inventory.repository import (
        create_reservation,
        get_stock_balances_by_product,
    )
    from app.inventory.models import StockReservation
    from app.inventory.service import check_low_stock
    from app.sales.repository import get_sale_items

    # SaleItem has no RLS, so reading via the caller's event session (already
    # scoped to the event's tenant) is correct.
    sale_items = await get_sale_items(session, UUID(sale_id))

    for item in sale_items:
        balances = await get_stock_balances_by_product(session, item.product_id)
        balance = None
        if store_id:
            balance = next((b for b in balances if str(b.store_id) == store_id), None)
        else:
            balance = balances[0] if balances else None
        if not balance:
            continue

        item_qty = item.qty if isinstance(item.qty, Decimal) else Decimal(str(item.qty))
        available = balance.qty - balance.reserved_qty
        if not envelope.payload.get("stock_already_deducted") and available >= item_qty:
            reservation = StockReservation(
                id=uuid4(),
                tenant_id=UUID(tenant_id),
                product_id=item.product_id,
                store_id=balance.store_id,
                sale_id=UUID(sale_id),
                qty=item_qty,
                status="active",
            )
            balance.reserved_qty += item_qty
            await create_reservation(session, reservation)

        # Evaluate low stock for the sale's store balance whether or not a
        # reservation could be placed (an oversold item is low stock too).
        product_row = await session.execute(
            select(Product.name, Product.reorder_point).where(
                Product.id == item.product_id
            )
        )
        product_name, product_reorder_point = product_row.first() or (None, None)
        low_stock_outbox = check_low_stock(
            balance,
            reorder_point=float(product_reorder_point or 0),
            product_name=product_name,
            correlation_id=envelope.correlation_id,
        )
        if low_stock_outbox:
            from app.common.events.outbox import OutboxWrite
            for outbox_event in low_stock_outbox:
                session.add(outbox_event.to_model())

    await session.flush()


async def handle_product_created(envelope: EventEnvelope, session: AsyncSession) -> None:
    """Handle product created event.

    Initializes stock balances for the product across all stores in the tenant.

    Args:
        envelope: Event envelope with product details.
        session: Database session.
    """
    from sqlalchemy import text

    tenant_id = envelope.payload.get("tenant_id") or (
        str(envelope.tenant_id) if envelope.tenant_id else None
    )
    product_id = envelope.payload.get("product_id")
    if not tenant_id or not product_id:
        return

    await session.execute(
        text("""
            INSERT INTO stock_balances
                (id, tenant_id, store_id, product_id, qty, reserved_qty, committed_qty)
            SELECT
                gen_random_uuid(),
                :tenant_id,
                s.id,
                :product_id,
                0, 0, 0
            FROM stores s
            WHERE s.tenant_id = :tenant_id
            AND s.status = 'active'
            ON CONFLICT DO NOTHING
        """),
        {"tenant_id": tenant_id, "product_id": product_id},
    )
    await session.flush()


async def handle_sale_voided(envelope: EventEnvelope, session: AsyncSession) -> None:
    """Handle sale voided event by releasing reservations.

    Releases all stock reservations associated with the voided sale,
    making the stock available for other orders.

    Args:
        envelope: Event envelope with sale details.
        session: Database session for inventory operations.
    """
    from app.inventory.repository import release_reservations_for_sale

    sale_id = envelope.payload.get("sale_id")
    tenant_id = envelope.payload.get("tenant_id") or (
        str(envelope.tenant_id) if envelope.tenant_id else None
    )
    if not sale_id or not tenant_id:
        return
    await release_reservations_for_sale(session, tenant_id=UUID(tenant_id), sale_id=UUID(sale_id))
