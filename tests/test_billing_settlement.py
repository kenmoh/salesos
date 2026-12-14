import json
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from app.common import bridge


@pytest.mark.asyncio
async def test_billing_settlement_preserves_debt_accrued_after_link_creation():
    tenant_id = uuid4()
    intent = SimpleNamespace(
        id=uuid4(),
        tenant_id=tenant_id,
        amount=100.0,
        status="pending",
        intent_metadata=json.dumps(
            {"type": "billing_settlement", "tenant_id": str(tenant_id)}
        ),
    )
    subscription = SimpleNamespace(
        tenant_id=tenant_id,
        accrued_debt=Decimal("125.00"),
    )

    result = MagicMock()
    result.scalar_one_or_none.return_value = subscription
    session = MagicMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    session.execute = AsyncMock(return_value=result)
    session.commit = AsyncMock()
    database = MagicMock()
    database.session.return_value = session

    with (
        patch("app.common.bridge._get_sdb", return_value=database),
        patch(
            "app.payments.repository.get_intent_by_id",
            new=AsyncMock(return_value=intent),
        ),
        patch("app.payments.repository.update_intent_status", new=AsyncMock()),
    ):
        await bridge.confirm_billing_settlement(
            business_id=str(tenant_id),
            intent_id=str(intent.id),
            gateway_data={"status": "successful"},
        )

    assert subscription.accrued_debt == Decimal("25.00")


@pytest.mark.asyncio
async def test_subaccount_payment_config_has_no_legacy_platform_charge():
    tenant_id = uuid4()
    subaccount = SimpleNamespace(subaccount_code="FLW_SUBACCOUNT")

    with patch(
        "app.payments.repository.get_subaccount_by_tenant",
        new=AsyncMock(return_value=subaccount),
    ):
        subaccounts = await bridge._build_subaccounts_for_payment(
            MagicMock(), tenant_id
        )

    assert subaccounts == [
        {
            "id": "FLW_SUBACCOUNT",
            "transaction_charge_type": "flat",
            "transaction_charge": 0,
        }
    ]


def test_legacy_platform_fee_settlement_routes_are_not_registered():
    from app.payments.routes import router

    assert not any("/settlement" in route.path for route in router.routes)


@pytest.mark.asyncio
async def test_settlement_intents_are_not_listed_as_pos_pending_payments():
    from app.payments.repository import get_pending_intents_by_tenant

    query_result = MagicMock()
    query_result.scalars.return_value.all.return_value = []
    session = MagicMock()
    session.execute = AsyncMock(return_value=query_result)

    await get_pending_intents_by_tenant(session, uuid4())

    query = session.execute.await_args.args[0]
    string_parameters = {
        value for value in query.compile().params.values() if isinstance(value, str)
    }
    assert {
        "SF-SETTLE-%",
        "SF-BILL-SETTLE-%",
        "SF-PLAN-UPGRADE-%",
        "SF-WALLET-FUND-%",
    }.issubset(string_parameters)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("intent_type", "confirm_name"),
    [
        ("plan_upgrade", "confirm_plan_upgrade"),
        ("billing_settlement", "confirm_billing_settlement"),
        ("wallet_funding", "confirm_wallet_funding"),
    ],
)
async def test_completed_billing_intent_is_not_settled_again(intent_type, confirm_name):
    tenant_id = uuid4()
    intent = SimpleNamespace(
        id=uuid4(),
        tenant_id=tenant_id,
        amount=Decimal("100.00"),
        status="completed",
        gateway_reference="SF-BILL-123",
        intent_metadata=json.dumps(
            {"type": intent_type, "tenant_id": str(tenant_id)}
        ),
    )
    session = MagicMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    database = MagicMock()
    database.session.return_value = session
    confirm = getattr(bridge, confirm_name)

    with (
        patch("app.common.bridge._get_sdb", return_value=database),
        patch(
            "app.payments.repository.get_intent_by_id",
            new=AsyncMock(return_value=intent),
        ) as get_intent,
        patch(
            "app.payments.repository.update_intent_status", new=AsyncMock()
        ) as update_status,
        patch("app.billing.invoices.credit_wallet", new=AsyncMock()) as credit_wallet,
        patch("app.billing.upgrade.apply_plan_upgrade", new=AsyncMock()) as apply_upgrade,
    ):
        result = await confirm(
            business_id=str(tenant_id),
            intent_id=str(intent.id),
            gateway_data={"status": "success"},
        )

    assert result == {"duplicate": True}
    get_intent.assert_awaited_once_with(
        session, intent.id, for_update=True
    )
    update_status.assert_not_awaited()
    credit_wallet.assert_not_awaited()
    apply_upgrade.assert_not_awaited()