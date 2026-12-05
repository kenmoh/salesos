"""Accounting event handlers for the StoreFlow worker service.

This module contains event handlers that create journal entries when specific
domain events occur (e.g., sale confirmed, payment succeeded). These handlers
are registered in the worker's event routing system and process events
asynchronously via RabbitMQ.

Abbreviations Used in This Module
----------------------------------
- JE: Journal Entry -- a record of a financial transaction (debit/credit line).
- UUID: Universally Unique Identifier -- a 128-bit identifier for primary keys.
- UTC: Coordinated Universal Time -- the primary time standard.
- AR: Accounts Receivable -- money owed TO the business by customers.
- COGS: Cost of Goods Sold -- the direct cost of products sold.
- NGN: Nigerian Naira -- the base currency for all financial amounts.

Double-Entry Bookkeeping Rules Applied:
    - Sale Confirmed: Debit Cash (1000), Credit Revenue (4000)
    - Payment Succeeded: Debit AR (1100), Credit Revenue (4000)
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.common.events.envelope import EventEnvelope
from app.common.scope_cache import ACCOUNTING, REPORTS, SALES, scope_bump


async def handle_sale_confirmed(envelope: EventEnvelope, session: AsyncSession) -> None:
    """Create journal entries when a sale is confirmed.

    When a sale is confirmed, two journal entries are created:
        1. Debit: Cash Account (1000) -- we received money
        2. Credit: Revenue Account (4000) -- we earned revenue

    This handler is triggered by the "sales.sale_confirmed" event.

    Event Payload:
        - sale_id (str): UUID of the confirmed sale
        - tenant_id (str): UUID of the business tenant
        - total (float): Total sale amount in NGN

    Args:
        envelope: The event envelope containing the sale confirmation payload.
        session: The async SQLAlchemy database session for persistence.
    """
    from sqlalchemy import select

    from app.accounting.models import Journal, JournalEntry
    from app.accounting.rpc import post_journal
    from app.accounting.repository import get_account_by_code
    from app.sales.models import Sale

    sale_id = envelope.payload.get("sale_id")
    tenant_id = envelope.payload.get("tenant_id") or (
        str(envelope.tenant_id) if envelope.tenant_id else None
    )
    total = envelope.payload.get("total")
    if not sale_id or not tenant_id or not total:
        return

    # Dedup: checkout already posts the sale journal synchronously; booking
    # again here would double-count cash and revenue.
    existing = await session.execute(
        select(Journal.id).where(
            Journal.tenant_id == UUID(tenant_id),
            Journal.reference_type == "sale",
            Journal.reference_id == UUID(sale_id),
            Journal.status == "posted",
        ).limit(1)
    )
    if existing.first():
        return

    # Store attribution: tag the journal with the sale's store when known
    sale_row = await session.execute(
        select(Sale).where(
            Sale.id == UUID(sale_id),
            Sale.tenant_id == UUID(tenant_id),
        ).limit(1)
    )
    sale = sale_row.scalar_one_or_none()
    if sale is None:
        return
    store_id = sale.store_id

    # Look up the Cash and Revenue accounts for this tenant
    cash_account = await get_account_by_code(session, UUID(tenant_id), "1000")
    revenue_account = await get_account_by_code(session, UUID(tenant_id), "4000")
    if not cash_account or not revenue_account:
        return

    description = f"Sale {sale_id}"
    await post_journal(
        session,
        business_id=tenant_id,
        user_id=None,
        description=description,
        entries=[
            {
                "account_id": str(cash_account.id),
                "debit": float(total),
                "credit": 0,
                "description": f"{description} - cash",
            },
            {
                "account_id": str(revenue_account.id),
                "debit": 0,
                "credit": float(total),
                "description": f"{description} - revenue",
            },
        ],
        ref_id=sale_id,
        ref_type="sale",
        store_id=str(store_id) if store_id else None,
        accounting_date=sale.created_at,
    )
    await scope_bump(tenant_id, "-", (SALES, ACCOUNTING, REPORTS))


async def handle_payment_succeeded(envelope: EventEnvelope, session: AsyncSession) -> None:
    """Create journal entries when a payment succeeds (card/transfer).

    When a card or transfer payment succeeds, two journal entries are created:
        1. Debit: Accounts Receivable (1100) -- customer now owes us
        2. Credit: Revenue Account (4000) -- we earned revenue

    This handler is triggered by the "payment.succeeded" event.

    Event Payload:
        - payment_id (str): UUID of the successful payment
        - tenant_id (str): UUID of the business tenant
        - amount (float): Payment amount in NGN

    Args:
        envelope: The event envelope containing the payment success payload.
        session: The async SQLAlchemy database session for persistence.
    """
    from sqlalchemy import select

    from app.accounting.models import Journal, JournalEntry
    from app.accounting.rpc import post_journal
    from app.accounting.repository import get_account_by_code
    from app.sales.models import Sale

    payment_id = envelope.payload.get("payment_id")
    tenant_id = envelope.payload.get("tenant_id") or (
        str(envelope.tenant_id) if envelope.tenant_id else None
    )
    amount = envelope.payload.get("amount")
    payment_date = envelope.payload.get("payment_date") or envelope.occurred_at
    if not payment_id or not tenant_id or not amount:
        return

    # Dedup: payments tied to a sale are already booked by checkout
    # (Dr cash/bank, Cr revenue) — only book payments with no sale journal.
    # Also guards against RabbitMQ redelivery of the same payment event.
    existing_payment = await session.execute(
        select(Journal.id).where(
            Journal.tenant_id == UUID(tenant_id),
            Journal.reference_type == "payment",
            Journal.reference_id == UUID(payment_id),
        ).limit(1)
    )
    if existing_payment.first():
        return
    sale_id = envelope.payload.get("sale_id")
    settles_receivable = False
    if sale_id:
        existing = await session.execute(
            select(Journal.id).where(
                Journal.tenant_id == UUID(tenant_id),
                Journal.reference_type == "sale",
                Journal.reference_id == UUID(sale_id),
                Journal.status == "posted",
            ).limit(1)
        )
        sale_journal_id = existing.scalar_one_or_none()
        if sale_journal_id:
            # A sale journal means the revenue is already recognised, so this
            # payment must not recognise it a second time — it settles what is
            # owed. Which is true depends on how the sale was booked: a sale
            # taken at the till already debited cash, so there is nothing left
            # to do, while one booked as unpaid debited receivables (1100) and
            # is waiting for exactly this entry. Read that off the entry rather
            # than the description, which is just the sale number.
            already_debited_receivable = await session.execute(
                select(JournalEntry.id).where(
                    JournalEntry.tenant_id == UUID(tenant_id),
                    JournalEntry.journal_id == sale_journal_id,
                    JournalEntry.account_code == "1100",
                    JournalEntry.debit > 0,
                ).limit(1)
            )
            if not already_debited_receivable.scalar_one_or_none():
                return
            settles_receivable = True

    # Store attribution: payment journals reference the payment (not the
    # sale), so the store must be resolved from the linked sale when present.
    store_id = None
    if sale_id:
        store_row = await session.execute(
            select(Sale.store_id).where(
                Sale.id == UUID(sale_id),
                Sale.tenant_id == UUID(tenant_id),
            ).limit(1)
        )
        store_id = store_row.scalar_one_or_none()

    # Look up the Accounts Receivable and Revenue accounts for this tenant
    receivable_account = await get_account_by_code(session, UUID(tenant_id), "1100")
    revenue_account = await get_account_by_code(session, UUID(tenant_id), "4000")
    if not receivable_account or not revenue_account:
        return

    description = f"Payment {payment_id}"
    # Debit entry. When settling a sale already recognised as a receivable, the
    # money has now arrived, so cash is debited and the receivable credited.
    # Otherwise there is no sale journal and this payment is the recognition:
    # debit the receivable, credit revenue.
    if settles_receivable:
        cash_account = await get_account_by_code(session, UUID(tenant_id), "1000")
        if not cash_account:
            return
        await post_journal(
            session,
            business_id=tenant_id,
            user_id=None,
            description=description,
            entries=[
                {
                    "account_id": str(cash_account.id),
                    "debit": float(amount),
                    "credit": 0,
                    "description": f"{description} - cash received",
                },
                {
                    "account_id": str(receivable_account.id),
                    "debit": 0,
                    "credit": float(amount),
                    "description": f"{description} - settles receivable",
                },
            ],
            ref_id=payment_id,
            ref_type="payment",
            store_id=str(store_id) if store_id else None,
            accounting_date=payment_date,
        )
        await scope_bump(tenant_id, "-", (SALES, ACCOUNTING, REPORTS))
        return

    await post_journal(
        session,
        business_id=tenant_id,
        user_id=None,
        description=description,
        entries=[
            {
                "account_id": str(receivable_account.id),
                "debit": float(amount),
                "credit": 0,
                "description": f"{description} - receivable",
            },
            {
                "account_id": str(revenue_account.id),
                "debit": 0,
                "credit": float(amount),
                "description": f"{description} - revenue",
            },
        ],
        ref_id=payment_id,
        ref_type="payment",
        store_id=str(store_id) if store_id else None,
        accounting_date=payment_date,
    )
    await scope_bump(tenant_id, "-", (SALES, ACCOUNTING, REPORTS))
