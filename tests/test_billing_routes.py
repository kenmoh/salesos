from datetime import datetime, UTC
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException

import app.billing.routes as billing_routes
from app.billing.routes import platform_update_plan
from app.billing.schemas import PlanOut, PlanUpdate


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
