from datetime import datetime, UTC
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException

import app.billing.routes as billing_routes
from app.billing.routes import platform_update_plan
from app.billing.schemas import PlanChangeRequest, PlanOut, PlanUpdate, UpgradeRequest


class _Result:
    def __init__(self, value):
        self.value = value

    def scalar_one_or_none(self):
        return self.value


class _Session:
    def __init__(self, plan):
        self.plan = plan
        self.statement = None

    async def execute(self, statement):
        self.statement = statement
        return _Result(self.plan)

    async def flush(self):
        pass


def test_tenant_wallet_debt_settlement_route_is_registered():
    route = next(
        route
        for route in billing_routes.tenant_billing_router.routes
        if route.endpoint is billing_routes.tenant_settle_debt_from_wallet
    )

    assert route.path == "/billing/wallet/settle-debt"
    assert route.methods == {"POST"}


@pytest.mark.asyncio
async def test_platform_update_plan_eager_loads_response_relationships():
    plan_id = uuid4()
    now = datetime.now(UTC)
    plan = SimpleNamespace(
        id=plan_id,
        name="Updated plan",
        slug="updated-plan",
        description=None,
        monthly_price=Decimal("100.00"),
        currency="NGN",
        is_active=True,
        sort_order=0,
        annual_discount_pct=Decimal("17.00"),
        created_at=now,
        updated_at=now,
        fee_tiers=[],
        plan_features=[],
    )
    session = _Session(plan)

    updated = await platform_update_plan(
        plan_id,
        PlanUpdate(name="Updated plan"),
        SimpleNamespace(session=session),
    )

    loaded_relationships = {option.path[1].key for option in session.statement._with_options}
    assert loaded_relationships == {"fee_tiers", "plan_features"}
    assert PlanOut.model_validate(updated).fee_tiers == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("value", "expected"),
    [("true", True), ("false", False), (None, False), ("invalid", False)],
)
async def test_free_only_mode_defaults_disabled_for_missing_or_invalid_values(value, expected):
    setting = SimpleNamespace(value=value) if value is not None else None
    session = SimpleNamespace(scalar=AsyncMock(return_value=setting))

    assert await billing_routes._is_free_only_mode(session) is expected


@pytest.mark.asyncio
async def test_public_pricing_settings_returns_discount_and_free_only_mode():
    session = SimpleNamespace(
        scalar=AsyncMock(
            side_effect=[
                SimpleNamespace(value="12.5"),
                SimpleNamespace(value="true"),
            ]
        )
    )

    settings = await billing_routes.public_pricing_settings(session)

    assert settings == {"annual_discount_pct": 12.5, "free_only_mode": True}


def _stub_plan_upgrade_services(monkeypatch, slug):
    from app.billing import upgrade

    plan = SimpleNamespace(
        id=uuid4(),
        slug=slug,
        name=slug.title(),
        monthly_price=Decimal("0.00") if slug == "free" else Decimal("1000.00"),
    )
    monkeypatch.setattr(upgrade, "resolve_plan", AsyncMock(return_value=plan))
    monkeypatch.setattr(
        upgrade,
        "build_quote",
        AsyncMock(return_value={"amount_due": 0}),
    )
    monkeypatch.setattr(upgrade, "apply_plan_upgrade", AsyncMock())
    monkeypatch.setattr(
        billing_routes.sub_service,
        "change_plan",
        AsyncMock(return_value=SimpleNamespace()),
    )
    monkeypatch.setattr(
        billing_routes.sub_service,
        "ensure_subscription",
        AsyncMock(return_value=SimpleNamespace(plan_id=uuid4())),
    )
    return plan


def _billing_context(setting_value):
    setting = (
        SimpleNamespace(value=setting_value) if setting_value is not None else None
    )
    session = SimpleNamespace(
        scalar=AsyncMock(return_value=setting),
        get=AsyncMock(return_value=SimpleNamespace(monthly_price=Decimal("0.00"))),
        commit=AsyncMock(),
    )
    ctx = SimpleNamespace(
        session=session,
        user=SimpleNamespace(business_id=str(uuid4()), user_id=str(uuid4())),
    )
    return ctx


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("endpoint", "payload"),
    [
        (billing_routes.tenant_change_plan, PlanChangeRequest(plan_slug="pro")),
        (billing_routes.tenant_upgrade_quote, UpgradeRequest(plan="pro")),
        (billing_routes.tenant_upgrade_pay, UpgradeRequest(plan="pro")),
    ],
)
async def test_free_only_mode_rejects_paid_plan_requests(endpoint, payload, monkeypatch):
    _stub_plan_upgrade_services(monkeypatch, "pro")
    ctx = _billing_context("true")

    with pytest.raises(HTTPException) as exc_info:
        await endpoint(payload, ctx)

    assert exc_info.value.status_code == 403
    assert exc_info.value.detail == "paid_plans_disabled"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("endpoint", "payload"),
    [
        (billing_routes.tenant_change_plan, PlanChangeRequest(plan_slug="free")),
        (billing_routes.tenant_upgrade_quote, UpgradeRequest(plan="free")),
        (billing_routes.tenant_upgrade_pay, UpgradeRequest(plan="free")),
    ],
)
async def test_free_only_mode_allows_free_plan_requests(endpoint, payload, monkeypatch):
    _stub_plan_upgrade_services(monkeypatch, "free")
    ctx = _billing_context("true")

    await endpoint(payload, ctx)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("endpoint", "payload"),
    [
        (billing_routes.tenant_change_plan, PlanChangeRequest(plan_slug="pro")),
        (billing_routes.tenant_upgrade_quote, UpgradeRequest(plan="pro")),
        (billing_routes.tenant_upgrade_pay, UpgradeRequest(plan="pro")),
    ],
)
@pytest.mark.parametrize("setting_value", ["false", None])
async def test_disabled_or_missing_free_only_mode_allows_paid_requests(
    endpoint, payload, setting_value, monkeypatch
):
    _stub_plan_upgrade_services(monkeypatch, "pro")
    ctx = _billing_context(setting_value)

    await endpoint(payload, ctx)


@pytest.mark.asyncio
async def test_tenant_list_pending_payments_returns_billing_intents_for_tenant(monkeypatch):
    tenant_id = uuid4()
    created_at = datetime.now(UTC)
    wallet_intent = SimpleNamespace(
        id=uuid4(),
        tenant_id=tenant_id,
        amount=Decimal("2000.00"),
        currency="NGN",
        status="pending",
        gateway_reference="SF-WALLET-FUND-123",
        authorization_url="https://checkout.paystack.com/wallet",
        intent_metadata='{"type":"wallet_funding","provider":"paystack"}',
        created_at=created_at,
    )
    pos_intent = SimpleNamespace(
        id=uuid4(),
        tenant_id=tenant_id,
        amount=Decimal("100.00"),
        currency="NGN",
        status="pending",
        gateway_reference="SF-POS-123",
        authorization_url="https://checkout.paystack.com/pos",
        intent_metadata='{"type":"sale_payment","provider":"paystack"}',
        created_at=created_at,
    )
    query_result = MagicMock()
    query_result.scalars.return_value.all.return_value = [wallet_intent, pos_intent]
    session = MagicMock()
    session.execute = AsyncMock(return_value=query_result)
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    database = MagicMock()
    database.session.return_value = session

    monkeypatch.setattr("app.common.bridge._get_sdb", lambda _: database)

    result = await billing_routes.tenant_list_pending_payments(
        SimpleNamespace(user=SimpleNamespace(business_id=str(tenant_id)))
    )

    assert result == [
        {
            "id": wallet_intent.id,
            "type": "wallet_funding",
            "provider": "paystack",
            "amount": 2000.0,
            "currency": "NGN",
            "status": "pending",
            "reference": "SF-WALLET-FUND-123",
            "checkout_url": "https://checkout.paystack.com/wallet",
            "created_at": created_at,
        }
    ]
    query = session.execute.await_args.args[0]
    assert str(tenant_id) in {str(value) for value in query.compile().params.values()}


@pytest.mark.asyncio
async def test_tenant_settle_debt_from_wallet_applies_available_balance_once():
    tenant_id = uuid4()
    subscription = SimpleNamespace(
        tenant_id=tenant_id,
        accrued_debt=Decimal("150.00"),
    )
    wallet = SimpleNamespace(
        id=uuid4(),
        tenant_id=tenant_id,
        balance=Decimal("80.00"),
        currency="NGN",
    )
    session = MagicMock()
    session.execute = AsyncMock(
        side_effect=[
            _Result(subscription),
            _Result(wallet),
            _Result(subscription),
            _Result(wallet),
        ]
    )
    session.add = MagicMock()
    session.flush = AsyncMock()
    ctx = SimpleNamespace(
        user=SimpleNamespace(business_id=str(tenant_id), user_id=str(uuid4())),
        session=session,
    )

    result = await billing_routes.tenant_settle_debt_from_wallet(ctx)

    assert result == {
        "amount_paid": Decimal("80.00"),
        "remaining_debt": Decimal("70.00"),
        "wallet_balance": Decimal("0.00"),
        "currency": "NGN",
    }
    assert subscription.accrued_debt == Decimal("70.00")
    assert wallet.balance == Decimal("0.00")
    assert session.add.call_count == 2
    for call in session.execute.await_args_list[:2]:
        statement = call.args[0]
        assert statement._for_update_arg is not None
        assert str(tenant_id) in {
            str(value) for value in statement.compile().params.values()
        }

    with pytest.raises(HTTPException) as exc_info:
        await billing_routes.tenant_settle_debt_from_wallet(ctx)

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "insufficient_wallet_balance"
    assert session.add.call_count == 2


@pytest.mark.asyncio
async def test_tenant_settle_debt_from_wallet_rejects_empty_wallet():
    tenant_id = uuid4()
    subscription = SimpleNamespace(
        tenant_id=tenant_id,
        accrued_debt=Decimal("150.00"),
    )
    wallet = SimpleNamespace(
        id=uuid4(),
        tenant_id=tenant_id,
        balance=Decimal("0.00"),
        currency="NGN",
    )
    session = MagicMock()
    session.execute = AsyncMock(
        side_effect=[_Result(subscription), _Result(wallet)]
    )
    ctx = SimpleNamespace(
        user=SimpleNamespace(business_id=str(tenant_id)),
        session=session,
    )

    with pytest.raises(HTTPException) as exc_info:
        await billing_routes.tenant_settle_debt_from_wallet(ctx)

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "insufficient_wallet_balance"
    assert subscription.accrued_debt == Decimal("150.00")
    assert wallet.balance == Decimal("0.00")


@pytest.mark.asyncio
async def test_tenant_settle_debt_from_wallet_rejects_when_no_debt_is_due():
    tenant_id = uuid4()
    subscription = SimpleNamespace(
        tenant_id=tenant_id,
        accrued_debt=Decimal("0.00"),
    )
    session = MagicMock()
    session.execute = AsyncMock(return_value=_Result(subscription))
    session.add = MagicMock()
    ctx = SimpleNamespace(
        user=SimpleNamespace(business_id=str(tenant_id)),
        session=session,
    )

    with pytest.raises(HTTPException) as exc_info:
        await billing_routes.tenant_settle_debt_from_wallet(ctx)

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "nothing_pending"
    session.execute.assert_awaited_once()
    session.add.assert_not_called()
