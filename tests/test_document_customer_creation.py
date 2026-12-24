from contextlib import asynccontextmanager
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import settings
from app.customers.models import Customer, CustomerType
from app.documents.customer_linking import get_or_create_document_customer
from app.documents.schemas import DocumentItemLine


class _Savepoint:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None


def _session_with_customers(customers):
    session = AsyncMock()
    session.add = MagicMock()
    result = MagicMock()
    result.scalars.return_value.all.return_value = customers
    session.execute.return_value = result
    session.begin_nested = MagicMock(return_value=_Savepoint())
    return session


class TestDocumentCustomerCreation:
    async def test_database_customer_is_reused_by_normalized_email(self):
        engine = create_async_engine(settings.admin_database_url or settings.database_url)
        tenant_id = uuid4()
        email = f"{uuid4().hex}@example.com"
        conn = await engine.connect()
        outer_transaction = await conn.begin()

        try:
            async with conn.begin_nested():
                session_factory = async_sessionmaker(
                    bind=conn,
                    expire_on_commit=False,
                    join_transaction_mode="create_savepoint",
                )
                async with session_factory() as session:
                    first_id = await get_or_create_document_customer(
                        session,
                        tenant_id=tenant_id,
                        doc_type="invoice",
                        customer_id=None,
                        name="Ada Lovelace",
                        email=email,
                        phone=None,
                        address=None,
                    )
                    second_id = await get_or_create_document_customer(
                        session,
                        tenant_id=tenant_id,
                        doc_type="invoice",
                        customer_id=None,
                        name="Ada",
                        email=f" {email.upper()} ",
                        phone=None,
                        address=None,
                    )
                    customer = await session.scalar(
                        select(Customer).where(
                            Customer.id == first_id,
                            Customer.tenant_id == tenant_id,
                        )
                    )

                    assert first_id == second_id
                    assert customer is not None
                    assert customer.type == CustomerType.CUSTOMER
        finally:
            await outer_transaction.rollback()
            await conn.close()
            await engine.dispose()

    async def test_reuses_customer_matched_by_email_or_phone(self):
        tenant_id = uuid4()
        existing = Customer(
            id=uuid4(),
            tenant_id=tenant_id,
            name="Ada Lovelace",
            type=CustomerType.CUSTOMER,
            email="ada@example.com",
            phone="5550100",
        )
        session = _session_with_customers([existing])

        customer_id = await get_or_create_document_customer(
            session,
            tenant_id=tenant_id,
            doc_type="invoice",
            customer_id=None,
            name="Ada",
            email=" ADA@example.com ",
            phone="5550100",
            address="Somewhere",
        )

        assert customer_id == existing.id
        session.add.assert_not_called()

    async def test_creates_customer_when_no_contact_match_exists(self):
        tenant_id = uuid4()
        session = _session_with_customers([])

        customer_id = await get_or_create_document_customer(
            session,
            tenant_id=tenant_id,
            doc_type="quote",
            customer_id=None,
            name="Grace Hopper",
            email="grace@example.com",
            phone=None,
            address="Arlington",
        )

        created = session.add.call_args.args[0]
        assert isinstance(created, Customer)
        assert customer_id == created.id
        assert created.tenant_id == tenant_id
        assert created.type == CustomerType.CUSTOMER
        assert created.name == "Grace Hopper"
        assert created.email == "grace@example.com"
        session.flush.assert_awaited_once()

    async def test_purchase_order_creates_vendor_record(self):
        session = _session_with_customers([])

        await get_or_create_document_customer(
            session,
            tenant_id=uuid4(),
            doc_type="purchase_order",
            customer_id=None,
            name="Acme Supplies",
            email=None,
            phone=None,
            address=None,
        )

        created = session.add.call_args.args[0]
        assert created.type == CustomerType.VENDOR

    async def test_existing_customer_id_is_preserved_without_lookup(self):
        session = _session_with_customers([])
        customer_id = uuid4()

        result = await get_or_create_document_customer(
            session,
            tenant_id=uuid4(),
            doc_type="invoice",
            customer_id=customer_id,
            name="Ada",
            email=None,
            phone=None,
            address=None,
        )

        assert result == customer_id
        session.execute.assert_not_awaited()

    async def test_conflicting_email_and_phone_matches_are_rejected(self):
        tenant_id = uuid4()
        email_match = Customer(
            id=uuid4(),
            tenant_id=tenant_id,
            name="Email Match",
            type=CustomerType.CUSTOMER,
            email="ada@example.com",
        )
        phone_match = Customer(
            id=uuid4(),
            tenant_id=tenant_id,
            name="Phone Match",
            type=CustomerType.CUSTOMER,
            phone="5550100",
        )
        session = _session_with_customers([email_match, phone_match])

        with pytest.raises(ValueError, match="customer_contact_conflict"):
            await get_or_create_document_customer(
                session,
                tenant_id=tenant_id,
                doc_type="invoice",
                customer_id=None,
                name="Ada",
                email="ada@example.com",
                phone="5550100",
                address=None,
            )

        session.add.assert_not_called()

    async def test_document_without_customer_details_stays_unlinked(self):
        session = _session_with_customers([])

        result = await get_or_create_document_customer(
            session,
            tenant_id=uuid4(),
            doc_type="invoice",
            customer_id=None,
            name=None,
            email=None,
            phone=None,
            address=None,
        )

        assert result is None
        session.execute.assert_not_awaited()

    async def test_document_creation_saves_the_resolved_customer_link(self, monkeypatch):
        import app.common.bridge as bridge
        import app.documents.customer_linking as customer_linking
        import app.documents.repository as document_repository

        tenant_id = uuid4()
        actor_id = uuid4()
        customer_id = uuid4()
        session = SimpleNamespace(add=MagicMock(), commit=AsyncMock())
        saved_documents = []

        @asynccontextmanager
        async def open_session():
            yield session

        async def save_document(_session, document):
            saved_documents.append(document)

        monkeypatch.setattr(
            bridge,
            "_get_sdb",
            MagicMock(return_value=SimpleNamespace(session=open_session)),
        )
        monkeypatch.setattr(
            "app.billing.fees.assert_billing_headroom", AsyncMock()
        )
        count_documents = AsyncMock(return_value=100)
        enforce_document_limit = AsyncMock()
        monkeypatch.setattr(
            "app.billing.limits.count_tenant_documents", count_documents
        )
        monkeypatch.setattr(
            "app.billing.limits.enforce_limit", enforce_document_limit
        )
        monkeypatch.setattr(
            bridge,
            "_resolve_document_item_lines",
            AsyncMock(
                return_value=[
                    DocumentItemLine(
                        description="Widget",
                        qty=Decimal("1"),
                        unit_price=Decimal("100"),
                    )
                ]
            ),
        )
        resolve_customer = AsyncMock(return_value=customer_id)
        monkeypatch.setattr(
            customer_linking, "get_or_create_document_customer", resolve_customer
        )
        monkeypatch.setattr(document_repository, "create_document", save_document)
        monkeypatch.setattr(
            document_repository, "create_document_items", AsyncMock()
        )
        book_document_fee = AsyncMock()
        monkeypatch.setattr(
            "app.platform.fee_calculator.book_document_fee", book_document_fee
        )

        await bridge.create_document(
            tenant_id=str(tenant_id),
            actor_id=str(actor_id),
            doc_type="invoice",
            items=[{"description": "Widget", "qty": 1, "unit_price": 100}],
            customer_name="Ada Lovelace",
            customer_email="ada@example.com",
        )

        assert saved_documents[0].customer_id == customer_id
        resolve_customer.assert_awaited_once()
        assert resolve_customer.await_args.kwargs["tenant_id"] == tenant_id
        assert resolve_customer.await_args.kwargs["doc_type"] == "invoice"
        assert resolve_customer.await_args.kwargs["name"] == "Ada Lovelace"
        count_documents.assert_not_awaited()
        enforce_document_limit.assert_not_awaited()
        book_document_fee.assert_awaited_once()
        session.commit.assert_awaited_once()