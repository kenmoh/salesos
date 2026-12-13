"""Tenant employee editing.

The PATCH payload uses ``exclude_unset`` so an omitted field is left alone
while an explicit null clears it. That distinction is what lets the owner
remove a phone number or an unassign a store without wiping the rest of
the profile.
"""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.common import auth_service
from app.core.dependencies import TenantContext, TokenData


def _user(**overrides):
    user = MagicMock()
    user.id = uuid4()
    user.email = "employee@example.com"
    user.full_name = "Existing Name"
    user.phone = "+2348000000000"
    user.store_id = uuid4()
    for name, value in overrides.items():
        setattr(user, name, value)
    return user


def _session(user, role_rows=None):
    user_result = MagicMock()
    user_result.scalar_one_or_none.return_value = user
    role_result = MagicMock()
    role_result.all.return_value = role_rows or []
    session = MagicMock()
    session.execute = AsyncMock(side_effect=[user_result, role_result])
    session.flush = AsyncMock()
    session.delete = AsyncMock()
    return session


async def test_clearing_phone_and_store_sets_them_to_none():
    user = _user()
    session = _session(user)

    result = await auth_service.update_employee(
        session=session,
        business_id=str(uuid4()),
        user_id=str(user.id),
        phone=None,
        store_id=None,
    )

    assert user.phone is None
    assert user.store_id is None
    assert result["phone"] is None
    assert result["store_id"] is None


async def test_omitted_fields_are_left_untouched():
    original_store = uuid4()
    user = _user(store_id=original_store)
    session = _session(user)

    await auth_service.update_employee(
        session=session,
        business_id=str(uuid4()),
        user_id=str(user.id),
        full_name="Updated Name",
    )

    assert user.full_name == "Updated Name"
    assert user.phone == "+2348000000000"
    assert user.store_id == original_store


async def test_unknown_employee_raises_not_found():
    session = _session(None)

    with pytest.raises(auth_service.AuthError) as exc:
        await auth_service.update_employee(
            session=session,
            business_id=str(uuid4()),
            user_id=str(uuid4()),
            full_name="Nope",
        )

    assert exc.value.code == "not_found"


def _route_app():
    from app.auth import routes as auth
    from app.core.dependencies import get_tenant_context, get_tenant_db_context

    token = TokenData(
        {
            "sub": str(uuid4()),
            "bid": str(uuid4()),
            "role": "admin",
            "roles": ["owner"],
            "perms": ["employees:update"],
            "jti": str(uuid4()),
            "exp": 9999999999,
        }
    )
    ctx = TenantContext(user=token, session=MagicMock())

    application = FastAPI()
    application.include_router(auth.router)

    async def override_tenant():
        yield ctx

    application.dependency_overrides[get_tenant_context] = override_tenant
    application.dependency_overrides[get_tenant_db_context] = override_tenant
    return application


async def test_patch_forwards_explicit_nulls():
    """An explicit null must reach the service (it means "clear")."""
    app = _route_app()
    updated = {
        "id": str(uuid4()),
        "email": "employee@example.com",
        "full_name": "Existing Name",
        "phone": None,
        "roles": [],
        "store_id": None,
    }

    with patch(
        "app.auth.routes.auth_service.update_employee",
        new_callable=AsyncMock,
        return_value=updated,
    ) as update:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            resp = await client.patch(
                f"/auth/employees/{uuid4()}",
                json={"phone": None, "store_id": None},
            )

    assert resp.status_code == 200
    kwargs = update.await_args.kwargs
    assert kwargs["phone"] is None
    assert kwargs["store_id"] is None


async def test_patch_does_not_forward_omitted_fields():
    app = _route_app()
    updated = {
        "id": str(uuid4()),
        "email": "employee@example.com",
        "full_name": "Only Name",
        "phone": "+2348000000000",
        "roles": [],
        "store_id": None,
    }

    with patch(
        "app.auth.routes.auth_service.update_employee",
        new_callable=AsyncMock,
        return_value=updated,
    ) as update:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            resp = await client.patch(
                f"/auth/employees/{uuid4()}", json={"full_name": "Only Name"}
            )

    assert resp.status_code == 200
    kwargs = update.await_args.kwargs
    assert kwargs["full_name"] == "Only Name"
    assert "phone" not in kwargs
    assert "store_id" not in kwargs
    assert "roles" not in kwargs
