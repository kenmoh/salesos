"""A tip settlement must leave an attributable trail in the audit log.

Paying a cashier real money has to answer three questions later: who
pressed the button, how much was paid, and exactly which sales made up
the batch. The settlement row answers the first two; the audit row has
to answer all three.
"""

import json
import uuid
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import FastAPI

from app.core.dependencies import (
    TenantContext,
    TokenData,
    get_db,
    get_tenant_context,
    get_tenant_db_context,
)
from app.identity.models import AuthAuditLog
from app.tips.routes import router as tips_router

TENANT_ID = uuid.uuid4()
CASHIER_ID = uuid.uuid4()
ACTOR_ID = uuid.uuid4()


def _token_data() -> TokenData:
    return TokenData(
        {
            "sub": str(ACTOR_ID),
            "bid": str(TENANT_ID),
            "role": "admin",
            "perms": ["tips:read", "tips:settle", "employees:read"],
            "jti": str(uuid.uuid4()),
            "exp": 9999999999,
        }
    )


def _session():
    session = AsyncMock()
    session.__aenter__.return_value = session
    session.__aexit__.return_value = None
    session.add = MagicMock()
    for method_name in ("begin", "begin_nested"):
        transaction = MagicMock()
        transaction.__aenter__ = AsyncMock(return_value=session)
        transaction.__aexit__ = AsyncMock(return_value=None)
        setattr(session, method_name, MagicMock(return_value=transaction))
    session.execute = AsyncMock(
        return_value=MagicMock(
            scalar_one_or_none=MagicMock(return_value=None),
            scalar=MagicMock(return_value=42),
            all=MagicMock(return_value=[]),
            mappings=MagicMock(all=MagicMock(return_value=[])),
        )
    )
    return session


@pytest.fixture
def settlement_client(monkeypatch):
    """An app wired to the tips router with the repository stubbed out."""
    from app.tips import routes as tips_routes

    app = FastAPI()
    app.include_router(tips_router)

    session = _session()
    ctx = TenantContext(user=_token_data(), session=session)

    async def override_tenant():
        yield ctx

    async def override_db():
        yield session

    app.dependency_overrides[get_tenant_context] = override_tenant
    app.dependency_overrides[get_tenant_db_context] = override_tenant
    app.dependency_overrides[get_db] = override_db

    # The tips the owner settled: one line from one sale.
    tip = MagicMock()
    tip.id = uuid.uuid4()
    tip.sale_id = uuid.uuid4()
    tip.sale_item_id = uuid.uuid4()
    tip.store_id = uuid.uuid4()
    tip.extra = 100
    tip.qty = 4
    tip.amount = 400

    monkeypatch.setattr(
        tips_routes.repo, "cashier_exists", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(
        tips_routes.repo, "lock_payable_tips", AsyncMock(return_value=[tip])
    )
    monkeypatch.setattr(
        tips_routes.repo, "create_settlement", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(
        tips_routes.repo, "mark_tips_settled", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(
        tips_routes.repo,
        "tip_lines_for_audit",
        AsyncMock(
            return_value=[(tip, "SL-20261211-48B6236F", "BIC biro")]
        ),
    )
    monkeypatch.setattr(
        tips_routes.repo,
        "user_display_names",
        AsyncMock(
            return_value={
                CASHIER_ID: "Ken Moh",
                ACTOR_ID: "Ada Owner",
            }
        ),
    )

    return app, session, tip


def _audit_rows(session) -> list[AuthAuditLog]:
    return [
        call.args[0]
        for call in session.add.call_args_list
        if isinstance(call.args[0], AuthAuditLog)
    ]


class TestSettlementAudit:
    async def test_settlement_writes_an_audit_row(self, settlement_client):
        app, session, _tip = settlement_client

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            resp = await client.post(
                "/tips/settlements",
                json={
                    "cashier_id": str(CASHIER_ID),
                    "period_start": "1970-01-01",
                    "period_end": "2026-12-11",
                    "note": "POS settlement for Ken Moh",
                },
            )

        assert resp.status_code == 201
        rows = _audit_rows(session)
        assert rows, "settling tips must write an audit row"
        assert rows[-1].action == "tips_settled"

    async def test_audit_row_names_the_actor_and_the_cashier_paid(
        self, settlement_client
    ):
        app, session, _tip = settlement_client

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            resp = await client.post(
                "/tips/settlements",
                json={
                    "cashier_id": str(CASHIER_ID),
                    "period_start": "1970-01-01",
                    "period_end": "2026-12-11",
                    "note": "POS settlement for Ken Moh",
                },
            )

        assert resp.status_code == 201
        row = _audit_rows(session)[-1]
        details = json.loads(row.details)

        # Who made the settlement, and who was paid.
        assert row.user_id == ACTOR_ID
        assert row.tenant_id == TENANT_ID
        assert details["paid_by"] == str(ACTOR_ID)
        assert details["paid_by_name"] == "Ada Owner"
        assert details["cashier_id"] == str(CASHIER_ID)
        assert details["cashier_name"] == "Ken Moh"

    async def test_audit_row_carries_the_full_settlement_detail(
        self, settlement_client
    ):
        app, session, tip = settlement_client

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            resp = await client.post(
                "/tips/settlements",
                json={
                    "cashier_id": str(CASHIER_ID),
                    "period_start": "1970-01-01",
                    "period_end": "2026-12-11",
                    "note": "POS settlement for Ken Moh",
                },
            )

        assert resp.status_code == 201
        details = json.loads(_audit_rows(session)[-1].details)

        assert details["amount"] == 400.0
        assert details["tip_count"] == 1
        assert details["period_start"] == "1970-01-01"
        assert details["period_end"] == "2026-12-11"
        assert details["note"] == "POS settlement for Ken Moh"
        assert details["status"] == "paid"
        assert details["settlement_id"] == resp.json()["data"]["id"]

    async def test_audit_row_lists_every_settled_tip_line(self, settlement_client):
        app, session, tip = settlement_client

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            resp = await client.post(
                "/tips/settlements",
                json={
                    "cashier_id": str(CASHIER_ID),
                    "period_start": "1970-01-01",
                    "period_end": "2026-12-11",
                },
            )

        assert resp.status_code == 201
        details = json.loads(_audit_rows(session)[-1].details)

        assert len(details["tips"]) == 1
        line = details["tips"][0]
        assert line["tip_id"] == str(tip.id)
        assert line["sale_id"] == str(tip.sale_id)
        assert line["sale_number"] == "SL-20261211-48B6236F"
        assert line["product_name"] == "BIC biro"
        assert line["extra"] == 100.0
        assert line["qty"] == 4.0
        assert line["amount"] == 400.0

    async def test_audit_row_captures_the_caller_ip_and_user_agent(
        self, settlement_client
    ):
        app, session, _tip = settlement_client

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            resp = await client.post(
                "/tips/settlements",
                json={
                    "cashier_id": str(CASHIER_ID),
                    "period_start": "1970-01-01",
                    "period_end": "2026-12-11",
                },
                headers={"user-agent": "StoreFlow/1.0.0"},
            )

        assert resp.status_code == 201
        row = _audit_rows(session)[-1]
        assert row.user_agent == "StoreFlow/1.0.0"
        assert row.ip_address is not None

    async def test_no_audit_row_when_there_is_nothing_to_settle(
        self, settlement_client, monkeypatch
    ):
        from app.tips import routes as tips_routes

        app, session, _tip = settlement_client
        monkeypatch.setattr(
            tips_routes.repo, "lock_payable_tips", AsyncMock(return_value=[])
        )

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            resp = await client.post(
                "/tips/settlements",
                json={
                    "cashier_id": str(CASHIER_ID),
                    "period_start": "1970-01-01",
                    "period_end": "2026-12-11",
                },
            )

        assert resp.status_code == 400
        assert not _audit_rows(session), "a failed settlement must not log a payout"


class TestSettlementInActivityTrail:
    """The settlement audit row must reach the Activity Logs screen."""

    def _activity_app(self, session):
        from app.auth import routes as auth_routes

        app = FastAPI()
        app.include_router(auth_routes.router)

        ctx = TenantContext(user=_token_data(), session=session)

        async def override_tenant():
            yield ctx

        async def override_db():
            yield session

        app.dependency_overrides[get_tenant_context] = override_tenant
        app.dependency_overrides[get_tenant_db_context] = override_tenant
        app.dependency_overrides[get_db] = override_db
        return app

    async def test_settlement_row_is_listed_with_its_resource(self):
        from datetime import UTC, datetime

        from app.identity.models import AuthAuditLog

        details = {
            "settlement_id": str(uuid.uuid4()),
            "cashier_id": str(CASHIER_ID),
            "cashier_name": "Ken Moh",
            "paid_by": str(ACTOR_ID),
            "paid_by_name": "Ada Owner",
            "amount": 400.0,
            "tip_count": 1,
            "period_start": "1970-01-01",
            "period_end": "2026-12-11",
            "note": "POS settlement for Ken Moh",
            "paid_at": "2026-12-11T01:22:45+00:00",
            "status": "paid",
            "store_ids": [],
            "tips": [],
        }
        row = AuthAuditLog(
            user_id=ACTOR_ID,
            tenant_id=TENANT_ID,
            action="tips_settled",
            details=json.dumps(details),
            created_at=datetime(2026, 12, 11, 1, 22, 45, tzinfo=UTC),
        )

        session = _session()
        session.execute = AsyncMock(
            side_effect=[
                MagicMock(all=MagicMock(return_value=[row])),
                MagicMock(all=MagicMock(return_value=[])),
            ]
        )
        app = self._activity_app(session)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            resp = await client.get("/auth/activity")

        assert resp.status_code == 200
        items = resp.json()["data"]["items"]
        assert len(items) == 1
        entry = items[0]
        assert entry["action"] == "tips_settled"
        assert entry["actor"] == str(ACTOR_ID)
        assert entry["resource"] == "tip_settlement"
        assert entry["resource_id"] == details["settlement_id"]
        assert entry["detail"]["cashier_name"] == "Ken Moh"

    async def test_settlement_rows_can_be_filtered_by_resource(self):
        from datetime import UTC, datetime

        from app.identity.models import AuthAuditLog

        settlement = AuthAuditLog(
            user_id=ACTOR_ID,
            tenant_id=TENANT_ID,
            action="tips_settled",
            details=json.dumps({"settlement_id": str(uuid.uuid4())}),
            created_at=datetime(2026, 12, 11, 1, 22, 45, tzinfo=UTC),
        )
        other = AuthAuditLog(
            user_id=ACTOR_ID,
            tenant_id=TENANT_ID,
            action="login_success",
            details=json.dumps({}),
            created_at=datetime(2026, 12, 11, 1, 20, 0, tzinfo=UTC),
        )

        session = _session()
        session.execute = AsyncMock(
            side_effect=[
                MagicMock(all=MagicMock(return_value=[settlement, other])),
                MagicMock(all=MagicMock(return_value=[])),
            ]
        )
        app = self._activity_app(session)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            resp = await client.get("/auth/activity?resource=tip_settlement")

        assert resp.status_code == 200
        items = resp.json()["data"]["items"]
        assert [entry["action"] for entry in items] == ["tips_settled"]
