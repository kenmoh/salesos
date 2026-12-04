from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query

from app.core.dependencies import (
    TenantDep,
    DbTenantDep,
    require_permission,
    require_price_override_enabled,
)
from app.core.responses import DataResponse, PaginatedResponse, ok, paginated
from app.auth.schemas.schema import SaleCreate, VoidSale
from app.auth.schemas.responses import (
    SaleCreated,
    SaleDetail,
    SaleListItem,
    SaleReturnResult,
    SuccessResponse,
)
import app.common.bridge as bridge
from app.common import services
from app.common.scope_cache import (
    ACCOUNTING,
    REPORTS,
    SALES,
    TENANT_SCOPE,
    scope_bump,
    scope_read,
)

router = APIRouter(prefix="/sales", tags=["Sales"])


def _parse_date_range(
    from_date: str | None, to_date: str | None
) -> tuple[datetime | None, datetime | None]:
    """Turn the query strings into aware datetimes.

    Binding the raw strings makes Postgres compare ``timestamptz >= varchar``
    and fail outright, so the conversion has to happen before the query. A
    bare ``to_date`` means the whole day; dropping the time would hide every
    sale made after midnight.
    """
    try:
        from_dt = datetime.fromisoformat(from_date) if from_date else None
        to_dt = datetime.fromisoformat(to_date) if to_date else None
    except ValueError:
        raise HTTPException(status_code=422, detail="Dates must be valid ISO dates")

    if from_dt is not None and from_dt.tzinfo is None:
        from_dt = from_dt.replace(tzinfo=UTC)
    if to_dt is not None:
        if to_dt.tzinfo is None:
            to_dt = to_dt.replace(tzinfo=UTC)
        if to_date and len(to_date) == 10:
            to_dt = to_dt + timedelta(days=1) - timedelta(microseconds=1)
    return from_dt, to_dt


@router.post(
    "",
    status_code=201,
    response_model=DataResponse[SaleCreated],
    dependencies=[Depends(require_permission("sales:create"))],
)
async def create_sale(payload: SaleCreate, ctx: DbTenantDep):
    if any(i.extra != 0 for i in payload.items):
        # Same owner-enabled switch as the cart paths.
        await require_price_override_enabled(ctx)
    items = [i.model_dump() for i in payload.items]
    # The taxes come from each product, resolved by the bridge: sending this
    # route the tenant's whole tax list would charge every tax on every line.
    return ok(
        await bridge.create_sale_via_service(
            tenant_id=ctx.user.business_id,
            cashier_id=ctx.user.user_id,
            items=items,
            discount=payload.discount,
            customer_name=payload.customer_name,
            customer_phone=payload.customer_phone,
            store_id=str(payload.store_id) if payload.store_id else None,
            notes=payload.notes,
        )
    )


@router.get(
    "/summary",
    response_model=DataResponse[dict],
    dependencies=[Depends(require_permission("sales:read"))],
)
async def sales_summary(
    ctx: DbTenantDep,
    store_id: str | None = Query(None, description="Filter to one store (omit for all stores)"),
    from_date: str | None = None,
    to_date: str | None = None,
):
    """Status tallies for the sales screen header cards: revenue from
    completed sales plus done/pending/voided counts, independent of the
    list's pagination."""
    if store_id:
        try:
            UUID(store_id)
        except ValueError:
            raise HTTPException(status_code=400, detail="store_id must be a valid UUID")
    from_dt, to_dt = _parse_date_range(from_date, to_date)
    result = await scope_read(
        tenant_id=ctx.user.business_id,
        store_id=store_id or TENANT_SCOPE,
        scope=SALES,
        fields={
            "summary": 1,
            "store": store_id or "",
            "from": from_date or "",
            "to": to_date or "",
        },
        ttl=30,
        fetch=lambda: services.sales_status_summary(
            session=ctx.session,
            business_id=ctx.user.business_id,
            store_id=store_id,
            from_date=from_dt,
            to_date=to_dt,
        ),
    )
    return ok(result)


@router.get(
    "",
    response_model=PaginatedResponse[SaleListItem],
    dependencies=[Depends(require_permission("sales:read"))],
)
async def list_sales(
    ctx: DbTenantDep,
    status: str | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
    cashier_id: str | None = None,
    store_id: str | None = Query(None, description="Filter to one store (omit for all stores)"),
    page: int = 1,
    page_size: int = 50,
):
    if store_id:
        try:
            UUID(store_id)
        except ValueError:
            raise HTTPException(status_code=400, detail="store_id must be a valid UUID")
    from_dt, to_dt = _parse_date_range(from_date, to_date)
    result = await scope_read(
        tenant_id=ctx.user.business_id,
        store_id=store_id or TENANT_SCOPE,
        scope=SALES,
        fields={
            "list": 1, "status": status or "", "from": from_date or "",
            "to": to_date or "", "cashier": cashier_id or "",
            "page": page, "page_size": page_size,
        },
        ttl=30,
        fetch=lambda: services.list_sales(
            session=ctx.session,
            business_id=ctx.user.business_id,
            status=status,
            from_date=from_dt,
            to_date=to_dt,
            cashier_id=cashier_id,
            store_id=store_id,
            page=page,
            page_size=page_size,
        ),
    )
    return paginated(
        result["items"], total=result["total"], page=result["page"], page_size=result["page_size"]
    )


@router.get(
    "/{sale_id}",
    response_model=DataResponse[SaleDetail],
    dependencies=[Depends(require_permission("sales:read"))],
)
async def get_sale(sale_id: str, ctx: DbTenantDep):
    return ok(
        await services.get_sale(
            session=ctx.session, business_id=ctx.user.business_id, sale_id=sale_id
        )
    )


@router.post(
    "/{sale_id}/void",
    response_model=DataResponse[SuccessResponse],
    dependencies=[Depends(require_permission("sales:void"))],
)
async def void_sale(sale_id: str, payload: VoidSale, ctx: DbTenantDep):
    try:
        success = await services.void_sale(
            session=ctx.session,
            business_id=ctx.user.business_id,
            user_id=ctx.user.user_id,
            sale_id=sale_id,
            reason=payload.reason,
        )
    except ValueError as e:
        code = 404 if str(e) == "sale_not_found" else 400
        raise HTTPException(status_code=code, detail=str(e))
    await scope_bump(ctx.user.business_id, TENANT_SCOPE, (SALES, ACCOUNTING, REPORTS))
    return ok({"success": success})


@router.post(
    "/{sale_id}/return",
    response_model=DataResponse[SaleReturnResult],
    dependencies=[Depends(require_permission("sales:void"))],
)
async def return_sale(sale_id: str, payload: VoidSale, ctx: DbTenantDep):
    try:
        result = await services.return_sale(
            session=ctx.session,
            business_id=ctx.user.business_id,
            user_id=ctx.user.user_id,
            sale_id=sale_id,
            reason=payload.reason,
        )
    except ValueError as e:
        code = 404 if str(e) == "sale_not_found" else 400
        raise HTTPException(status_code=code, detail=str(e))
    await scope_bump(ctx.user.business_id, TENANT_SCOPE, (SALES, ACCOUNTING, REPORTS))
    return ok(result)
