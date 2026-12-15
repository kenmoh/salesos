"""Receipt invoice references in document list and detail responses."""

from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.auth.schemas.responses import DocumentDetail, DocumentListItem
from app.documents.models import Document
from app.documents.repository import get_receipt_source_fields


class _FakeSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None


class _FakeDatabase:
    def session(self):
        return _FakeSession()


@pytest.mark.asyncio
async def test_receipt_source_lookup_returns_linked_invoice_and_payment_date():
    receipt_id = uuid4()
    invoice_id = uuid4()
    payment_date = datetime(2026, 3, 2, tzinfo=timezone.utc)

    class FakeSession:
        async def execute(self, statement):
            return [
                SimpleNamespace(
                    receipt_id=receipt_id,
                    invoice_id=invoice_id,
                    invoice_number="INV-20260301-ABC12345",
                    payment_date=payment_date,
                )
            ]

    fields = await get_receipt_source_fields(FakeSession(), [receipt_id], uuid4())

    assert fields[receipt_id] == {
        "source_invoice_id": str(invoice_id),
        "invoice_number": "INV-20260301-ABC12345",
        "payment_date": payment_date.isoformat(),
    }


@pytest.mark.asyncio
async def test_document_list_and_detail_include_receipt_source_fields(monkeypatch):
    from app.common import bridge
    from app.documents import repository

    tenant_id = uuid4()
    receipt = Document(
        id=uuid4(),
        tenant_id=tenant_id,
        doc_number="RCP-20260302-ABC12345",
        doc_type="receipt",
        status="issued",
        customer_name="Receipt Customer",
        subtotal=60000,
        discount=0,
        tax=0,
        total=60000,
        show_bank_details=False,
    )
    invoice_id = uuid4()
    payment_date = "2026-03-02T00:00:00+00:00"
    source_fields = {
        receipt.id: {
            "source_invoice_id": str(invoice_id),
            "invoice_number": "INV-20260301-ABC12345",
            "payment_date": payment_date,
        }
    }

    async def list_documents(*args, **kwargs):
        return [receipt]

    async def count_items(*args, **kwargs):
        return {receipt.id: 1}

    async def get_document(*args, **kwargs):
        return receipt

    async def get_items(*args, **kwargs):
        return []

    async def get_sources(*args, **kwargs):
        return source_fields

    monkeypatch.setattr(bridge, "_get_sdb", lambda name: _FakeDatabase())
    monkeypatch.setattr(repository, "list_documents_by_tenant", list_documents)
    monkeypatch.setattr(repository, "count_items_by_documents", count_items)
    monkeypatch.setattr(repository, "get_document_by_id", get_document)
    monkeypatch.setattr(repository, "get_document_items", get_items)
    monkeypatch.setattr(repository, "get_receipt_source_fields", get_sources)

    listed = await bridge.list_documents(str(tenant_id), doc_type="receipt")
    detail = await bridge.get_document_by_id(str(tenant_id), str(receipt.id))
    list_item = DocumentListItem.model_validate(listed["items"][0])
    detail_item = DocumentDetail.model_validate(detail)

    for item in (list_item, detail_item):
        assert item.source_invoice_id == str(invoice_id)
        assert item.invoice_number == "INV-20260301-ABC12345"
        assert item.payment_date == payment_date