from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.core.dependencies import TokenData, TenantContext, get_tenant_context
from app.stores.routes import router, stores


def _context(permissions: list[str], tenant_id: str | None = None) -> TenantContext:
    user = TokenData(
        {
            "sub": str(uuid4()),
            "bid": tenant_id or str(uuid4()),
            "role": "owner",
            "perms": permissions,
            "jti": str(uuid4()),
            "exp": 9999999999,
        }
    )
    return TenantContext(user)


async def _read_scope(**kwargs):
    return await kwargs["fetch"]()


@pytest.mark.asyncio
async def test_store_reader_only_lists_the_assigned_store():
    store_id = str(uuid4())
    tenant_id = str(uuid4())
    ctx = _context(["stores:read"], tenant_id)
    store_list = [{"id": store_id, "name": "Assigned"}]

    with (
        patch(
            "app.common.bridge.get_user_store_id",
            AsyncMock(return_value=store_id),
        ) as get_user_store_id,
        patch(
            "app.common.bridge.list_stores",
            AsyncMock(return_value=store_list),
        ) as list_stores,
        patch(
            "app.common.scope_cache.scope_read",
            AsyncMock(side_effect=_read_scope),
        ),
    ):
        response = await stores(ctx)

    assert response["data"] == store_list
    get_user_store_id.assert_awaited_once_with(
        tenant_id=tenant_id,
        user_id=ctx.user.user_id,
    )
    list_stores.assert_awaited_once_with(tenant_id=tenant_id, store_id=store_id)


@pytest.mark.asyncio
async def test_store_reader_without_assignment_sees_no_stores():
    ctx = _context(["stores:read"])

    with (
        patch(
            "app.common.bridge.get_user_store_id",
            AsyncMock(return_value=None),
        ),
        patch("app.common.bridge.list_stores", AsyncMock()) as list_stores,
    ):
        response = await stores(ctx)

    assert response["data"] == []
    list_stores.assert_not_awaited()


@pytest.mark.asyncio
async def test_read_all_permission_lists_all_tenant_stores():
    ctx = _context(["stores:read", "stores:read_all"])
    store_list = [{"id": str(uuid4()), "name": "Store"}]

    with (
        patch(
            "app.common.bridge.get_user_store_id",
            AsyncMock(),
        ) as get_user_store_id,
        patch(
            "app.common.bridge.list_stores",
            AsyncMock(return_value=store_list),
        ) as list_stores,
        patch(
            "app.common.scope_cache.scope_read",
            AsyncMock(side_effect=_read_scope),
        ),
    ):
        response = await stores(ctx)

    assert response["data"] == store_list
    get_user_store_id.assert_not_awaited()
    list_stores.assert_awaited_once_with(
        tenant_id=ctx.user.business_id,
        store_id=None,
    )


@pytest.mark.asyncio
async def test_transfer_requester_can_list_all_stores_without_store_read_permission():
    ctx = _context(["inventory:transfer_request"])
    store_list = [{"id": str(uuid4()), "name": "Supplying store"}]
    app = FastAPI()
    app.include_router(router)

    async def override_tenant():
        yield ctx

    app.dependency_overrides[get_tenant_context] = override_tenant

    with (
        patch(
            "app.common.bridge.get_user_store_id",
            AsyncMock(),
        ) as get_user_store_id,
        patch(
            "app.common.bridge.list_stores",
            AsyncMock(return_value=store_list),
        ) as list_stores,
        patch(
            "app.common.scope_cache.scope_read",
            AsyncMock(side_effect=_read_scope),
        ),
    ):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            response = await client.get("/stores")

    assert response.status_code == 200
    data = response.json()["data"]
    assert len(data) == 1
    assert data[0]["id"] == store_list[0]["id"]
    assert data[0]["name"] == store_list[0]["name"]
    get_user_store_id.assert_not_awaited()
    list_stores.assert_awaited_once_with(
        tenant_id=ctx.user.business_id,
        store_id=None,
    )
