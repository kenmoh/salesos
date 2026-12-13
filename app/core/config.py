"""Application configuration module.

This module defines the ApiSettings class which loads configuration
from environment variables and .env files. It includes validation
for critical secrets required in production.
"""

import logging
import re
import sys
from functools import lru_cache
from typing import Literal
from urllib.parse import quote

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger("storeflow.config")


class ApiSettings(BaseSettings):
    """Application settings loaded from environment variables.

    All settings can be overridden via environment variables or .env file.
    Critical secrets (JWT_ACCESS_SECRET, JWT_REFRESH_SECRET, SECRET_KEY)
    are validated at startup in production mode.
    """

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "StoreFlow"
    app_version: str = "0.1.0"
    env: Literal["development", "staging", "production"] = "development"
    debug: bool = False

    secret_key: str = Field(default="", alias="SECRET_KEY")
    allowed_origins: list[str] = Field(
        default=[
            "http://localhost:8080",
            "http://localhost:8000",
            "http://localhost:8001",
            "http://localhost:3000",
            "http://localhost:5173",
            "http://localhost:4319",
            "http://localhost:4321",
            "http://localhost:4322",
            "https://storeflow.servi-pal.com",
        ],
        alias="ALLOWED_ORIGINS",
    )

    db_user: str = Field(default="storeflow_app", alias="DATABASE_USER")
    db_password: str = Field(default="", alias="DATABASE_PASSWORD")
    db_name: str = Field(default="storeflow", alias="DATABASE_NAME")
    database_url: str = ""
    admin_database_url: str = ""
    database_url_sync: str = ""
    db_pool_size: int = 20
    db_max_overflow: int = 10
    db_echo: bool = False

    def model_post_init(self, __context) -> None:
        pw = quote(self.db_password) if self.db_password else ""
        user = self.db_user
        db = self.db_name
        ssl = "?sslmode=require" if self.is_production else ""
        if not self.database_url:
            self.database_url = f"postgresql+asyncpg://{user}:{pw}@localhost:5432/{db}{ssl}"
        if not self.database_url_sync:
            self.database_url_sync = f"postgresql+psycopg2://{user}:{pw}@localhost:5432/{db}{ssl}"

    redis_url: str = Field(default="redis://localhost:6379/0", alias="REDIS_URL")
    redis_cache_db: int = 1
    redis_session_db: int = 2

    jwt_algorithm: str = "HS256"
    jwt_access_secret: str = Field(default="", alias="JWT_ACCESS_SECRET")
    jwt_refresh_secret: str = Field(default="", alias="JWT_REFRESH_SECRET")
    access_token_expire_minutes: int = 600
    refresh_token_expire_days: int = 7

    totp_issuer: str = "StoreFlow"
    password_bcrypt_rounds: int = 12

    celery_broker_url: str = Field(default="", alias="RABBIT_MQ_URL")
    celery_result_backend: str = ""

    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    smtp_user: str = "noreply@salesos.ng"
    smtp_password: str = ""
    email_from_name: str = "StoreFlow"

    resend_api_key: str = Field(default="", alias="RESEND_API_KEY")
    resend_from_email: str = Field(default="noreply@storeflow.ng", alias="RESEND_FROM_EMAIL")

    logfire_token: str = Field(default="", alias="LOGFIRE_TOKEN")

    termii_api_key: str = Field(default="", alias="TERMII_API_KEY")
    termii_from: str = Field(default="StoreFlow", alias="TERMII_FROM")
    termii_base_url: str = Field(
        default="https://api.termii.com/api", alias="TERMII_BASE_URL"
    )

    flutterwave_secret_key: str = Field(default="", alias="FLW_SECRET_KEY")
    flutterwave_public_key: str = Field(default="", alias="FLUTTERWAVE_PUBLIC_KEY")
    flutterwave_secret_hash: str = Field(default="", alias="FLW_SECRET_HASH")
    flutterwave_base_url: str = Field(
        default="https://api.flutterwave.com/v3", alias="FLUTTERWAVE_BASE_URL"
    )
    paystack_secret_key: str = Field(default="", alias="PAYSTACK_SECRET_KEY")
    paystack_webhook_signing_secret: str = Field(
        default="", alias="PAYSTACK_WEBHOOK_SIGNING_SECRET"
    )
    paystack_base_url: str = Field(
        default="https://api.paystack.co", alias="PAYSTACK_BASE_URL"
    )
    billing_payment_provider: Literal["paystack", "flutterwave"] = Field(
        default="paystack", alias="BILLING_PAYMENT_PROVIDER"
    )
    # Where the browser lands after a hosted payment completes. The callback
    # page displays status; provider webhooks settle the billing effect.
    # NOTE: must include the /api/v1 prefix — the callback route lives on
    # the API, so `…/payment/callback` without it answers 404 JSON.
    app_callback_url: str = Field(
        default="https://salesos.fastapicloud.dev/api/v1/payment/callback",
        alias="APP_CALLBACK_URL",
    )

    google_client_id: str = Field(default="", alias="GOOGLE_CLIENT_ID")
    google_android_client_id: str = Field(default="", alias="GOOGLE_ANDROID_CLIENT_ID")
    google_ios_client_id: str = Field(default="", alias="GOOGLE_IOS_CLIENT_ID")
    google_client_secret: str = Field(default="", alias="GOOGLE_CLIENT_SECRET")
    apple_client_id: str = Field(default="", alias="APPLE_CLIENT_ID")


    api_base_url: str = Field(
        default="https://salesos.fastapicloud.dev", alias="API_BASE_URL"
    )
    # Where the web console lives. Password-reset emails link here so the
    # recipient can finish on any device without the mobile app installed.
    web_app_url: str = Field(
        default="https://storeflow.servi-pal.com", alias="WEB_APP_URL"
    )

    ai_groq_api_key: str = Field(default="", alias="AI_GROQ_API_KEY")
    ai_model: str = Field(default="gemini-3.5-flash-lite", alias="AI_MODEL")
    llm_provider: str = Field(default="google", alias="LLM_PROVIDER")
    llm_api_key: str = Field(default="", alias="LLM_API_KEY")
    llm_model: str = Field(default="", alias="LLM_MODEL")
    openai_api_key: str = Field(default="", alias="OPENAI_API_KEY")
    anthropic_api_key: str = Field(default="", alias="ANTHROPIC_API_KEY")
    google_api_key: str = Field(default="", alias="GOOGLE_API_KEY")
    serpapi_key: str = Field(default="", alias="SERPAPI_KEY")

    supervisor_pin_expire_days: int = 7

    def _redis_db_url(self, db: int) -> str:
        """The Redis URL pointed at a logical db.

        URLs usually end with a db number (``…:6379/0``); swap it. A provider
        URL without one (``rediss://…@host``) gets the db appended.
        """
        url = self.redis_url.rstrip("/")
        if re.search(r"/\d+$", url):
            return re.sub(r"/\d+$", f"/{db}", url)
        return f"{url}/{db}"

    @property
    def redis_cache_url(self) -> str:
        return self._redis_db_url(self.redis_cache_db)

    @property
    def redis_session_url(self) -> str:
        return self._redis_db_url(self.redis_session_db)

    @property
    def celery_result_backend_url(self) -> str:
        if self.celery_result_backend:
            return self.celery_result_backend
        return self._redis_db_url(3)

    @property
    def is_production(self) -> bool:
        return self.env == "production"

    def validate_production_secrets(self) -> None:
        """Validate that critical secrets are set in production.

        Raises:
            SystemExit: If required secrets are missing in production.
        """
        if not self.is_production:
            return

        missing = []
        if not self.secret_key:
            missing.append("SECRET_KEY")
        if not self.jwt_access_secret:
            missing.append("JWT_ACCESS_SECRET")
        if not self.jwt_refresh_secret:
            missing.append("JWT_REFRESH_SECRET")
        if not self.paystack_secret_key:
            missing.append("PAYSTACK_SECRET_KEY")
        if not self.paystack_webhook_signing_secret:
            missing.append("PAYSTACK_WEBHOOK_SIGNING_SECRET")
        if not self.flutterwave_secret_key:
            missing.append("FLW_SECRET_KEY")
        if not self.database_url or "localhost" in self.database_url:
            missing.append("DATABASE_URL (must not be localhost)")

        if not self.celery_broker_url:
            missing.append("RABBIT_MQ_URL")

        if missing:
            logger.critical(
                "Missing required environment variables for production: %s",
                ", ".join(missing),
            )
            sys.exit(1)

        if not self.resend_api_key:
            # Not fatal — the POS must still run without email — but every
            # transactional email (password reset included) will be skipped,
            # so it has to be loud.
            logger.critical(
                "RESEND_API_KEY is not set: transactional email (password reset) "
                "will be skipped until it is configured."
            )


@lru_cache
def get_settings() -> ApiSettings:
    return ApiSettings()


settings = get_settings()
