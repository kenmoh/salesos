from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from app.accounting import repository
from app.common import bridge
from app.common import services


@pytest.mark.parametrize("insert_server_event", [False, True])
async def test_sync_event_insert_compiles_payload_as_jsonb(insert_server_event):
    session = MagicMock()
    session.execute = AsyncMock(return_value=MagicMock(scalar=MagicMock(return_value="event-id")))

    if insert_server_event:
        await services.queue_server_event(
            session=session,
            business_id="tenant-id",
            tenant_id="tenant-id",
            event_type="sale.created",
            payload={"sale_id": "sale-id"},
        )
    else:
        await services.process_sync_batch(
            session=session,
            business_id="tenant-id",
            user_id="user-id",
            events=[
                {
                    "event_type": "legacy",
                    "client_id": None,
                    "client_ts": None,
                    "payload": {"sale_id": "sale-id"},
                }
            ],
        )

    statement = session.execute.call_args_list[0].args[0]
    compiled = statement.compile(dialect=postgresql.dialect())

    assert "payload" in compiled.params
    assert ":payload" not in str(compiled)
    assert "CAST(" in str(compiled)


@pytest.mark.parametrize(
    ("status", "set_applied_at", "increment_retry"),
    [
        ("pending", False, False),
        ("processed", True, False),
        ("failed", True, True),
    ],
)
async def test_mark_sync_event_uses_separately_typed_status_flags(
    status, set_applied_at, increment_retry
):
    session = MagicMock()
    session.execute = AsyncMock()

    await services._mark_sync_event(
        session,
        "event-id",
        status=status,
        error="event error" if status == "failed" else None,
    )

    statement, parameters = session.execute.call_args.args
    compiled = statement.compile(dialect=postgresql.dialect())

    assert "status" in compiled.params
    assert "set_applied_at" in compiled.params
    assert "increment_retry" in compiled.params
    assert parameters["set_applied_at"] is set_applied_at
    assert parameters["increment_retry"] is increment_retry
    assert "IN ('processed','failed')" not in str(statement)


async def test_accounting_rpc_normalizes_date_and_passes_store(monkeypatch):
    from datetime import date

    from app.accounting import rpc

    tenant_id = uuid4()
    store_id = uuid4()
    call_scalar = AsyncMock(return_value=uuid4())
    monkeypatch.setattr(rpc, "call_scalar", call_scalar)

    await rpc.post_journal(
        MagicMock(),
        business_id=str(tenant_id),
        user_id=None,
        description="backdated journal",
        entries=[],
        store_id=str(store_id),
        accounting_date="2024-05-10",
    )

    call_scalar.assert_awaited_once()
    assert call_scalar.call_args.kwargs["p_store_id"] == store_id
    assert call_scalar.call_args.kwargs["p_accounting_date"] == date(2024, 5, 10)


async def test_settle_sale_receivable_resolves_accounts(monkeypatch):
    from types import SimpleNamespace

    from app.accounting import rpc
    from app.common.db import session as db_session

    tenant_id = uuid4()
    sale_id = uuid4()
    store_id = uuid4()
    account = SimpleNamespace(id=uuid4(), code="1000")
    receivable = SimpleNamespace(
        balance=5,
        amount_paid=0,
        status="pending",
    )
    scalar_result = MagicMock(first=MagicMock(return_value=receivable))
    session = MagicMock()
    session.execute = AsyncMock(
        return_value=MagicMock(scalars=MagicMock(return_value=scalar_result))
    )
    set_rls_context = AsyncMock()
    get_account_by_code = AsyncMock(return_value=account)
    post_journal = AsyncMock()
    monkeypatch.setattr(db_session, "set_rls_context", set_rls_context)
    monkeypatch.setattr(repository, "get_account_by_code", get_account_by_code)
    monkeypatch.setattr(rpc, "post_journal", post_journal)

    await bridge._settle_sale_receivable(
        session,
        business_id=str(tenant_id),
        sale=SimpleNamespace(
            id=sale_id,
            sale_number="SALE-1",
            store_id=store_id,
        ),
        amount=5,
        method="cash",
    )

    get_account_by_code.assert_awaited()
    post_journal.assert_awaited_once()
    assert post_journal.call_args.kwargs["store_id"] == str(store_id)
    assert receivable.amount_paid == 5
    assert receivable.balance == 0
    assert receivable.status == "paid"


async def test_sale_worker_posts_with_source_store(monkeypatch):
    from types import SimpleNamespace

    from app.accounting import repository, rpc
    from app.common.events.envelope import EventEnvelope
    from app.worker.handlers import accounting
    from datetime import datetime

    tenant_id = uuid4()
    sale_id = uuid4()
    store_id = uuid4()
    sale = SimpleNamespace(
        store_id=store_id,
        created_at=datetime(2024, 5, 6),
    )
    cash_account = SimpleNamespace(id=uuid4())
    revenue_account = SimpleNamespace(id=uuid4())
    session = MagicMock()
    session.execute = AsyncMock(
        side_effect=[
            MagicMock(first=MagicMock(return_value=None)),
            MagicMock(scalar_one_or_none=MagicMock(return_value=sale)),
        ]
    )
    get_account_by_code = AsyncMock(side_effect=[cash_account, revenue_account])
    post_journal = AsyncMock()
    monkeypatch.setattr(repository, "get_account_by_code", get_account_by_code)
    monkeypatch.setattr(rpc, "post_journal", post_journal)
    monkeypatch.setattr(accounting, "scope_bump", AsyncMock())

    await accounting.handle_sale_confirmed(
        EventEnvelope(
            event_type="sales.sale_confirmed",
            tenant_id=tenant_id,
            payload={
                "tenant_id": str(tenant_id),
                "sale_id": str(sale_id),
                "total": 25,
            },
        ),
        session,
    )

    post_journal.assert_awaited_once()
    assert post_journal.call_args.kwargs["store_id"] == str(store_id)
    assert post_journal.call_args.kwargs["accounting_date"] == sale.created_at


async def test_invoice_paid_worker_uses_event_idempotency_and_source_store(monkeypatch):
    from types import SimpleNamespace

    from app.accounting import rpc
    from app.common.events.envelope import EventEnvelope
    from app.worker.handlers import documents

    tenant_id = uuid4()
    document_id = uuid4()
    store_id = uuid4()
    event_id = uuid4()
    ar = SimpleNamespace(
        id=uuid4(),
        invoice_id=document_id,
        tenant_id=tenant_id,
        balance=100,
        store_id=store_id,
    )
    session = MagicMock()
    session.execute = AsyncMock(
        side_effect=[
            MagicMock(scalar_one_or_none=MagicMock(return_value=None)),
            MagicMock(scalar_one_or_none=MagicMock(return_value=ar)),
            MagicMock(scalar_one_or_none=MagicMock(return_value=None)),
        ]
    )
    record_payment = AsyncMock(
        return_value={
            "payment_id": str(uuid4()),
            "journal_id": str(uuid4()),
            "error": None,
        }
    )
    monkeypatch.setattr(rpc, "record_ar_payment", record_payment)
    envelope = EventEnvelope(
        event_id=event_id,
        event_type="documents.status_changed",
        tenant_id=tenant_id,
        payload={
            "tenant_id": str(tenant_id),
            "document_id": str(document_id),
            "doc_type": "invoice",
            "new_status": "paid",
            "doc_number": "INV-1",
            "total": "75.00",
        },
    )

    await documents.handle_document_status_changed(envelope, session)

    record_payment.assert_awaited_once()
    assert record_payment.call_args.kwargs["ar_id"] == str(ar.id)
    assert record_payment.call_args.kwargs["amount"] == 75
    assert record_payment.call_args.kwargs["idempotency_key"] == str(event_id)
    assert record_payment.call_args.kwargs["store_id"] == str(store_id)
    assert len(record_payment.call_args.kwargs["request_fingerprint"]) == 64
