import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from sqlalchemy.dialects import postgresql

from app.platform.analytics_extra import device_distribution


def test_device_distribution_groups_coalesced_values_by_label():
    result = SimpleNamespace(all=lambda: [])
    session = SimpleNamespace(execute=AsyncMock(side_effect=[result] * 4))

    asyncio.run(device_distribution(SimpleNamespace(session=session)))

    statements = [call.args[0] for call in session.execute.call_args_list]
    device_sql = str(statements[0].compile(dialect=postgresql.dialect()))
    provider_sql = str(statements[3].compile(dialect=postgresql.dialect()))

    assert "GROUP BY device_type" in device_sql
    assert "GROUP BY provider" in provider_sql