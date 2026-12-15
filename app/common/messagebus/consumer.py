import json
import logging
from collections.abc import Callable, Coroutine
from typing import Any

import aio_pika
import logfire
from aio_pika.abc import AbstractIncomingMessage
from app.common.events.envelope import EventEnvelope
from app.common.events.inbox import InboxEvent
from app.common.events.names import DOCUMENT_STATUS_CHANGED
from app.common.messagebus.publisher import EXCHANGE_NAME, EXCHANGE_TYPE
from sqlalchemy import select, text

logger = logging.getLogger("storeflow.messagebus.consumer")

EventHandler = Callable[[EventEnvelope, Any], Coroutine[Any, Any, None]]
INVOICE_STATUS_RETRY_DELAYS_MS = (30_000, 60_000, 120_000, 240_000, 300_000)
INVOICE_STATUS_RETRY_HEADER = "x-invoice-status-retry-count"


class EventConsumer:
    """Consumes events from a RabbitMQ topic queue with idempotent inbox processing."""

    def __init__(
        self,
        connection_url: str,
        service_name: str,
        database_session_factory: Any,
        *,
        schema: str | None = None,
        queue_name: str | None = None,
        routing_keys: list[str] | None = None,
        prefetch_count: int = 10,
    ):
        self.connection_url = connection_url
        self.service_name = service_name
        self.database_session_factory = database_session_factory
        self.schema = schema or service_name
        self.queue_name = queue_name or f"{service_name}.events"
        self.routing_keys = routing_keys or ["#"]
        self.prefetch_count = prefetch_count
        self._handlers: dict[str, EventHandler] = {}
        self._running = False
        self._retry_exchange_name = f"{self.queue_name}.retry.exchange"
        self._retry_queue_names = [
            f"{self.queue_name}.retry.{attempt}"
            for attempt in range(1, len(INVOICE_STATUS_RETRY_DELAYS_MS) + 1)
        ]
        self._dead_letter_queue_name = f"{self.queue_name}.dead-letter"

    def register_handler(self, event_type: str, handler: EventHandler) -> None:
        self._handlers[event_type] = handler

    async def start(self) -> None:
        self._running = True
        connection = await aio_pika.connect_robust(self.connection_url)
        async with connection:
            channel = await connection.channel()
            await channel.set_qos(prefetch_count=self.prefetch_count)
            exchange = await channel.declare_exchange(EXCHANGE_NAME, EXCHANGE_TYPE, durable=True)
            queue = await channel.declare_queue(self.queue_name, durable=True, auto_delete=False)
            for key in self.routing_keys:
                await queue.bind(exchange, routing_key=key)
            if self.service_name == "documents":
                await self._declare_invoice_retry_topology(channel, queue)
            logger.info(
                "Consumer '%s' listening on %s with keys %s",
                self.service_name,
                self.queue_name,
                self.routing_keys,
            )
            async with queue.iterator() as queue_iter:
                async for message in queue_iter:
                    async with message.process(ignore_processed=True):
                        span: Any = None
                        try:
                            span = logfire.span(
                                "event.consume",
                                service=self.service_name,
                                queue=self.queue_name,
                            )
                            with span:
                                outcome = await self._process_delivery(channel, message)
                                span.set_attribute("outcome", outcome)
                        except Exception:
                            if span is not None:
                                span.set_attribute("outcome", "failed")
                            logger.exception("Unexpected consumer delivery failure")
                            if (
                                not message.processed
                                and self._is_retryable_invoice_status(message.body)
                            ):
                                await message.nack(requeue=True)

    async def stop(self) -> None:
        self._running = False

    async def _process_delivery(
        self,
        channel: Any,
        message: AbstractIncomingMessage,
    ) -> str:
        try:
            await self._handle_message(message)
            return "processed"
        except Exception as exc:
            if not self._is_retryable_invoice_status(message.body):
                logger.exception("Dropping unprocessable event after handler failure")
                logfire.span(
                    "event.failed",
                    service=self.service_name,
                    queue=self.queue_name,
                    outcome="runner-drop",
                )
                return "runner-drop"

            try:
                target_queue = await self._route_failed_invoice_event(
                    channel, message, exc
                )
                await message.ack()
                return f"routed:{target_queue}"
            except Exception:
                logger.exception("Could not route invoice status event; requeueing")
                await message.nack(requeue=True)
                return "requeued"

    async def _declare_invoice_retry_topology(self, channel: Any, queue: Any) -> None:
        retry_exchange = await channel.declare_exchange(
            self._retry_exchange_name,
            aio_pika.ExchangeType.DIRECT,
            durable=True,
        )
        await queue.bind(retry_exchange, routing_key=self.queue_name)

        for retry_queue_name, delay_ms in zip(
            self._retry_queue_names, INVOICE_STATUS_RETRY_DELAYS_MS
        ):
            await channel.declare_queue(
                retry_queue_name,
                durable=True,
                auto_delete=False,
                arguments={
                    "x-message-ttl": delay_ms,
                    "x-dead-letter-exchange": self._retry_exchange_name,
                    "x-dead-letter-routing-key": self.queue_name,
                },
            )

        await channel.declare_queue(
            self._dead_letter_queue_name,
            durable=True,
            auto_delete=False,
        )

    def _is_retryable_invoice_status(self, body: bytes) -> bool:
        if self.service_name != "documents":
            return False
        try:
            envelope = EventEnvelope(**json.loads(body.decode("utf-8")))
        except Exception:
            return False
        return (
            envelope.event_type == DOCUMENT_STATUS_CHANGED
            and envelope.payload.get("doc_type") == "invoice"
        )

    async def _route_failed_invoice_event(
        self,
        channel: Any,
        message: AbstractIncomingMessage,
        error: Exception,
    ) -> str:
        headers = dict(message.headers or {})
        try:
            retry_count = int(headers.get(INVOICE_STATUS_RETRY_HEADER, 0))
        except (TypeError, ValueError):
            retry_count = 0
        retry_count = max(0, retry_count)

        if retry_count >= len(INVOICE_STATUS_RETRY_DELAYS_MS):
            target_queue = self._dead_letter_queue_name
            headers["x-dead-letter-reason"] = str(error)[:500]
            logger.error(
                "Invoice status event exhausted %d retries; routed to %s",
                retry_count,
                target_queue,
            )
        else:
            retry_count += 1
            headers[INVOICE_STATUS_RETRY_HEADER] = retry_count
            target_queue = self._retry_queue_names[retry_count - 1]
            logger.warning(
                "Retrying invoice status event (%d/%d) via %s",
                retry_count,
                len(INVOICE_STATUS_RETRY_DELAYS_MS),
                target_queue,
            )

        retry_message = aio_pika.Message(
            body=message.body,
            content_type=message.content_type,
            headers=headers,
            message_id=message.message_id,
            correlation_id=message.correlation_id,
            delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
        )
        await channel.default_exchange.publish(
            retry_message,
            routing_key=target_queue,
            mandatory=True,
        )
        return target_queue

    async def _handle_message(self, message: AbstractIncomingMessage) -> None:
        try:
            body = json.loads(message.body.decode("utf-8"))
            envelope = EventEnvelope(**body)
        except Exception as exc:
            logger.error("Failed to parse event message: %s", exc)
            logfire.span(
                "event.failed",
                service=self.service_name,
                queue=self.queue_name,
                outcome="parse-error",
            )
            return

        async with self.database_session_factory() as session:
            async with session.begin():
                # Scope the transaction to the event's tenant so RLS-guarded
                # tables (documents, chart_of_accounts, accounts_receivable,
                # journals, ...) are visible/writable to the handler.
                tenant_id = envelope.tenant_id or envelope.payload.get("tenant_id")
                await session.execute(
                    text(
                        "SELECT set_config('app.business_id',:b,true),"
                        " set_config('app.user_id',:u,true),"
                        " set_config('app.role',:r,true)"
                    ),
                    {
                        "b": str(tenant_id) if tenant_id else "",
                        "u": str(envelope.actor_id or ""),
                        "r": "system",
                    },
                )

                # The inbox is keyed by (event_id, service_name): every
                # consumer that subscribes to the same event tracks its own
                # processing, so concurrent deliveries cannot collide.
                already_processed = await session.scalar(
                    select(InboxEvent).where(
                        InboxEvent.event_id == envelope.event_id,
                        InboxEvent.service_name == self.service_name,
                    )
                )
                if already_processed:
                    logger.debug("Skipping duplicate event %s", envelope.event_id)
                    return

                handler = self._handlers.get(envelope.event_type)
                if handler is None:
                    logger.debug("No handler for event type %s", envelope.event_type)
                else:
                    try:
                        await handler(envelope, session)
                        logger.debug("Processed event %s", envelope.event_type)
                    except Exception as exc:
                        logger.error("Handler failed for event %s: %s", envelope.event_type, exc)
                        logfire.span(
                            "event.failed",
                            service=self.service_name,
                            queue=self.queue_name,
                            event_id=str(envelope.event_id),
                            event_type=envelope.event_type,
                            outcome="handler-failed",
                        )
                        raise

                session.add(
                    InboxEvent(
                        event_id=envelope.event_id,
                        service_name=self.service_name,
                        event_type=envelope.event_type,
                    )
                )
