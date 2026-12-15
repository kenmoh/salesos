"""Invoice payment requests must use the pending state until posting succeeds."""

from uuid import uuid4

import pytest

from app.documents.models import Document
from app.documents.schemas import DocumentStatusCommand
from app.documents.service import plan_status_change


def _invoice(status: str) -> Document:
    return Document(
        id=uuid4(),
        tenant_id=uuid4(),
        doc_number="INV-STATUS-001",
        doc_type="invoice",
        status=status,
        total=100,
    )


def _command(invoice: Document, new_status: str) -> DocumentStatusCommand:
    return DocumentStatusCommand(
        document_id=invoice.id,
        tenant_id=invoice.tenant_id,
        actor_id=uuid4(),
        new_status=new_status,
    )


def test_paid_request_stores_pending_and_emits_paid_intent():
    invoice = _invoice("sent")

    updated, outbox = plan_status_change(_command(invoice, "paid"), invoice)

    assert updated.status == "payment_pending"
    assert outbox[0].event.payload["old_status"] == "sent"
    assert outbox[0].event.payload["new_status"] == "paid"


def test_draft_invoice_cannot_be_marked_paid():
    invoice = _invoice("draft")

    with pytest.raises(ValueError):
        plan_status_change(_command(invoice, "paid"), invoice)


def test_pending_invoice_cannot_be_voided():
    invoice = _invoice("payment_pending")

    with pytest.raises(ValueError):
        plan_status_change(_command(invoice, "void"), invoice)


def test_pending_invoice_cannot_receive_another_paid_request():
    invoice = _invoice("payment_pending")

    with pytest.raises(ValueError):
        plan_status_change(_command(invoice, "paid"), invoice)


@pytest.mark.asyncio
async def test_status_bridge_returns_payment_pending_for_paid_request(monkeypatch):
    from app.common import bridge
    from app.documents import repository

    invoice = _invoice("sent")
    actor_id = uuid4()

    class FakeSession:
        def __init__(self):
            self.added = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        def add(self, item):
            self.added.append(item)

        async def commit(self):
            return None

    class FakeDatabase:
        def __init__(self):
            self.session_value = FakeSession()

        def session(self):
            return self.session_value

    database = FakeDatabase()

    async def get_document(session, document_id, *, for_update=False):
        assert for_update
        return invoice

    async def update_status(session, document_id, status):
        invoice.status = status
        return invoice

    monkeypatch.setattr(bridge, "_get_sdb", lambda name: database)
    monkeypatch.setattr(repository, "get_document_by_id", get_document)
    monkeypatch.setattr(repository, "update_document_status", update_status)

    result = await bridge.update_document_status(
        str(invoice.tenant_id),
        str(invoice.id),
        str(actor_id),
        "paid",
    )

    assert result["status"] == "payment_pending"
    assert invoice.status == "payment_pending"
    assert len(database.session_value.added) == 1
    assert database.session_value.added[0].payload["new_status"] == "paid"