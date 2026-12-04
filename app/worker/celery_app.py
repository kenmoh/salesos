from celery import Celery
from celery.schedules import crontab

from app.common.settings import get_common_settings

settings = get_common_settings()

celery_app = Celery(
    "salesos",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
    include=[
        "app.worker.tasks",
    ],
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    # Nothing in this codebase reads task results (only .delay() is used, no
    # AsyncResult/Flower), so storing them is pure overhead. Writing results
    # also crashed the worker whenever the result backend was unreachable.
    # Keep this off unless a feature starts depending on task state.
    task_ignore_result=True,
    task_track_started=False,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    broker_connection_retry_on_startup=True,
    task_routes={
        "app.worker.tasks.task_process_notifications": {"queue": "notifications"},
        "app.worker.tasks.task_verify_payment": {"queue": "payments"},
        "app.worker.tasks.task_reconcile_events": {"queue": "sync"},
        "app.worker.tasks.task_cleanup_sessions": {"queue": "notifications"},
        "app.worker.tasks.task_check_suspicious_login": {"queue": "notifications"},
        "app.worker.tasks.task_generate_product_qr": {"queue": "catalog"},
        "app.worker.tasks.task_refresh_analytics_mvs": {"queue": "analytics"},
        "app.worker.tasks.task_cleanup_in_app_notifications": {"queue": "notifications"},
        "app.worker.tasks.task_generate_billing_invoices": {"queue": "billing"},
        "app.worker.tasks.task_send_subscription_reminders": {"queue": "notifications"},
    },
    # Beat schedule for periodic tasks
    beat_schedule={
        "process-notifications": {
            "task": "app.worker.tasks.task_process_notifications",
            "schedule": crontab(minute="*/5"),  # Every 5 minutes
        },
        "cleanup-expired-carts": {
            "task": "app.worker.tasks.task_cleanup_sessions",
            "schedule": crontab(minute=0, hour="*/1"),  # Every hour
        },
        "refresh-analytics": {
            "task": "app.worker.tasks.task_refresh_analytics_mvs",
            "schedule": crontab(minute=0, hour="*/2"),  # Every 2 hours
        },
        "cleanup-in-app-notifications": {
            "task": "app.worker.tasks.task_cleanup_in_app_notifications",
            "schedule": crontab(minute=0, hour="*/1"),  # Every hour
        },
        "queue-health": {
            "task": "app.worker.tasks.task_queue_health",
            "schedule": crontab(minute="*/5"),  # Every 5 minutes
        },
        "generate-billing-invoices": {
            "task": "app.worker.tasks.task_generate_billing_invoices",
            "schedule": crontab(minute=0, hour=0),  # Daily at midnight UTC
        },
        "send-subscription-reminders": {
            "task": "app.worker.tasks.task_send_subscription_reminders",
            "schedule": crontab(minute=5, hour=0),  # Daily at 00:05 UTC
        },
    },
)

# Logfire telemetry for the workers (no-op when no write token configured)
from app.common.observability import configure_worker_telemetry

configure_worker_telemetry("celery-worker")
