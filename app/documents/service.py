"""Document service layer for planning business logic.

This module contains pure planning functions that validate business rules and
create model instances without persisting them. The actual persistence is handled
by the repository layer. This separation keeps business logic testable and
independent of database concerns.

Planning Function Pattern:
    1. Accept a Command (Pydantic schema) as input
    2. Validate business rules (e.g., valid status transitions)
    3. Create model instances (in-memory, not persisted)
    4. Return a tuple of (Result, Model, [optional models], [OutboxWrite events])

Abbreviations Used in This Module
----------------------------------
- QT: Quote -- a price quotation offered to a customer.
- INV: Invoice -- a request for payment from a customer.
- RCP: Receipt -- proof that payment has been received.
- PO: Purchase Order -- an order placed with a supplier.
- AR: Accounts Receivable -- money owed TO the business by customers.
- NGN: Nigerian Naira -- the base currency for all financial amounts.
- OutboxWrite: A record to be written to the transactional outbox table for
    reliable event publishing (ensures events are published exactly once).

Document Lifecycle:
    - Documents start in "draft" status and can be edited.
    - When sent to a customer/supplier, status changes to "sent".
    - For invoices: "sent" → "payment_pending" → "paid" after settlement.
    - For quotes: "sent" → "accepted" (customer accepted) or "expired" (past有效期).
    - A payment-pending invoice cannot be voided.
"""

from datetime import UTC, datetime
from uuid import uuid4

from app.common.events.outbox import OutboxWrite
from app.documents.events import (
    document_created_event,
    document_status_changed_event,
)
from app.documents.models import Document, DocumentItem
from app.documents.schemas import (
    DocumentCreateCommand,
    DocumentResult,
    DocumentStatusCommand,
    DocumentUpdateCommand,
)
from app.taxes.calc import DEFAULT_TAX_ACCOUNT, TaxLine, compute_taxes

# Valid status values per document type.
VALID_TRANSITIONS: dict[str, list[str]] = {
    "quote": ["draft", "sent", "accepted", "expired", "void"],
    "invoice": ["draft", "sent", "payment_pending", "paid", "overdue", "void"],
    "receipt": ["draft", "issued", "void"],
    "purchase_order": ["draft", "sent", "confirmed", "received", "cancelled"],
}

INVOICE_STATUS_TRANSITIONS: dict[str, set[str]] = {
    "draft": {"sent", "void"},
    "sent": {"payment_pending", "overdue", "void"},
    "overdue": {"payment_pending", "void"},
    "payment_pending": set(),
    "paid": set(),
    "void": set(),
}


def _new_doc_number(doc_type: str) -> str:
    """Generate a unique document number based on the document type.

    Document numbers follow the format: PREFIX-YYYYMMDD-XXXXXXXX
    Where PREFIX is determined by the document type:
        - QT: Quote
        - INV: Invoice
        - RCP: Receipt
        - PO: Purchase Order

    Args:
        doc_type: The type of document (quote, invoice, receipt, purchase_order).

    Returns:
        A unique document number string.

    Example:
        >>> _new_doc_number("invoice")
        'INV-20260826-A1B2C3D4'
    """
    prefix = {"quote": "QT", "invoice": "INV", "receipt": "RCP", "purchase_order": "PO"}
    p = prefix.get(doc_type, "DOC")
    return f"{p}-{datetime.now(UTC).strftime('%Y%m%d')}-{uuid4().hex[:8].upper()}"


def _line_taxes(line) -> list[dict]:
    """The taxes a document line carries, or its bare rate as a stand-in.

    A caller that only knows a rate -- a client that predates tax selection,
    or a one-off script -- still gets taxed, but a rate has no name and no
    liability account, so it books as a generic tax rather than vanishing.
    """
    if line.taxes:
        return list(line.taxes)
    rate = float(line.tax_rate or 0)
    if not rate:
        return []
    return [
        {
            "id": None,
            "name": "Tax",
            "rate": rate,
            "account_code": DEFAULT_TAX_ACCOUNT,
        }
    ]


def plan_document_creation(
    command: DocumentCreateCommand,
) -> tuple[DocumentResult, Document, list[DocumentItem], list[OutboxWrite]]:
    """Plan the creation of a new document with line items.

    This function validates the command, calculates totals, and creates in-memory
    Document and DocumentItem models. It does NOT persist to the database.

    Financial Calculations:
        1. subtotal = sum(qty × unit_price) for all items
        2. discount = sum(qty × unit_price × discount_pct / 100) for all items
        3. tax = sum over lines of their assigned taxes on the discounted base
        4. total = (subtotal - discount) + tax

    Args:
        command: The DocumentCreateCommand containing document details and line items.
            Must include: tenant_id, actor_id, doc_type, items (at least 1).
            Optional: customer info, due_date, notes, terms, linked_sale_id.

    Returns:
        A tuple of:
            - DocumentResult: Pydantic result schema for API responses.
            - Document: SQLAlchemy model instance for database persistence.
            - list[DocumentItem]: List of line item models.
            - list[OutboxWrite]: Outbox events for reliable event publishing.

    Example:
        >>> command = DocumentCreateCommand(
        ...     tenant_id=uuid4(),
        ...     actor_id=uuid4(),
        ...     doc_type="invoice",
        ...     customer_name="John Doe",
        ...     items=[DocumentItemLine(description="Phone", qty=1, unit_price=85000)],
        ... )
        >>> result, doc, items, events = plan_document_creation(command)
        >>> print(result.doc_number)
        INV-20260826-A1B2C3D4
    """
    doc_id = uuid4()
    doc_number = _new_doc_number(command.doc_type)

    # Calculate financial totals from line items. Discounts are per line here,
    # so the calculator needs no cart discount to spread -- but it is still the
    # same calculator a sale uses, because a document that converts must keep
    # the tax it quoted.
    calc = compute_taxes(
        [
            TaxLine(
                qty=float(i.qty),
                unit_price=float(i.unit_price),
                discount_pct=float(i.discount_pct),
                taxes=_line_taxes(i),
                tax_inclusive=any(t.get("tax_inclusive") for t in _line_taxes(i)),
            )
            for i in command.items
        ]
    )
    subtotal = calc.subtotal
    discount_amt = calc.discount
    tax = calc.total_tax
    total = round(calc.taxable + tax, 2)

    # Receipts linked to sales start as "issued" (no draft needed)
    initial_status = "draft"
    if command.doc_type == "receipt" and command.linked_sale_id:
        initial_status = "issued"

    # Create the document header
    doc = Document(
        id=doc_id,
        tenant_id=command.tenant_id,
        doc_number=doc_number,
        doc_type=command.doc_type,
        status=initial_status,
        customer_id=command.customer_id,
        customer_name=command.customer_name,
        customer_email=command.customer_email,
        customer_phone=command.customer_phone,
        customer_address=command.customer_address,
        subtotal=subtotal,
        discount=discount_amt,
        tax=tax,
        total=total,
        due_date=command.due_date,
        notes=command.notes,
        terms=command.terms,
        linked_sale_id=command.linked_sale_id,
        store_id=command.store_id,
        show_bank_details=command.show_bank_details,
        created_by=command.actor_id,
    )

    # Create line items
    items = []
    for line, line_taxes, tax_rate, line_base, line_customer_total in zip(
        command.items, calc.line_taxes, calc.line_rates, calc.line_bases, calc.line_totals
    ):
        line_inclusive = any(t.get("tax_inclusive") for t in line_taxes)
        item = DocumentItem(
            id=uuid4(),
            document_id=doc_id,
            product_id=line.product_id,
            description=line.description,
            qty=float(line.qty),
            unit_price=float(line.unit_price),
            discount_pct=float(line.discount_pct),
            tax_rate=tax_rate if line_taxes else None,
            tax_breakdown=line_taxes or None,
            line_total=line_customer_total if line_inclusive else line_base,
        )
        items.append(item)

    # Create the document_created event for the outbox
    event = document_created_event(
        tenant_id=command.tenant_id,
        document_id=doc_id,
        doc_number=doc_number,
        doc_type=command.doc_type,
        total=str(total),
        created_by=command.actor_id,
        item_count=len(items),
        correlation_id=command.correlation_id,
    )

    result = DocumentResult(
        id=doc_id,
        tenant_id=command.tenant_id,
        doc_number=doc_number,
        doc_type=command.doc_type,
        status=initial_status,
        subtotal=subtotal,
        discount=discount_amt,
        tax=tax,
        total=total,
        item_count=len(items),
        due_date=command.due_date,
        linked_sale_id=str(command.linked_sale_id) if command.linked_sale_id else None,
        show_bank_details=command.show_bank_details,
    )

    outbox = [OutboxWrite(event=event, aggregate_type="document", aggregate_id=str(doc_id))]
    return result, doc, items, outbox


def plan_document_update(
    command: DocumentUpdateCommand,
    doc: Document,
) -> tuple[DocumentResult, Document, list[DocumentItem], list[OutboxWrite]]:
    """Plan updates to an existing draft document.

    Only draft documents may be edited. Customer details, dates, notes, terms,
    store, and the bank-details flag are applied directly. When ``items`` is
    provided it replaces every existing line item and the document totals are
    recomputed from the new lines.

    Args:
        command: The DocumentUpdateCommand with the fields to change.
        doc: The existing draft Document model to update.

    Returns:
        A tuple of:
            - DocumentResult: Pydantic result schema reflecting the updated document.
            - Document: The updated SQLAlchemy model (mutated in place).
            - list[DocumentItem]: New line item models when ``items`` was provided,
              otherwise an empty list (existing lines are left untouched).
            - list[OutboxWrite]: Always empty for updates; no side effects are emitted.

    Raises:
        ValueError: If the document is not in ``draft`` status.
    """
    if doc.status != "draft":
        raise ValueError("document_not_draft")

    doc.customer_id = command.customer_id
    doc.customer_name = command.customer_name
    doc.customer_email = command.customer_email
    doc.customer_phone = command.customer_phone
    doc.customer_address = command.customer_address
    doc.due_date = command.due_date
    doc.notes = command.notes
    doc.terms = command.terms
    doc.store_id = command.store_id
    doc.show_bank_details = command.show_bank_details

    items = []
    if command.items is not None:
        calc = compute_taxes(
            [
                TaxLine(
                    qty=float(i.qty),
                    unit_price=float(i.unit_price),
                    discount_pct=float(i.discount_pct),
                    taxes=_line_taxes(i),
                    tax_inclusive=any(t.get("tax_inclusive") for t in _line_taxes(i)),
                )
                for i in command.items
            ]
        )
        doc.subtotal = calc.subtotal
        doc.discount = calc.discount
        doc.tax = calc.total_tax
        doc.total = round(calc.taxable + calc.total_tax, 2)

        for line, line_taxes, tax_rate, line_base, line_customer_total in zip(
            command.items, calc.line_taxes, calc.line_rates, calc.line_bases, calc.line_totals
        ):
            line_inclusive = any(t.get("tax_inclusive") for t in line_taxes)
            items.append(
                DocumentItem(
                    id=uuid4(),
                    document_id=doc.id,
                    product_id=line.product_id,
                    description=line.description,
                    qty=float(line.qty),
                    unit_price=float(line.unit_price),
                    discount_pct=float(line.discount_pct),
                    tax_rate=tax_rate if line_taxes else None,
                    tax_breakdown=line_taxes or None,
                    line_total=line_customer_total if line_inclusive else line_base,
                )
            )

    result = DocumentResult(
        id=doc.id,
        tenant_id=doc.tenant_id,
        doc_number=doc.doc_number,
        doc_type=doc.doc_type,
        status=doc.status,
        subtotal=doc.subtotal,
        discount=doc.discount,
        tax=doc.tax,
        total=doc.total,
        item_count=len(items) if command.items is not None else 0,
        due_date=doc.due_date,
        linked_sale_id=str(doc.linked_sale_id) if doc.linked_sale_id else None,
        show_bank_details=doc.show_bank_details,
    )

    return result, doc, items, []


def plan_status_change(
    command: DocumentStatusCommand, doc: Document
) -> tuple[Document, list[OutboxWrite]]:
    """Plan a status change for a document with transition validation.

    This function validates that the requested status transition is allowed for
    the document type, then creates the status change event.

    Invoice transitions are checked against the current state. A paid request
    stores ``payment_pending`` and keeps ``paid`` in the event as the worker's
    settlement intent.

    Accounting Impact (handled by worker event handler):
        - invoice sent → sent: Creates AR record and journal entry
        - invoice payment_pending → paid: Posts payment and creates its receipt

    Args:
        command: The DocumentStatusCommand containing the new status.
        doc: The current Document model instance.

    Returns:
        A tuple of:
            - Document: Updated Document model with new status.
            - list[OutboxWrite]: Outbox events for the status change.

    Raises:
        ValueError: If the status transition is not allowed for this document type.

    Example:
        >>> command = DocumentStatusCommand(
        ...     document_id=doc.id,
        ...     tenant_id=doc.tenant_id,
        ...     actor_id=user_id,
        ...     new_status="sent",
        ... )
        >>> updated_doc, events = plan_status_change(command, doc)
    """
    old_status = doc.status
    event_status = command.new_status
    status_to_store = command.new_status

    if doc.doc_type == "invoice":
        if command.new_status == "payment_pending":
            raise ValueError("payment_pending is an internal invoice status")
        if command.new_status == "paid":
            status_to_store = "payment_pending"
        allowed = INVOICE_STATUS_TRANSITIONS.get(doc.status, set())
        if status_to_store not in allowed:
            raise ValueError(
                f"Invalid status transition '{doc.status}' to '{command.new_status}' "
                "for invoice"
            )
    else:
        allowed = VALID_TRANSITIONS.get(doc.doc_type, [])
        if command.new_status not in allowed:
            raise ValueError(
                f"Invalid status '{command.new_status}' for {doc.doc_type}. Allowed: {allowed}"
            )

    doc.status = status_to_store

    # Create the status_changed event for the outbox
    # Includes doc_type, total, customer info, and due_date for accounting worker
    event = document_status_changed_event(
        tenant_id=command.tenant_id,
        document_id=command.document_id,
        doc_number=doc.doc_number,
        doc_type=doc.doc_type,
        old_status=old_status,
        new_status=event_status,
        actor_id=command.actor_id,
        total=str(doc.total) if doc.total else None,
        customer_name=doc.customer_name,
        customer_id=doc.customer_id,
        due_date=doc.due_date.isoformat() if doc.due_date else None,
        correlation_id=command.correlation_id,
    )

    outbox = [
        OutboxWrite(event=event, aggregate_type="document", aggregate_id=str(command.document_id))
    ]
    return doc, outbox


def plan_accept_quote(doc: Document) -> tuple[Document, list[OutboxWrite]]:
    """Plan the acceptance of a quote for conversion to a sale.

    This function validates that the document is a quote in "sent" or "accepted"
    status, then marks it as "accepted" and creates the status change event.

    Args:
        doc: The Document model instance to accept.

    Returns:
        A tuple of:
            - Document: Updated Document model with status="accepted".
            - list[OutboxWrite]: Outbox events for the acceptance.

    Raises:
        ValueError: If the document is not a quote.
        ValueError: If the quote is not in "sent" or "accepted" status.

    Example:
        >>> updated_doc, events = plan_accept_quote(quote_doc)
        >>> print(updated_doc.status)
        accepted
    """
    if doc.doc_type != "quote":
        raise ValueError("Only quotes can be accepted for conversion")
    if doc.status not in ("sent", "accepted"):
        raise ValueError(f"Quote must be 'sent' or 'accepted', currently '{doc.status}'")

    old_status = doc.status
    doc.status = "accepted"

    event = document_status_changed_event(
        tenant_id=doc.tenant_id,
        document_id=doc.id,
        doc_number=doc.doc_number,
        doc_type=doc.doc_type,
        old_status=old_status,
        new_status="accepted",
        actor_id=doc.created_by,
        total=str(doc.total) if doc.total else None,
        customer_name=doc.customer_name,
        customer_id=doc.customer_id,
        due_date=doc.due_date.isoformat() if doc.due_date else None,
    )

    outbox = [OutboxWrite(event=event, aggregate_type="document", aggregate_id=str(doc.id))]
    return doc, outbox
