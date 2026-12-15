"""Retry policy for invoice status events in the documents consumer."""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.common.events.envelope import EventEnvelope
from app.common.events.inbox import InboxEvent
from app.common.events.names import DOCUMENT_STATUS_CHANGED
from app.common.messagebus.consumer import (
    INVOICE_STATUS_RETRY_DELAYS_MS,
    INVOICE_STATUS_RETRY_HEADER,
    EventConsumer,
)
from app.common.messagebus.setup import SERVICE_QUEUES
from app.common.db.session import set_rls_context
from app.core.config import settings


def _consumer(service_name="documents", database_session_factory=None):
    return EventConsumer(
        connection_url="amqp://guest:guest@localhost/",
        service_name=service_name,
        database_session_factory=database_session_factory,
    )


def _body(*, event_type=DOCUMENT_STATUS_CHANGED, doc_type="invoice"):
    envelope = EventEnvelope(
        event_type=event_type,
        tenant_id=uuid4(),
        payload={"doc_type": doc_type},
    )
    return envelope.model_dump_json().encode()


class _FakeQueue:
    def __init__(self, name, arguments=None):
        self.name = name
        self.arguments = arguments
        self.bindings = []

    async def bind(self, exchange, routing_key):
        self.bindings.append((exchange, routing_key))


class _FakeChannel:
    def __init__(self):
        self.exchanges = []
        self.queues = []
        self.published = []
        self.default_exchange = self
        self.publish_error = None

    async def declare_exchange(self, name, exchange_type, durable):
        exchange = SimpleNamespace(name=name, exchange_type=exchange_type, durable=durable)
        self.exchanges.append(exchange)
        return exchange

    async def declare_queue(self, name, durable, auto_delete, arguments=None):
        queue = _FakeQueue(name, arguments)
        self.queues.append(queue)
        return queue

    async def publish(self, message, routing_key, mandatory):
        if self.publish_error:
            raise self.publish_error
        self.published.append((message, routing_key, mandatory))


class _FakeMessage:
    def __init__(self, *, headers=None, body=None):
        self.headers = headers or {}
        self.body = body or _body()
        self.content_type = "application/json"
        self.message_id = str(uuid4())
        self.correlation_id = str(uuid4())
        self.acknowledged = False
        self.requeued = False

    async def ack(self):
        self.acknowledged = True

    async def nack(self, *, requeue):
        self.requeued = requeue


def test_only_invoice_document_status_events_are_retryable():
    consumer = _consumer()

    assert consumer._is_retryable_invoice_status(_body())
    assert not consumer._is_retryable_invoice_status(
        _body(event_type="documents.created")
    )
    assert not consumer._is_retryable_invoice_status(_body(doc_type="quote"))
    assert not _consumer("billing")._is_retryable_invoice_status(_body())


def test_documents_queue_is_configured_for_status_events():
    assert DOCUMENT_STATUS_CHANGED in SERVICE_QUEUES["documents"]


@pytest.mark.asyncio
async def test_retry_topology_uses_five_increasing_delays_and_documents_only_dlx():
    consumer = _consumer()
    channel = _FakeChannel()
    main_queue = _FakeQueue(consumer.queue_name)

    await consumer._declare_invoice_retry_topology(channel, main_queue)

    assert [queue.arguments["x-message-ttl"] for queue in channel.queues[:-1]] == list(
        INVOICE_STATUS_RETRY_DELAYS_MS
    )
    assert all(
        queue.arguments["x-dead-letter-exchange"] == consumer._retry_exchange_name
        and queue.arguments["x-dead-letter-routing-key"] == consumer.queue_name
        for queue in channel.queues[:-1]
    )
    assert channel.queues[-1].name == consumer._dead_letter_queue_name
    assert channel.exchanges[0].name == consumer._retry_exchange_name
    assert main_queue.bindings == [(channel.exchanges[0], consumer.queue_name)]


@pytest.mark.asyncio
async def test_failed_invoice_event_is_published_to_next_retry_queue():
    consumer = _consumer()
    channel = _FakeChannel()
    message = _FakeMessage()

    target = await consumer._route_failed_invoice_event(
        channel, message, RuntimeError("temporary database failure")
    )

    retry_message, routing_key, mandatory = channel.published[0]
    assert target == consumer._retry_queue_names[0]
    assert routing_key == target
    assert mandatory
    assert retry_message.body == message.body
    assert retry_message.headers[INVOICE_STATUS_RETRY_HEADER] == 1
    assert message.headers == {}


@pytest.mark.asyncio
async def test_exhausted_invoice_event_is_sent_to_dead_letter_queue():
    consumer = _consumer()
    channel = _FakeChannel()
    message = _FakeMessage(
        headers={INVOICE_STATUS_RETRY_HEADER: len(INVOICE_STATUS_RETRY_DELAYS_MS)}
    )

    target = await consumer._route_failed_invoice_event(
        channel, message, RuntimeError("persistent database failure")
    )

    retry_message, routing_key, _ = channel.published[0]
    assert target == consumer._dead_letter_queue_name
    assert routing_key == target
    assert retry_message.headers[INVOICE_STATUS_RETRY_HEADER] == 5
    assert retry_message.headers["x-dead-letter-reason"] == "persistent database failure"


@pytest.mark.asyncio
async def test_failed_invoice_delivery_is_acked_only_after_retry_publish():
    consumer = _consumer()
    channel = _FakeChannel()
    message = _FakeMessage()

    async def fail_handler(_message):
        raise RuntimeError("transient posting failure")

    consumer._handle_message = fail_handler
    outcome = await consumer._process_delivery(channel, message)

    assert outcome == f"routed:{consumer._retry_queue_names[0]}"
    assert len(channel.published) == 1
    assert message.acknowledged
    assert not message.requeued


@pytest.mark.asyncio
async def test_failed_unrelated_document_event_does_not_enter_retry_path():
    consumer = _consumer()
    channel = _FakeChannel()
    message = _FakeMessage(body=_body(doc_type="quote"))

    async def fail_handler(_message):
        raise RuntimeError("unrelated event failure")

    consumer._handle_message = fail_handler
    outcome = await consumer._process_delivery(channel, message)

    assert outcome == "runner-drop"
    assert not channel.published
    assert not message.acknowledged
    assert not message.requeued


@pytest.mark.asyncio
async def test_failed_retry_publish_requeues_original_message():
    consumer = _consumer()
    channel = _FakeChannel()
    channel.publish_error = RuntimeError("broker unavailable")
    message = _FakeMessage()

    async def fail_handler(_message):
        raise RuntimeError("posting failed")

    consumer._handle_message = fail_handler
    outcome = await consumer._process_delivery(channel, message)

    assert outcome == "requeued"
    assert message.requeued
    assert not message.acknowledged


@pytest.mark.asyncio
async def test_failed_handler_leaves_inbox_open_then_successful_replay_is_idempotent():
    engine = create_async_engine(settings.database_url)
    factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    try:
        async with factory() as session:
            tenant_id = (
                await session.execute(text("SELECT id FROM tenants LIMIT 1"))
            ).scalar()
        envelope = EventEnvelope(
            event_type=DOCUMENT_STATUS_CHANGED,
            tenant_id=tenant_id,
            payload={"doc_type": "invoice"},
        )
        message = _FakeMessage(body=envelope.model_dump_json().encode())
        consumer = _consumer(database_session_factory=factory)
        attempts = 0

        async def fail_handler(_envelope, _session):
            raise RuntimeError("posting failed")

        consumer.register_handler(DOCUMENT_STATUS_CHANGED, fail_handler)
        with pytest.raises(RuntimeError, match="posting failed"):
            await consumer._handle_message(message)

        async with factory() as session:
            await set_rls_context(session, str(tenant_id), str(tenant_id), "admin")
            inbox = await session.scalar(
                select(InboxEvent).where(
                    InboxEvent.event_id == envelope.event_id,
                    InboxEvent.service_name == "documents",
                )
            )
            assert inbox is None

        async def succeed_handler(_envelope, _session):
            nonlocal attempts
            attempts += 1

        consumer.register_handler(DOCUMENT_STATUS_CHANGED, succeed_handler)
        await consumer._handle_message(message)
        await consumer._handle_message(message)
        assert attempts == 1

        async with factory() as session:
            await set_rls_context(session, str(tenant_id), str(tenant_id), "admin")
            inbox = await session.scalar(
                select(InboxEvent).where(
                    InboxEvent.event_id == envelope.event_id,
                    InboxEvent.service_name == "documents",
                )
            )
            assert inbox is not None
    finally:
        await engine.dispose()