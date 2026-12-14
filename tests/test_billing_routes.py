from datetime import datetime, UTC
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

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
