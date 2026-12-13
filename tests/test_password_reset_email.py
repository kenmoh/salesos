"""Password-reset delivery.

The reset token used to be generated and thrown away, so the email never
went out. These tests pin the contract: the plain token is emailed, it
opens the web console, the stored hash matches the token in the link, and
the operational pieces (old links retired, sessions revoked, provider config
read from settings) all behave.
"""

from html import unescape
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

from app.common import auth_service
from app.core.config import settings
from app.core.security import generate_reset_token, hash_token
from app.notifications import service as notifications
from app.notifications.templates import render_password_reset_email


def _request():
    req = MagicMock()
    req.headers = {"user-agent": "pytest"}
    req.client = MagicMock()
    req.client.host = "127.0.0.1"
    return req


def _session(user):
    result = MagicMock()
    result.scalar_one_or_none.return_value = user
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)
    session.add = MagicMock()
    session.flush = AsyncMock()
    return session


def _user(email: str):
    user = MagicMock()
    user.id = uuid4()
    user.tenant_id = uuid4()
    user.email = email
    user.full_name = "Test User"
    user.password_hash = "hashed-password"
    user.status = "active"
    user.totp_enabled = False
    user.totp_secret = None
    user.last_login_at = None
    user.last_device_type = None
    user.last_browser = None
    user.last_seen_at = None
    user.last_ip_address = None
    user.avatar_url = None
    user.store_id = None
    return user


def _reset_token_from_email(html_body: str):
    """Pull the token out of the first link in the email body."""
    href = html_body.split('href="', 1)[1].split('"', 1)[0]
    query = parse_qs(urlparse(unescape(href)).query)
    assert query["mode"] == ["reset"]
    return unescape(href), query["token"][0]


async def test_forgot_password_emails_web_reset_link(monkeypatch):
    user = _user("owner@example.com")
    session = _session(user)
    sent = []

    async def fake_send_email(*, to, subject, html_body):
        sent.append({"to": to, "subject": subject, "html_body": html_body})
        return True

    monkeypatch.setattr(auth_service, "send_email", fake_send_email)

    await auth_service.forgot_password(
        session=session, email="owner@example.com", req=_request()
    )

    assert len(sent) == 1
    assert sent[0]["to"] == "owner@example.com"
    assert sent[0]["subject"] == "Reset your StoreFlow password"

    href, token = _reset_token_from_email(sent[0]["html_body"])
    assert href.startswith(settings.web_app_url.rstrip("/"))
    assert "/auth?" in href

    persisted = session.add.call_args_list[0].args[0]
    assert persisted.token_hash == hash_token(token)
    assert str(persisted.user_id) == str(user.id)


async def test_forgot_password_retires_previous_tokens(monkeypatch):
    """Only the newest link may work."""
    session = _session(_user("owner@example.com"))

    async def fake_send_email(**kwargs):
        return True

    monkeypatch.setattr(auth_service, "send_email", fake_send_email)

    await auth_service.forgot_password(
        session=session, email="owner@example.com", req=_request()
    )

    statements = [str(call.args[0]) for call in session.execute.await_args_list]
    assert any("DELETE FROM password_reset_tokens" in stmt for stmt in statements)


async def test_forgot_password_unknown_email_sends_nothing(monkeypatch):
    session = _session(None)
    send = AsyncMock(return_value=True)
    monkeypatch.setattr(auth_service, "send_email", send)

    await auth_service.forgot_password(
        session=session, email="nobody@example.com", req=_request()
    )

    send.assert_not_awaited()
    session.add.assert_not_called()


async def test_forgot_password_survives_mail_provider_failure(monkeypatch):
    """A provider outage must not expose whether the account exists."""
    session = _session(_user("owner@example.com"))

    async def failing_send_email(**kwargs):
        raise RuntimeError("resend down")

    monkeypatch.setattr(auth_service, "send_email", failing_send_email)

    await auth_service.forgot_password(
        session=session, email="owner@example.com", req=_request()
    )

    # The reset row is still persisted, so the request stays retryable.
    persisted = session.add.call_args_list[0].args[0]
    assert persisted.token_hash
    session.flush.assert_awaited()


async def test_complete_reset_revokes_every_session(monkeypatch):
    """A reset means the old password was compromised — sessions must go."""
    user = _user("owner@example.com")
    token_row = MagicMock()
    token_row.user_id = user.id

    token_result = MagicMock()
    token_result.scalar_one_or_none.return_value = token_row
    user_result = MagicMock()
    user_result.scalar_one_or_none.return_value = user

    session = MagicMock()
    session.execute = AsyncMock(side_effect=[token_result, user_result])
    session.delete = AsyncMock()
    session.flush = AsyncMock()

    revoked = AsyncMock()
    monkeypatch.setattr(auth_service, "revoke_all_sessions", revoked)
    monkeypatch.setattr(auth_service, "bust_perms", AsyncMock())

    ok = await auth_service.complete_reset(
        session=session, token="plain-token", new_pw="Str0ng!New", req=_request()
    )

    assert ok is True
    revoked.assert_awaited_once_with(str(user.id))


async def test_password_reset_email_contains_the_plain_token():
    token = generate_reset_token()
    body = render_password_reset_email(
        f"{settings.web_app_url}/auth?mode=reset&token={token}", token
    )

    href, emailed = _reset_token_from_email(body)
    assert emailed == token
    assert token in body


def test_reset_email_brands_with_the_app_icon():
    body = render_password_reset_email(
        f"{settings.web_app_url}/auth?mode=reset&token=abc", "abc"
    )

    assert f"{settings.web_app_url.rstrip('/')}/logo.png" in body
    assert "<img" in body


def test_resend_config_comes_from_settings(monkeypatch):
    """The key must be read through settings, not os.environ.

    pydantic-settings loads .env into the settings object but does not
    export it to the process environment, so reading os.environ made a
    configured RESEND_API_KEY look missing and every email was skipped.
    """
    monkeypatch.setattr(settings, "resend_api_key", "re_test_key")
    monkeypatch.setattr(settings, "resend_from_email", "noreply@storeflow.ng")

    api_key, from_email = notifications._get_resend_config()

    assert api_key == "re_test_key"
    assert from_email == "noreply@storeflow.ng"
