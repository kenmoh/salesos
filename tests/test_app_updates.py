"""Public app update checks and super admin release management."""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient

from app.core.platform_deps import PlatformUserData
from app.platform.models import AppRelease
from app.platform.releases import (
    AppReleaseActivate,
    AppReleaseCreate,
    AppReleaseUpdate,
    activate_app_release,
    check_app_update,
    create_app_release,
    delete_app_release,
    update_app_release,
)


def _context(roles=("super_admin",), permissions=("platform:releases:manage",)):
    user = PlatformUserData(
        {
            "sub": str(uuid4()),
            "role": roles[0] if roles else "",
            "perms": [],
            "jti": "test-jti",
            "exp": 1,
        }
    )
    user.set_access(list(roles), list(permissions))
    session = MagicMock()
    session.add = MagicMock()
    session.flush = AsyncMock()
    session.delete = AsyncMock()
    return MagicMock(user=user, session=session)


def _release(
    *,
    version_code=43,
    minimum_version_code=40,
    is_active=True,
    published=True,
    platform="android",
    release_notes="Faster checkout",
):
    release = AppRelease(
        platform=platform,
        version_name="1.2.0",
        version_code=version_code,
        minimum_version_code=minimum_version_code,
        release_notes=release_notes,
        is_active=is_active,
        published_at=None,
    )
    release.id = uuid4()
    if published:
        from datetime import UTC, datetime

        release.published_at = datetime.now(UTC)
    return release


def _result(*, scalar_one_or_none=None, scalar=None, rows=None, scalars=None):
    result = MagicMock()
    result.scalar_one_or_none.return_value = scalar_one_or_none
    result.scalar.return_value = scalar
    if rows is not None:
        result.all.return_value = rows
    if scalars is not None:
        result.scalars.return_value.all.return_value = scalars
    return result


def _public_app(session):
    from app.common.db.session import get_db
    from app.platform.releases import public_router

    application = FastAPI()
    application.include_router(public_router, prefix="/api/v1")

    async def override_db():
        yield session

    application.dependency_overrides[get_db] = override_db
    return application


async def _get_check(session, query):
    app = _public_app(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        return await ac.get("/api/v1/app/updates/check", params=query)


class TestPublicUpdateCheck:
    async def test_optional_update_compares_the_installed_build(self):
        session = MagicMock()
        session.execute = AsyncMock(return_value=_result(scalar_one_or_none=_release()))

        response = await _get_check(
            session, {"platform": "android", "version_code": 41}
        )

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["update_available"] is True
        assert data["mandatory"] is False
        assert data["latest_version_name"] == "1.2.0"
        assert data["latest_version_code"] == 43
        assert data["minimum_version_code"] == 40
        assert data["release_notes"] == "Faster checkout"
        assert response.headers["cache-control"] == "no-store"

    async def test_a_build_below_the_minimum_is_mandatory(self):
        session = MagicMock()
        session.execute = AsyncMock(return_value=_result(scalar_one_or_none=_release()))

        response = await _get_check(
            session, {"platform": "android", "version_code": 39}
        )

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["update_available"] is True
        assert data["mandatory"] is True

    async def test_the_current_build_reports_no_update(self):
        session = MagicMock()
        session.execute = AsyncMock(return_value=_result(scalar_one_or_none=_release()))

        response = await _get_check(
            session, {"platform": "android", "version_code": 43}
        )

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["update_available"] is False
        assert data["mandatory"] is False

    async def test_no_active_release_returns_empty_release_fields(self):
        session = MagicMock()
        session.execute = AsyncMock(return_value=_result(scalar_one_or_none=None))

        response = await _get_check(
            session, {"platform": "android", "version_code": 1}
        )

        assert response.status_code == 200
        data = response.json()["data"]
        assert data == {
            "update_available": False,
            "mandatory": False,
            "latest_version_name": None,
            "latest_version_code": None,
            "minimum_version_code": None,
            "release_notes": None,
        }

    async def test_bad_platform_and_version_code_are_rejected(self):
        session = MagicMock()
        session.execute = AsyncMock(return_value=_result(scalar_one_or_none=None))

        for query in (
            {"platform": "windows", "version_code": 1},
            {"platform": "android", "version_code": 0},
            {"platform": "android"},
        ):
            response = await _get_check(session, query)
            assert response.status_code == 422, query


class TestReleaseManagement:
    async def test_super_admin_creates_a_draft_and_it_is_audited(self):
        ctx = _context()
        ctx.session.execute = AsyncMock(return_value=_result(scalar_one_or_none=None))

        with patch(
            "app.platform.audit.log_platform_audit", new_callable=AsyncMock
        ) as audit:
            result = await create_app_release(
                AppReleaseCreate(
                    platform="android",
                    version_name=" 1.3.0 ",
                    version_code=44,
                    minimum_version_code=43,
                    release_notes="  Fixes  ",
                ),
                ctx,
            )

        created = ctx.session.add.call_args.args[0]
        assert created.version_name == "1.3.0"
        assert created.version_code == 44
        assert created.minimum_version_code == 43
        assert created.release_notes == "Fixes"
        assert created.is_active is False
        assert result["data"]["status"] == "draft"
        audit.assert_awaited_once()

    async def test_duplicate_platform_version_code_is_a_conflict(self):
        ctx = _context()
        ctx.session.execute = AsyncMock(
            return_value=_result(scalar_one_or_none=uuid4())
        )

        with pytest.raises(HTTPException) as error:
            await create_app_release(
                AppReleaseCreate(
                    platform="android",
                    version_name="1.3.0",
                    version_code=44,
                    minimum_version_code=43,
                ),
                ctx,
            )

        assert error.value.status_code == 409
        ctx.session.add.assert_not_called()

    async def test_minimum_cannot_exceed_the_release_version(self):
        ctx = _context()

        with pytest.raises(HTTPException) as error:
            await create_app_release(
                AppReleaseCreate(
                    platform="android",
                    version_name="1.3.0",
                    version_code=44,
                    minimum_version_code=45,
                ),
                ctx,
            )

        assert error.value.status_code == 422

    async def test_non_super_admin_cannot_manage_releases(self):
        ctx = _context(
            roles=("admin",), permissions=("platform:releases:manage",)
        )

        with pytest.raises(HTTPException) as error:
            await create_app_release(
                AppReleaseCreate(
                    platform="android",
                    version_name="1.3.0",
                    version_code=44,
                    minimum_version_code=43,
                ),
                ctx,
            )

        assert error.value.status_code == 403

    async def test_active_release_only_allows_notes_edits(self):
        ctx = _context()
        release = _release()
        ctx.session.execute = AsyncMock(return_value=_result(scalar_one_or_none=release))

        with pytest.raises(HTTPException) as error:
            await update_app_release(
                str(release.id), AppReleaseUpdate(version_code=45), ctx
            )
        assert error.value.status_code == 409

        with patch(
            "app.platform.audit.log_platform_audit", new_callable=AsyncMock
        ):
            result = await update_app_release(
                str(release.id),
                AppReleaseUpdate(release_notes="Corrected notes"),
                ctx,
            )
        assert release.release_notes == "Corrected notes"
        assert result["data"]["release_notes"] == "Corrected notes"

    async def test_activating_a_lower_release_needs_rollback_confirmation(self):
        ctx = _context()
        older = _release(version_code=42, minimum_version_code=40, is_active=False)
        active = _release(version_code=44, minimum_version_code=43)
        ctx.session.execute = AsyncMock(
            side_effect=[
                _result(scalar_one_or_none=older),
                _result(scalars=[older, active]),
            ]
        )

        with pytest.raises(HTTPException) as error:
            await activate_app_release(str(older.id), ctx, AppReleaseActivate())
        assert error.value.status_code == 409
        assert active.is_active is True

    async def test_activation_retires_the_previous_release(self):
        ctx = _context()
        newer = _release(version_code=44, minimum_version_code=43, is_active=False)
        active = _release(version_code=43, minimum_version_code=40)
        ctx.session.execute = AsyncMock(
            side_effect=[
                _result(scalar_one_or_none=newer),
                _result(scalars=[newer, active]),
            ]
        )

        with patch("app.platform.audit.log_platform_audit", new_callable=AsyncMock):
            result = await activate_app_release(
                str(newer.id), ctx, AppReleaseActivate()
            )

        assert newer.is_active is True
        assert newer.published_at is not None
        assert active.is_active is False
        assert result["data"]["status"] == "active"

    async def test_activating_the_already_active_release_is_idempotent(self):
        ctx = _context()
        active = _release()
        ctx.session.execute = AsyncMock(
            side_effect=[
                _result(scalar_one_or_none=active),
                _result(scalars=[active]),
            ]
        )

        result = await activate_app_release(str(active.id), ctx, None)
        assert result["data"]["id"] == str(active.id)
        assert active.is_active is True

    async def test_only_drafts_can_be_deleted(self):
        ctx = _context()
        active = _release()
        ctx.session.execute = AsyncMock(
            return_value=_result(scalar_one_or_none=active)
        )

        with pytest.raises(HTTPException) as error:
            await delete_app_release(str(active.id), ctx)
        assert error.value.status_code == 409
        ctx.session.delete.assert_not_awaited()

    async def test_a_draft_can_be_deleted(self):
        ctx = _context()
        draft = _release(is_active=False, published=False)
        ctx.session.execute = AsyncMock(
            return_value=_result(scalar_one_or_none=draft)
        )

        with patch("app.platform.audit.log_platform_audit", new_callable=AsyncMock):
            response = await delete_app_release(str(draft.id), ctx)

        assert response.status_code == 204
        ctx.session.delete.assert_awaited_once_with(draft)
