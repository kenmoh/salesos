"""Tenant soft delete for employees and store products.

A delete keeps the row and everything that points at it. The row is marked
deleted, hidden from every live list, and can be restored with one call. The
tests below cover the employee path and the store product path, the
refusals, and the places a deleted row must never leak back into.
"""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from app.common import auth_service, bridge
from app.identity.constants import DELETED_USER_STATUS


# ── helpers ──────────────────────────────────────────────────────────────────


def _employee(**overrides):
    user = MagicMock()
    user.id = uuid4()
    user.tenant_id = uuid4()
    user.email = "employee@example.com"
    user.full_name = "Existing Name"
    user.phone = "+2348000000000"
    user.store_id = uuid4()
    user.status = "active"
    user.deleted_at = None
    for name, value in overrides.items():
        setattr(user, name, value)
    return user


def _result(value=None, rows=None, scalar=None):
    result = MagicMock()
    result.scalar_one_or_none.return_value = value
    result.scalar.return_value = scalar
    result.all.return_value = rows or []
    result.scalars.return_value = MagicMock(
        all=MagicMock(return_value=rows or []),
        first=MagicMock(return_value=value),
    )
    return result


def _session(*results, scalar=None):
    session = MagicMock()
    session.execute = AsyncMock(side_effect=list(results))
    session.scalar = AsyncMock(return_value=scalar)
    session.flush = AsyncMock()
    session.add = MagicMock()
    session.delete = AsyncMock()
    session.commit = AsyncMock()
    return session


# ── employee delete ──────────────────────────────────────────────────────────


async def test_delete_marks_the_row_and_keeps_it():
    employee = _employee()
    session = _session(
        _result(employee),  # the employee lookup
        _result(scalar=0),  # is the employee an owner
        _result(scalar=1),  # how many live owners are left
    )

    with patch(
        "app.common.auth_service.revoke_all_sessions", new_callable=AsyncMock
    ) as revoke:
        result = await auth_service.delete_employee(
            session=session,
            business_id=str(employee.tenant_id),
            user_id=str(employee.id),
            actor_id=str(uuid4()),
        )

    assert employee.status == DELETED_USER_STATUS
    assert employee.deleted_at is not None
    assert result["deleted"] is True
    # The row must survive: history points at it.
    session.delete.assert_not_called()
    revoke.assert_awaited_once_with(str(employee.id))


async def test_delete_writes_an_audit_entry():
    employee = _employee()
    session = _session(
        _result(employee),
        _result(scalar=0),
        _result(scalar=1),
    )
    actor = str(uuid4())

    with patch(
        "app.common.auth_service.revoke_all_sessions", new_callable=AsyncMock
    ):
        await auth_service.delete_employee(
            session=session,
            business_id=str(employee.tenant_id),
            user_id=str(employee.id),
            actor_id=actor,
        )

    logged = [call.args[0] for call in session.add.call_args_list]
    actions = [entry.action for entry in logged]
    assert "employee_deleted" in actions
    entry = next(e for e in logged if e.action == "employee_deleted")
    assert entry.user_id == str(employee.id)
    assert actor in entry.details


async def test_delete_refuses_your_own_account():
    employee = _employee()
    session = _session(_result(employee))

    with pytest.raises(auth_service.AuthError) as exc:
        await auth_service.delete_employee(
            session=session,
            business_id=str(employee.tenant_id),
            user_id=str(employee.id),
            actor_id=str(employee.id),
        )

    assert exc.value.code == "cannot_delete_self"
    assert employee.status == "active"


async def test_delete_refuses_the_last_owner():
    employee = _employee()
    session = _session(
        _result(employee),
        _result(scalar=1),  # the employee is an owner
        _result(scalar=1),  # and the only live owner
    )

    with pytest.raises(auth_service.AuthError) as exc:
        await auth_service.delete_employee(
            session=session,
            business_id=str(employee.tenant_id),
            user_id=str(employee.id),
            actor_id=str(uuid4()),
        )

    assert exc.value.code == "cannot_delete_last_owner"
    assert employee.status == "active"


async def test_delete_allows_an_owner_while_another_one_is_left():
    employee = _employee()
    session = _session(
        _result(employee),
        _result(scalar=1),
        _result(scalar=2),
    )

    with patch(
        "app.common.auth_service.revoke_all_sessions", new_callable=AsyncMock
    ):
        await auth_service.delete_employee(
            session=session,
            business_id=str(employee.tenant_id),
            user_id=str(employee.id),
            actor_id=str(uuid4()),
        )

    assert employee.status == DELETED_USER_STATUS


async def test_deleting_an_already_deleted_employee_is_refused():
    employee = _employee(status=DELETED_USER_STATUS)
    session = _session(_result(employee))

    with pytest.raises(auth_service.AuthError) as exc:
        await auth_service.delete_employee(
            session=session,
            business_id=str(employee.tenant_id),
            user_id=str(employee.id),
            actor_id=str(uuid4()),
        )

    assert exc.value.code == "already_deleted"


async def test_a_deleted_employee_is_not_found_by_email():
    """A deleted account never answers a sign in or a password reset."""
    session = _session(_result(None))

    found = await auth_service._get_user_by_email(session, "employee@example.com")

    assert found is None
    statement = session.execute.await_args.args[0]
    assert "status" in str(statement)


async def test_a_deleted_employee_cannot_sign_in():
    """The login path never finds a deleted account, so the sign in fails."""
    session = _session(_result(None))

    with pytest.raises(auth_service.AuthError) as exc:
        await auth_service.login(
            session=session,
            email="employee@example.com",
            password="whatever",
            totp_code=None,
            req=MagicMock(),
        )

    assert exc.value.code == "invalid_credentials"


async def test_a_freed_address_can_be_used_by_a_new_employee():
    """A deleted employee releases their address for somebody else."""
    session = _session(
        _result(None),  # the duplicate check finds no live holder
        _result(None),  # the role lookup finds nothing to assign
    )

    with (
        patch(
            "app.billing.limits.count_tenant_users",
            new_callable=AsyncMock,
            return_value=0,
        ),
        patch("app.billing.limits.enforce_limit", new_callable=AsyncMock),
    ):
        created = await auth_service.create_employee(
            session=session,
            business_id=str(uuid4()),
            actor_id=str(uuid4()),
            email="employee@example.com",
            full_name="Same Person",
            phone=None,
            roles=["cashier"],
            password="secret123",
            req=MagicMock(),
        )

    assert created["email"] == "employee@example.com"


async def test_a_live_address_is_still_refused():
    """A live employee keeps their address to themselves."""
    session = _session(_result(_employee()))

    with pytest.raises(auth_service.AuthError) as exc:
        await auth_service.create_employee(
            session=session,
            business_id=str(uuid4()),
            actor_id=str(uuid4()),
            email="employee@example.com",
            full_name="Same Person",
            phone=None,
            roles=["cashier"],
            password="secret123",
            req=MagicMock(),
        )

    assert exc.value.code == "duplicate_email"


async def test_the_live_employee_list_hides_deleted_rows():
    """The live list asks for everything that is not deleted."""
    from app.auth.routes import employees

    session = _session(_result(rows=[]))
    ctx = MagicMock()
    ctx.session = session
    ctx.user.business_id = str(uuid4())

    await employees(ctx=ctx)

    sql = str(session.execute.await_args.args[0])
    assert "u.status <> 'deleted'" in sql
    assert "include_deleted" not in sql


async def test_the_deleted_tab_asks_for_the_removed_rows_only():
    from app.auth.routes import employees

    session = _session(_result(rows=[]))
    ctx = MagicMock()
    ctx.session = session
    ctx.user.business_id = str(uuid4())

    await employees(ctx=ctx, include_deleted=True)

    sql = str(session.execute.await_args.args[0])
    assert "u.status = 'deleted'" in sql


async def test_a_deleted_employee_cannot_use_a_token_that_was_already_issued():
    """The per request guard refuses a deleted account, token or not."""
    from fastapi import HTTPException

    from app.core.dependencies import assert_user_not_deleted

    with patch(
        "app.core.dependencies.cache_get",
        new_callable=AsyncMock,
        return_value=DELETED_USER_STATUS,
    ):
        with pytest.raises(HTTPException) as exc:
            await assert_user_not_deleted(str(uuid4()))

    assert exc.value.status_code == 403
    assert exc.value.detail["code"] == "account_deleted"


async def test_a_live_employee_passes_the_per_request_guard():
    from app.core.dependencies import assert_user_not_deleted

    with patch(
        "app.core.dependencies.cache_get",
        new_callable=AsyncMock,
        return_value="active",
    ):
        await assert_user_not_deleted(str(uuid4()))


# ── employee restore ─────────────────────────────────────────────────────────


async def test_restore_brings_the_employee_back_as_active():
    employee = _employee(status=DELETED_USER_STATUS, deleted_at=object())
    session = _session(
        _result(employee),  # the employee lookup
        _result(None),  # the address is still free
        _result(rows=[("cashier",), ("manager",)]),  # the roles they held
    )

    result = await auth_service.restore_employee(
        session=session,
        business_id=str(employee.tenant_id),
        user_id=str(employee.id),
        actor_id=str(uuid4()),
    )

    assert employee.status == "active"
    assert employee.deleted_at is None
    assert result["status"] == "active"
    actions = [call.args[0].action for call in session.add.call_args_list]
    assert "employee_restored" in actions


async def test_the_restore_answer_carries_the_roles_and_the_store():
    """A restored employee keeps their roles and their store, so the answer
    has to say so. A client that trusts the payload must not be told that the
    person came back with nothing."""
    employee = _employee(status=DELETED_USER_STATUS, deleted_at=object())
    session = _session(
        _result(employee),
        _result(None),
        _result(rows=[("cashier",), ("manager",)]),
    )

    result = await auth_service.restore_employee(
        session=session,
        business_id=str(employee.tenant_id),
        user_id=str(employee.id),
        actor_id=str(uuid4()),
    )

    assert result["roles"] == ["cashier", "manager"]
    assert result["role"] == "cashier,manager"
    assert result["store_id"] == str(employee.store_id)
    assert result["deleted"] is False
    assert result["deleted_at"] is None


async def test_restore_is_refused_when_the_address_was_taken():
    employee = _employee(status=DELETED_USER_STATUS)
    session = _session(
        _result(employee),
        _result(_employee()),  # another live employee holds the address
    )

    with pytest.raises(auth_service.AuthError) as exc:
        await auth_service.restore_employee(
            session=session,
            business_id=str(employee.tenant_id),
            user_id=str(employee.id),
            actor_id=str(uuid4()),
        )

    assert exc.value.code == "email_taken"
    # Nothing changed: the employee stays deleted.
    assert employee.status == DELETED_USER_STATUS


async def test_restore_is_refused_for_a_live_employee():
    employee = _employee()
    session = _session(_result(employee))

    with pytest.raises(auth_service.AuthError) as exc:
        await auth_service.restore_employee(
            session=session,
            business_id=str(employee.tenant_id),
            user_id=str(employee.id),
            actor_id=str(uuid4()),
        )

    assert exc.value.code == "not_deleted"


async def test_editing_a_deleted_employee_is_refused():
    employee = _employee(status=DELETED_USER_STATUS)
    session = _session(_result(employee))

    with pytest.raises(auth_service.AuthError) as exc:
        await auth_service.update_employee(
            session=session,
            business_id=str(employee.tenant_id),
            user_id=str(employee.id),
            full_name="New Name",
        )

    assert exc.value.code == "employee_deleted"


async def test_a_deleted_employee_does_not_take_a_seat_on_the_plan():
    from app.billing.limits import count_tenant_users

    session = _session(_result(scalar=3))

    used = await count_tenant_users(str(uuid4()), session)

    assert used == 3
    statement = session.execute.await_args.args[0]
    # The deleted accounts are filtered out, not counted as seats.
    params = statement.compile().params
    assert DELETED_USER_STATUS in params.values()


# ── store product delete and restore ─────────────────────────────────────────


def _balance(**overrides):
    balance = MagicMock()
    balance.id = uuid4()
    balance.qty = 50
    balance.reserved_qty = 0
    balance.deleted_at = None
    for name, value in overrides.items():
        setattr(balance, name, value)
    return balance


def _store_product(**overrides):
    store_product = MagicMock()
    store_product.id = uuid4()
    store_product.status = "active"
    store_product.deleted_at = None
    for name, value in overrides.items():
        setattr(store_product, name, value)
    return store_product


class _FakeServiceDatabase:
    """A service database whose session yields one prepared session."""

    def __init__(self, session):
        self._session = session

    def session(self):
        database = self

        class _Ctx:
            async def __aenter__(self):
                return database._session

            async def __aexit__(self, *args):
                return False

        return _Ctx()


async def test_delete_store_product_hides_the_rows_and_keeps_the_quantity():
    balance = _balance(qty=50)
    store_product = _store_product()
    inventory_session = _session(_result(balance))
    stores_session = _session(_result(store_product))

    with (
        patch.object(
            bridge, "_get_sdb", side_effect=lambda service: _FakeServiceDatabase(
                inventory_session if service == "inventory" else stores_session
            )
        ),
        patch.object(bridge, "cache", new_callable=AsyncMock) as cache,
        patch.object(bridge, "scope_bump", new_callable=AsyncMock),
        patch.object(
            bridge, "_log_store_product_change", new_callable=AsyncMock
        ) as audit,
    ):
        await bridge.delete_store_product(
            tenant_id=str(uuid4()),
            store_id=str(uuid4()),
            product_id=str(uuid4()),
            actor_id=str(uuid4()),
        )

    assert balance.deleted_at is not None
    # The quantity is untouched, so a restore gives the product back intact.
    assert balance.qty == 50
    assert store_product.status == "deleted"
    assert store_product.deleted_at is not None
    inventory_session.delete.assert_not_called()
    stores_session.delete.assert_not_called()
    audit.assert_awaited_once()
    assert audit.await_args.kwargs["action"] == "store_product_deleted"


async def test_delete_store_product_refuses_reserved_stock():
    balance = _balance(reserved_qty=3)
    inventory_session = _session(_result(balance))

    with patch.object(
        bridge, "_get_sdb", return_value=_FakeServiceDatabase(inventory_session)
    ):
        with pytest.raises(ValueError) as exc:
            await bridge.delete_store_product(
                tenant_id=str(uuid4()),
                store_id=str(uuid4()),
                product_id=str(uuid4()),
            )

    assert str(exc.value) == "has_reserved_stock"
    assert balance.deleted_at is None


async def _store_product_list_statements(include_deleted: bool) -> list:
    """Run the store product list and hand back the statements it built."""
    session = _session(
        _result(rows=[]),  # the page of products
        _result(scalar=0),  # the count of the same page
    )
    statements: list = []

    async def execute(statement):
        statements.append(statement)
        return _result(rows=[])

    session.execute = AsyncMock(side_effect=execute)

    with (
        patch.object(
            bridge, "_get_sdb", return_value=_FakeServiceDatabase(session)
        ),
        patch.object(
            bridge, "product_tax_map", new_callable=AsyncMock, return_value={}
        ),
        patch.object(
            bridge, "_store_catalog_count", new_callable=AsyncMock, return_value=0
        ),
    ):
        await bridge.get_store_products(
            tenant_id=str(uuid4()),
            store_id=str(uuid4()),
            include_deleted=include_deleted,
        )
    return statements


async def test_the_live_store_product_list_hides_deleted_rows():
    statements = await _store_product_list_statements(include_deleted=False)

    page_query = str(statements[0])
    assert "stock_balances.deleted_at IS NULL" in page_query


async def test_the_deleted_tab_asks_for_the_removed_store_products():
    statements = await _store_product_list_statements(include_deleted=True)

    page_query = str(statements[0])
    assert "stock_balances.deleted_at IS NOT NULL" in page_query


async def test_a_deleted_store_product_is_not_scannable():
    """A removed product scans as not found, so it cannot reach the till."""
    store = MagicMock()
    store.tenant_id = uuid4()
    store_product = _store_product(status="deleted", deleted_at=object())
    stores_session = _session(_result(store), _result(store_product))

    with (
        patch.object(
            bridge, "_get_sdb", return_value=_FakeServiceDatabase(stores_session)
        ),
        patch(
            "app.stores.repository.get_store_product",
            new_callable=AsyncMock,
            return_value=store_product,
        ),
    ):
        found = await bridge.lookup_product_by_scan(
            store_id=str(uuid4()), product_id=str(uuid4())
        )

    assert found is None


async def test_restore_store_product_clears_both_markers():
    balance = _balance(qty=50, deleted_at=object())
    store_product = _store_product(status="deleted", deleted_at=object())
    inventory_session = _session(_result(balance))
    stores_session = _session(_result(store_product))

    with (
        patch.object(
            bridge, "_get_sdb", side_effect=lambda service: _FakeServiceDatabase(
                inventory_session if service == "inventory" else stores_session
            )
        ),
        patch.object(bridge, "cache", new_callable=AsyncMock),
        patch.object(bridge, "scope_bump", new_callable=AsyncMock),
        patch.object(
            bridge, "_log_store_product_change", new_callable=AsyncMock
        ) as audit,
    ):
        await bridge.restore_store_product(
            tenant_id=str(uuid4()),
            store_id=str(uuid4()),
            product_id=str(uuid4()),
        )

    assert balance.deleted_at is None
    assert balance.qty == 50
    assert store_product.status == "active"
    assert store_product.deleted_at is None
    assert audit.await_args.kwargs["action"] == "store_product_restored"


async def test_a_deleted_product_cannot_be_added_to_a_cart():
    cart = MagicMock()
    cart.id = uuid4()
    cart.tenant_id = uuid4()
    cart.store_id = uuid4()
    cart.status = "active"

    catalog_product = MagicMock()
    catalog_product.id = uuid4()
    catalog_product.tenant_id = cart.tenant_id
    catalog_product.expiry_date = None
    catalog_product.block_sale_after_expiry = False
    catalog_product.public_id = "pub-1"
    catalog_product.name = "Widget"
    catalog_product.selling_price = 100

    cart_session = _session(_result(cart), _result(None))
    catalog_session = _session(_result(catalog_product))
    inventory_session = _session(_result(_balance(deleted_at=object())))

    def fake_sdb(service):
        if service == "cart":
            return _FakeServiceDatabase(cart_session)
        if service == "catalog":
            return _FakeServiceDatabase(catalog_session)
        return _FakeServiceDatabase(inventory_session)

    with (
        patch.object(bridge, "_get_sdb", side_effect=fake_sdb),
        patch(
            "app.inventory.repository.get_stock_balance",
            new_callable=AsyncMock,
            return_value=_balance(deleted_at=object()),
        ),
    ):
        with pytest.raises(ValueError) as exc:
            await bridge.add_to_cart(
                tenant_id=str(cart.tenant_id),
                cart_id=str(cart.id),
                product_id=str(catalog_product.id),
                qty=1,
            )

    assert str(exc.value) == "product_not_available"


async def test_adding_a_removed_product_back_restores_it():
    """Adding a product the store already held brings the copy back."""
    balance = _balance(qty=50, deleted_at=object())
    store_product = _store_product(status="deleted", deleted_at=object())
    catalog_product = MagicMock()
    catalog_product.id = uuid4()
    catalog_product.name = "Widget"
    catalog_product.sku = "SKU-1"
    catalog_product.selling_price = 100
    catalog_product.cost_price = 40

    catalog_session = _session(_result(catalog_product))
    stores_session = _session(_result(store_product), scalar=store_product)
    inventory_session = _session(_result(balance))

    def fake_sdb(service):
        if service == "catalog":
            return _FakeServiceDatabase(catalog_session)
        if service == "stores":
            return _FakeServiceDatabase(stores_session)
        return _FakeServiceDatabase(inventory_session)

    with (
        patch.object(bridge, "_get_sdb", side_effect=fake_sdb),
        patch.object(bridge, "cache", new_callable=AsyncMock),
        patch.object(bridge, "scope_bump", new_callable=AsyncMock),
        patch(
            "app.inventory.repository.get_stock_balance",
            new_callable=AsyncMock,
            return_value=balance,
        ),
    ):
        result = await bridge.add_product_to_store(
            tenant_id=str(uuid4()),
            store_id=str(uuid4()),
            product_id=str(catalog_product.id),
            qty=0,
        )

    assert result["restored"] is True
    # The quantity it had is kept, and no second row is created.
    assert result["qty"] == 50
    assert balance.deleted_at is None
    assert store_product.status == "active"
    inventory_session.add.assert_not_called()


# ── what the answers say ─────────────────────────────────────────────────────


def test_the_employee_removal_answer_keeps_the_removed_markers():
    """The answer has to carry the moment of the removal.

    It used to be declared as a plain success, which quietly dropped the
    fields the service had already produced.
    """
    from app.auth.schemas.responses import EmployeeDeleted

    kept = EmployeeDeleted.model_validate(
        {
            "success": True,
            "id": "e1",
            "deleted": True,
            "deleted_at": "2026-12-13T10:00:00+00:00",
        }
    )

    assert kept.success is True
    assert kept.id == "e1"
    assert kept.deleted is True
    assert kept.deleted_at == "2026-12-13T10:00:00+00:00"


def test_the_product_removal_answers_keep_the_removed_markers():
    from app.auth.schemas.responses import StoreProductDeleted, StoreProductRestored

    removed = StoreProductDeleted.model_validate({"success": True, "deleted": True})
    restored = StoreProductRestored.model_validate({"success": True, "restored": True})

    assert removed.deleted is True
    assert restored.restored is True


async def test_the_employee_removal_route_answers_with_the_removal():
    from app.auth.routes import delete_employee

    ctx = MagicMock()
    ctx.session = _session()
    ctx.user.business_id = str(uuid4())
    ctx.user.user_id = str(uuid4())
    removed_at = "2026-12-13T10:00:00+00:00"

    with patch.object(
        auth_service,
        "delete_employee",
        new_callable=AsyncMock,
        return_value={
            "deleted": True,
            "user_id": "e1",
            "deleted_at": removed_at,
        },
    ):
        answer = await delete_employee(ctx=ctx, user_id="e1")

    assert answer["data"]["deleted"] is True
    assert answer["data"]["id"] == "e1"
    assert answer["data"]["deleted_at"] == removed_at


# ── checkout refuses a removed product ───────────────────────────────────────


async def test_a_removed_product_cannot_be_checked_out():
    """A product removed from the store cannot be sold from it.

    The cart refuses it when it is added, but a cart can already be open when
    the product is removed. The sale has to be refused then too, otherwise the
    product leaves the shelf and still sells.
    """
    cart = MagicMock()
    cart.id = uuid4()
    cart.tenant_id = uuid4()
    cart.store_id = uuid4()
    cart.status = "active"

    catalog_product = MagicMock()
    catalog_product.id = uuid4()
    catalog_product.tenant_id = cart.tenant_id
    catalog_product.expiry_date = None
    catalog_product.block_sale_after_expiry = False
    catalog_product.public_id = "pub-1"
    catalog_product.name = "Widget"
    catalog_product.selling_price = 100

    removed_store_product = _store_product(status="deleted", deleted_at=object())
    removed_store_product.product_id = catalog_product.id

    cart_session = _session(_result(cart))
    catalog_session = _session(_result(rows=[catalog_product]))
    # The store product row says removed, and no stock row is marked.
    inventory_session = _session(_result(rows=[removed_store_product]), _result(rows=[]))

    def fake_sdb(service):
        if service == "cart":
            return _FakeServiceDatabase(cart_session)
        if service == "catalog":
            return _FakeServiceDatabase(catalog_session)
        return _FakeServiceDatabase(inventory_session)

    with (
        patch.object(bridge, "_get_sdb", side_effect=fake_sdb),
        patch.object(bridge, "product_tax_map", new_callable=AsyncMock, return_value={}),
    ):
        with pytest.raises(ValueError) as exc:
            await bridge.checkout_cart(
                tenant_id=str(cart.tenant_id),
                cart_id=str(cart.id),
                items=[{"product_public_id": "pub-1", "qty": 1}],
                store_id=str(cart.store_id),
            )

    assert str(exc.value) == "product_removed_from_store:Widget"


async def test_a_product_with_a_removed_stock_row_cannot_be_checked_out():
    """The stock row carries its own removed marker.

    The two writes are not one transaction, so a partial failure can leave the
    stock row removed while the store product still looks live. The live
    product list follows the stock row, so the checkout has to as well.
    """
    cart = MagicMock()
    cart.id = uuid4()
    cart.tenant_id = uuid4()
    cart.store_id = uuid4()
    cart.status = "active"

    catalog_product = MagicMock()
    catalog_product.id = uuid4()
    catalog_product.tenant_id = cart.tenant_id
    catalog_product.expiry_date = None
    catalog_product.block_sale_after_expiry = False
    catalog_product.public_id = "pub-1"
    catalog_product.name = "Widget"
    catalog_product.selling_price = 100

    live_store_product = _store_product(status="active")
    live_store_product.product_id = catalog_product.id

    removed_balance = _balance(deleted_at=object())
    removed_balance.product_id = catalog_product.id

    cart_session = _session(_result(cart))
    catalog_session = _session(_result(rows=[catalog_product]))
    # The store product row looks live, but the stock row says removed.
    inventory_session = _session(
        _result(rows=[live_store_product]), _result(rows=[removed_balance])
    )

    def fake_sdb(service):
        if service == "cart":
            return _FakeServiceDatabase(cart_session)
        if service == "catalog":
            return _FakeServiceDatabase(catalog_session)
        return _FakeServiceDatabase(inventory_session)

    with (
        patch.object(bridge, "_get_sdb", side_effect=fake_sdb),
        patch.object(bridge, "product_tax_map", new_callable=AsyncMock, return_value={}),
    ):
        with pytest.raises(ValueError) as exc:
            await bridge.checkout_cart(
                tenant_id=str(cart.tenant_id),
                cart_id=str(cart.id),
                items=[{"product_public_id": "pub-1", "qty": 1}],
                store_id=str(cart.store_id),
            )

    assert str(exc.value) == "product_removed_from_store:Widget"
