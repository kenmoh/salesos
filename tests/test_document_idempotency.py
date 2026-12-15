"""The invoice status handler must be safe to run twice.

An outbox event can be replayed after a retry or a broker redelivery. Before
the guards, replaying "invoice sent" posted Dr 1100 / Cr 4000 a second time
and double-counted the revenue, and replaying "invoice paid" credited 1100
again. These tests drive the handler twice and assert the ledger moved once.
"""

import hashlib
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text

from app.common.events.envelope import EventEnvelope


def _envelope(payload: dict, event_id=None) -> EventEnvelope:
    return EventEnvelope(
        event_id=event_id or uuid4(),
        event_type="document.status_changed",
        tenant_id=UUID(payload["tenant_id"]) if payload.get("tenant_id") else None,
        payload=payload,
    )


@pytest.fixture
async def session_factory():
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.common.db.session import set_rls_context
    from app.core.config import settings

    engine = create_async_engine(settings.database_url)
    factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    try:
        yield factory, set_rls_context
    finally:
        await engine.dispose()


@pytest.fixture
async def invoices(session_factory):
    """Factory for running a whole event sequence against the real database.

    Every scenario runs inside one transaction that is always rolled back, so
    a replayed event can be observed in the same transaction that created it
    without leaving test invoices behind in the shared database.
    """
    factory, set_rls_context = session_factory

    async def scenario(*payload_updates_list, prior_payment_amount=None):
        """Run the handler once per payload dict, then report the ledger state."""
        async with factory() as session:
            transaction = await session.begin()
            try:
                tenant = (
                    await session.execute(text("SELECT id FROM tenants LIMIT 1"))
                ).scalar()
                tenant_id = str(tenant)
                await set_rls_context(session, tenant_id, tenant_id, "admin")
                from app.accounting.models import ChartOfAccount

                account_codes = (
                    await session.execute(
                        select(ChartOfAccount.code).where(
                            ChartOfAccount.tenant_id == tenant,
                            ChartOfAccount.code.in_(("1000", "1100", "4000")),
                        )
                    )
                ).scalars().all()
                assert {"1000", "1100", "4000"}.issubset(account_codes)

                document_id = uuid4()
                doc_number = f"INV-IDEM-{document_id.hex[:8].upper()}"
                initial_status = (
                    "payment_pending"
                    if any(updates.get("new_status") == "paid" for updates in payload_updates_list)
                    else "sent"
                )
                if any(updates.get("new_status") == "paid" for updates in payload_updates_list):
                    payment_function = await session.execute(
                        text("""
                            SELECT to_regprocedure(
                                'fn_record_ar_payment(uuid,uuid,numeric,text,text,uuid,text,text,uuid)'
                            )
                        """)
                    )
                    if payment_function.scalar_one_or_none() is None:
                        pytest.skip("invoice paid integration requires the payment link migration")
                await session.execute(
                    text(
                        """
                        INSERT INTO documents (
                            id, tenant_id, doc_number, doc_type, status,
                            customer_name, subtotal, discount, tax, total,
                            created_at, updated_at
                        ) VALUES (
                            :id, :tenant, :number, 'invoice', 'sent',
                            'Idempotency Co', 0, 0, 0, :total, NOW(), NOW()
                        )
                        """
                    ),
                    {"id": document_id, "tenant": tenant, "number": doc_number,
                     "total": Decimal("100000")},
                )
                await session.execute(
                    text("UPDATE documents SET status = :status WHERE id = :id"),
                    {"status": initial_status, "id": document_id},
                )

                from app.worker.handlers.documents import handle_document_status_changed

                event_ids = {}
                seeded_partial_payment = False
                for updates in payload_updates_list:
                    payload = {
                            "tenant_id": tenant_id,
                            "document_id": str(document_id),
                            "doc_number": doc_number,
                            "doc_type": "invoice",
                            "old_status": "draft",
                            "new_status": "sent",
                            "total": "100000",
                            "customer_name": "Idempotency Co",
                            "customer_id": str(uuid4()),
                        } | updates
                    event_key = (payload["new_status"], payload.get("total"))
                    event_ids.setdefault(event_key, uuid4())
                    envelope = _envelope(payload, event_ids[event_key])
                    await handle_document_status_changed(envelope, session)
                    if (
                        prior_payment_amount
                        and not seeded_partial_payment
                        and payload["new_status"] == "sent"
                    ):
                        from app.accounting.models import AccountReceivable
                        from app.accounting.rpc import record_ar_payment

                        ar = await session.scalar(
                            select(AccountReceivable).where(
                                AccountReceivable.tenant_id == tenant,
                                AccountReceivable.invoice_id == document_id,
                            )
                        )
                        partial_result = await record_ar_payment(
                            session,
                            business_id=tenant_id,
                            ar_id=str(ar.id),
                            amount=float(prior_payment_amount),
                            payment_date="2026-01-01",
                            notes="Pre-existing partial payment",
                            recorded_by=None,
                            idempotency_key=str(uuid4()),
                            request_fingerprint=hashlib.sha256(
                                str(uuid4()).encode()
                            ).hexdigest(),
                            store_id=None,
                        )
                        assert not partial_result.get("error")
                        seeded_partial_payment = True

                result = await session.execute(
                    text(
                        """
                        SELECT
                          :expected_invoice_id AS invoice_id,
                          (SELECT COUNT(*) FROM journals
                            WHERE reference_id = :doc
                              AND reference_type = 'invoice_sent') AS sent_journals,
                          (SELECT COUNT(*) FROM ar_payments p
                            JOIN accounts_receivable ar ON ar.id = p.ar_id
                              AND ar.tenant_id = p.tenant_id
                            WHERE ar.invoice_id = :doc) AS paid_journals,
                          (SELECT COUNT(*) FROM accounts_receivable
                            WHERE invoice_id = :doc) AS ar_records,
                          (SELECT COUNT(*) FROM documents
                            WHERE source_invoice_id = :doc) AS receipt_count,
                          (SELECT COALESCE(SUM(total), 0) FROM documents
                            WHERE source_invoice_id = :doc) AS receipt_total,
                          (SELECT COUNT(*) FROM documents
                            WHERE source_invoice_id = :doc AND status = 'issued') AS issued_receipts,
                          (SELECT COUNT(*) FROM document_items i
                            JOIN documents r ON r.id = i.document_id
                            WHERE r.source_invoice_id = :doc) AS receipt_items,
                          (SELECT COALESCE(SUM(i.line_total), 0) FROM document_items i
                            JOIN documents r ON r.id = i.document_id
                            WHERE r.source_invoice_id = :doc) AS receipt_item_total,
                          (SELECT total FROM documents WHERE id = :doc) AS invoice_total,
                          (SELECT status FROM documents WHERE id = :doc) AS invoice_status,
                          (SELECT COUNT(*) FROM outbox_events
                            WHERE event_type = 'documents.document_created'
                              AND aggregate_id IN (
                                SELECT id::text FROM documents WHERE source_invoice_id = :doc
                              )) AS receipt_outbox_count,
                          (SELECT COALESCE(SUM(debit), 0) FROM journal_entries e
                            JOIN chart_of_accounts a ON a.id = e.account_id
                            JOIN journals j ON j.id = e.journal_id
                            WHERE e.account_code = '1100'
                              AND j.reference_type = 'invoice_sent'
                              AND j.reference_id = :doc) AS ar_debits,
                          (SELECT COALESCE(SUM(credit), 0) FROM journal_entries e
                            JOIN chart_of_accounts a ON a.id = e.account_id
                            JOIN journals j ON j.id = e.journal_id
                            WHERE e.account_code = '4000'
                              AND j.reference_type = 'invoice_sent'
                              AND j.reference_id = :doc) AS revenue_credits,
                          (SELECT COALESCE(SUM(e.credit), 0) FROM journal_entries e
                            JOIN ar_payments p ON p.journal_id = e.journal_id
                              AND p.tenant_id = e.tenant_id
                            JOIN accounts_receivable ar ON ar.id = p.ar_id
                              AND ar.tenant_id = p.tenant_id
                            WHERE e.account_code = '1100' AND ar.invoice_id = :doc) AS ar_credits
                        """
                    ),
                    {
                        "doc": document_id,
                        "expected_invoice_id": str(document_id),
                    },
                )
                from app.documents.models import Document
                from app.documents.repository import get_receipt_source_fields

                receipt_id = await session.scalar(
                    select(Document.id).where(Document.source_invoice_id == document_id)
                )
                source_fields = {
                    "source_invoice_id": None,
                    "invoice_number": None,
                    "payment_date": None,
                }
                if receipt_id:
                    source_fields = (
                        await get_receipt_source_fields(
                            session, [receipt_id], tenant
                        )
                    )[receipt_id]
                return SimpleNamespace(
                    **dict(result.first()._mapping),
                    **source_fields,
                )
            finally:
                await transaction.rollback()

    return scenario


class TestInvoiceSentIsIdempotent:
    async def test_first_delivery_books_once(self, invoices):
        row = await invoices({})
        assert row.sent_journals == 1
        assert row.ar_debits == Decimal("100000")
        assert row.revenue_credits == Decimal("100000")

    async def test_replay_does_not_book_twice(self, invoices):
        row = await invoices({}, {}, {})
        assert row.sent_journals == 1, "replayed event created a second journal"
        assert row.ar_debits == Decimal("100000"), "receivable was debited twice"
        assert row.revenue_credits == Decimal("100000"), "revenue was credited twice"


class TestInvoicePaidIsIdempotent:
    async def test_paid_settles_the_receivable_once(self, invoices):
        paid = {"new_status": "paid", "old_status": "sent"}
        row = await invoices({}, paid)

        assert row.paid_journals == 1
        assert row.ar_credits == Decimal("100000")

    async def test_replayed_paid_event_credits_ar_once(self, invoices):
        paid = {"new_status": "paid", "old_status": "sent"}
        row = await invoices({}, paid, paid, paid)

        assert row.paid_journals == 1, "replayed paid event created a second journal"
        assert row.ar_credits == Decimal("100000"), "receivable was credited twice"
        assert row.receipt_count == 1
        assert row.receipt_outbox_count == 1

    async def test_paid_event_uses_invoice_total_not_event_payload_total(self, invoices):
        paid = {"new_status": "paid", "old_status": "sent", "total": "60000"}
        row = await invoices({}, paid)

        assert row.paid_journals == 1
        assert row.ar_credits == Decimal("100000")
        assert row.receipt_total == Decimal("100000")


class TestInvoicePaidBeforeArExists:
    async def test_paid_event_creates_ar_and_invoice_journal_before_payment(self, invoices):
        paid = {"new_status": "paid", "old_status": "sent"}
        row = await invoices(paid)

        assert row.sent_journals == 1
        assert row.paid_journals == 1
        assert row.ar_debits == Decimal("100000")
        assert row.revenue_credits == Decimal("100000")
        assert row.ar_credits == Decimal("100000")
        assert row.ar_records == 1
        assert row.receipt_count == 1
        assert row.receipt_total == Decimal("100000")
        assert row.issued_receipts == 1
        assert row.receipt_items == 1
        assert row.receipt_item_total == Decimal("100000")
        assert row.invoice_status == "paid"
        assert row.receipt_outbox_count == 1
        assert row.source_invoice_id == str(row.invoice_id)
        assert row.invoice_number.startswith("INV-IDEM-")
        assert row.payment_date is not None

    async def test_receipt_uses_only_amount_applied_after_prior_partial_payment(self, invoices):
        paid = {"new_status": "paid", "old_status": "sent", "total": "100000"}
        row = await invoices({}, paid, prior_payment_amount=Decimal("40000"))

        assert row.paid_journals == 2
        assert row.ar_credits == Decimal("100000")
        assert row.receipt_count == 1
        assert row.receipt_total == Decimal("60000")
        assert row.issued_receipts == 1
        assert row.receipt_items == 1
        assert row.receipt_item_total == Decimal("60000")
        assert row.invoice_total == Decimal("100000")
        assert row.source_invoice_id == str(row.invoice_id)
        assert row.payment_date is not None


@pytest.mark.asyncio
async def test_payment_and_journal_roll_back_when_receipt_creation_fails(
    monkeypatch, session_factory
):
    from app.documents.models import Document
    from app.worker.handlers import documents as document_handlers

    factory, set_rls_context = session_factory

    async def fail_receipt_creation(*args, **kwargs):
        raise RuntimeError("receipt insert failed")

    monkeypatch.setattr(
        document_handlers,
        "_create_invoice_payment_receipt",
        fail_receipt_creation,
    )

    async with factory() as session:
        transaction = await session.begin()
        try:
            tenant = (
                await session.execute(text("SELECT id FROM tenants LIMIT 1"))
            ).scalar()
            tenant_id = str(tenant)
            await set_rls_context(session, tenant_id, tenant_id, "admin")
            invoice_id = uuid4()
            invoice = Document(
                id=invoice_id,
                tenant_id=tenant,
                doc_number=f"INV-ROLLBACK-{invoice_id.hex[:8]}",
                doc_type="invoice",
                status="payment_pending",
                customer_name="Rollback Co",
                subtotal=Decimal("100000"),
                discount=0,
                tax=0,
                total=Decimal("100000"),
            )
            session.add(invoice)
            await session.flush()

            from app.worker.handlers.documents import handle_document_status_changed

            sent_event = EventEnvelope(
                event_type="documents.status_changed",
                tenant_id=tenant,
                payload={
                    "document_id": str(invoice_id),
                    "doc_type": "invoice",
                    "new_status": "sent",
                },
            )
            await handle_document_status_changed(sent_event, session)

            paid_event = EventEnvelope(
                event_type="documents.status_changed",
                tenant_id=tenant,
                payload={
                    "document_id": str(invoice_id),
                    "doc_type": "invoice",
                    "new_status": "paid",
                    "total": "100000",
                },
            )
            with pytest.raises(RuntimeError, match="receipt insert failed"):
                async with session.begin_nested():
                    await handle_document_status_changed(paid_event, session)

            result = await session.execute(
                text(
                    """
                    SELECT
                      (SELECT status FROM documents WHERE id = :invoice_id) AS status,
                      (SELECT COUNT(*) FROM ar_payments p
                        JOIN accounts_receivable ar ON ar.id = p.ar_id
                        WHERE ar.invoice_id = :invoice_id) AS payments,
                      (SELECT COUNT(*) FROM documents
                        WHERE source_invoice_id = :invoice_id) AS receipts,
                      (SELECT COUNT(*) FROM journals
                        WHERE reference_id = :invoice_id
                          AND reference_type = 'invoice_sent') AS invoice_journals
                    """
                ),
                {"invoice_id": invoice_id},
            )
            state = result.first()
            assert state.status == "payment_pending"
            assert state.payments == 0
            assert state.receipts == 0
            assert state.invoice_journals == 1
        finally:
            await transaction.rollback()
