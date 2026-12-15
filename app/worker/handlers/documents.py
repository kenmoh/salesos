"""Document event handlers for invoice accounting and receipt posting."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.common.events.envelope import EventEnvelope


async def _ensure_invoice_ar_and_journal(
    session: AsyncSession,
    invoice,
    tenant_id: UUID,
    *,
    accounting_date: datetime,
):
    from sqlalchemy import select

    from app.accounting.models import AccountReceivable, Journal
    from app.accounting.repository import create_accounts_receivable, get_account_by_code
    from app.accounting.rpc import post_journal

    ar = await session.scalar(
        select(AccountReceivable)
        .where(
            AccountReceivable.tenant_id == tenant_id,
            AccountReceivable.invoice_id == invoice.id,
        )
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    if ar is None:
        total = Decimal(str(invoice.total))
        if total <= 0:
            raise ValueError("An invoice must have a positive total before posting")
        due_date = invoice.due_date or invoice.created_at + timedelta(days=30)
        ar = AccountReceivable(
            id=uuid4(),
            tenant_id=tenant_id,
            invoice_id=invoice.id,
            customer_id=invoice.customer_id,
            customer_name=invoice.customer_name or "Unknown Customer",
            invoice_number=invoice.doc_number,
            amount=total,
            amount_paid=0,
            balance=total,
            due_date=due_date,
            status="pending",
            store_id=invoice.store_id,
        )
        await create_accounts_receivable(session, ar)
    elif Decimal(str(ar.amount)) != Decimal(str(invoice.total)):
        raise ValueError("Invoice total does not match its accounts receivable record")

    if ar.tenant_id != tenant_id or ar.invoice_id != invoice.id:
        raise ValueError("Invoice and receivable tenant or source link mismatch")

    journal = await session.scalar(
        select(Journal)
        .where(
            Journal.tenant_id == tenant_id,
            Journal.reference_id == invoice.id,
            Journal.reference_type == "invoice_sent",
        )
        .with_for_update()
    )
    if journal is not None:
        if journal.status != "posted":
            raise ValueError("Invoice journal exists but is not posted")
        return ar

    receivable_account = await get_account_by_code(session, tenant_id, "1100")
    revenue_account = await get_account_by_code(session, tenant_id, "4000")
    if not receivable_account or not revenue_account:
        raise ValueError("Required invoice ledger accounts are missing")

    await post_journal(
        session,
        business_id=str(tenant_id),
        user_id=None,
        description=f"Invoice {invoice.doc_number} sent",
        entries=[
            {
                "account_id": str(receivable_account.id),
                "debit": float(ar.amount),
                "credit": 0,
                "description": f"Invoice {invoice.doc_number} - receivable",
            },
            {
                "account_id": str(revenue_account.id),
                "debit": 0,
                "credit": float(ar.amount),
                "description": f"Invoice {invoice.doc_number} - revenue",
            },
        ],
        ref_id=str(invoice.id),
        ref_type="invoice_sent",
        store_id=str(invoice.store_id) if invoice.store_id else None,
        accounting_date=accounting_date,
    )
    return ar


async def _create_invoice_payment_receipt(
    session: AsyncSession,
    envelope: EventEnvelope,
    invoice,
    ar,
    payment,
    tenant_id: UUID,
):
    from sqlalchemy import select

    from app.common.events.outbox import OutboxWrite
    from app.documents.events import document_created_event
    from app.documents.models import Document, DocumentItem
    from app.documents.service import _new_doc_number

    if invoice.tenant_id != tenant_id:
        raise ValueError("Invoice tenant does not match the payment event")
    if ar.tenant_id != tenant_id or ar.invoice_id != invoice.id:
        raise ValueError("Payment receivable does not belong to the source invoice")
    if payment.tenant_id != tenant_id or payment.ar_id != ar.id:
        raise ValueError("Payment tenant or receivable does not match the source invoice")

    receipt = await session.scalar(
        select(Document)
        .where(Document.source_payment_id == payment.id)
        .with_for_update()
    )
    if receipt is not None:
        if (
            receipt.tenant_id != tenant_id
            or receipt.source_invoice_id != invoice.id
            or receipt.doc_type != "receipt"
        ):
            raise ValueError("Existing payment receipt has mismatched source records")
        return receipt

    amount = Decimal(str(payment.amount))
    if amount <= 0:
        raise ValueError("A receipt requires a positive applied payment amount")
    created_by = envelope.actor_id or invoice.created_by
    receipt = Document(
        id=uuid4(),
        tenant_id=tenant_id,
        doc_number=_new_doc_number("receipt"),
        doc_type="receipt",
        status="issued",
        customer_id=invoice.customer_id,
        customer_name=invoice.customer_name,
        customer_email=invoice.customer_email,
        customer_phone=invoice.customer_phone,
        customer_address=invoice.customer_address,
        subtotal=amount,
        discount=0,
        tax=0,
        total=amount,
        notes=None,
        terms=None,
        source_invoice_id=invoice.id,
        source_payment_id=payment.id,
        store_id=invoice.store_id,
        show_bank_details=False,
        created_by=created_by,
    )
    item = DocumentItem(
        id=uuid4(),
        document_id=receipt.id,
        description=f"Payment received for invoice {invoice.doc_number}",
        qty=1,
        unit_price=amount,
        discount_pct=0,
        tax_rate=None,
        line_total=amount,
    )
    session.add_all((receipt, item))
    await session.flush()

    event = document_created_event(
        tenant_id=tenant_id,
        document_id=receipt.id,
        doc_number=receipt.doc_number,
        doc_type="receipt",
        total=str(amount),
        created_by=created_by,
        item_count=1,
        correlation_id=envelope.correlation_id,
    )
    session.add(
        OutboxWrite(
            event=event,
            aggregate_type="document",
            aggregate_id=str(receipt.id),
        ).to_model()
    )
    return receipt


async def handle_document_status_changed(
    envelope: EventEnvelope, session: AsyncSession
) -> None:
    """Create or update AR records when a document's status changes.

    This handler processes document.status_changed events and performs
    accounting actions based on the document type and new status:

        - Invoice → sent: Creates an Accounts Receivable record and a journal
          entry (Debit AR 1100, Credit Revenue 4000).
        - Invoice → paid: Posts the AR payment and journal, creates an issued
          receipt, and marks the invoice paid in the same transaction.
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
    from app.accounting.models import ArPayment, Journal
    from app.accounting.rpc import record_ar_payment
    from app.documents.models import Document
    from sqlalchemy import select

    doc_type = envelope.payload.get("doc_type")
    new_status = envelope.payload.get("new_status")
    document_id = envelope.payload.get("document_id")
    payload_tenant_id = envelope.payload.get("tenant_id")
    tenant_id = payload_tenant_id or (
        str(envelope.tenant_id) if envelope.tenant_id else None
    )

    # Only handle invoices (other document types have no AR impact)
    if doc_type != "invoice":
        return
    if new_status not in {"sent", "paid"}:
        return
    if not document_id or not tenant_id:
        raise ValueError("Invoice status event is missing its document or tenant ID")

    tenant_uuid = UUID(tenant_id)
    if envelope.tenant_id and payload_tenant_id and envelope.tenant_id != tenant_uuid:
        raise ValueError("Invoice status event tenant IDs do not match")

    invoice = await session.scalar(
        select(Document)
        .where(
            Document.id == UUID(document_id),
            Document.tenant_id == tenant_uuid,
        )
        .with_for_update()
    )
    if invoice is None or invoice.doc_type != "invoice":
        raise ValueError("Invoice status event source document was not found")

    # ─── Invoice → sent: Create AR + journal entry ──────────────────────────
    if new_status == "sent":
        await _ensure_invoice_ar_and_journal(
            session,
            invoice,
            tenant_uuid,
            accounting_date=envelope.occurred_at,
        )
        return

    # ─── Invoice → paid: Record an AR payment and linked journal ────────────
    elif new_status == "paid":
        if invoice.status in {"draft", "void"}:
            raise ValueError(f"Invoice in '{invoice.status}' status cannot be paid")

        # Older invoice-paid events were journaled against the document ID.
        already_paid = await session.scalar(
            select(Journal.id).where(
                Journal.tenant_id == tenant_uuid,
                Journal.reference_id == invoice.id,
                Journal.reference_type == "invoice_paid",
                Journal.status == "posted",
            )
        )
        if already_paid is not None:
            return

        ar = await _ensure_invoice_ar_and_journal(
            session,
            invoice,
            tenant_uuid,
            accounting_date=invoice.created_at,
        )

        payment_key = str(envelope.event_id)
        prior_payment = await session.scalar(
            select(ArPayment).where(
                ArPayment.tenant_id == tenant_uuid,
                ArPayment.idempotency_key == payment_key,
            ).with_for_update()
        )
        if prior_payment is not None and prior_payment.ar_id != ar.id:
            raise ValueError("Payment event idempotency key belongs to a different receivable")

        if prior_payment is not None:
            to_apply = Decimal(str(prior_payment.amount))
        else:
            outstanding = Decimal(str(ar.balance))
            to_apply = min(Decimal(str(invoice.total)), outstanding)
        if to_apply <= 0:
            if invoice.status == "paid":
                return
            raise ValueError("Invoice has no outstanding AR balance to settle")

        description = f"Invoice {invoice.doc_number} paid"
        payment_date = prior_payment.payment_date if prior_payment else (
            envelope.payload.get("payment_date") or envelope.occurred_at
        )
        if isinstance(payment_date, datetime):
            payment_date = (
                payment_date.astimezone(UTC)
                if payment_date.tzinfo
                else payment_date.replace(tzinfo=UTC)
            ).date()
        elif isinstance(payment_date, date):
            pass
        else:
            payment_date = date.fromisoformat(str(payment_date)[:10])

        notes = prior_payment.notes if prior_payment else description
        store_id = prior_payment.store_id if prior_payment else ar.store_id
        if prior_payment:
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
            business_id=str(tenant_uuid),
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

        payment_id = result.get("payment_id") or (
            str(prior_payment.id) if prior_payment else None
        )
        if not payment_id:
            raise ValueError("AR payment posting did not return a payment ID")
        payment = await session.scalar(
            select(ArPayment)
            .where(
                ArPayment.id == UUID(str(payment_id)),
                ArPayment.tenant_id == tenant_uuid,
            )
            .with_for_update()
        )
        if payment is None:
            raise ValueError("Posted AR payment could not be reloaded")

        await _create_invoice_payment_receipt(
            session,
            envelope,
            invoice,
            ar,
            payment,
            tenant_uuid,
        )
        invoice.status = "paid"
        await session.flush()
        return

