from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest


@pytest.mark.asyncio
async def test_seed_classifies_all_default_accounts_for_cash_flow():
    from app.accounting.seed import seed_chart_of_accounts

    created_accounts = []
    existing_accounts = Mock()
    existing_accounts.scalars.return_value = iter(())
    session = Mock()
    session.execute = AsyncMock(return_value=existing_accounts)
    session.add.side_effect = created_accounts.append
    session.flush = AsyncMock()

    await seed_chart_of_accounts(uuid4(), session)

    unclassified_accounts = [
        account.code for account in created_accounts if account.cash_flow_class is None
    ]
    assert unclassified_accounts == []