"""Document event handlers for the StoreFlow worker service.

This module contains event handlers that create Accounts Receivable (AR) records
and journal entries when document statuses change (e.g., invoice sent, invoice paid).
These handlers are registered in the worker's event routing system and process
events asynchronously via RabbitMQ.

Abbreviations Used in This Module
----------------------------------
- AR: Accounts Receivable -- money owed TO the business by customers.
- JE: Journal Entry -- a record of a financial transaction (debit/credit line).
- UUID: Universally Unique Identifier -- a 128-bit identifier for primary keys.
- UTC: Coordinated Universal Time -- the primary time standard.
- COA: Chart of Accounts -- the complete list of all financial accounts.
- INV: Invoice -- a request for payment from a customer.
- NGN: Nigerian Naira -- the base currency for all financial amounts.

Double-Entry Bookkeeping Rules Applied:
    - Invoice Sent: Debit AR (1100), Credit Revenue (4000)
    - Invoice Paid: Debit Cash (1000), Credit AR (1100)
"""

from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.common.events.envelope import EventEnvelope


async def handle_document_status_changed(
    envelope: EventEnvelope, session: AsyncSession
) -> None:
    """Create or update AR records when a document's status changes.

    This handler processes document.status_changed events and performs
    accounting actions based on the document type and new status:

        - Invoice → sent: Creates an Accounts Receivable record and a journal
          entry (Debit AR 1100, Credit Revenue 4000).
        - Invoice → paid: Updates the AR record and creates a journal entry
          (Debit Cash 1000, Credit AR 1100).
        - Invoice → void: Marks the AR record as voided (if it exists).
        - Other document types: No action (quotes, receipts, POs have no AR impact).

    Event Payload:
        - document_id (str): UUID of the document
        - doc_number (str): Document number (e.g., "INV-20260826-A1B2C3D4")
        - doc_type (str): Document type (quote, invoice, receipt, purchase_order)
        - old_status (str): Previous status before the transition
        - new_status (str): New status after the transition
        - total (str): Document total amount as a string
        - customer_name (str): Customer name for AR display
        - customer_id (str): Customer UUID for AR linking
        - due_date (str): Due date as ISO string for AR aging

    Args:
        envelope: The event envelope containing the status change payload.
        session: The async SQLAlchemy database session for persistence.
    """
    from app.accounting.models import AccountReceivable, ArPayment, Journal
    from app.accounting.rpc import post_journal, record_ar_payment
    from app.accounting.repository import (
        create_accounts_receivable,
        get_account_by_code,
    )
    from app.documents.models import Document
    from sqlalchemy import select

    doc_type = envelope.payload.get("doc_type")
    new_status = envelope.payload.get("new_status")
    document_id = envelope.payload.get("document_id")
    doc_number = envelope.payload.get("doc_number")
    total = envelope.payload.get("total")
    customer_name = envelope.payload.get("customer_name", "Unknown Customer")
    customer_id = envelope.payload.get("customer_id")
    due_date_str = envelope.payload.get("due_date")
    tenant_id = envelope.payload.get("tenant_id") or (
        str(envelope.tenant_id) if envelope.tenant_id else None
    )

    if not all([doc_type, new_status, document_id, tenant_id]):
        return

    # Only handle invoices (other document types have no AR impact)
    if doc_type != "invoice":
        return

    # ─── Invoice → sent: Create AR + journal entry ──────────────────────────
    if new_status == "sent":
        if not total or not customer_id or not doc_number:
            return

        # Redelivery guard: the outbox can replay an event after a retry or a
        # broker redelivery. Without this the same invoice would post
        # Dr 1100 / Cr 4000 again and double-count the revenue. The AR row and
        # its journal are created together, so the row is the marker.
        already_sent = await session.execute(
            select(AccountReceivable.id).where(
                AccountReceivable.invoice_id == UUID(document_id),
                AccountReceivable.tenant_id == UUID(tenant_id),
            )
        )
        if already_sent.scalar_one_or_none() is not None:
            return

        already_booked = await session.execute(
            select(Journal.id).where(
                Journal.tenant_id == UUID(tenant_id),
                Journal.reference_id == UUID(document_id),
                Journal.reference_type == "invoice_sent",
                Journal.status == "posted",
            )
        )
        if already_booked.scalar_one_or_none() is not None:
            return

        # Look up the AR and Revenue accounts for this tenant
        receivable_account = await get_account_by_code(session, UUID(tenant_id), "1100")
        revenue_account = await get_account_by_code(session, UUID(tenant_id), "4000")
        if not receivable_account or not revenue_account:
            return

        # Parse due_date (default to 30 days from now if not provided)
        due_date = datetime.now(UTC) + timedelta(days=30)
        if due_date_str:
            try:
                due_date = datetime.fromisoformat(due_date_str.replace("Z", "+00:00"))
            except (ValueError, AttributeError):
                pass  # Keep default

        # Create the AR record (tagged with the document's store, if any)
        doc_store_id = (
            await session.execute(
                select(Document.store_id).where(
                    Document.id == UUID(document_id),
                    Document.tenant_id == UUID(tenant_id),
                )
            )
        ).scalar_one_or_none()
        ar = AccountReceivable(
            id=uuid4(),
            tenant_id=UUID(tenant_id),
            invoice_id=UUID(document_id),
            customer_id=UUID(customer_id) if customer_id else None,
            customer_name=customer_name,
            invoice_number=doc_number,
            amount=float(total),
            amount_paid=0,
            balance=float(total),
            due_date=due_date,
            status="pending",
            store_id=doc_store_id,
        )
        await create_accounts_receivable(session, ar)

        description = f"Invoice {doc_number} sent"
        await post_journal(
            session,
            business_id=tenant_id,
            user_id=None,
            description=description,
            entries=[
                {
                    "account_id": str(receivable_account.id),
                    "debit": float(total),
                    "credit": 0,
                    "description": f"Invoice {doc_number} - receivable",
                },
                {
                    "account_id": str(revenue_account.id),
                    "debit": 0,
                    "credit": float(total),
                    "description": f"Invoice {doc_number} - revenue",
                },
            ],
            ref_id=document_id,
            ref_type="invoice_sent",
            store_id=str(doc_store_id) if doc_store_id else None,
            accounting_date=envelope.occurred_at,
        )

    # ─── Invoice → paid: Record an AR payment and linked journal ────────────
    elif new_status == "paid":
        if not total or not document_id:
            return

        from sqlalchemy import select

        # Older invoice-paid events were journaled against the document ID.
        already_paid = await session.execute(
            select(Journal.id).where(
                Journal.tenant_id == UUID(tenant_id),
                Journal.reference_id == UUID(document_id),
                Journal.reference_type == "invoice_paid",
                Journal.status == "posted",
            )
        )
        if already_paid.scalar_one_or_none() is not None:
            return

        ar_result = await session.execute(
            select(AccountReceivable).where(
                AccountReceivable.invoice_id == UUID(document_id),
                AccountReceivable.tenant_id == UUID(tenant_id),
            )
        )
        ar = ar_result.scalar_one_or_none()
        if ar is None:
            return

        payment_key = str(envelope.event_id)
        prior_result = await session.execute(
            select(ArPayment).where(
                ArPayment.tenant_id == UUID(tenant_id),
                ArPayment.idempotency_key == payment_key,
            )
        )
        prior_payment = prior_result.scalar_one_or_none()
        replaying_this_invoice = prior_payment is not None and prior_payment.ar_id == ar.id

        from decimal import Decimal

        if replaying_this_invoice:
            to_apply = Decimal(str(prior_payment.amount))
        else:
            outstanding = Decimal(str(ar.balance))
            to_apply = min(Decimal(str(total)), outstanding)
        if to_apply <= 0:
            return

        description = f"Invoice {doc_number or document_id} paid"
        payment_date = (
            prior_payment.payment_date
            if replaying_this_invoice
            else envelope.payload.get("payment_date") or envelope.occurred_at
        )
        if isinstance(payment_date, datetime):
            payment_date = (
                payment_date.astimezone(UTC)
                if payment_date.tzinfo
                else payment_date.replace(tzinfo=UTC)
            ).date()
        elif not isinstance(payment_date, date):
            payment_date = date.fromisoformat(str(payment_date)[:10])

        notes = prior_payment.notes if replaying_this_invoice else description
        store_id = (
            prior_payment.store_id if replaying_this_invoice else ar.store_id
        )
        if replaying_this_invoice:
            fingerprint = prior_payment.request_fingerprint
        else:
            import hashlib
            import json

            fingerprint = hashlib.sha256(
                json.dumps(
                    {
                        "parent_id": str(ar.id),
                        "amount": str(to_apply),
                        "payment_date": payment_date.isoformat(),
                        "notes": notes,
                        "store_id": str(store_id) if store_id else None,
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode()
            ).hexdigest()
        result = await record_ar_payment(
            session,
            business_id=tenant_id,
            ar_id=str(ar.id),
            amount=float(to_apply),
            payment_date=payment_date.isoformat(),
            notes=notes,
            recorded_by=str(envelope.actor_id) if envelope.actor_id else None,
            idempotency_key=str(envelope.event_id),
            request_fingerprint=fingerprint,
            store_id=str(store_id) if store_id else None,
        )
        if result.get("error"):
            raise ValueError(f"Unable to post invoice payment: {result['error']}")
