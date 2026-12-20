import json

from collections.abc import AsyncGenerator
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import app.common.auth_service as auth_service
import app.common.bridge as bridge

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.core.dependencies import TenantContext, TokenData
from app.core.platform_deps import PlatformContext
from app.customers.models import CustomerType

ALL_PERMISSIONS = [
    "products:create",
    "products:read",
    "products:update",
    "products:delete",
    "sales:create",
    "sales:read",
    "sales:void",
    "cart:create",
    "cart:read",
    "cart:delete",
    "cart:checkout",
    "inventory:write",
    "inventory:read",
    "inventory:adjust",
    "inventory:transfer",
    "inventory:transfer_request",
    "inventory:transfer_approve",
    "inventory:transfer_fulfill",
    "payments:create",
    "payments:read",
    "accounting:read",
    "accounting:write",
    "accounting:post",
    "reports:read",
    "admin:security",
    "ai:generate",
    "ai:manage",
    "ai:read",
    "documents:create",
    "documents:read",
    "documents:update",
    "sync:read",
    "sync:manage",
    "auth:manage_sessions",
    "auth:manage_totp",
    "auth:login",
    "employees:create",
    "employees:read",
    "employees:update",
    "employees:delete",
    "employees:assign_roles",
    "roles:read",
    "stores:create",
    "stores:read",
    "stores:update",
    "stores:manage_main",
    "customers:read",
    "customers:create",
    "customers:update",
    "customers:delete",
    "categories:create",
    "categories:read",
    "categories:update",
    "categories:delete",
]


def _make_app():
    app = FastAPI()

    from app.accounting import routes as accounting
    from app.identity import routes as admin_security
    from app.ai import routes as ai
    from app.auth import routes as auth
    from app.cart import routes as cart
    from app.customers import routes as customers
    from app.documents import routes as documents
    from app.inventory import routes as inventory
    from app.payments import routes as payments
    from app.reporting import routes as reports
    from app.sales import routes as sales
    from app.stores import routes as stores
    from app.stores.routes_sync import sync_router as sync_mod

    for router in (
        accounting.router,
        admin_security.router,
        ai.router,
        auth.router,
        cart.router,
        customers.router,
        documents.router,
        inventory.router,
        payments.router,
        reports.router,
        sales.router,
        stores.router,
        sync_mod,
    ):
        app.include_router(router)

    return app


def _make_token_data():
    return TokenData(
        {
            "sub": str(uuid4()),
            "bid": str(uuid4()),
            "role": "admin",
            "perms": ALL_PERMISSIONS,
            "jti": str(uuid4()),
            "exp": 9999999999,
        }
    )


def _make_session():
    session = AsyncMock()
    session.__aenter__.return_value = session
    session.__aexit__.return_value = None
    session.add = MagicMock()
    for method_name in ("begin", "begin_nested"):
        transaction = MagicMock()
        transaction.__aenter__ = AsyncMock(return_value=session)
        transaction.__aexit__ = AsyncMock(return_value=None)
        setattr(session, method_name, MagicMock(return_value=transaction))
    session.execute = AsyncMock(
        return_value=MagicMock(
            scalar_one_or_none=MagicMock(return_value=None),
            scalar=MagicMock(return_value=42),
            mappings=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[]))),
        )
    )
    return session


@pytest.fixture
def app():
    from app.core.dependencies import get_db, get_tenant_context, get_tenant_db_context

    application = _make_app()
    token_data = _make_token_data()
    session = _make_session()
    ctx = TenantContext(user=token_data, session=session)

    async def override_tenant():
        yield ctx

    async def override_db():
        yield session

    application.dependency_overrides[get_tenant_context] = override_tenant
    application.dependency_overrides[get_tenant_db_context] = override_tenant
    application.dependency_overrides[get_db] = override_db

    return application


@pytest.fixture
async def client(app: FastAPI) -> AsyncGenerator[AsyncClient, None]:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        yield ac


async def test_flutterwave_webhook_is_available_at_configured_api_path():
    from app.payments.routes import webhook_router

    application = FastAPI()
    application.include_router(webhook_router, prefix="/api/v1")

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        with patch(
            "app.payments.routes.flutterwave_service.verify_webhook_signature",
            return_value=False,
        ):
            response = await client.post(
                "/api/v1/webhook/flutterwave", content=b"{}"
            )

    assert response.status_code == 401


@pytest.mark.asyncio
async def test_flutterwave_webhook_verifies_recorded_billing_provider():
    from types import SimpleNamespace

    reference = "SF-WALLET-FUND-FLW-123"
    tenant_id = uuid4()
    intent = SimpleNamespace(
        id=uuid4(),
        tenant_id=tenant_id,
        gateway_reference=reference,
        amount=Decimal("125.50"),
        currency="NGN",
        status="pending",
        intent_metadata=json.dumps(
            {"type": "wallet_funding", "provider": "flutterwave"}
        ),
    )
    query_result = MagicMock()
    query_result.scalar_one_or_none.return_value = intent
    session = MagicMock()
    session.execute = AsyncMock(return_value=query_result)
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    database = MagicMock()
    database.session.return_value = session
    payload = {
        "event": "charge.completed",
        "data": {
            "id": 456,
            "tx_ref": reference,
            "meta": {"intent_id": str(intent.id)},
        },
    }
    verified = {
        "status": "successful",
        "tx_ref": reference,
        "amount": 125.50,
        "currency": "NGN",
    }

    with (
        patch(
            "app.payments.routes.flutterwave_service.verify_webhook_signature",
            return_value=True,
        ),
        patch(
            "app.payments.routes._webhook_event_exists",
            new=AsyncMock(return_value=False),
        ),
        patch("app.payments.routes._get_sdb", return_value=database),
        patch(
            "app.payments.routes.flutterwave_service.verify_transaction",
            new=AsyncMock(return_value=verified),
        ) as verify_transaction,
        patch(
            "app.payments.routes.bridge.confirm_wallet_funding",
            new=AsyncMock(),
        ) as confirm_wallet_funding,
        patch("app.payments.routes._log_webhook_event", new=AsyncMock()),
    ):
        response = await _post_flutterwave_webhook(payload)

    assert response.status_code == 200
    assert response.json()["data"]["confirmed"] is True
    verify_transaction.assert_awaited_once_with(tx_ref=reference)
    confirm_wallet_funding.assert_awaited_once_with(
        business_id=str(tenant_id),
        intent_id=str(intent.id),
        gateway_data=verified,
    )


@pytest.mark.asyncio
async def test_flutterwave_webhook_ignores_paystack_billing_intent():
    from types import SimpleNamespace

    reference = "SF-WALLET-FUND-PS-123"
    intent = SimpleNamespace(
        id=uuid4(),
        tenant_id=uuid4(),
        gateway_reference=reference,
        amount=Decimal("125.50"),
        currency="NGN",
        status="pending",
        intent_metadata=json.dumps(
            {"type": "wallet_funding", "provider": "paystack"}
        ),
    )
    query_result = MagicMock()
    query_result.scalar_one_or_none.return_value = intent
    session = MagicMock()
    session.execute = AsyncMock(return_value=query_result)
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    database = MagicMock()
    database.session.return_value = session
    payload = {
        "event": "charge.completed",
        "data": {
            "id": 457,
            "tx_ref": reference,
            "meta": {"intent_id": str(intent.id)},
        },
    }

    with (
        patch(
            "app.payments.routes.flutterwave_service.verify_webhook_signature",
            return_value=True,
        ),
        patch(
            "app.payments.routes._webhook_event_exists",
            new=AsyncMock(return_value=False),
        ),
        patch("app.payments.routes._get_sdb", return_value=database),
        patch(
            "app.payments.routes.flutterwave_service.verify_transaction",
            new=AsyncMock(),
        ) as verify_transaction,
        patch(
            "app.payments.routes.bridge.confirm_wallet_funding",
            new=AsyncMock(),
        ) as confirm_wallet_funding,
    ):
        response = await _post_flutterwave_webhook(payload)

    assert response.status_code == 200
    assert response.json()["data"]["ignored"] is True
    verify_transaction.assert_not_awaited()
    confirm_wallet_funding.assert_not_awaited()


def _paystack_webhook_app():
    from app.payments.routes import webhook_router

    application = FastAPI()
    application.include_router(webhook_router, prefix="/api/v1")
    return application


async def _post_paystack_webhook(payload, signature="signed", legacy=False):
    application = _paystack_webhook_app()
    signature_header = (
        "x-paystack-signature" if legacy else "paystack-signature"
    )
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        return await client.post(
            "/api/v1/webhook/paystack",
            json=payload,
            headers={signature_header: signature},
        )


async def _post_flutterwave_webhook(payload, signature="signed"):
    application = FastAPI()
    from app.payments.routes import webhook_router

    application.include_router(webhook_router, prefix="/api/v1")
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        return await client.post(
            "/api/v1/webhook/flutterwave",
            json=payload,
            headers={"verif-hash": signature},
        )


async def _get_payment_callback(**params):
    application = _paystack_webhook_app()
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        return await client.get("/api/v1/payment/callback", params=params)


def _paystack_intent_session():
    session = MagicMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    database = MagicMock()
    database.session.return_value = session
    return database


def _paystack_charge_payload(reference="SF-WALLET-FUND-123", event="charge.success"):
    return {
        "event": event,
        "data": {
            "id": 12345,
            "reference": reference,
            "status": "success" if event == "charge.success" else "failed",
            "amount": 12550,
            "currency": "NGN",
        },
    }


@pytest.mark.asyncio
async def test_paystack_webhook_is_available_at_configured_api_path():
    with patch(
        "app.payments.routes.paystack_service.verify_webhook_signature",
        return_value=False,
    ):
        response = await _post_paystack_webhook(_paystack_charge_payload())

    assert response.status_code == 401


@pytest.mark.asyncio
async def test_paystack_webhook_accepts_deprecated_signature_header():
    payload = {"event": "subscription.create", "data": {"id": 12}}
    with (
        patch(
            "app.payments.routes.paystack_service.verify_webhook_signature",
            return_value=True,
        ) as verify_signature,
        patch(
            "app.payments.routes._webhook_event_exists",
            new=AsyncMock(return_value=False),
        ),
    ):
        response = await _post_paystack_webhook(
            payload, signature="legacy", legacy=True
        )

    assert response.status_code == 200
    assert verify_signature.call_args.args[1:] == ("", "legacy")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("intent_type", "confirm_name"),
    [
        ("plan_upgrade", "confirm_plan_upgrade"),
        ("billing_settlement", "confirm_billing_settlement"),
        ("wallet_funding", "confirm_wallet_funding"),
    ],
)
async def test_paystack_webhook_verifies_and_settles_matching_intent_once(
    intent_type, confirm_name
):
    from types import SimpleNamespace

    reference = "SF-BILLING-123"
    tenant_id = uuid4()
    intent = SimpleNamespace(
        id=uuid4(),
        tenant_id=tenant_id,
        gateway_reference=reference,
        amount=Decimal("125.50"),
        currency="NGN",
        status="pending",
        intent_metadata=json.dumps(
            {"type": intent_type, "provider": "paystack"}
        ),
    )
    payload = _paystack_charge_payload(reference)
    verified = dict(payload["data"])
    database = _paystack_intent_session()
    confirmers = {
        name: AsyncMock()
        for name in (
            "confirm_plan_upgrade",
            "confirm_billing_settlement",
            "confirm_wallet_funding",
        )
    }

    with (
        patch(
            "app.payments.routes.paystack_service.verify_webhook_signature",
            return_value=True,
        ),
        patch(
            "app.payments.routes._webhook_event_exists",
            new=AsyncMock(return_value=False),
            create=True,
        ),
        patch(
            "app.payments.routes.paystack_service.verify_transaction",
            new=AsyncMock(return_value=verified),
        ) as verify_transaction,
        patch("app.payments.routes._get_sdb", return_value=database),
        patch(
            "app.payments.repository.get_intent_by_reference",
            new=AsyncMock(return_value=intent),
        ),
        patch(
            "app.payments.routes.bridge.confirm_plan_upgrade",
            new=confirmers["confirm_plan_upgrade"],
        ),
        patch(
            "app.payments.routes.bridge.confirm_billing_settlement",
            new=confirmers["confirm_billing_settlement"],
        ),
        patch(
            "app.payments.routes.bridge.confirm_wallet_funding",
            new=confirmers["confirm_wallet_funding"],
        ),
        patch(
            "app.payments.routes._log_webhook_event", new=AsyncMock()
        ) as log_event,
    ):
        response = await _post_paystack_webhook(payload)

    assert response.status_code == 200
    assert response.json()["data"]["confirmed"] is True
    verify_transaction.assert_awaited_once_with(reference=reference)
    confirmers[confirm_name].assert_awaited_once_with(
        business_id=str(tenant_id),
        intent_id=str(intent.id),
        gateway_data=verified,
    )
    for name, confirmer in confirmers.items():
        if name != confirm_name:
            confirmer.assert_not_awaited()
    log_event.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "verified_override",
    [
        {"status": "failed"},
        {"reference": "SF-OTHER-123"},
        {"amount": 12549},
        {"currency": "USD"},
    ],
)
async def test_paystack_webhook_rejects_mismatched_verified_transactions(
    verified_override,
):
    from types import SimpleNamespace

    reference = "SF-WALLET-FUND-123"
    tenant_id = uuid4()
    intent = SimpleNamespace(
        id=uuid4(),
        tenant_id=tenant_id,
        gateway_reference=reference,
        amount=Decimal("125.50"),
        currency="NGN",
        status="pending",
        intent_metadata=json.dumps(
            {"type": "wallet_funding", "provider": "paystack"}
        ),
    )
    verified = {**_paystack_charge_payload(reference)["data"], **verified_override}
    database = _paystack_intent_session()
    confirm_wallet_funding = AsyncMock()

    with (
        patch(
            "app.payments.routes.paystack_service.verify_webhook_signature",
            return_value=True,
        ),
        patch(
            "app.payments.routes._webhook_event_exists",
            new=AsyncMock(return_value=False),
            create=True,
        ),
        patch(
            "app.payments.routes.paystack_service.verify_transaction",
            new=AsyncMock(return_value=verified),
        ),
        patch("app.payments.routes._get_sdb", return_value=database),
        patch(
            "app.payments.repository.get_intent_by_reference",
            new=AsyncMock(return_value=intent),
        ),
        patch(
            "app.payments.routes.bridge.confirm_wallet_funding",
            new=confirm_wallet_funding,
        ),
    ):
        response = await _post_paystack_webhook(
            _paystack_charge_payload(reference)
        )

    assert response.status_code == 400
    confirm_wallet_funding.assert_not_awaited()


@pytest.mark.asyncio
async def test_paystack_webhook_acknowledges_duplicate_without_reverification():
    payload = _paystack_charge_payload()
    with (
        patch(
            "app.payments.routes.paystack_service.verify_webhook_signature",
            return_value=True,
        ),
        patch(
            "app.payments.routes._webhook_event_exists",
            new=AsyncMock(return_value=True),
            create=True,
        ),
        patch(
            "app.payments.routes.paystack_service.verify_transaction",
            new=AsyncMock(),
        ) as verify_transaction,
        patch(
            "app.payments.routes.bridge.confirm_wallet_funding",
            new=AsyncMock(),
        ) as confirm_wallet_funding,
    ):
        response = await _post_paystack_webhook(payload)

    assert response.status_code == 200
    assert response.json()["data"]["duplicate"] is True
    verify_transaction.assert_not_awaited()
    confirm_wallet_funding.assert_not_awaited()


@pytest.mark.asyncio
async def test_paystack_failed_event_does_not_verify_or_settle():
    payload = _paystack_charge_payload(event="charge.failed")
    with (
        patch(
            "app.payments.routes.paystack_service.verify_webhook_signature",
            return_value=True,
        ),
        patch(
            "app.payments.routes._webhook_event_exists",
            new=AsyncMock(return_value=False),
            create=True,
        ),
        patch(
            "app.payments.routes.paystack_service.verify_transaction",
            new=AsyncMock(),
        ) as verify_transaction,
        patch(
            "app.payments.routes.bridge.confirm_wallet_funding",
            new=AsyncMock(),
        ) as confirm_wallet_funding,
        patch(
            "app.payments.routes._log_webhook_event", new=AsyncMock()
        ) as log_event,
    ):
        response = await _post_paystack_webhook(payload)

    assert response.status_code == 200
    assert response.json()["data"]["failed"] is True
    verify_transaction.assert_not_awaited()
    confirm_wallet_funding.assert_not_awaited()
    log_event.assert_awaited_once()


@pytest.mark.asyncio
async def test_paystack_webhook_ignores_flutterwave_intent():
    from types import SimpleNamespace

    reference = "SF-WALLET-FUND-OLD"
    intent = SimpleNamespace(
        id=uuid4(),
        tenant_id=uuid4(),
        gateway_reference=reference,
        amount=Decimal("125.50"),
        currency="NGN",
        status="pending",
        intent_metadata=json.dumps(
            {"type": "wallet_funding", "provider": "flutterwave"}
        ),
    )
    database = _paystack_intent_session()
    confirm_wallet_funding = AsyncMock()

    with (
        patch(
            "app.payments.routes.paystack_service.verify_webhook_signature",
            return_value=True,
        ),
        patch(
            "app.payments.routes._webhook_event_exists",
            new=AsyncMock(return_value=False),
            create=True,
        ),
        patch(
            "app.payments.routes.paystack_service.verify_transaction",
            new=AsyncMock(
                return_value={
                    "status": "success",
                    "reference": reference,
                    "amount": 12550,
                    "currency": "NGN",
                }
            ),
        ),
        patch("app.payments.routes._get_sdb", return_value=database),
        patch(
            "app.payments.repository.get_intent_by_reference",
            new=AsyncMock(return_value=intent),
        ),
        patch(
            "app.payments.routes.bridge.confirm_wallet_funding",
            new=confirm_wallet_funding,
        ),
    ):
        response = await _post_paystack_webhook(
            _paystack_charge_payload(reference)
        )

    assert response.status_code == 200
    assert response.json()["data"]["ignored"] is True
    confirm_wallet_funding.assert_not_awaited()


@pytest.mark.asyncio
async def test_plan_upgrade_reconciliation_verifies_paystack_transaction():
    from types import SimpleNamespace

    from app.payments.routes import reconcile_plan_upgrade

    tenant_id = uuid4()
    reference = "SF-PLAN-UPGRADE-123"
    intent = SimpleNamespace(
        id=uuid4(),
        tenant_id=tenant_id,
        gateway_reference=reference,
        amount=Decimal("125.50"),
        currency="NGN",
        status="pending",
        intent_metadata=json.dumps(
            {"type": "plan_upgrade", "provider": "paystack"}
        ),
    )
    query_result = MagicMock()
    query_result.scalar_one_or_none.return_value = intent
    session = MagicMock()
    session.execute = AsyncMock(return_value=query_result)
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    database = MagicMock()
    database.session.return_value = session
    ctx = SimpleNamespace(user=SimpleNamespace(business_id=str(tenant_id)))
    verified = {
        "id": 12345,
        "status": "success",
        "reference": reference,
        "amount": 12550,
        "currency": "NGN",
    }

    with (
        patch("app.payments.routes._get_sdb", return_value=database),
        patch(
            "app.payments.routes.paystack_service.verify_transaction",
            new=AsyncMock(return_value=verified),
        ) as verify_transaction,
        patch(
            "app.payments.routes.bridge.confirm_plan_upgrade",
            new=AsyncMock(return_value={"activated": True}),
        ) as confirm_plan_upgrade,
    ):
        await reconcile_plan_upgrade(ctx, tx_ref=reference)

    verify_transaction.assert_awaited_once_with(reference=reference)
    confirm_plan_upgrade.assert_awaited_once_with(
        business_id=str(tenant_id),
        intent_id=str(intent.id),
        gateway_data={
            "source": "manual_reconcile",
            "reference": reference,
            "id": 12345,
            "status": "success",
            "amount": 12550,
            "currency": "NGN",
        },
    )


@pytest.mark.asyncio
async def test_plan_upgrade_reconciliation_uses_recorded_flutterwave_provider():
    from types import SimpleNamespace

    from app.payments.routes import reconcile_plan_upgrade

    tenant_id = uuid4()
    reference = "SF-PLAN-UPGRADE-FLW-123"
    intent = SimpleNamespace(
        id=uuid4(),
        tenant_id=tenant_id,
        gateway_reference=reference,
        amount=Decimal("125.50"),
        currency="NGN",
        status="pending",
        intent_metadata=json.dumps(
            {"type": "plan_upgrade", "provider": "flutterwave"}
        ),
    )
    query_result = MagicMock()
    query_result.scalar_one_or_none.return_value = intent
    session = MagicMock()
    session.execute = AsyncMock(return_value=query_result)
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    database = MagicMock()
    database.session.return_value = session
    ctx = SimpleNamespace(user=SimpleNamespace(business_id=str(tenant_id)))
    verified = {
        "id": 12346,
        "status": "successful",
        "tx_ref": reference,
        "amount": 125.50,
        "currency": "NGN",
    }

    with (
        patch("app.payments.routes._get_sdb", return_value=database),
        patch(
            "app.payments.routes.flutterwave_service.verify_transaction",
            new=AsyncMock(return_value=verified),
        ) as verify_transaction,
        patch(
            "app.payments.routes.paystack_service.verify_transaction",
            new=AsyncMock(),
        ) as paystack_verify,
        patch(
            "app.payments.routes.bridge.confirm_plan_upgrade",
            new=AsyncMock(return_value={"activated": True}),
        ) as confirm_plan_upgrade,
    ):
        await reconcile_plan_upgrade(ctx, tx_ref=reference)

    verify_transaction.assert_awaited_once_with(tx_ref=reference)
    paystack_verify.assert_not_awaited()
    confirm_plan_upgrade.assert_awaited_once_with(
        business_id=str(tenant_id),
        intent_id=str(intent.id),
        gateway_data={
            "source": "manual_reconcile",
            "reference": reference,
            "id": 12346,
            "status": "successful",
            "amount": 125.50,
            "currency": "NGN",
        },
    )


@pytest.mark.asyncio
async def test_payment_callback_uses_paystack_reference_and_verified_status():
    from types import SimpleNamespace

    reference = "SF-WALLET-FUND-CALLBACK"
    intent = SimpleNamespace(
        id=uuid4(),
        tenant_id=uuid4(),
        gateway_reference=reference,
        amount=Decimal("125.50"),
        currency="NGN",
        status="pending",
        intent_metadata=json.dumps(
            {"type": "wallet_funding", "provider": "paystack"}
        ),
    )
    query_result = MagicMock()
    query_result.scalar_one_or_none.return_value = intent
    session = MagicMock()
    session.execute = AsyncMock(return_value=query_result)
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    database = MagicMock()
    database.session.return_value = session

    with (
        patch("app.common.bridge._get_sdb", return_value=database),
        patch(
            "app.payments.routes.paystack_service.verify_transaction",
            new=AsyncMock(
                return_value={
                    "status": "success",
                    "reference": reference,
                    "amount": 12550,
                    "currency": "NGN",
                }
            ),
        ) as verify_transaction,
        patch(
            "app.payments.routes.bridge.confirm_wallet_funding",
            new=AsyncMock(return_value={"credited": 125.5}),
        ) as confirm_wallet_funding,
        patch(
            "app.core.config.settings.web_app_url",
            "https://storeflow.servi-pal.com",
        ),
    ):
        response = await _get_payment_callback(
            reference=reference, status="failed"
        )

    assert response.status_code == 200
    assert "Payment received" in response.text
    assert "Wallet funding" in response.text
    assert "Wallet funding is complete" in response.text
    assert "accrued transaction debt is paid first" in response.text
    assert 'href="https://storeflow.servi-pal.com/billing"' in response.text
    assert 'setAttribute("href", "storeflow://billing")' in response.text
    assert "Open web billing instead." in response.text
    assert reference in response.text
    verify_transaction.assert_awaited_once_with(reference=reference)
    confirm_wallet_funding.assert_awaited_once_with(
        business_id=str(intent.tenant_id),
        intent_id=str(intent.id),
        gateway_data={
            "status": "success",
            "reference": reference,
            "amount": 12550,
            "currency": "NGN",
        },
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "verified_override",
    [
        {"status": "failed"},
        {"reference": "SF-OTHER-REFERENCE"},
        {"amount": 12549},
        {"currency": "USD"},
    ],
)
async def test_payment_callback_does_not_settle_mismatched_paystack_transaction(
    verified_override,
):
    from types import SimpleNamespace

    reference = "SF-WALLET-FUND-CALLBACK-INVALID"
    intent = SimpleNamespace(
        id=uuid4(),
        tenant_id=uuid4(),
        gateway_reference=reference,
        amount=Decimal("125.50"),
        currency="NGN",
        status="pending",
        intent_metadata=json.dumps(
            {"type": "wallet_funding", "provider": "paystack"}
        ),
    )
    query_result = MagicMock()
    query_result.scalar_one_or_none.return_value = intent
    session = MagicMock()
    session.execute = AsyncMock(return_value=query_result)
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    database = MagicMock()
    database.session.return_value = session
    verified = {
        "status": "success",
        "reference": reference,
        "amount": 12550,
        "currency": "NGN",
        **verified_override,
    }

    with (
        patch("app.common.bridge._get_sdb", return_value=database),
        patch(
            "app.payments.routes.paystack_service.verify_transaction",
            new=AsyncMock(return_value=verified),
        ),
        patch(
            "app.payments.routes.bridge.confirm_wallet_funding",
            new=AsyncMock(),
        ) as confirm_wallet_funding,
    ):
        response = await _get_payment_callback(reference=reference)

    assert response.status_code == 200
    assert "Your billing account has been updated" not in response.text
    confirm_wallet_funding.assert_not_awaited()


@pytest.mark.asyncio
async def test_payment_callback_uses_completed_intent_state():
    from types import SimpleNamespace

    reference = "SF-PLAN-UPGRADE-COMPLETE"
    intent = SimpleNamespace(
        id=uuid4(),
        tenant_id=uuid4(),
        gateway_reference=reference,
        amount=Decimal("125.50"),
        currency="NGN",
        status="completed",
        intent_metadata=json.dumps(
            {"type": "plan_upgrade", "provider": "paystack"}
        ),
    )
    query_result = MagicMock()
    query_result.scalar_one_or_none.return_value = intent
    session = MagicMock()
    session.execute = AsyncMock(return_value=query_result)
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    database = MagicMock()
    database.session.return_value = session

    with (
        patch("app.common.bridge._get_sdb", return_value=database),
        patch(
            "app.payments.routes.paystack_service.verify_transaction",
            new=AsyncMock(),
        ) as verify_transaction,
    ):
        response = await _get_payment_callback(
            reference=reference, status="failed"
        )

    assert response.status_code == 200
    assert "Payment received" in response.text
    assert "Subscription plan upgrade" in response.text
    verify_transaction.assert_not_awaited()


@pytest.mark.asyncio
async def test_payment_callback_does_not_trust_unknown_reference_status():
    query_result = MagicMock()
    query_result.scalar_one_or_none.return_value = None
    session = MagicMock()
    session.execute = AsyncMock(return_value=query_result)
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    database = MagicMock()
    database.session.return_value = session

    with patch("app.common.bridge._get_sdb", return_value=database):
        response = await _get_payment_callback(
            reference="not-a-payment-intent", status="success"
        )

    assert response.status_code == 200
    assert "Status unknown" in response.text
    assert "Payment received" not in response.text


def _bridge_kwargs():
    return dict(
        create_tenant=AsyncMock(return_value={"id": str(uuid4()), "slug": "test"}),
        get_tenant_by_id=AsyncMock(return_value={"id": str(uuid4()), "slug": "test"}),
        list_products=AsyncMock(return_value={"items": [], "total": 0, "page": 1, "page_size": 50}),
        list_categories=AsyncMock(return_value=[]),
        list_stores=AsyncMock(return_value=[]),
        get_store=AsyncMock(return_value={"id": str(uuid4()), "name": "Test Store"}),
        get_store_details=AsyncMock(return_value={"id": str(uuid4()), "name": "Test Store"}),
        get_product_by_id=AsyncMock(return_value={"id": str(uuid4()), "name": "Test"}),
        get_product_qr_download=AsyncMock(return_value=(b"png", "qr_id")),
        get_category=AsyncMock(return_value={"id": str(uuid4()), "name": "Cat"}),
        get_cart=AsyncMock(return_value={"id": str(uuid4()), "items": []}),
        list_assignable_roles=AsyncMock(return_value=[{"name": "cashier"}]),
        list_all_roles=AsyncMock(return_value=[{"name": "admin"}]),
        list_all_permissions=AsyncMock(return_value=[{"code": "p:r"}]),
        get_user_roles=AsyncMock(return_value=[{"name": "cashier"}]),
        assign_role=AsyncMock(),
        remove_role=AsyncMock(return_value={"success": True}),
        create_category=AsyncMock(return_value={"id": str(uuid4())}),
        create_store=AsyncMock(return_value={"id": str(uuid4()), "name": "Store"}),
        update_store=AsyncMock(return_value={"id": str(uuid4()), "name": "Main"}),
        sync_store_products=AsyncMock(return_value={"synced": 5, "skipped": 2}),
        get_store_products=AsyncMock(
            return_value={"items": [], "total": 0, "page": 1, "page_size": 50}
        ),
        add_product_to_store=AsyncMock(
            return_value={"product_id": "pid", "store_id": "sid", "qty": 10}
        ),
        create_product_for_store=AsyncMock(
            return_value={"product_id": "pid", "store_id": "sid", "name": "Widget", "selling_price": 500, "qty": 20}
        ),
        get_store_product=AsyncMock(
            side_effect=lambda tenant_id, store_id, product_id: (
                {"id": product_id, "name": "Widget", "sku": None, "selling_price": 500, "qty": 20, "available": 20, "status": "active", "history": []}
                if product_id == "pid" else None
            )
        ),
        update_store_product=AsyncMock(
            side_effect=lambda tenant_id, store_id, product_id, **fields: (
                {"product_id": product_id, "store_id": store_id, "name": fields.get("name", "Widget"), "selling_price": fields.get("selling_price", 500), "status": "active"}
                if product_id == "pid" else None
            )
        ),
        delete_store_product=AsyncMock(
            side_effect=lambda tenant_id, store_id, product_id, actor_id=None: (
                True if product_id == "pid" else (_ for _ in ()).throw(ValueError("product_not_in_store"))
            )
        ),
        restore_store_product=AsyncMock(
            side_effect=lambda tenant_id, store_id, product_id, actor_id=None: (
                True if product_id == "pid" else (_ for _ in ()).throw(ValueError("product_not_in_store"))
            )
        ),
        set_min_stock_level=AsyncMock(
            return_value={"store_id": "sid", "product_id": "pid", "min_stock_level": 10}
        ),
        adjust_stock=AsyncMock(return_value={"id": str(uuid4())}),
        transfer_stock=AsyncMock(return_value={"id": str(uuid4())}),
        create_product=AsyncMock(return_value={"id": str(uuid4())}),
        create_products=AsyncMock(return_value={"products": [], "errors": []}),
        update_product=AsyncMock(),
        delete_product=AsyncMock(),
        create_sale_via_service=AsyncMock(return_value={"id": str(uuid4())}),
        create_or_resume_cart=AsyncMock(return_value={"id": str(uuid4()), "items": []}),
        remove_cart_item=AsyncMock(),
        checkout_cart=AsyncMock(return_value={"sale_id": str(uuid4())}),
        create_account=AsyncMock(),
        update_category=AsyncMock(),
        delete_category=AsyncMock(),
        create_document=AsyncMock(return_value={"id": str(uuid4()), "doc_number": "DOC-001"}),
        create_customer=AsyncMock(return_value={"id": str(uuid4()), "name": "Ada"}),
        list_customers=AsyncMock(
            return_value={"items": [], "total": 0, "page": 1, "page_size": 50}
        ),
        get_customer=AsyncMock(return_value={"id": str(uuid4()), "name": "Ada"}),
        update_customer=AsyncMock(return_value={"id": str(uuid4()), "name": "Ada"}),
        delete_customer=AsyncMock(return_value=True),
        list_documents=AsyncMock(
            return_value={"items": [], "total": 0, "page": 1, "page_size": 50}
        ),
        get_document_by_id=AsyncMock(return_value={"id": str(uuid4()), "doc_number": "DOC-001"}),
        update_document_status=AsyncMock(return_value={"id": str(uuid4()), "status": "sent"}),
        convert_document_to_sale=AsyncMock(return_value={"sale_id": str(uuid4())}),
        record_payment=AsyncMock(
            return_value={
                "payment_id": str(uuid4()),
                "payment_status": "completed",
                "sale_status": "partial",
                "total": 100.0,
                "amount_paid": 50.0,
                "balance": 50.0,
            }
        ),
        record_split_payment=AsyncMock(
            return_value={
                "payments": [{"payment_id": str(uuid4()), "status": "completed"}],
                "sale_status": "partial",
                "total": 100.0,
                "amount_paid": 50.0,
                "balance": 50.0,
            }
        ),
        suggest_even_split=AsyncMock(
            return_value={
                "sale_id": str(uuid4()),
                "total": 9000.0,
                "splits": {"card": 3000.0, "transfer": 3000.0, "cash": 3000.0},
            }
        ),
        process_split_payment=AsyncMock(
            return_value={
                "sale_id": str(uuid4()),
                "total": 9000.0,
                "cash": {"amount": 3000.0, "status": "completed"},
                "card": {
                    "amount": 3000.0,
                    "payment_url": "https://checkout.flutterwave.com/...",
                    "qr_code_base64": "abc",
                    "tx_ref": "SF-XXX",
                    "status": "pending",
                },
                "transfer": {
                    "amount": 3000.0,
                    "payment_id": str(uuid4()),
                    "status": "completed",
                },
                "sale_status": "partial",
                "amount_paid": 3000.0,
                "balance": 6000.0,
            }
        ),
        confirm_split_card_payment=AsyncMock(),
        confirm_split_transfer_payment=AsyncMock(),
        initiate_card_payment=AsyncMock(
            return_value={
                "sale_id": str(uuid4()),
                "payment_url": "https://checkout.flutterwave.com/...",
                "qr_code_base64": "abc123",
                "tx_ref": "SF-XXX",
                "amount": 5000.0,
                "status": "pending",
            }
        ),
        record_transfer_payment=AsyncMock(
            return_value={
                "payment_id": str(uuid4()),
                "sale_id": str(uuid4()),
                "method": "transfer",
                "amount": 5000.0,
                "status": "completed",
                "total": 5000.0,
                "amount_paid": 5000.0,
                "balance": 0.0,
            }
        ),
    )


def _services_kwargs():
    return dict(
        list_products=AsyncMock(return_value={"items": [], "total": 0, "page": 1, "page_size": 50}),
        list_sales=AsyncMock(return_value={"items": [], "total": 0, "page": 1, "page_size": 50}),
        list_journals=AsyncMock(return_value={"items": [], "total": 0, "page": 1, "page_size": 50}),
        inventory_history=AsyncMock(
            return_value={"items": [], "total": 0, "page": 1, "page_size": 50}
        ),
        create_product=AsyncMock(return_value=str(uuid4())),
        low_stock_report=AsyncMock(return_value=[]),
        get_product=AsyncMock(
            return_value={"id": str(uuid4()), "name": "Test", "selling_price": 10}
        ),
        update_product=AsyncMock(),
        transfer_stock=AsyncMock(),
        queue_server_event=AsyncMock(),
        post_journal=AsyncMock(return_value=str(uuid4())),
        trial_balance=AsyncMock(return_value={}),
        profit_and_loss=AsyncMock(return_value={}),
        get_sale=AsyncMock(return_value={"id": str(uuid4()), "total": 100}),
        void_sale=AsyncMock(return_value=True),
        record_payment=AsyncMock(return_value={"id": str(uuid4())}),
        split_payment=AsyncMock(return_value={"id": str(uuid4())}),
        process_sync_batch=AsyncMock(return_value={"processed": 1}),
        get_pending_events=AsyncMock(return_value=[]),
        get_pending_event_count=AsyncMock(return_value=0),
        call=AsyncMock(return_value=[]),
    )


def _analytics_kwargs():
    return dict(
        dashboard_summary=AsyncMock(return_value={}),
        sales_summary=AsyncMock(return_value={}),
        top_products=AsyncMock(return_value=[]),
        payment_breakdown=AsyncMock(return_value={}),
        cashier_performance=AsyncMock(return_value=[]),
        inventory_alerts=AsyncMock(return_value={"summary": {}, "items": []}),
        profit_loss=AsyncMock(return_value={"items": [], "totals": {}}),
        customer_insights=AsyncMock(return_value={"summary": {}, "top_customers": []}),
        document_summary=AsyncMock(return_value={"summary": {}, "aging": []}),
    )


@pytest.fixture(autouse=True)
def patch_services():
    mock_sdb = MagicMock()
    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=None)
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = MagicMock(
        id=uuid4(), tenant_id=uuid4(), user_id=uuid4(),
        title="test", conversation_id=uuid4(), role="user",
        content="hi", tool_calls=None,
        created_at=datetime.now(timezone.utc), updated_at=datetime.now(timezone.utc),
    )
    mock_result.scalars.return_value.all.return_value = []
    mock_result.all.return_value = []
    mock_session.execute.return_value = mock_result
    mock_sdb.session.return_value = mock_session

    with (
        patch.multiple("app.common.bridge", **_bridge_kwargs()),
        patch.multiple("app.common.services", **_services_kwargs()),
        patch("app.core.redis_client.cache_get", new_callable=AsyncMock, return_value=None),
        patch("app.core.redis_client.cache_set", new_callable=AsyncMock),
        patch("app.common.cache.cache.get", new_callable=AsyncMock, return_value=None),
        patch("app.common.cache.cache.set", new_callable=AsyncMock),
        patch("app.common.cache.cache.delete", new_callable=AsyncMock),
        patch("app.common.cache.cache.delete_pattern", new_callable=AsyncMock),
        patch("app.ai.routes._ai_db", return_value=mock_sdb),
        patch.multiple(
            "app.common.flutterwave_service",
            create_payment_link=AsyncMock(
                return_value={"link": "https://checkout.flutterwave.com/...", "tx_ref": "SF-XXX"}
            ),
            verify_transaction=AsyncMock(return_value={"status": "successful"}),
            initiate_transfer=AsyncMock(
                return_value={"transfer_id": 123, "reference": "SF-TRF-XXX", "status": "NEW"}
            ),
            verify_transfer=AsyncMock(return_value={"status": "successful"}),
            initiate_bank_transfer_charge=AsyncMock(
                return_value={
                    "tx_ref": "SF-TRF-XXX",
                    "transfer_reference": "REF123",
                    "account_number": "9755152912",
                    "bank_name": "Flutterwave MFB",
                    "account_expiration": "2026-08-26 12:00:00",
                    "transfer_note": "Payment for sale",
                    "amount": 5000,
                }
            ),
            create_subaccount=AsyncMock(
                return_value={"subaccount_id": "RS_XXX", "account_number": "1234567890"}
            ),
            list_banks=AsyncMock(return_value=[{"name": "Bank", "code": "001"}]),
            resolve_account=AsyncMock(return_value={"account_number": "1234567890"}),
            verify_webhook_signature=MagicMock(return_value=True),
        ),
        patch.multiple("app.common.analytics", **_analytics_kwargs()),
        patch.multiple(
            "app.common.auth_service",
            login=AsyncMock(
                return_value=(
                    {"access_token": "tok", "refresh_token": "rtok"},
                    {"id": "u1", "email": "a@a.com"},
                )
            ),
            refresh_tokens=AsyncMock(return_value={"access_token": "tok", "refresh_token": "rtok"}),
            logout=AsyncMock(),
            forgot_password=AsyncMock(),
            complete_reset=AsyncMock(return_value=True),
            change_password=AsyncMock(),
            setup_totp=AsyncMock(
                return_value={"secret": "xxx", "qr_code": "data:image/png;base64,qr"}
            ),
            enable_totp=AsyncMock(),
            disable_totp=AsyncMock(),
            create_employee=AsyncMock(
                return_value={"id": "emp1", "email": "e@e.com", "password": "tmp"}
            ),
            update_employee=AsyncMock(
                return_value={"user_id": "emp1", "email": "e@e.com", "full_name": "Emp"}
            ),
            delete_employee=AsyncMock(return_value={"deleted": True}),
            set_employee_status=AsyncMock(return_value={"user_id": "emp1", "status": "suspended"}),
            TotpRequired=auth_service.TotpRequired,
            AuthError=auth_service.AuthError,
        ),
    ):
        yield


# ---------------------------------------------------------------------------
# Sales
# ---------------------------------------------------------------------------


class TestSales:
    ROUTE = "/sales"

    async def test_create_sale(self, client):
        resp = await client.post(
            self.ROUTE,
            json={
                "store_id": "00000000-0000-0000-0000-000000000001",
                "items": [
                    {
                        "product_id": "00000000-0000-0000-0000-000000000002",
                        "product_name": "Widget",
                        "qty": 1,
                        "unit_price": 10,
                    }
                ],
            },
        )
        assert resp.status_code == 201
        assert "data" in resp.json()

    async def test_list_sales(self, client):
        resp = await client.get(self.ROUTE)
        assert resp.status_code == 200
        body = resp.json()
        assert "data" in body
        assert "total" in body

    async def test_get_sale(self, client):
        resp = await client.get(f"{self.ROUTE}/x")
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_void_sale(self, client):
        resp = await client.post(f"{self.ROUTE}/x/void", json={"reason": "test"})
        assert resp.status_code == 200
        assert "data" in resp.json()


# ---------------------------------------------------------------------------
# Cart
# ---------------------------------------------------------------------------


class TestCart:
    ROUTE = "/cart"

    async def test_create_cart(self, client):
        resp = await client.post(self.ROUTE, json={"store_id": str(uuid4())})
        assert resp.status_code == 201
        assert "data" in resp.json()

    async def test_remove_item(self, client):
        resp = await client.delete(f"{self.ROUTE}/items/x")
        assert resp.status_code == 200
        assert resp.json() == {"message": "ok", "data": {"success": True}}

    async def test_adding_an_expired_blocked_product_is_rejected(self, client):
        from app.common import bridge

        with patch.object(
            bridge,
            "add_to_cart",
            AsyncMock(side_effect=ValueError("product_expired")),
        ):
            resp = await client.post(
                f"{self.ROUTE}/cart-1/items",
                json={"product_id": str(uuid4()), "qty": 1},
            )
        assert resp.status_code == 400
        assert resp.json()["detail"] == (
            "This product has expired and cannot be sold."
        )

    async def test_get_cart(self, client):
        resp = await client.get(f"{self.ROUTE}/x")
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_checkout_cart(self, client):
        resp = await client.post(f"{self.ROUTE}/x/checkout", json={})
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_checkout_forwards_line_overrides(self, client):
        from app.common import bridge

        with patch(
            "app.cart.routes.require_price_override_enabled", AsyncMock()
        ):
            resp = await client.post(
                f"{self.ROUTE}/x/checkout",
                json={
                    "items": [
                        {
                            "product_public_id": "prd_abc123",
                            "qty": 2,
                            "extra": 150,
                        }
                    ]
                },
            )

        assert resp.status_code == 200
        forwarded = bridge.checkout_cart.await_args.kwargs["items"]
        assert forwarded[0]["product_public_id"] == "prd_abc123"
        assert float(forwarded[0]["extra"]) == 150

    async def test_checkout_accepts_a_product_uuid_for_older_clients(self, client):
        """Older carts carry the UUID; the bridge resolves it to a public id."""
        from app.common import bridge

        product_id = str(uuid4())
        with patch(
            "app.cart.routes.require_price_override_enabled", AsyncMock()
        ):
            resp = await client.post(
                f"{self.ROUTE}/x/checkout",
                json={
                    "items": [
                        {
                            "product_public_id": product_id,
                            "qty": 1,
                            "extra": 0,
                        }
                    ]
                },
            )

        assert resp.status_code == 200
        forwarded = bridge.checkout_cart.await_args.kwargs["items"]
        assert forwarded[0]["product_public_id"] == product_id

    async def test_checkout_with_expired_blocked_stock_is_rejected(self, client):
        from app.common import bridge

        with patch.object(
            bridge,
            "checkout_cart",
            AsyncMock(side_effect=ValueError("product_expired:Milk")),
        ):
            resp = await client.post(f"{self.ROUTE}/x/checkout", json={})
        assert resp.status_code == 400
        assert resp.json()["detail"] == (
            "Milk has expired and cannot be sold."
        )


# ---------------------------------------------------------------------------
# Inventory
# ---------------------------------------------------------------------------


class TestStores:
    STORES = "/stores"

    async def test_create_store(self, client):
        resp = await client.post(self.STORES, json={"name": "Main"})
        assert resp.status_code == 201
        assert "data" in resp.json()

    async def test_list_stores(self, client):
        resp = await client.get(self.STORES)
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_get_store(self, client):
        resp = await client.get(f"{self.STORES}/sid")
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_get_store_404(self, client):
        from app.common import bridge

        bridge.get_store_details.return_value = {}
        resp = await client.get(f"{self.STORES}/missing")
        assert resp.status_code == 404

    async def test_update_store(self, client):
        resp = await client.patch(
            f"{self.STORES}/00000000-0000-0000-0000-000000000001", json={"name": "Main"}
        )
        assert resp.status_code == 200
        assert "data" in resp.json()


class TestInventory:
    CATEGORIES = "/inventory/00000000-0000-0000-0000-000000000001/categories"

    async def test_create_category(self, client):
        resp = await client.post(self.CATEGORIES, json={"name": "Cat"})
        assert resp.status_code == 201
        assert "data" in resp.json()

    async def test_list_categories(self, client):
        resp = await client.get(self.CATEGORIES)
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_get_category(self, client):
        resp = await client.get(f"{self.CATEGORIES}/x")
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_get_category_404(self, client):
        from app.common import bridge

        bridge.get_category.return_value = None
        resp = await client.get(f"{self.CATEGORIES}/missing")
        assert resp.status_code == 404

    async def test_update_category(self, client):
        resp = await client.patch(f"{self.CATEGORIES}/x", json={"name": "N"})
        assert resp.status_code == 200
        assert resp.json() == {"message": "ok", "data": {"success": True}}

    async def test_delete_category(self, client):
        resp = await client.delete(f"{self.CATEGORIES}/x")
        assert resp.status_code == 200
        assert resp.json() == {"message": "ok", "data": {"success": True}}

    async def test_download_qr(self, client):
        resp = await client.get("/inventory/00000000-0000-0000-0000-000000000001/products/x/qr")
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "image/png"

    async def test_download_qr_404(self, client):
        from app.common import bridge

        bridge.get_product_qr_download.return_value = None
        resp = await client.get("/inventory/00000000-0000-0000-0000-000000000001/products/missing/qr")
        assert resp.status_code == 404

    async def test_adjust_stock(self, client):
        resp = await client.post(
            "/inventory/00000000-0000-0000-0000-000000000001/adjust",
            json={
                "product_id": "00000000-0000-0000-0000-000000000001",
                "reason": "count",
                "qty_change": 5,
            },
        )
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_store_products(self, client):
        resp = await client.get("/inventory/00000000-0000-0000-0000-000000000001/products")
        assert resp.status_code == 200
        body = resp.json()
        assert "data" in body
        assert "total" in body

    async def test_store_products_keep_public_id(self, client):
        """The checkout API needs the short public id; the response must not drop it."""
        from app.common import bridge

        bridge.get_store_products.return_value = {
            "items": [
                {
                    "id": "00000000-0000-0000-0000-000000000002",
                    "public_id": "prd_abc123",
                    "name": "Widget",
                    "selling_price": 500,
                    "qty": 20,
                    "available": 20,
                    "status": "active",
                }
            ],
            "total": 1,
            "page": 1,
            "page_size": 50,
        }
        resp = await client.get("/inventory/00000000-0000-0000-0000-000000000001/products")
        assert resp.status_code == 200
        assert resp.json()["data"][0]["public_id"] == "prd_abc123"

    async def test_store_product_detail_keeps_public_id(self, client):
        from app.common import bridge

        bridge.get_store_product.side_effect = None
        bridge.get_store_product.return_value = {
            "id": "pid",
            "public_id": "prd_abc123",
            "name": "Widget",
            "description": "A test product",
            "selling_price": 500,
            "qty": 20,
            "available": 20,
            "status": "active",
            "auto_calc_tax": True,
            "unit": "kg",
            "history": [],
        }
        resp = await client.get(
            "/inventory/00000000-0000-0000-0000-000000000001/products/pid"
        )
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["public_id"] == "prd_abc123"
        assert data["description"] == "A test product"
        assert data["unit"] == "kg"
        assert data["auto_calc_tax"] is True

    async def test_store_products_category_filter_is_passed_to_bridge(self, client):
        category_id = "00000000-0000-0000-0000-000000000002"
        resp = await client.get(
            "/inventory/00000000-0000-0000-0000-000000000001/products",
            params={"category": category_id},
        )
        assert resp.status_code == 200
        assert bridge.get_store_products.await_args.kwargs["category"] == category_id

    async def test_store_products_rejects_invalid_category(self, client):
        resp = await client.get(
            "/inventory/00000000-0000-0000-0000-000000000001/products",
            params={"category": "not-a-uuid"},
        )
        assert resp.status_code == 400

    async def test_add_store_product(self, client):
        resp = await client.post(
            "/inventory/00000000-0000-0000-0000-000000000001/products",
            json={"product_id": "00000000-0000-0000-0000-000000000001", "qty": 10},
        )
        assert resp.status_code == 201
        body = resp.json()
        assert "data" in body
        assert body["data"]["product_id"] == "pid"

    async def test_create_product_for_store(self, client):
        resp = await client.post(
            "/inventory/00000000-0000-0000-0000-000000000001/products/create",
            json={
                "name": "Widget",
                "selling_price": 500,
                "qty": 20,
                "expiry_warning_days": 7,
                "block_sale_after_expiry": True,
            },
        )
        assert resp.status_code == 201
        body = resp.json()
        assert body["data"]["name"] == "Widget"
        assert body["data"]["selling_price"] == 500
        assert (
            bridge.create_product_for_store.await_args.kwargs["expiry_warning_days"]
            == 7
        )
        assert (
            bridge.create_product_for_store.await_args.kwargs[
                "block_sale_after_expiry"
            ]
            is True
        )

    async def test_get_store_product(self, client):
        resp = await client.get("/inventory/00000000-0000-0000-0000-000000000001/products/pid")
        assert resp.status_code == 200
        body = resp.json()
        assert "data" in body
        assert body["data"]["id"] == "pid"

    async def test_get_store_product_not_found(self, client):
        resp = await client.get(
            "/inventory/00000000-0000-0000-0000-000000000001/products/00000000-0000-0000-0000-999999999999"
        )
        assert resp.status_code == 404

    async def test_update_store_product(self, client):
        resp = await client.patch(
            "/inventory/00000000-0000-0000-0000-000000000001/products/pid",
            json={
                "selling_price": 750,
                "name": "Updated Widget",
                "expiry_warning_days": 14,
                "block_sale_after_expiry": True,
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["data"]["product_id"] == "pid"
        assert (
            bridge.update_store_product.await_args.kwargs["expiry_warning_days"]
            == 14
        )
        assert (
            bridge.update_store_product.await_args.kwargs[
                "block_sale_after_expiry"
            ]
            is True
        )

    async def test_update_store_product_not_found(self, client):
        resp = await client.patch(
            "/inventory/00000000-0000-0000-0000-000000000001/products/00000000-0000-0000-0000-999999999999",
            json={"selling_price": 100},
        )
        assert resp.status_code == 404

    async def test_delete_store_product(self, client):
        resp = await client.delete("/inventory/00000000-0000-0000-0000-000000000001/products/pid")
        assert resp.status_code == 200
        body = resp.json()
        assert "data" in body
        assert body["data"]["success"] is True

    async def test_delete_store_product_not_found(self, client):
        resp = await client.delete(
            "/inventory/00000000-0000-0000-0000-000000000001/products/00000000-0000-0000-0000-999999999999"
        )
        assert resp.status_code == 404

    async def test_sync_store_products(self, client):
        resp = await client.post("/inventory/00000000-0000-0000-0000-000000000001/sync")
        assert resp.status_code == 200
        body = resp.json()
        assert "data" in body
        assert "synced" in body["data"]

    async def test_set_min_stock_level(self, client):
        resp = await client.patch(
            "/inventory/00000000-0000-0000-0000-000000000001/min-level/pid",
            json={"min_stock_level": 10},
        )
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_distribute_stock(self, client):
        resp = await client.post(
            "/inventory/00000000-0000-0000-0000-000000000001/distribute",
            json={
                "product_id": "00000000-0000-0000-0000-000000000002",
                "to_store_id": "00000000-0000-0000-0000-000000000003",
                "qty": 5,
            },
        )
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_inventory_history(self, client):
        resp = await client.get(
            "/inventory/00000000-0000-0000-0000-000000000001/history"
        )
        assert resp.status_code == 200
        body = resp.json()
        assert "data" in body
        assert "total" in body


# ---------------------------------------------------------------------------
# Payments
# ---------------------------------------------------------------------------


class TestPayments:
    ROUTE = "/payments"

    async def test_cash(self, client):
        resp = await client.post(
            f"{self.ROUTE}/cash",
            json={
                "sale_id": "00000000-0000-0000-0000-000000000001",
                "method": "cash",
                "amount": 100,
            },
        )
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_card_payment(self, client):
        from app.common import bridge

        sale_id = "00000000-0000-0000-0000-000000000001"
        bridge.record_payment.return_value = {
            "payment_id": str(uuid4()),
            "sale_id": sale_id,
            "method": "card",
            "amount": 5000.0,
            "payment_status": "completed",
            "sale_status": "completed",
            "total": 5000.0,
            "amount_paid": 5000.0,
            "balance": 0.0,
        }
        resp = await client.post(
            f"{self.ROUTE}/card",
            json={
                "sale_id": sale_id,
                "amount": 5000,
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert "data" in data
        assert data["data"]["method"] == "card"
        assert data["data"]["amount"] == 5000.0
        assert data["data"]["status"] == "completed"
        assert data["data"]["sale_status"] == "completed"
        bridge.record_payment.assert_awaited_once()
        assert bridge.record_payment.await_args.kwargs["method"] == "card"
        bridge.initiate_card_payment.assert_not_awaited()

    async def test_transfer_payment(self, client):
        resp = await client.post(
            f"{self.ROUTE}/transfer",
            json={
                "sale_id": "00000000-0000-0000-0000-000000000001",
                "amount": 5000,
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert "data" in data
        assert data["data"]["method"] == "transfer"
        assert data["data"]["amount"] == 5000.0
        assert data["data"]["status"] == "completed"

    async def test_suggest_split(self, client):
        resp = await client.get(f"{self.ROUTE}/split/suggest/00000000-0000-0000-0000-000000000001")
        assert resp.status_code == 200
        data = resp.json()
        assert "data" in data
        assert "card" in data["data"]
        assert "cash" in data["data"]
        assert "transfer" in data["data"]

    async def test_split_payment(self, client):
        resp = await client.post(
            f"{self.ROUTE}/split",
            json={
                "sale_id": "00000000-0000-0000-0000-000000000001",
                "splits": {"cash": 3000, "card": 3000, "transfer": 3000},
                "customer_email": "c@c.com",
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert "data" in data
        assert isinstance(data["data"], dict)
        assert "sale_status" in data["data"]
        assert "balance" in data["data"]

    async def test_list_banks(self, client):
        resp = await client.get(f"{self.ROUTE}/setup/banks")
        assert resp.status_code == 200
        body = resp.json()
        assert "data" in body
        assert body["data"] == [{"name": "Bank", "code": "001"}]

    async def test_resolve_account(self, client):
        resp = await client.post(
            f"{self.ROUTE}/setup/verify-account",
            json={"account_number": "1234567890", "bank_code": "001"},
        )
        assert resp.status_code == 200
        assert "data" in resp.json()


# ---------------------------------------------------------------------------
# Accounting
# ---------------------------------------------------------------------------


class TestAccounting:
    ROUTE = "/accounting"

    async def test_list_accounts(self, client):
        resp = await client.get(f"{self.ROUTE}/accounts")
        assert resp.status_code == 200
        assert resp.json() == {"message": "ok", "data": []}

    async def test_create_account(self, client):
        resp = await client.post(
            f"{self.ROUTE}/accounts",
            json={
                "code": "100",
                "name": "Cash",
                "account_type": "asset",
            },
        )
        assert resp.status_code == 201
        assert "data" in resp.json()

    async def test_account_classification_is_returned_and_audited(self, client):
        from app.accounting import routes as accounting

        account_id = str(uuid4())
        create_account = AsyncMock(
            return_value={
                "id": account_id,
                "tenant_id": str(uuid4()),
                "code": "4100",
                "name": "Other Income",
                "account_type": "revenue",
                "status": "active",
                "cash_flow_class": "operating",
                "is_cash_equivalent": False,
            }
        )
        audit = AsyncMock()
        with (
            patch.object(accounting.rpc, "create_account", new=create_account),
            patch.object(accounting, "_log_account_action", new=audit),
            patch.object(accounting, "scope_bump", new=AsyncMock()),
        ):
            response = await client.post(
                f"{self.ROUTE}/accounts",
                json={
                    "code": "4100",
                    "name": "Other Income",
                    "account_type": "revenue",
                    "cash_flow_class": "operating",
                },
            )

        assert response.status_code == 201
        assert response.json()["data"]["cash_flow_class"] == "operating"
        assert response.json()["data"]["is_cash_equivalent"] is False
        audit.assert_awaited_once()
        assert audit.call_args.args[1] == "cash_flow_classification_created"
        assert create_account.call_args.kwargs["cash_flow_class"] == "operating"

    async def test_name_only_account_update_preserves_classification(self, client, app):
        from types import SimpleNamespace

        from app.accounting import repository, routes as accounting
        from app.core.dependencies import get_tenant_context

        account_id = str(uuid4())
        tenant_id = uuid4()
        old_account = SimpleNamespace(
            id=UUID(account_id),
            tenant_id=tenant_id,
            name="Cash",
            account_type="asset",
            status="active",
            cash_flow_class="excluded",
            is_cash_equivalent=True,
        )
        updated_account = SimpleNamespace(
            id=old_account.id,
            tenant_id=old_account.tenant_id,
            code="1000",
            name="Main Cash",
            account_type=old_account.account_type,
            status=old_account.status,
            cash_flow_class=old_account.cash_flow_class,
            is_cash_equivalent=old_account.is_cash_equivalent,
        )
        generator = app.dependency_overrides[get_tenant_context]()
        ctx = await generator.__anext__()
        ctx.session.execute = AsyncMock(
            return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=old_account))
        )
        update_account = AsyncMock(return_value=updated_account)
        audit = AsyncMock()
        with (
            patch.object(repository, "update_account", new=update_account),
            patch.object(accounting, "_log_account_action", new=audit),
            patch.object(accounting, "scope_bump", new=AsyncMock()),
        ):
            response = await client.put(
                f"{self.ROUTE}/accounts/{account_id}",
                json={"name": "Main Cash"},
            )
        await generator.aclose()

        assert response.status_code == 200
        assert response.json()["data"]["cash_flow_class"] == "excluded"
        assert response.json()["data"]["is_cash_equivalent"] is True
        assert update_account.call_args.kwargs["cash_flow_class"] is None
        assert update_account.call_args.kwargs["is_cash_equivalent"] is None
        audit.assert_not_awaited()

    async def test_account_classification_update_is_audited(self, client, app):
        from types import SimpleNamespace

        from app.accounting import repository, routes as accounting
        from app.core.dependencies import get_tenant_context

        account_id = str(uuid4())
        old_account = SimpleNamespace(
            id=UUID(account_id),
            tenant_id=uuid4(),
            name="Other Income",
            code="4100",
            account_type="revenue",
            status="active",
            cash_flow_class="operating",
            is_cash_equivalent=False,
        )
        updated_account = SimpleNamespace(
            id=old_account.id,
            tenant_id=old_account.tenant_id,
            name=old_account.name,
            code=old_account.code,
            account_type=old_account.account_type,
            status=old_account.status,
            cash_flow_class="investing",
            is_cash_equivalent=False,
        )
        generator = app.dependency_overrides[get_tenant_context]()
        ctx = await generator.__anext__()
        ctx.session.execute = AsyncMock(
            return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=old_account))
        )
        update_account = AsyncMock(return_value=updated_account)
        audit = AsyncMock()
        with (
            patch.object(repository, "update_account", new=update_account),
            patch.object(accounting, "_log_account_action", new=audit),
            patch.object(accounting, "scope_bump", new=AsyncMock()),
        ):
            response = await client.put(
                f"{self.ROUTE}/accounts/{account_id}",
                json={"name": "Other Income", "cash_flow_class": "investing"},
            )
        await generator.aclose()

        assert response.status_code == 200
        audit.assert_awaited_once()
        assert audit.call_args.args[1] == "cash_flow_classification_updated"
        assert audit.call_args.args[2]["old"]["cash_flow_class"] == "operating"
        assert audit.call_args.args[2]["new"]["cash_flow_class"] == "investing"

    async def test_cash_flow_response_keeps_flat_fields_and_all_categories(self, client):
        from app.accounting import routes as accounting

        operating = {
            "inflows": [
                {
                    "account_id": "account-id",
                    "account_code": "4000",
                    "account_name": "Sales",
                    "journal_number": "JRN-1",
                    "date": "2024-05-10",
                    "description": "Sale",
                    "amount": 100,
                }
            ],
            "outflows": [],
            "net": 100,
        }
        excluded_inflow = {
            "account_id": "excluded-account-id",
            "account_code": "2300",
            "account_name": "Excluded Tax",
            "journal_number": "JRN-EXCLUDED",
            "date": "2024-05-10",
            "description": "Excluded movement",
            "amount": 5,
        }
        result = {
            "period": {"from": "2024-05-01", "to": "2024-05-31"},
            "operating": operating,
            "investing": {"inflows": [], "outflows": [], "net": -25},
            "financing": {"inflows": [], "outflows": [], "net": 10},
            "excluded": {"inflows": [excluded_inflow], "outflows": [], "net": 5},
            "inflows": operating["inflows"] + [excluded_inflow],
            "outflows": [],
            "total_inflows": 115,
            "total_outflows": 25,
            "net_cash_flow": 90,
        }
        with patch.object(accounting, "_acct_read", new=AsyncMock(return_value=result)):
            response = await client.get(
                f"{self.ROUTE}/cash-flow?from_date=2024-05-01&to_date=2024-05-31"
            )

        data = response.json()["data"]
        assert response.status_code == 200
        assert data["inflows"][0]["account_id"] == "JRN-1"
        assert data["inflows"][1]["account_id"] == "JRN-EXCLUDED"
        assert data["net_cash_flow"] == 90
        assert data["investing"]["net"] == -25
        assert data["financing"]["net"] == 10
        assert data["excluded"]["net"] == 5
        assert data["operating"]["inflows"][0]["account_code"] == "4000"

    async def test_create_journal(self, client):
        resp = await client.post(
            f"{self.ROUTE}/journals",
            json={
                "description": "test",
                "entries": [
                    {"account_id": "00000000-0000-0000-0000-000000000001", "account_code": "100", "debit": 100, "credit": 0},
                    {"account_id": "00000000-0000-0000-0000-000000000002", "account_code": "200", "debit": 0, "credit": 100},
                ],
                "store_id": STORE_ID,
            },
        )
        assert resp.status_code == 201
        assert "data" in resp.json()

    async def test_manual_journal_passes_accounting_date_and_store_to_rpc(self, client):
        from app.accounting import routes as accounting

        post_journal = AsyncMock(return_value=str(uuid4()))
        with patch.object(accounting.rpc, "post_journal", new=post_journal):
            resp = await client.post(
                f"{self.ROUTE}/journals",
                json={
                    "description": "backdated manual journal",
                    "accounting_date": "2024-05-10",
                    "entries": [
                        {
                            "account_id": "00000000-0000-0000-0000-000000000001",
                            "account_code": "100",
                            "debit": 100,
                            "credit": 0,
                        },
                        {
                            "account_id": "00000000-0000-0000-0000-000000000002",
                            "account_code": "200",
                            "debit": 0,
                            "credit": 100,
                        },
                    ],
                    "store_id": STORE_ID,
                },
            )

        assert resp.status_code == 201
        assert post_journal.call_args.kwargs["accounting_date"].isoformat() == "2024-05-10"
        assert post_journal.call_args.kwargs["store_id"] == STORE_ID

    async def test_create_journal_refuses_all_stores(self, client):
        """A journal belongs to a store; All Stores only views."""
        resp = await client.post(
            f"{self.ROUTE}/journals",
            json={
                "description": "test",
                "entries": [
                    {"account_id": "00000000-0000-0000-0000-000000000001", "account_code": "100", "debit": 100, "credit": 0},
                    {"account_id": "00000000-0000-0000-0000-000000000002", "account_code": "200", "debit": 0, "credit": 100},
                ],
            },
        )
        assert resp.status_code == 400
        assert "All Stores" in resp.json()["detail"]

    async def test_list_journals(self, client):
        resp = await client.get(f"{self.ROUTE}/journals")
        assert resp.status_code == 200
        body = resp.json()
        assert "data" in body
        assert "total" in body

    async def test_trial_balance(self, client):
        resp = await client.get(f"{self.ROUTE}/trial-balance")
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_profit_and_loss(self, client):
        from app.accounting import routes as accounting

        expected = {
            "revenue": [
                {
                    "account_id": str(uuid4()),
                    "account_code": "4000",
                    "account_name": "Sales Revenue",
                    "amount": 1250,
                }
            ],
            "expenses": [
                {
                    "account_id": str(uuid4()),
                    "account_code": "5000",
                    "account_name": "Cost of Goods Sold",
                    "amount": 450,
                }
            ],
            "total_revenue": 1250,
            "total_expenses": 450,
        }
        with patch.object(
            accounting.rpc, "profit_and_loss", new=AsyncMock(return_value=expected)
        ):
            resp = await client.get(
                f"{self.ROUTE}/profit-and-loss?from_date=2024-01-01&to_date=2024-12-31"
            )

        assert resp.status_code == 200
        assert resp.json()["data"] == expected

    async def test_commission(self, client):
        resp = await client.get(f"{self.ROUTE}/commission")
        assert resp.status_code == 200
        assert resp.json() == {"message": "ok", "data": {}}

    async def test_record_commission(self, client):
        resp = await client.post(f"{self.ROUTE}/commission/x/record")
        assert resp.status_code == 200
        assert resp.json() == {"message": "ok", "data": {"success": True}}


# ---------------------------------------------------------------------------
# Receivable / payable payments
# ---------------------------------------------------------------------------


class TestRecordPayments:
    AR = "/accounting/receivable"
    AP = "/accounting/payable"

    def _payment_patch(self, result):
        from app.accounting import routes as accounting

        return patch.object(
            accounting.rpc, "record_ar_payment", new=AsyncMock(return_value=result)
        ), patch.object(
            accounting.rpc,
            "post_journal",
            new=AsyncMock(return_value=str(uuid4())),
        )

    async def _set_payment_parent(self, app, parent_id, store_id=None):
        from app.core.dependencies import get_tenant_context

        override = app.dependency_overrides[get_tenant_context]
        generator = override()
        ctx = await generator.__anext__()
        parent = MagicMock(
            id=parent_id, store_id=store_id, invoice_number="INV-1", bill_number="BILL-1"
        )
        no_row = MagicMock(
            scalar_one_or_none=MagicMock(return_value=None)
        )
        parent_row = MagicMock(
            scalar_one_or_none=MagicMock(return_value=parent)
        )
        ctx.session.execute = AsyncMock(
            side_effect=[parent_row, no_row, no_row, no_row]
        )

    async def test_ar_payment_returns_updated_receivable(self, client, app):
        from app.accounting import routes as accounting

        ar_id = str(uuid4())
        payment_id = str(uuid4())
        await self._set_payment_parent(app, UUID(ar_id))

        rpc_patch, journal_patch = self._payment_patch(
            {
                "id": str(uuid4()),
                "invoice_number": "INV-1",
                "amount": 1000,
                "amount_paid": 400,
                "balance": 600,
                "status": "partial",
                "payment_id": payment_id,
                "journal_id": str(uuid4()),
            }
        )
        with rpc_patch as record, journal_patch as journal:
            resp = await client.post(
                f"{self.AR}/{ar_id}/payment",
                json={"amount": 400, "payment_date": "2026-10-04"},
                headers={"Idempotency-Key": "ar-key-1"},
            )

        assert resp.status_code == 200
        body = resp.json()["data"]
        assert body["status"] == "partial"
        assert body["balance"] == 600
        assert body["payment_id"] == payment_id
        assert body["journal_id"]
        assert record.await_args.kwargs["amount"] == 400
        assert record.await_args.kwargs["idempotency_key"] == "ar-key-1"
        assert len(record.await_args.kwargs["request_fingerprint"]) == 64
        assert journal.await_count == 0

    async def test_payment_requires_idempotency_key(self, client):
        response = await client.post(
            f"{self.AR}/{uuid4()}/payment",
            json={"amount": 100, "payment_date": "2026-10-04"},
        )
        assert response.status_code == 422

    async def test_ar_payment_replay_does_not_post_another_journal(
        self, client, app
    ):
        ar_id = str(uuid4())
        payment_id = str(uuid4())
        journal_id = str(uuid4())
        await self._set_payment_parent(app, UUID(ar_id))
        rpc_patch, journal_patch = self._payment_patch(
            {
                "id": ar_id,
                "payment_id": payment_id,
                "journal_id": journal_id,
                "replayed": True,
            }
        )

        with rpc_patch, journal_patch as journal:
            response = await client.post(
                f"{self.AR}/{ar_id}/payment",
                json={"amount": 100, "payment_date": "2026-10-04"},
                headers={"Idempotency-Key": "same-request"},
            )

        assert response.status_code == 200
        assert response.json()["data"]["payment_id"] == payment_id
        assert response.json()["data"]["journal_id"] == journal_id
        assert journal.await_count == 0

    async def test_ar_payment_key_reuse_with_changed_request_conflicts(
        self, client, app
    ):
        ar_id = str(uuid4())
        await self._set_payment_parent(app, UUID(ar_id))
        rpc_patch, journal_patch = self._payment_patch(
            {
                "error": (
                    "Idempotency-Key has already been used with a different request"
                )
            }
        )

        with rpc_patch, journal_patch as journal:
            response = await client.post(
                f"{self.AR}/{ar_id}/payment",
                json={"amount": 100, "payment_date": "2026-10-04"},
                headers={"Idempotency-Key": "same-key"},
            )

        assert response.status_code == 409
        assert journal.await_count == 0

    async def test_ar_payment_records_who_took_it(self, client, app):
        from app.accounting import routes as accounting

        ar_id = str(uuid4())
        await self._set_payment_parent(app, UUID(ar_id))

        rpc_patch, journal_patch = self._payment_patch(
            {
                "id": str(uuid4()),
                "payment_id": str(uuid4()),
                "journal_id": str(uuid4()),
            }
        )
        with rpc_patch as record, journal_patch:
            await client.post(
                f"{self.AR}/{ar_id}/payment",
                json={"amount": 100, "payment_date": "2026-10-04"},
                headers={"Idempotency-Key": "ar-key-2"},
            )
        assert record.await_args.kwargs["recorded_by"] is not None

    async def test_refused_payment_is_a_400_and_posts_no_journal(self, client, app):
        from app.accounting import routes as accounting

        ar_id = str(uuid4())
        await self._set_payment_parent(app, UUID(ar_id))

        rpc_patch, journal_patch = self._payment_patch(
            {"error": "Payment amount exceeds the remaining balance of 0.00"}
        )
        with rpc_patch, journal_patch as journal:
            resp = await client.post(
                f"{self.AR}/{ar_id}/payment",
                json={"amount": 500, "payment_date": "2026-10-04"},
                headers={"Idempotency-Key": "ar-key-refused"},
            )

        assert resp.status_code == 400
        assert "exceeds" in resp.json()["detail"]
        assert journal.await_count == 0

    async def test_ap_payment_refusal_is_a_400(self, client, app):
        from app.accounting import routes as accounting

        ap_id = str(uuid4())
        await self._set_payment_parent(app, UUID(ap_id))

        with (
            patch.object(
                accounting.rpc,
                "record_ap_payment",
                new=AsyncMock(return_value={"error": "Payable not found"}),
            ),
            patch.object(accounting.rpc, "post_journal", new=AsyncMock()) as journal,
        ):
            resp = await client.post(
                f"{self.AP}/{ap_id}/payment",
                json={"amount": 100, "payment_date": "2026-10-04"},
                headers={"Idempotency-Key": "ap-key-refused"},
            )

        assert resp.status_code == 400
        assert journal.await_count == 0

    async def test_list_ar_payments(self, client):
        from app.accounting import routes as accounting

        with patch.object(
            accounting.rpc,
            "list_ar_payments",
            new=AsyncMock(
                return_value=[
                    {
                        "id": "pay-1",
                        "amount": 400,
                        "payment_date": "2026-10-04",
                        "notes": "part",
                    }
                ]
            ),
        ):
            resp = await client.get(f"{self.AR}/ar-1/payments")

        assert resp.status_code == 200
        payments = resp.json()["data"]
        assert payments[0]["amount"] == 400
        assert payments[0]["notes"] == "part"

    async def test_list_ar_payments_empty(self, client):
        from app.accounting import routes as accounting

        with patch.object(
            accounting.rpc, "list_ar_payments", new=AsyncMock(return_value=[])
        ):
            resp = await client.get(f"{self.AR}/ar-1/payments")

        assert resp.status_code == 200
        assert resp.json()["data"] == []

    async def test_list_ap_payments(self, client):
        from app.accounting import routes as accounting

        with patch.object(
            accounting.rpc,
            "list_ap_payments",
            new=AsyncMock(
                return_value=[
                    {"id": "pay-9", "amount": 1000, "payment_date": "2026-10-01"}
                ]
            ),
        ) as list_payments:
            resp = await client.get(f"{self.AP}/ap-1/payments")

        assert resp.status_code == 200
        assert resp.json()["data"][0]["amount"] == 1000
        assert list_payments.await_args.kwargs["ap_id"] == "ap-1"


class TestPaymentRpcMapping:
    """The rpc layer renames the function's out_* columns for the API."""

    async def test_ar_payment_surfaces_payment_id_and_error(self):
        from app.accounting import rpc

        with patch.object(rpc, "call", new_callable=AsyncMock) as mock_call:
            mock_call.return_value = [
                {
                    "out_id": uuid4(),
                    "out_tenant_id": uuid4(),
                    "amount_paid": 400,
                    "out_payment_id": uuid4(),
                    "out_journal_id": uuid4(),
                    "out_store_id": None,
                    "out_replayed": False,
                    "out_error": None,
                }
            ]
            row = await rpc.record_ar_payment(
                None,
                business_id=str(uuid4()),
                ar_id=str(uuid4()),
                amount=400,
                payment_date="2026-10-04",
                recorded_by=str(uuid4()),
                idempotency_key="key",
                request_fingerprint="a" * 64,
                store_id=None,
            )

        assert "id" in row and "tenant_id" in row
        assert "out_payment_id" not in row and "out_error" not in row
        assert row["payment_id"] is not None
        assert row["journal_id"] is not None
        assert row["replayed"] is False
        assert row["error"] is None
        assert mock_call.call_args.kwargs["p_recorded_by"] is not None
        assert mock_call.call_args.kwargs["p_idempotency_key"] == "key"
        assert mock_call.call_args.kwargs["p_request_fingerprint"] == "a" * 64

    async def test_ar_payment_forwards_notes(self):
        from app.accounting import rpc

        with patch.object(rpc, "call", new_callable=AsyncMock) as mock_call:
            mock_call.return_value = []
            await rpc.record_ar_payment(
                None,
                business_id=str(uuid4()),
                ar_id=str(uuid4()),
                amount=100,
                payment_date="2026-10-04",
                notes="part payment",
                idempotency_key="key",
                request_fingerprint="b" * 64,
                store_id=None,
            )
        assert mock_call.call_args.kwargs["p_notes"] == "part payment"
        assert mock_call.call_args.kwargs["p_recorded_by"] is None

    async def test_list_ar_payments_forwards_ids(self):
        from app.accounting import rpc

        with patch.object(rpc, "call", new_callable=AsyncMock) as mock_call:
            mock_call.return_value = []
            await rpc.list_ar_payments(
                None, business_id=str(uuid4()), ar_id=str(uuid4())
            )
        assert mock_call.call_args.args[1] == "fn_list_ar_payments"
        assert mock_call.call_args.kwargs["p_ar_id"] is not None

    async def test_list_ap_payments_forwards_ids(self):
        from app.accounting import rpc

        with patch.object(rpc, "call", new_callable=AsyncMock) as mock_call:
            mock_call.return_value = []
            await rpc.list_ap_payments(
                None, business_id=str(uuid4()), ap_id=str(uuid4())
            )
        assert mock_call.call_args.args[1] == "fn_list_ap_payments"
        assert mock_call.call_args.kwargs["p_ap_id"] is not None


# ---------------------------------------------------------------------------
# Per-store accounting: store_id filters + journal/expense attribution
# ---------------------------------------------------------------------------

STORE_ID = "11111111-1111-1111-1111-111111111111"


class TestStoreIdQueryParams:
    ROUTE = "/accounting"

    async def test_trial_balance_with_store_id(self, client):
        resp = await client.get(f"{self.ROUTE}/trial-balance?store_id={STORE_ID}")
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_profit_and_loss_with_store_id(self, client):
        resp = await client.get(
            f"{self.ROUTE}/profit-and-loss?from_date=2024-01-01"
            f"&to_date=2024-12-31&store_id={STORE_ID}"
        )
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_list_journals_with_store_id(self, client):
        resp = await client.get(f"{self.ROUTE}/journals?store_id={STORE_ID}")
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_balance_sheet_with_store_id(self, client):
        resp = await client.get(f"{self.ROUTE}/balance-sheet?store_id={STORE_ID}")
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_cash_flow_with_store_id(self, client):
        resp = await client.get(f"{self.ROUTE}/cash-flow?store_id={STORE_ID}")
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_expenses_with_store_id(self, client):
        resp = await client.get(f"{self.ROUTE}/expenses?store_id={STORE_ID}")
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_expense_summary_with_store_id(self, client):
        resp = await client.get(f"{self.ROUTE}/expenses/summary?store_id={STORE_ID}")
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_dashboard_with_store_id(self, client):
        resp = await client.get(f"{self.ROUTE}/dashboard?store_id={STORE_ID}")
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_invalid_store_id_rejected(self, client):
        resp = await client.get(f"{self.ROUTE}/trial-balance?store_id=not-a-uuid")
        assert resp.status_code == 400

    async def test_invalid_store_id_rejected_on_post(self, client):
        resp = await client.post(
            f"{self.ROUTE}/expenses",
            json={
                "category": "rent",
                "description": "Shop rent",
                "amount": 5000,
                "expense_date": "2024-01-01",
                "store_id": "nope",
            },
        )
        assert resp.status_code == 400

    async def test_create_expense_with_store_id(self, client):
        resp = await client.post(
            f"{self.ROUTE}/expenses",
            json={
                "category": "rent",
                "description": "Shop rent",
                "amount": 5000,
                "expense_date": "2024-01-01",
                "store_id": STORE_ID,
            },
        )
        assert resp.status_code == 201

    async def test_create_journal_with_store_id(self, client):
        resp = await client.post(
            f"{self.ROUTE}/journals",
            json={
                "description": "manual journal",
                "entries": [
                    {"account_id": "00000000-0000-0000-0000-000000000001", "account_code": "100", "debit": 100, "credit": 0},
                    {"account_id": "00000000-0000-0000-0000-000000000002", "account_code": "200", "debit": 0, "credit": 100},
                ],
                "store_id": STORE_ID,
            },
        )
        assert resp.status_code == 201

    async def test_endpoints_still_work_without_store_id(self, client):
        resp = await client.get(f"{self.ROUTE}/trial-balance")
        assert resp.status_code == 200


class TestStoreAttribution:
    def test_plan_sale_journal_tags_store(self):
        from app.accounting.service import plan_sale_journal

        store = uuid4()
        journal, entries = plan_sale_journal(
            tenant_id=uuid4(),
            sale_id=uuid4(),
            sale_number="SALE-1",
            sale_items=[{"product_name": "x", "qty": 1, "unit_price": 100, "cost_price": 50}],
            total=100.0,
            discount=0.0,
            store_id=store,
        )
        assert journal.store_id == store
        assert journal.reference_type == "sale"
        assert len(entries) >= 2

    def test_plan_sale_journal_defaults_to_business_wide(self):
        from app.accounting.service import plan_sale_journal

        journal, _ = plan_sale_journal(
            tenant_id=uuid4(),
            sale_id=uuid4(),
            sale_number="SALE-2",
            sale_items=[],
            total=50.0,
            discount=0.0,
        )
        assert journal.store_id is None

    def test_plan_create_expense_tags_expense_and_journal(self):
        from app.accounting.schemas import ExpenseCreateCommand
        from app.accounting.service import plan_create_expense

        store = uuid4()
        command = ExpenseCreateCommand(
            tenant_id=uuid4(),
            category="rent",
            description="Shop rent",
            amount=150000,
            expense_date=datetime.now(timezone.utc),
            account_id=uuid4(),
            created_by=uuid4(),
            store_id=store,
        )
        result, expense, journal, entries, events = plan_create_expense(command)
        assert expense.store_id == store
        assert journal.store_id == store
        assert result.store_id == store

    def test_plan_create_journal_tags_store(self):
        from app.accounting.schemas import JournalCreateCommand, JournalEntryLine
        from app.accounting.service import plan_create_journal

        store = uuid4()
        command = JournalCreateCommand(
            tenant_id=uuid4(), description="manual", store_id=store
        )
        lines = [
            JournalEntryLine(account_id=uuid4(), account_code="1000", debit=100),
            JournalEntryLine(account_id=uuid4(), account_code="4000", credit=100),
        ]
        result, journal, entries, events = plan_create_journal(command, lines)
        assert journal.store_id == store


class TestValidatedStoreId:
    def test_none_and_empty_pass_through(self):
        from app.accounting.routes import _validated_store_id

        assert _validated_store_id(None) is None
        assert _validated_store_id("") is None

    def test_valid_uuid_returned(self):
        from app.accounting.routes import _validated_store_id

        assert _validated_store_id(STORE_ID) == STORE_ID

    def test_invalid_uuid_raises_400(self):
        from fastapi import HTTPException

        from app.accounting.routes import _validated_store_id

        with pytest.raises(HTTPException) as exc:
            _validated_store_id("nope")
        assert exc.value.status_code == 400


class TestRpcStorePassThrough:
    async def test_list_journals_forwards_store_id(self):
        from app.accounting import rpc

        with patch.object(rpc, "call", new_callable=AsyncMock) as mock_call:
            mock_call.return_value = []
            await rpc.list_journals(None, business_id=str(uuid4()), store_id=STORE_ID)
            assert str(mock_call.call_args.kwargs["p_store_id"]) == STORE_ID

    async def test_list_journals_without_store_passes_none(self):
        from app.accounting import rpc

        with patch.object(rpc, "call", new_callable=AsyncMock) as mock_call:
            mock_call.return_value = []
            await rpc.list_journals(None, business_id=str(uuid4()))
            assert mock_call.call_args.kwargs["p_store_id"] is None

    async def test_profit_and_loss_forwards_store_id(self):
        from app.accounting import rpc

        with patch.object(rpc, "call", new_callable=AsyncMock) as mock_call:
            mock_call.return_value = []
            await rpc.profit_and_loss(
                None, business_id=str(uuid4()),
                from_date="2024-01-01", to_date="2024-12-31",
                store_id=STORE_ID,
            )
            assert str(mock_call.call_args.kwargs["p_store_id"]) == STORE_ID

    async def test_create_expense_forwards_store_id(self):
        from app.accounting import rpc

        with patch.object(rpc, "call", new_callable=AsyncMock) as mock_call:
            mock_call.return_value = []
            await rpc.create_expense(
                None,
                business_id=str(uuid4()),
                category="rent",
                description="d",
                amount=100,
                expense_date="2024-01-01",
                created_by=str(uuid4()),
                store_id=STORE_ID,
            )
            assert str(mock_call.call_args.kwargs["p_store_id"]) == STORE_ID

    async def test_financial_dashboard_forwards_store_id(self):
        from app.accounting import rpc

        with patch.object(rpc, "call", new_callable=AsyncMock) as mock_call:
            mock_call.return_value = []
            await rpc.financial_dashboard(None, business_id=str(uuid4()), store_id=STORE_ID)
            assert str(mock_call.call_args.kwargs["p_store_id"]) == STORE_ID


# ---------------------------------------------------------------------------
# Reports
# ---------------------------------------------------------------------------


class TestReports:
    ROUTE = "/reports"

    async def test_dashboard(self, client):
        resp = await client.get(f"{self.ROUTE}/dashboard")
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_sales_summary(self, client):
        resp = await client.get(
            f"{self.ROUTE}/sales-summary?from_date=2024-01-01&to_date=2024-12-31"
        )
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_top_products(self, client):
        resp = await client.get(
            f"{self.ROUTE}/top-products?from_date=2024-01-01&to_date=2024-12-31"
        )
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_payment_methods(self, client):
        resp = await client.get(
            f"{self.ROUTE}/payment-methods?from_date=2024-01-01&to_date=2024-12-31"
        )
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_cashier_performance(self, client):
        resp = await client.get(
            f"{self.ROUTE}/cashier-performance?from_date=2024-01-01&to_date=2024-12-31"
        )
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_inventory_alerts(self, client):
        resp = await client.get(f"{self.ROUTE}/inventory-alerts")
        assert resp.status_code == 200
        data = resp.json()
        assert "data" in data
        assert "summary" in data["data"]
        assert "items" in data["data"]

    async def test_profit_loss(self, client):
        resp = await client.get(f"{self.ROUTE}/profit-loss?from_date=2024-01-01&to_date=2024-12-31")
        assert resp.status_code == 200
        data = resp.json()
        assert "data" in data
        assert "items" in data["data"]
        assert "totals" in data["data"]

    async def test_customer_insights(self, client):
        resp = await client.get(
            f"{self.ROUTE}/customer-insights?from_date=2024-01-01&to_date=2024-12-31"
        )
        assert resp.status_code == 200
        data = resp.json()
        assert "data" in data
        assert "summary" in data["data"]
        assert "top_customers" in data["data"]

    async def test_document_summary(self, client):
        resp = await client.get(
            f"{self.ROUTE}/document-summary?from_date=2024-01-01&to_date=2024-12-31"
        )
        assert resp.status_code == 200
        data = resp.json()
        assert "data" in data
        assert "summary" in data["data"]
        assert "aging" in data["data"]


# ---------------------------------------------------------------------------
# Admin Security
# ---------------------------------------------------------------------------


class TestAdminSecurity:
    ROUTE = "/security"

    async def test_audit_stream(self, client):
        resp = await client.get(f"{self.ROUTE}/audit-stream")
        assert resp.status_code == 200
        assert resp.json() == {"message": "ok", "data": []}

    async def test_list_bans(self, client):
        resp = await client.get(f"{self.ROUTE}/bans")
        assert resp.status_code == 200
        assert resp.json() == {"message": "ok", "data": []}

    async def test_create_ban(self, client):
        resp = await client.post(f"{self.ROUTE}/bans", json={"ip": "1.2.3.4"})
        assert resp.status_code == 201
        assert "data" in resp.json()

    async def test_delete_ban(self, client):
        resp = await client.delete(f"{self.ROUTE}/bans/1.2.3.4")
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_get_ban(self, client):
        resp = await client.get(f"{self.ROUTE}/bans/1.2.3.4")
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_rate_limits(self, client):
        resp = await client.get(f"{self.ROUTE}/rate-limits/1.2.3.4")
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_reset_rate_limits(self, client):
        resp = await client.post(f"{self.ROUTE}/rate-limits/1.2.3.4/reset")
        assert resp.status_code == 200
        assert "data" in resp.json()


# ---------------------------------------------------------------------------
# AI
# ---------------------------------------------------------------------------


class TestAI:
    ROUTE = "/ai"

    async def test_generate_ui(self, client):
        resp = await client.post(
            f"{self.ROUTE}/chat",
            json={
                "message": "button",
            },
        )
        assert resp.status_code == 200
        assert "data" in resp.json()


# ---------------------------------------------------------------------------
# Documents
# ---------------------------------------------------------------------------


class TestDocuments:
    ROUTE = "/documents"

    async def test_create_document(self, client):
        resp = await client.post(
            self.ROUTE,
            json={
                "doc_type": "invoice",
                "items": [{"description": "Item", "qty": 1, "unit_price": 10}],
            },
        )
        assert resp.status_code == 201
        assert "data" in resp.json()

    async def test_list_documents(self, client):
        resp = await client.get(self.ROUTE)
        assert resp.status_code == 200
        body = resp.json()
        assert "data" in body
        assert "total" in body

    async def test_get_document(self, client):
        resp = await client.get(f"{self.ROUTE}/x")
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_update_document_status(self, client):
        resp = await client.patch(f"{self.ROUTE}/x/status", json={"status": "sent"})
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_convert_to_sale(self, client):
        resp = await client.post(f"{self.ROUTE}/x/convert-to-sale")
        assert resp.status_code == 201
        assert "data" in resp.json()

    async def test_create_document_links_customer(self, client):
        customer_id = str(uuid4())
        with patch(
            "app.documents.routes.create_document",
            new=AsyncMock(return_value={"id": str(uuid4()), "doc_number": "DOC-001"}),
        ) as create_document:
            resp = await client.post(
                self.ROUTE,
                json={
                    "doc_type": "invoice",
                    "customer_id": customer_id,
                    "customer_name": "Ada",
                    "items": [{"description": "Item", "qty": 1, "unit_price": 10}],
                },
            )
        assert resp.status_code == 201
        assert create_document.await_args.kwargs["customer_id"] == customer_id

    async def test_create_document_rejects_conflicting_customer_contacts(self, client):
        with patch(
            "app.documents.routes.create_document",
            new=AsyncMock(side_effect=ValueError("customer_contact_conflict")),
        ):
            resp = await client.post(
                self.ROUTE,
                json={
                    "doc_type": "invoice",
                    "customer_name": "Ada",
                    "customer_email": "ada@example.com",
                    "items": [{"description": "Item", "qty": 1, "unit_price": 10}],
                },
            )

        assert resp.status_code == 409

    async def test_list_documents_filters_by_customer(self, client):
        customer_id = str(uuid4())
        with patch(
            "app.documents.routes.list_documents",
            new=AsyncMock(
                return_value={"items": [], "total": 0, "page": 1, "page_size": 50}
            ),
        ) as list_documents:
            resp = await client.get(f"{self.ROUTE}?doc_type=invoice&customer_id={customer_id}")
        assert resp.status_code == 200
        kwargs = list_documents.await_args.kwargs
        assert kwargs["doc_type"] == "invoice"
        assert kwargs["customer_id"] == customer_id

    async def test_list_documents_rejects_bad_customer_id(self, client):
        resp = await client.get(f"{self.ROUTE}?customer_id=not-a-uuid")
        assert resp.status_code == 400

    async def test_list_documents_bounds_page_size(self, client):
        resp = await client.get(f"{self.ROUTE}?page_size=5000")
        assert resp.status_code == 422


# ---------------------------------------------------------------------------
# Customers
# ---------------------------------------------------------------------------


class TestCustomers:
    ROUTE = "/customers"

    async def test_create_defaults_to_customer_type(self, client):
        resp = await client.post(self.ROUTE, json={"name": "Ada"})
        assert resp.status_code == 201
        assert bridge.create_customer.await_args.kwargs["type"] == CustomerType.CUSTOMER

    async def test_create_vendor(self, client):
        resp = await client.post(
            self.ROUTE, json={"name": "Acme Supplies", "type": "vendor"}
        )
        assert resp.status_code == 201
        assert bridge.create_customer.await_args.kwargs["type"] == CustomerType.VENDOR

    async def test_create_rejects_unknown_type(self, client):
        resp = await client.post(self.ROUTE, json={"name": "Ada", "type": "supplier"})
        assert resp.status_code == 422

    async def test_list_customers(self, client):
        resp = await client.get(self.ROUTE)
        assert resp.status_code == 200
        assert "data" in resp.json()


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------


class TestAuth:
    ROUTE = "/auth"

    async def test_register(self, client):
        # Unique emails: these tests write to the shared dev database, so a
        # fixed address collides on the second run (duplicate key on
        # ix_users_email) and cascades into the rest of the class.
        suffix = uuid4().hex[:10]
        resp = await client.post(
            f"{self.ROUTE}/register",
            json={
                "business_name": "Biz",
                "business_email": f"biz-{suffix}@b.com",
                "owner_name": "Owner",
                "owner_email": f"owner-{suffix}@o.com",
                "password": "Str0ng!Pass",
                "confirm_password": "Str0ng!Pass",
            },
        )
        assert resp.status_code == 201
        body = resp.json()
        assert "data" in body
        assert "message" in body

    async def test_register_without_a_business_name(self, client):
        """Registration no longer asks for a store name; the owner names the
        business in settings, so the tenant is seeded with a placeholder."""
        suffix = uuid4().hex[:10]
        resp = await client.post(
            f"{self.ROUTE}/register",
            json={
                "business_email": f"unnamed-{suffix}@b.com",
                "owner_name": "Ada Obi",
                "owner_email": f"ada-{suffix}@b.com",
                "password": "Str0ng!Pass",
                "confirm_password": "Str0ng!Pass",
            },
        )
        assert resp.status_code == 201
        body = resp.json()
        assert "data" in body
        assert "message" in body

    async def test_login(self, client):
        resp = await client.post(
            f"{self.ROUTE}/login",
            json={
                "email": "a@a.com",
                "password": "p",
            },
        )
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_refresh(self, client):
        resp = await client.post(f"{self.ROUTE}/refresh", json={"refresh_token": "tok"})
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_logout(self, client):
        resp = await client.post(f"{self.ROUTE}/logout", json={"refresh_token": "tok"})
        assert resp.status_code == 200
        assert resp.json() == {"data": None, "message": "Logged out"}

    async def test_me(self, client):
        resp = await client.get(f"{self.ROUTE}/me")
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_auto_create_cart_sets_the_requested_state(self, app: FastAPI):
        """The flag is set, not toggled, so a retry cannot flip it back."""
        from types import SimpleNamespace

        from app.core.dependencies import get_db, get_tenant_db_context

        user = SimpleNamespace(auto_create_cart=0)
        session = _make_session()
        session.execute = AsyncMock(
            return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=user))
        )
        ctx = TenantContext(user=_make_token_data(), session=session)

        async def override_tenant():
            yield ctx

        async def override_db():
            yield session

        app.dependency_overrides[get_tenant_db_context] = override_tenant
        app.dependency_overrides[get_db] = override_db

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as ac:
            resp = await ac.patch(
                f"{self.ROUTE}/auto-create-cart", json={"auto_create_cart": True}
            )
            again = await ac.patch(
                f"{self.ROUTE}/auto-create-cart", json={"auto_create_cart": True}
            )

        assert resp.status_code == 200
        assert resp.json()["data"]["auto_create_cart"] is True
        assert again.json()["data"]["auto_create_cart"] is True
        assert user.auto_create_cart == 1

    async def test_auto_create_cart_toggles_for_older_clients(self, app: FastAPI):
        """An older client sends no body, so the flag still flips."""
        from types import SimpleNamespace

        from app.core.dependencies import get_db, get_tenant_db_context

        user = SimpleNamespace(auto_create_cart=0)
        session = _make_session()
        session.execute = AsyncMock(
            return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=user))
        )
        ctx = TenantContext(user=_make_token_data(), session=session)

        async def override_tenant():
            yield ctx

        async def override_db():
            yield session

        app.dependency_overrides[get_tenant_db_context] = override_tenant
        app.dependency_overrides[get_db] = override_db

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as ac:
            resp = await ac.patch(f"{self.ROUTE}/auto-create-cart")

        assert resp.status_code == 200
        assert resp.json()["data"]["auto_create_cart"] is True
        assert user.auto_create_cart == 1

    async def test_verify_email(self, client):
        resp = await client.post(f"{self.ROUTE}/verify-email", json={"token": "x"})
        assert resp.status_code == 200
        assert resp.json() == {"data": None, "message": "Email verified"}

    async def test_resend_verify(self, client):
        resp = await client.post(f"{self.ROUTE}/resend-verify", json={"email": "a@a.com"})
        assert resp.status_code == 200
        assert resp.json() == {"data": None, "message": "Verification email queued"}

    async def test_forgot_password(self, client):
        resp = await client.post(f"{self.ROUTE}/forgot-password", json={"email": "a@a.com"})
        assert resp.status_code == 200
        assert resp.json() == {"data": None, "message": "Password reset email queued"}

    async def test_reset_password(self, client):
        resp = await client.post(
            f"{self.ROUTE}/reset-password",
            json={
                "token": "x",
                "new_password": "Str0ng!New",
                "confirm_password": "Str0ng!New",
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert "data" in body
        assert "message" in body

    async def test_change_password(self, client):
        resp = await client.post(
            f"{self.ROUTE}/change-password",
            json={
                "current_password": "old",
                "new_password": "Str0ng!New",
                "confirm_password": "Str0ng!New",
            },
        )
        assert resp.status_code == 200
        assert resp.json() == {"data": None, "message": "Password changed"}

    async def test_sessions(self, client):
        resp = await client.get(f"{self.ROUTE}/sessions")
        assert resp.status_code == 200
        assert resp.json() == {"message": "ok", "data": []}

    async def test_revoke_session(self, client):
        resp = await client.delete(f"{self.ROUTE}/sessions/x")
        assert resp.status_code == 200
        assert resp.json() == {"data": None, "message": "Session revoked"}

    async def test_totp_setup(self, client):
        resp = await client.post(f"{self.ROUTE}/totp/setup")
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_totp_verify(self, client):
        resp = await client.post(f"{self.ROUTE}/totp/verify", json={"code": "123456"})
        assert resp.status_code == 200
        assert resp.json() == {"data": None, "message": "TOTP enabled"}

    async def test_totp_disable(self, client):
        resp = await client.post(
            f"{self.ROUTE}/totp/disable", json={"password": "p", "code": "123456"}
        )
        assert resp.status_code == 200
        assert resp.json() == {"data": None, "message": "TOTP disabled"}

    async def test_create_employee(self, client):
        resp = await client.post(
            f"{self.ROUTE}/employees",
            json={
                "email": "e@e.com",
                "full_name": "Emp",
                "roles": ["cashier", "manager"],
            },
        )
        assert resp.status_code == 201
        assert "data" in resp.json()

    async def test_list_employees(self, client):
        resp = await client.get(f"{self.ROUTE}/employees")
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_update_role(self, client):
        resp = await client.patch(
            f"{self.ROUTE}/employees/role",
            json={
                "user_id": "00000000-0000-0000-0000-000000000001",
                "new_role": "manager",
            },
        )
        assert resp.status_code == 200
        assert resp.json() == {"data": None, "message": "Role assigned"}

    async def test_roles(self, client):
        resp = await client.get(f"{self.ROUTE}/roles")
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_all_roles(self, client):
        resp = await client.get(f"{self.ROUTE}/roles/all")
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_permissions(self, client):
        resp = await client.get(f"{self.ROUTE}/permissions")
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_employee_roles(self, client):
        resp = await client.get(f"{self.ROUTE}/employees/x/roles")
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_assign_employee_role(self, client):
        resp = await client.post(
            f"{self.ROUTE}/employees/x/roles",
            json={
                "user_id": "00000000-0000-0000-0000-000000000001",
                "new_role": "cashier",
            },
        )
        assert resp.status_code == 201
        assert resp.json() == {"data": None, "message": "Role assigned"}

    async def test_assign_employee_role_already_held_is_a_409(self, client):
        from app.auth import routes as auth_routes

        with patch.object(
            auth_routes, "assign_role", AsyncMock(side_effect=ValueError("role_already_assigned"))
        ):
            resp = await client.post(
                f"{self.ROUTE}/employees/x/roles",
                json={
                    "user_id": "00000000-0000-0000-0000-000000000001",
                    "new_role": "cashier",
                },
            )

        assert resp.status_code == 409, resp.text
        assert "already" in resp.json()["detail"]

    async def test_remove_employee_role(self, client):
        resp = await client.delete(f"{self.ROUTE}/employees/x/roles/cashier")
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_update_employee(self, client):
        resp = await client.patch(
            f"{self.ROUTE}/employees/00000000-0000-0000-0000-000000000001",
            json={"full_name": "Updated Name", "phone": "1234567890"},
        )
        assert resp.status_code == 200
        assert resp.json()["message"] == "Employee updated"

    async def test_delete_employee(self, client):
        resp = await client.delete(
            f"{self.ROUTE}/employees/00000000-0000-0000-0000-000000000001",
        )
        assert resp.status_code == 200
        assert resp.json()["message"] == "Employee deleted"

    async def test_suspend_employee(self, client):
        resp = await client.patch(
            f"{self.ROUTE}/employees/00000000-0000-0000-0000-000000000001/status",
            json={"status": "suspended"},
        )
        assert resp.status_code == 200
        assert resp.json()["message"] == "Employee suspended"

    async def test_activate_employee(self, client):
        resp = await client.patch(
            f"{self.ROUTE}/employees/00000000-0000-0000-0000-000000000001/status",
            json={"status": "active"},
        )
        assert resp.status_code == 200
        assert resp.json()["message"] == "Employee active"

    async def test_suspend_employee_invalid_status(self, client):
        resp = await client.patch(
            f"{self.ROUTE}/employees/00000000-0000-0000-0000-000000000001/status",
            json={"status": "invalid"},
        )
        assert resp.status_code == 422

    async def test_audit(self, client):
        resp = await client.get(f"{self.ROUTE}/audit")
        assert resp.status_code == 200
        assert resp.json() == {"message": "ok", "data": []}


# ---------------------------------------------------------------------------
# Sync
# ---------------------------------------------------------------------------


class TestSync:
    async def test_sync_events(self, client):
        resp = await client.post(
            "/sync/events",
            json={
                "events": [{"event_type": "test", "payload": {"x": 1}}],
            },
        )
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_pending_events(self, client):
        resp = await client.get("/sync/pending")
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_pending_events_invalid_date(self, client):
        resp = await client.get("/sync/pending?since=invalid")
        assert resp.status_code == 400

    async def test_trigger_sync(self, client):
        resp = await client.post("/sync/trigger")
        assert resp.status_code == 200
        assert "data" in resp.json()

    async def test_business_settings(self, client):
        resp = await client.get("/business/settings")
        assert resp.status_code == 200
        assert "data" in resp.json()
        assert resp.json()["data"]["show_tips"] is False

    async def test_update_business_settings(self, app: FastAPI):
        from types import SimpleNamespace

        from app.core.dependencies import get_db, get_tenant_db_context

        # The route 404s when the tenant row is missing, so this test needs a
        # session whose tenant lookup returns one (the shared mock returns None).
        tenant = SimpleNamespace(
            id=uuid4(),
            business_name="Old Name",
            business_description=None,
            owner_phone="000",
            account_number=None,
            account_name=None,
            bank_name=None,
            settings="{}",
        )
        session = _make_session()
        session.execute = AsyncMock(
            return_value=MagicMock(
                scalar_one_or_none=MagicMock(return_value=tenant),
            )
        )
        ctx = TenantContext(user=_make_token_data(), session=session)

        async def override_tenant():
            yield ctx

        async def override_db():
            yield session

        app.dependency_overrides[get_tenant_db_context] = override_tenant
        app.dependency_overrides[get_db] = override_db

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as ac:
            resp = await ac.patch(
                "/business/settings",
                json={
                    "name": "N",
                    "business_description": "Retail chain",
                    "account_number": "0123456789",
                    "account_name": "N Ventures",
                    "bank_name": "Wema Bank",
                },
            )
        assert resp.status_code == 200
        assert "data" in resp.json()
        data = resp.json()["data"]
        assert data["business_description"] == "Retail chain"
        assert data["account_number"] == "0123456789"
        assert data["account_name"] == "N Ventures"
        assert data["bank_name"] == "Wema Bank"

    async def test_update_business_settings_show_tips(self, app: FastAPI):
        from types import SimpleNamespace

        from app.core.dependencies import get_db, get_tenant_db_context

        tenant = SimpleNamespace(
            id=uuid4(),
            business_name="Tips Co",
            business_description=None,
            owner_phone=None,
            account_number=None,
            account_name=None,
            bank_name=None,
            settings="{}",
        )
        session = _make_session()
        session.execute = AsyncMock(
            return_value=MagicMock(
                scalar_one_or_none=MagicMock(return_value=tenant),
            )
        )
        ctx = TenantContext(user=_make_token_data(), session=session)

        async def override_tenant():
            yield ctx

        async def override_db():
            yield session

        app.dependency_overrides[get_tenant_db_context] = override_tenant
        app.dependency_overrides[get_db] = override_db

        # The flag is owner-only; the route's rank lookup needs a real tenant
        # role graph, so stand in for the guard here.
        with patch("app.stores.routes_sync.require_owner", AsyncMock()):
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as ac:
                resp = await ac.patch(
                    "/business/settings", json={"show_tips": True}
                )

        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["show_tips"] is True
        assert json.loads(tenant.settings)["show_tips"] is True

    async def test_business_permissions(self, client):
        resp = await client.get("/business/permissions")
        assert resp.status_code == 200
        assert resp.json() == {"message": "ok", "data": []}

    async def test_update_business_permissions(self, client):
        resp = await client.patch("/business/permissions", json={"perm": True})
        assert resp.status_code == 200
        assert "data" in resp.json()


# --- Platform Commission Tests ---


def _make_platform_app():
    app = FastAPI()
    from app.platform import routes as platform_router

    app.include_router(platform_router.router)
    return app


def _make_platform_token_data():
    from app.core.platform_deps import PlatformUserData

    user = PlatformUserData(
        {
            "sub": str(uuid4()),
            "bid": "platform",
            "role": "admin",
            "perms": ["platform:*"],
            "jti": str(uuid4()),
            "exp": 9999999999,
            "type": "access",
        }
    )
    user.set_access(["super_admin"], [])
    return user


def _make_platform_session():
    from datetime import UTC, datetime

    session = AsyncMock()
    session.__aenter__.return_value = session
    session.__aexit__.return_value = None
    session.begin.return_value.__aenter__.return_value = session
    session.begin.return_value.__aexit__.return_value = None

    original_add = session.add

    def mock_add(obj):
        if hasattr(obj, "created_at") and obj.created_at is None:
            obj.created_at = datetime.now(UTC)
        if hasattr(obj, "updated_at") and obj.updated_at is None:
            obj.updated_at = datetime.now(UTC)
        if hasattr(obj, "id") and obj.id is None:
            from uuid import uuid4

            obj.id = uuid4()

    session.add = mock_add
    session.flush = AsyncMock()
    session.delete = AsyncMock()
    session.execute = AsyncMock(
        return_value=MagicMock(
            scalar_one_or_none=MagicMock(return_value=None),
            scalar=MagicMock(return_value=42),
            scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[]))),
            all=MagicMock(return_value=[]),
        )
    )
    return session


@pytest.fixture
def platform_app():
    from app.core.platform_deps import get_platform_context

    application = _make_platform_app()
    token_data = _make_platform_token_data()
    session = _make_platform_session()
    ctx = PlatformContext(user=token_data, session=session)

    async def override_platform():
        yield ctx

    async def override_session():
        yield session

    application.dependency_overrides[get_platform_context] = override_platform

    return application


@pytest.fixture
async def platform_client(platform_app: FastAPI) -> AsyncGenerator[AsyncClient, None]:
    from app.platform.audit import log_platform_audit

    with patch("app.platform.audit.log_platform_audit", new_callable=AsyncMock):
        async with AsyncClient(
            transport=ASGITransport(app=platform_app), base_url="http://test"
        ) as ac:
            yield ac


class TestPlatformCommissions:
    ROUTE = "/platform/commissions"

    async def test_create_commission(self, platform_client):
        resp = await platform_client.post(
            self.ROUTE,
            json={
                "label": "transaction_greater_than_5000",
                "fee_type": "percentage",
                "amount": 1.8,
                "min_threshold": 5000.01,
            },
        )
        assert resp.status_code == 201
        data = resp.json()
        assert "data" in data
        assert data["data"]["label"] == "transaction_greater_than_5000"
        assert data["data"]["fee_type"] == "percentage"
        assert data["data"]["amount"] == 1.8
        assert data["data"]["min_threshold"] == 5000.01
        assert "id" in data["data"]
        assert "created_at" in data["data"]

    async def test_create_commission_flat(self, platform_client):
        resp = await platform_client.post(
            self.ROUTE,
            json={
                "label": "transaction_less_or_equal_5000",
                "fee_type": "flat",
                "amount": 100,
                "min_threshold": 0,
            },
        )
        assert resp.status_code == 201
        data = resp.json()
        assert data["data"]["fee_type"] == "flat"
        assert data["data"]["amount"] == 100
        assert data["data"]["min_threshold"] == 0

    async def test_create_commission_invalid_fee_type(self, platform_client):
        resp = await platform_client.post(
            self.ROUTE,
            json={"label": "test", "fee_type": "invalid", "amount": 100},
        )
        assert resp.status_code == 400

    async def test_list_commissions(self, platform_client):
        resp = await platform_client.get(self.ROUTE)
        assert resp.status_code == 200
        data = resp.json()
        assert "data" in data
        assert isinstance(data["data"], list)
        assert "total" in data

    async def test_get_commission_not_found(self, platform_client):
        resp = await platform_client.get(f"{self.ROUTE}/00000000-0000-0000-0000-000000000000")
        assert resp.status_code == 404

    async def test_update_commission_not_found(self, platform_client):
        resp = await platform_client.patch(
            f"{self.ROUTE}/00000000-0000-0000-0000-000000000000",
            json={"amount": 2000},
        )
        assert resp.status_code == 404

    async def test_delete_commission_not_found(self, platform_client):
        resp = await platform_client.delete(f"{self.ROUTE}/00000000-0000-0000-0000-000000000000")
        assert resp.status_code == 404

    async def test_update_commission_invalid_fee_type(self, platform_client):
        resp = await platform_client.patch(
            f"{self.ROUTE}/00000000-0000-0000-0000-000000000000",
            json={"fee_type": "bad_type"},
        )
        assert resp.status_code in (400, 404)


class TestMovingSubledgerRecordsBetweenStores:
    """A receivable or payable raised against the wrong store has to be
    fixable, otherwise it sits in a store the user never meant and per-store
    figures stay wrong. Re-attributing one rewrites the store's cash and
    receivable history, so it needs a supervisor PIN unless the caller is an
    owner, and every correction is audited."""

    class _FakeRedis:
        """Just enough Redis for the PIN attempt counter."""

        def __init__(self):
            self.counters: dict[str, int] = {}
            self.locked = False

        async def get(self, key):
            if self.locked and key.startswith("sf:pin_attempts:"):
                return "5"
            return str(self.counters[key]) if key in self.counters else None

        async def delete(self, key):
            self.counters.pop(key, None)

        def pipeline(self):
            return self

        async def incr(self, key):
            self.counters[key] = self.counters.get(key, 0) + 1

        async def expire(self, key, ttl):
            return None

        async def execute(self):
            return None

    def _session_with(self, row, *, approver=None):
        """A session that answers by statement, not by call order.

        The gate queries the PIN table and the permission table before the
        route reads the document, so ordering the results positionally would
        make these tests brittle. Dispatching on the SQL keeps each assertion
        about the thing it is actually testing.
        """
        session = AsyncMock()
        approver_id = approver or uuid4()

        async def execute(stmt, *args, **kwargs):
            # Plain str() keeps the bind placeholders, which is all the
            # dispatch needs; literal_binds would try to render them.
            text = str(stmt)
            if "supervisor_pins" in text:
                found = MagicMock()
                found.scalars.return_value.all.return_value = [
                    MagicMock(user_id=approver_id, pin_hash="hashed")
                ]
                return found
            if "permissions" in text:
                return MagicMock(
                    scalar_one_or_none=MagicMock(
                        return_value=uuid4() if approver else None
                    )
                )
            if "accounts_receivable" in text or "accounts_payable" in text:
                return MagicMock(scalar_one_or_none=MagicMock(return_value=row))
            return MagicMock()

        session.execute = AsyncMock(side_effect=execute)
        session.add = MagicMock()
        session.flush = AsyncMock()
        return session

    def _receivable(self, store_id):
        from app.accounting.models import AccountReceivable

        return AccountReceivable(
            id=uuid4(),
            tenant_id=uuid4(),
            customer_id=uuid4(),
            customer_name="Acme",
            invoice_number="INV-1",
            amount=100,
            amount_paid=0,
            balance=100,
            due_date=datetime(2026, 12, 1, tzinfo=timezone.utc),
            status="pending",
            store_id=store_id,
        )

    def _payable(self):
        from app.accounting.models import AccountPayable

        return AccountPayable(
            id=uuid4(),
            tenant_id=uuid4(),
            bill_number="BILL-1",
            vendor_name="Vendor",
            description=None,
            amount=100,
            amount_paid=0,
            balance=100,
            due_date=datetime(2026, 12, 1, tzinfo=timezone.utc),
            status="pending",
            store_id=None,
        )

    async def _call(
        self,
        client,
        session,
        path,
        store_id,
        *,
        rank=80,
        supervisor_pin=None,
        pin_matches=True,
        lock=False,
    ):
        """Call a move endpoint with the request session swapped out.

        ``rank`` stands in for the caller's highest role rank: 80 (owner) skips
        the supervisor gate, anything lower requires a PIN.
        """
        from unittest.mock import patch

        from app.core.dependencies import get_tenant_db_context

        user = TokenData(
            {
                "sub": str(uuid4()),
                "bid": str(uuid4()),
                "role": "owner" if rank >= 80 else "manager",
                "perms": ALL_PERMISSIONS,
                "jti": str(uuid4()),
                "exp": 9999999999,
            }
        )
        ctx = TenantContext(user=user, session=session)

        async def override():
            yield ctx

        app = client._transport.app
        app.dependency_overrides[get_tenant_db_context] = override
        body = {} if store_id is None else {"store_id": str(store_id)}
        if supervisor_pin is not None:
            body["supervisor_pin"] = supervisor_pin

        self.redis = self._FakeRedis()
        self.redis.locked = lock
        try:
            with (
                patch(
                    "app.core.dependencies.get_cached_role_rank",
                    AsyncMock(return_value=rank),
                ),
                patch(
                    "app.core.redis_client.get_cache_redis",
                    AsyncMock(return_value=self.redis),
                ),
                patch("app.core.approval.verify_pin", return_value=pin_matches),
            ):
                return await client.patch(path, json=body)
        finally:
            app.dependency_overrides.pop(get_tenant_db_context, None)

    def _executed(self, session, needle):
        """Every statement the route ran whose SQL mentions ``needle``."""
        return [
            str(call.args[0].compile(compile_kwargs={"literal_binds": True}))
            for call in session.execute.await_args_list
            if needle in str(call.args[0].compile(compile_kwargs={"literal_binds": True}))
        ]

    async def test_move_receivable_moves_the_journal_too(self, client):
        store_id = uuid4()
        receivable = self._receivable(uuid4())
        session = self._session_with(receivable)

        resp = await self._call(
            client, session, f"/accounting/receivable/{receivable.id}/store", store_id
        )

        assert resp.status_code == 200, resp.text
        assert str(receivable.store_id) == str(store_id)

        retag = self._executed(session, "journals")
        assert retag, "the journal retag never ran"
        # Postgres renders UUIDs without dashes, so compare on the bare hex.
        assert store_id.hex in retag[0].replace("-", "")
        assert "'ar_payment'" in retag[0]

    async def test_move_receivable_rejects_unknown_id(self, client):
        session = self._session_with(None)
        resp = await self._call(
            client, session, f"/accounting/receivable/{uuid4()}/store", uuid4()
        )
        assert resp.status_code == 404

    async def test_move_receivable_rejects_bad_store_id(self, client):
        resp = await client.patch(
            f"/accounting/receivable/{uuid4()}/store", json={"store_id": "nope"}
        )
        assert resp.status_code == 400

    async def test_move_payable_moves_the_journal_too(self, client):
        store_id = uuid4()
        payable = self._payable()
        session = self._session_with(payable)

        resp = await self._call(
            client, session, f"/accounting/payable/{payable.id}/store", store_id
        )

        assert resp.status_code == 200, resp.text
        assert str(payable.store_id) == str(store_id)
        retag = self._executed(session, "journals")
        assert retag, "the journal retag never ran"
        assert store_id.hex in retag[0].replace("-", "")
        assert "'ap_payment'" in retag[0]

    async def test_move_accepts_no_store_to_untag(self, client):
        """Omitting store_id clears it, which is how a record goes back to
        showing under all stores."""
        receivable = self._receivable(uuid4())
        session = self._session_with(receivable)

        resp = await self._call(
            client, session, f"/accounting/receivable/{receivable.id}/store", None
        )

        assert resp.status_code == 200
        assert receivable.store_id is None

    async def test_owner_correction_is_audited_without_a_pin(self, client):
        receivable = self._receivable(uuid4())
        session = self._session_with(receivable)
        new_store = uuid4()

        resp = await self._call(
            client, session, f"/accounting/receivable/{receivable.id}/store", new_store
        )

        assert resp.status_code == 200, resp.text
        audit = session.add.call_args.args[0]
        assert audit.action == "receivable_store_corrected"
        details = json.loads(audit.details)
        assert details["to_store_id"] == str(new_store)
        assert details["reference"] == "INV-1"
        assert details["supervisor_id"] is None

    async def test_non_owner_needs_a_supervisor_pin(self, client):
        """The route already demands accounting:write, so rank is the only
        thing separating a routine correction from an approved one."""
        receivable = self._receivable(uuid4())
        original_store = receivable.store_id
        session = self._session_with(receivable)

        resp = await self._call(
            client,
            session,
            f"/accounting/receivable/{receivable.id}/store",
            uuid4(),
            rank=60,
        )

        assert resp.status_code == 403
        assert resp.json()["detail"] == "supervisor_pin_required"
        assert receivable.store_id == original_store
        session.add.assert_not_called()

    async def test_wrong_pin_is_rejected_and_counted(self, client):
        receivable = self._receivable(uuid4())
        session = self._session_with(receivable, approver=uuid4())

        resp = await self._call(
            client,
            session,
            f"/accounting/receivable/{receivable.id}/store",
            uuid4(),
            rank=60,
            supervisor_pin="0000",
            pin_matches=False,
        )

        assert resp.status_code == 403
        assert resp.json()["detail"] == "invalid_supervisor_pin"
        session.add.assert_not_called()
        # Brute force guard: the failure is counted, not just refused.
        assert self.redis.counters

    async def test_locked_out_after_five_bad_attempts(self, client):
        """A 4-6 digit PIN is brute-forceable without a counter."""
        session = self._session_with(self._receivable(uuid4()), approver=uuid4())

        resp = await self._call(
            client,
            session,
            f"/accounting/receivable/{uuid4()}/store",
            uuid4(),
            rank=60,
            supervisor_pin="0000",
            pin_matches=True,
            lock=True,
        )

        assert resp.status_code == 429
        session.add.assert_not_called()

    async def test_supervisor_pin_approves_and_is_recorded(self, client):
        original_store = uuid4()
        receivable = self._receivable(original_store)
        supervisor = uuid4()
        session = self._session_with(receivable, approver=supervisor)
        new_store = uuid4()

        resp = await self._call(
            client,
            session,
            f"/accounting/receivable/{receivable.id}/store",
            new_store,
            rank=60,
            supervisor_pin="1234",
        )

        assert resp.status_code == 200, resp.text
        assert str(receivable.store_id) == str(new_store)
        audit = session.add.call_args.args[0]
        details = json.loads(audit.details)
        assert details["supervisor_id"] == str(supervisor)
        assert details["from_store_id"] == str(original_store)
        assert details["to_store_id"] == str(new_store)

    async def test_payable_correction_also_audits(self, client):
        payable = self._payable()
        session = self._session_with(payable)

        resp = await self._call(
            client, session, f"/accounting/payable/{payable.id}/store", uuid4()
        )

        assert resp.status_code == 200, resp.text
        audit = session.add.call_args.args[0]
        assert audit.action == "payable_store_corrected"
        assert json.loads(audit.details)["reference"] == "BILL-1"


class TestPaymentResponseSerialisation:
    """A DATE column comes back as datetime.date; handing that to a str field
    used to fail response validation with a 500."""

    def test_stringify_converts_dates_and_decimals(self):
        from datetime import date

        from decimal import Decimal as D

        from app.accounting.rpc import _stringify

        row = _stringify(
            {
                "payment_date": date(2026, 10, 4),
                "created_at": datetime(2026, 10, 4, 12, 0, tzinfo=timezone.utc),
                "amount": D("400.00"),
                "notes": None,
            }
        )
        assert row["payment_date"] == "2026-10-04"
        assert row["created_at"].startswith("2026-10-04T12:00:00")
        assert row["amount"] == 400.0 and isinstance(row["amount"], float)
        assert row["notes"] is None

    async def test_payments_endpoint_returns_a_string_date(self, client):
        from app.accounting import routes as accounting

        with patch.object(
            accounting.rpc,
            "list_ap_payments",
            new=AsyncMock(
                return_value=[
                    {
                        "id": "pay-1",
                        "amount": 1000,
                        "payment_date": "2026-10-01",
                        "notes": None,
                        "recorded_by": None,
                        "created_at": "2026-10-01T09:00:00+00:00",
                    }
                ]
            ),
        ):
            resp = await client.get("/accounting/payable/ap-1/payments")

        assert resp.status_code == 200
        assert isinstance(resp.json()["data"][0]["payment_date"], str)
