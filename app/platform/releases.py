"""Public mobile update checks and superadmin release management.

The public endpoint tells an installed build whether a newer release exists
and whether the build is still supported. It never returns draft or retired
records and never needs a signed-in user. The management endpoints are
platform routes guarded by the release permissions and the super admin role.
"""

from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import aliased

from app.common.db.session import get_db
from app.core.platform_deps import PlatformDep, require_platform_permission
from app.core.ratelimit import app_update_rate_limit
from app.core.responses import ok, paginated
from app.platform.access import assert_super_admin
from app.platform.models import AppRelease, PlatformAdmin

public_router = APIRouter(prefix="/app", tags=["App Updates"])
router = APIRouter(prefix="/platform", tags=["Platform"])

PLATFORMS = ("android", "ios")
RELEASE_STATUSES = ("all", "draft", "active", "retired")


class AppReleaseCreate(BaseModel):
    platform: str = Field(pattern="^(android|ios)$")
    version_name: str = Field(min_length=1, max_length=32)
    version_code: int = Field(ge=1)
    minimum_version_code: int = Field(ge=1)
    release_notes: str | None = Field(default=None, max_length=2000)


class AppReleaseUpdate(BaseModel):
    version_name: str | None = Field(default=None, min_length=1, max_length=32)
    version_code: int | None = Field(default=None, ge=1)
    minimum_version_code: int | None = Field(default=None, ge=1)
    release_notes: str | None = Field(default=None, max_length=2000)


class AppReleaseActivate(BaseModel):
    confirm_rollback: bool = False


def _release_status(release: AppRelease) -> str:
    if release.is_active:
        return "active"
    return "retired" if release.published_at else "draft"


def _release_as_dict(
    release: AppRelease, created_by_name: str | None = None
) -> dict:
    return {
        "id": str(release.id),
        "platform": release.platform,
        "version_name": release.version_name,
        "version_code": release.version_code,
        "minimum_version_code": release.minimum_version_code,
        "release_notes": release.release_notes,
        "is_active": release.is_active,
        "status": _release_status(release),
        "published_at": release.published_at.isoformat() if release.published_at else None,
        "created_by": str(release.created_by) if release.created_by else None,
        "created_by_name": created_by_name,
        "created_at": release.created_at.isoformat() if release.created_at else None,
        "updated_at": release.updated_at.isoformat() if release.updated_at else None,
    }


def _validate_version_range(version_code: int, minimum_version_code: int) -> None:
    if minimum_version_code > version_code:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="minimum_version_code cannot be higher than version_code",
        )


async def _find_duplicate(
    session, platform: str, version_code: int, exclude_id: UUID | None = None
):
    query = select(AppRelease.id).where(
        AppRelease.platform == platform,
        AppRelease.version_code == version_code,
    )
    if exclude_id is not None:
        query = query.where(AppRelease.id != exclude_id)
    return (await session.execute(query.limit(1))).scalar_one_or_none()


async def _get_release(session, release_id: str) -> AppRelease:
    release = (
        await session.execute(select(AppRelease).where(AppRelease.id == release_id))
    ).scalar_one_or_none()
    if not release:
        raise HTTPException(status_code=404, detail="Release not found")
    return release


async def _flush_release(session, detail: str) -> None:
    try:
        await session.flush()
    except IntegrityError as exc:
        raise HTTPException(status_code=409, detail=detail) from exc


# ── Public update check ──────────────────────────────────────────


@public_router.get(
    "/updates/check", dependencies=[Depends(app_update_rate_limit())]
)
async def check_app_update(
    response: Response,
    platform: str = Query(..., pattern="^(android|ios)$"),
    version_code: int = Query(..., ge=1),
    db=Depends(get_db),
):
    release = (
        await db.execute(
            select(AppRelease)
            .where(AppRelease.platform == platform, AppRelease.is_active.is_(True))
            .order_by(AppRelease.version_code.desc())
            .limit(1)
        )
    ).scalar_one_or_none()

    update_available = bool(release and version_code < release.version_code)
    mandatory = bool(release and version_code < release.minimum_version_code)

    response.headers["Cache-Control"] = "no-store"
    return ok(
        {
            "update_available": update_available,
            "mandatory": mandatory,
            "latest_version_name": release.version_name if release else None,
            "latest_version_code": release.version_code if release else None,
            "minimum_version_code": release.minimum_version_code if release else None,
            "release_notes": release.release_notes if release else None,
        }
    )


# ── Super admin release management ───────────────────────────────


@router.get(
    "/app-releases",
    dependencies=[Depends(require_platform_permission("platform:releases:read"))],
)
async def list_app_releases(
    ctx: PlatformDep,
    platform: str | None = None,
    release_status: str | None = Query(default=None, alias="status"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
):
    assert_super_admin(ctx)
    if platform is not None and platform not in PLATFORMS:
        raise HTTPException(status_code=422, detail="platform must be android or ios")
    if release_status is not None and release_status not in RELEASE_STATUSES:
        raise HTTPException(
            status_code=422,
            detail="status must be one of all, draft, active, retired",
        )

    creator = aliased(PlatformAdmin)
    conditions = []
    if platform:
        conditions.append(AppRelease.platform == platform)
    if release_status and release_status != "all":
        if release_status == "active":
            conditions.append(AppRelease.is_active.is_(True))
        elif release_status == "draft":
            conditions.append(AppRelease.is_active.is_(False))
            conditions.append(AppRelease.published_at.is_(None))
        else:
            conditions.append(AppRelease.is_active.is_(False))
            conditions.append(AppRelease.published_at.is_not(None))

    base = (
        select(AppRelease, creator.full_name)
        .outerjoin(creator, creator.id == AppRelease.created_by)
        .where(*conditions)
    )
    count_query = select(func.count(AppRelease.id)).where(*conditions)

    total = (await ctx.session.execute(count_query)).scalar() or 0
    rows = (
        await ctx.session.execute(
            base.order_by(AppRelease.version_code.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()

    return paginated(
        [
            _release_as_dict(release, created_by_name=created_by_name)
            for release, created_by_name in rows
        ],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.post(
    "/app-releases",
    status_code=201,
    dependencies=[Depends(require_platform_permission("platform:releases:manage"))],
)
async def create_app_release(payload: AppReleaseCreate, ctx: PlatformDep):
    from app.platform.audit import log_platform_audit

    assert_super_admin(ctx)
    _validate_version_range(payload.version_code, payload.minimum_version_code)

    version_name = payload.version_name.strip()
    if not version_name:
        raise HTTPException(status_code=422, detail="version_name cannot be blank")
    if await _find_duplicate(ctx.session, payload.platform, payload.version_code):
        raise HTTPException(
            status_code=409,
            detail="A release with this platform and version code already exists",
        )

    release = AppRelease(
        platform=payload.platform,
        version_name=version_name,
        version_code=payload.version_code,
        minimum_version_code=payload.minimum_version_code,
        release_notes=(payload.release_notes or "").strip() or None,
        is_active=False,
        created_by=UUID(ctx.user.admin_id),
    )
    ctx.session.add(release)
    await _flush_release(
        ctx.session,
        "A release with this platform and version code already exists",
    )
    await log_platform_audit(
        ctx.session,
        admin_id=UUID(ctx.user.admin_id),
        action="release.create",
        resource="app_release",
        resource_id=str(release.id),
        details={
            "platform": release.platform,
            "version_name": release.version_name,
            "version_code": release.version_code,
            "minimum_version_code": release.minimum_version_code,
        },
    )
    return ok(_release_as_dict(release))


@router.patch(
    "/app-releases/{release_id}",
    dependencies=[Depends(require_platform_permission("platform:releases:manage"))],
)
async def update_app_release(
    release_id: str, payload: AppReleaseUpdate, ctx: PlatformDep
):
    from app.platform.audit import log_platform_audit

    assert_super_admin(ctx)
    release = await _get_release(ctx.session, release_id)

    provided = payload.model_fields_set
    if release.is_active:
        unexpected = provided - {"release_notes"}
        if unexpected:
            raise HTTPException(
                status_code=409,
                detail="An active release can only change its release notes",
            )
    elif release.published_at is not None:
        raise HTTPException(status_code=409, detail="A retired release cannot be edited")

    if "version_name" in provided and payload.version_name is not None:
        version_name = payload.version_name.strip()
        if not version_name:
            raise HTTPException(status_code=422, detail="version_name cannot be blank")
        release.version_name = version_name
    if "version_code" in provided and payload.version_code is not None:
        release.version_code = payload.version_code
    if "minimum_version_code" in provided and payload.minimum_version_code is not None:
        release.minimum_version_code = payload.minimum_version_code
    if "release_notes" in provided:
        release.release_notes = (payload.release_notes or "").strip() or None

    _validate_version_range(release.version_code, release.minimum_version_code)
    if "version_code" in provided and await _find_duplicate(
        ctx.session, release.platform, release.version_code, exclude_id=release.id
    ):
        raise HTTPException(
            status_code=409,
            detail="A release with this platform and version code already exists",
        )

    await _flush_release(
        ctx.session,
        "A release with this platform and version code already exists",
    )
    await log_platform_audit(
        ctx.session,
        admin_id=UUID(ctx.user.admin_id),
        action="release.update",
        resource="app_release",
        resource_id=str(release.id),
        details={
            "platform": release.platform,
            "version_name": release.version_name,
            "version_code": release.version_code,
            "minimum_version_code": release.minimum_version_code,
        },
    )
    return ok(_release_as_dict(release))


@router.post(
    "/app-releases/{release_id}/activate",
    dependencies=[Depends(require_platform_permission("platform:releases:manage"))],
)
async def activate_app_release(
    release_id: str,
    ctx: PlatformDep,
    payload: AppReleaseActivate | None = None,
):
    from app.platform.audit import log_platform_audit

    assert_super_admin(ctx)
    release = await _get_release(ctx.session, release_id)

    # Lock every release for the platform so two activations serialize. The
    # partial unique index is the final guard if a transaction slips through.
    siblings = (
        await ctx.session.execute(
            select(AppRelease)
            .where(AppRelease.platform == release.platform)
            .with_for_update()
        )
    ).scalars().all()
    release = next((row for row in siblings if row.id == release.id), release)

    if release.is_active:
        return ok(_release_as_dict(release))

    current_active = next((row for row in siblings if row.is_active), None)
    confirm_rollback = payload.confirm_rollback if payload else False
    if (
        current_active is not None
        and release.version_code < current_active.version_code
        and not confirm_rollback
    ):
        raise HTTPException(
            status_code=409,
            detail=(
                "This release is older than the active release. "
                "Send confirm_rollback to roll back."
            ),
        )

    for row in siblings:
        if row.is_active:
            row.is_active = False
    release.is_active = True
    release.published_at = datetime.now(UTC)
    await _flush_release(
        ctx.session,
        "Another release for this platform was activated at the same time. Retry.",
    )

    await log_platform_audit(
        ctx.session,
        admin_id=UUID(ctx.user.admin_id),
        action="release.activate",
        resource="app_release",
        resource_id=str(release.id),
        details={
            "platform": release.platform,
            "version_name": release.version_name,
            "version_code": release.version_code,
            "minimum_version_code": release.minimum_version_code,
            "rollback": bool(
                current_active and release.version_code < current_active.version_code
            ),
        },
    )
    return ok(_release_as_dict(release))


@router.delete(
    "/app-releases/{release_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_platform_permission("platform:releases:manage"))],
)
async def delete_app_release(release_id: str, ctx: PlatformDep):
    from app.platform.audit import log_platform_audit

    assert_super_admin(ctx)
    release = await _get_release(ctx.session, release_id)
    if release.is_active or release.published_at is not None:
        raise HTTPException(status_code=409, detail="Only drafts can be deleted")

    await log_platform_audit(
        ctx.session,
        admin_id=UUID(ctx.user.admin_id),
        action="release.delete",
        resource="app_release",
        resource_id=str(release.id),
        details={
            "platform": release.platform,
            "version_name": release.version_name,
            "version_code": release.version_code,
        },
    )
    await ctx.session.delete(release)
    await ctx.session.flush()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
