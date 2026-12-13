import pytest
from pydantic import ValidationError

from app.core.config import ApiSettings

REQUIRED_PRODUCTION_ENV = {
    "ENV": "production",
    "SECRET_KEY": "test-secret",
    "JWT_ACCESS_SECRET": "test-access",
    "JWT_REFRESH_SECRET": "test-refresh",
    "FLW_SECRET_KEY": "test-flw",
    "PAYSTACK_SECRET_KEY": "test-paystack",
    "PAYSTACK_WEBHOOK_SIGNING_SECRET": "whsec-test",
    "RABBIT_MQ_URL": "amqps://broker.example.com",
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
    settings = _production_settings(monkeypatch, RABBIT_MQ_URL="")

    with pytest.raises(SystemExit):
        settings.validate_production_secrets()


def test_production_validation_rejects_a_missing_paystack_secret(monkeypatch):
    settings = _production_settings(monkeypatch, PAYSTACK_SECRET_KEY="")

    with pytest.raises(SystemExit):
        settings.validate_production_secrets()


def test_production_validation_rejects_a_missing_paystack_webhook_secret(monkeypatch):
    settings = _production_settings(
        monkeypatch, PAYSTACK_WEBHOOK_SIGNING_SECRET=""
    )

    with pytest.raises(SystemExit):
        settings.validate_production_secrets()


def test_production_validation_still_requires_flutterwave_secret(monkeypatch):
    settings = _production_settings(monkeypatch, FLW_SECRET_KEY="")

    with pytest.raises(SystemExit):
        settings.validate_production_secrets()


def test_billing_payment_provider_defaults_to_paystack(monkeypatch):
    monkeypatch.delenv("BILLING_PAYMENT_PROVIDER", raising=False)

    assert ApiSettings(_env_file=None).billing_payment_provider == "paystack"


def test_billing_payment_provider_accepts_flutterwave(monkeypatch):
    settings = _production_settings(
        monkeypatch, BILLING_PAYMENT_PROVIDER="flutterwave"
    )

    assert settings.billing_payment_provider == "flutterwave"


def test_billing_payment_provider_rejects_unknown_value(monkeypatch):
    with pytest.raises(ValidationError):
        _production_settings(monkeypatch, BILLING_PAYMENT_PROVIDER="stripe")


def test_app_callback_url_is_configurable(monkeypatch):
    callback_url = "https://api.example.com/api/v1/payment/callback"
    settings = _production_settings(monkeypatch, APP_CALLBACK_URL=callback_url)

    assert settings.app_callback_url == callback_url
