import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from sqlalchemy.dialects import postgresql

from app.billing.routes import platform_list_subscriptions


def test_platform_subscriptions_include_tenant_business_name():
    tenant_id = uuid4()
    now = datetime.now(UTC)
    subscription = SimpleNamespace(
        id=uuid4(),
        tenant_id=tenant_id,
        plan_id=uuid4(),
        pending_plan_id=None,
        status="active",
        billing_interval="monthly",
        current_period_start=now,
        current_period_end=now,
        next_billing_date=now,
        auto_debit_enabled=True,
        accrued_debt=Decimal("0"),
        debt_cap=Decimal("2000"),
        created_at=now,
        updated_at=now,
    )
    result = SimpleNamespace(all=lambda: [(subscription, "Example Tenant")])
    session = SimpleNamespace(execute=AsyncMock(return_value=result))

    subscriptions = asyncio.run(
        platform_list_subscriptions(SimpleNamespace(session=session))
    )

    statement = session.execute.call_args.args[0]
    sql = str(statement.compile(dialect=postgresql.dialect()))
    assert "LEFT OUTER JOIN tenants" in sql
    assert subscriptions[0]["tenant_id"] == tenant_id
    assert subscriptions[0]["business_name"] == "Example Tenant"