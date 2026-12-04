import pytest

from app.core.config import ApiSettings

REQUIRED_PRODUCTION_ENV = {
    "ENV": "production",
    "SECRET_KEY": "test-secret",
    "JWT_ACCESS_SECRET": "test-access",
    "JWT_REFRESH_SECRET": "test-refresh",
    "FLW_SECRET_KEY": "test-flw",
    "DATABASE_URL": "postgresql+asyncpg://user:pass@db.example.com:5432/storeflow",
}


def _production_settings(monkeypatch, **extra):
    for key, value in {**REQUIRED_PRODUCTION_ENV, **extra}.items():
        monkeypatch.setenv(key, value)
    return ApiSettings(_env_file=None)


def test_production_validation_reads_the_configured_broker(monkeypatch):
    settings = _production_settings(
        monkeypatch, RABBIT_MQ_URL="amqps://broker.example.com"
    )

    # The API settings expose the broker as celery_broker_url; validation used
    # to look for a rabbitmq_url attribute that does not exist and crashed
    # every production startup with AttributeError.
    settings.validate_production_secrets()


def test_production_validation_rejects_a_missing_broker(monkeypatch):
    monkeypatch.delenv("RABBIT_MQ_URL", raising=False)
    settings = _production_settings(monkeypatch)

    with pytest.raises(SystemExit):
        settings.validate_production_secrets()
