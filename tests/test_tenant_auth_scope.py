import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials

from app.core.dependencies import TokenData, get_tenant_context, get_tenant_db_context


@pytest.mark.parametrize("dependency", [get_tenant_context, get_tenant_db_context])
def test_tenant_dependencies_reject_platform_business_id(dependency):
    user = TokenData(
        {
            "sub": "77be9499-79cc-4fb7-b450-d3f989312774",
            "bid": "platform",
            "role": "admin",
            "perms": ["platform:*"],
            "jti": "token-id",
            "exp": 2_000_000_000,
        }
    )
    request = Request({"type": "http", "method": "GET", "path": "/", "headers": []})
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="platform-token")

    async def invoke_dependency():
        with patch(
            "app.core.dependencies._authenticate",
            new=AsyncMock(return_value=user),
        ):
            generator = dependency(request, credentials)
            try:
                with pytest.raises(HTTPException) as exc_info:
                    await generator.__anext__()
            finally:
                await generator.aclose()

        assert exc_info.value.status_code == 403
        assert exc_info.value.detail == "Tenant-scoped authentication required"

    asyncio.run(invoke_dependency())