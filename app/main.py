"""StoreFlow API entry point.

This module creates the FastAPI application, configures middleware,
and registers all route modules.
"""

import logging
from contextlib import asynccontextmanager
import logfire

from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse

from app.core.config import settings
from app.core.redis_client import close_redis

logging.basicConfig(
    level=logging.DEBUG if settings.debug else logging.INFO,
    format="%(asctime)s %(levelname)-8s %(name)s - %(message)s",
)
logger = logging.getLogger("storeflow")


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("StoreFlow %s starting [env=%s]", settings.app_version, settings.env)
    settings.validate_production_secrets()

    # NOTE: Background workers (Celery, outbox relay, event consumer) are NOT
    # started here. Spawning long-running worker subprocesses from the FastAPI
    # lifespan is not production-safe: there is no supervision, restarts, or
    # clean signal handling, and worker failures are silent. Run them as
    # separate managed processes (systemd, supervisord, Kubernetes Jobs, etc.):
    #
    #   celery -A app.worker.celery_app worker --pool=solo --concurrency=1
    #   python -m app.worker.outbox_runner
    #   python -m app.worker.consumer_runner
    #
    # The API process only serves HTTP. It publishes domain events to the
    # outbox_events table; the outbox relay publishes them to RabbitMQ.

    # Live event stream. The subscriber lives here rather than in the consumer
    # subprocess because it feeds SSE connections held by this process.
    from app.core.sse import broker

    yield

    await broker.shutdown()
    logger.info("StoreFlow shutting down")
    await close_redis()


def create_app() -> FastAPI:
    app = FastAPI(
        title="StoreFlow API",
        description="SaaS POS, Inventory, Invoicing and Accounting for businesses.",
        version=settings.app_version,
        docs_url="/docs" if not settings.is_production else None,
        redoc_url="/redoc" if not settings.is_production else None,
        lifespan=lifespan,
    )

    @app.exception_handler(Exception)
    async def global_exc_handler(request: Request, exc: Exception):
        request_id = getattr(request.state, "request_id", "")
        logger.exception("Unhandled exception: rid=%s path=%s", request_id, request.url.path)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": "An internal error occurred", "request_id": request_id},
        )

    # --- Middleware (order matters: last added = first executed) ---

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "X-Request-ID",
            "Accept",
            "Origin",
            "X-Requested-With",
            "X-Idempontency-Key",
        ],
        expose_headers=["X-Request-ID", "X-Process-Time", "X-RateLimit-IP", "Retry-After", "X-Idempontency-Key"],
        max_age=600,
    )
    app.add_middleware(GZipMiddleware, minimum_size=1000)
    if settings.is_production:
        app.add_middleware(
            TrustedHostMiddleware, allowed_hosts=["storeflowapi.servi-pal.com", "*.servi-pal.com"]
        )

    from app.middleware.csrf import CSRFTokenMiddleware
    from app.middleware.audit import AuditMiddleware
    from app.middleware.timeout import TimeoutMiddleware
    from app.middleware.security_headers import SecurityHeadersMiddleware
    from app.middleware.rate_limiter import DistributedRateLimiterMiddleware
    from app.middleware.webhook_replay import WebhookReplayMiddleware
    from app.middleware.request_validator import RequestValidatorMiddleware
    from app.middleware.ip_filter import IPFilterMiddleware
    from app.middleware.request_id import RequestIDMiddleware

    app.add_middleware(CSRFTokenMiddleware)
    app.add_middleware(AuditMiddleware)
    app.add_middleware(TimeoutMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(DistributedRateLimiterMiddleware)
    app.add_middleware(WebhookReplayMiddleware)
    app.add_middleware(RequestValidatorMiddleware)
    app.add_middleware(IPFilterMiddleware)
    app.add_middleware(RequestIDMiddleware)

    # --- Routers ---

    prefix = "/api/v1"

    from app.auth.routes import router as auth_router
    from app.inventory.routes import router as inventory_router
    from app.stores.routes import router as stores_router
    from app.sales.routes import router as sales_router
    from app.payments.routes import router as payments_router
    from app.payments.routes import webhook_router as flutterwave_webhook_router
    from app.accounting.routes import router as accounting_router
    from app.documents.routes import router as documents_router
    from app.reporting.routes import router as reports_router
    from app.identity.routes import router as security_router
    from app.cart.routes import router as cart_router
    from app.customers.routes import router as customers_router
    from app.ai.routes import router as ai_router
    from app.discounts.routes import router as discounts_router
    from app.discounts.routes import coupon_router
    from app.taxes.routes import router as taxes_router
    from app.tips.routes import router as tips_router

    for router in (
        auth_router,
        inventory_router,
        stores_router,
        sales_router,
        payments_router,
        accounting_router,
        documents_router,
        reports_router,
        security_router,
        cart_router,
        customers_router,
        ai_router,
        discounts_router,
        coupon_router,
        taxes_router,
        tips_router,
    ):
        app.include_router(router, prefix=prefix)

    app.include_router(flutterwave_webhook_router, prefix=prefix)

    from app.events.routes import router as events_router
    from app.catalog.routes import scan_router as scan_products_router
    from app.contact.routes import router as contact_router
    from app.waitlist.routes import router as waitlist_router

    app.include_router(scan_products_router, prefix=prefix)
    app.include_router(events_router, prefix=prefix)
    app.include_router(contact_router, prefix=prefix)
    app.include_router(waitlist_router, prefix=prefix)

    from app.platform.routes import router as platform_router
    from app.platform.analytics_extra import router as platform_analytics_router
    from app.platform.management import router as platform_management_router
    from app.platform.releases import (
        public_router as app_updates_router,
        router as platform_releases_router,
    )

    app.include_router(platform_router, prefix=prefix)
    app.include_router(platform_management_router, prefix=prefix)
    app.include_router(platform_analytics_router, prefix=prefix)
    app.include_router(platform_releases_router, prefix=prefix)
    app.include_router(app_updates_router, prefix=prefix)

    from app.billing import routes as billing_routes

    app.include_router(billing_routes.platform_billing_router, prefix="/api/v1/platform")
    app.include_router(billing_routes.tenant_billing_router, prefix=prefix)
    app.include_router(billing_routes.public_pricing_router, prefix=prefix)

    from app.stores.routes_sync import sync_router

    app.include_router(sync_router, prefix=prefix)

    from app.notifications.routes import notif_router

    app.include_router(notif_router, prefix=prefix)

    from app.feedback.routes import router as feedback_router

    app.include_router(feedback_router, prefix=prefix)

    # --- Health / Readiness ---

    @app.get("/health", tags=["System"], include_in_schema=False)
    async def health():
        from sqlalchemy import text

        health_status = {
            "status": "ok",
            "version": settings.app_version,
            "env": settings.env,
            "dependencies": {},
        }

        try:
            from app.common.db.session import SessionLocal

            async with SessionLocal() as session:
                await session.execute(text("SELECT 1"))
            health_status["dependencies"]["database"] = "ok"
        except Exception as e:
            health_status["status"] = "degraded"
            health_status["dependencies"]["database"] = f"error: {str(e)[:50]}"

        try:
            from app.core.redis_client import get_cache_redis

            redis = await get_cache_redis()
            if redis:
                await redis.ping()
                health_status["dependencies"]["redis"] = "ok"
            else:
                health_status["dependencies"]["redis"] = "unavailable"
        except Exception as e:
            health_status["status"] = "degraded"
            health_status["dependencies"]["redis"] = f"error: {str(e)[:50]}"
        finally:
            # Point the host out without the credentials so a wrong dashboard
            # value can be told apart from a network block.
            try:
                from urllib.parse import urlsplit

                parts = urlsplit(settings.redis_session_url)
                health_status["dependencies"]["redis_host"] = (
                    f"{parts.scheme}://{parts.hostname}:{parts.port}"
                )
            except Exception:
                pass

        return health_status

    @app.get("/ready", tags=["System"], include_in_schema=False)
    async def ready():
        return {"status": "ready"}

    return app


app = create_app()

logfire.configure(service_name="salesos")
logfire.instrument_system_metrics()
logfire.instrument_fastapi(app)


def run() -> None:
    """Console entrypoint for local API development."""
    import uvicorn

    uvicorn.run(
        "app.main:app", host="0.0.0.0", port=8000, reload=not settings.is_production
    )
