from uuid import UUID

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import StreamingResponse

from app.auth.schemas.responses import (
    CategoryCreated,
    CategoryDetail,
    DistributeResult,
    DistributionCancelled,
    DistributionCreated,
    DistributionListItem,
    DistributionRead,
    DistributionReceived,
    LowStockItem,
    MinStockLevelResult,
    ProductCreatedForStore,
    ProductStockSeries,
    StockAdjustmentResult,
    StockBalanceItem,
    StockMovementItem,
    StoreProductAdded,
    StoreProductDeleted,
    StoreProductDetail,
    StoreProductsResponse,
    StoreProductRestored,
    StoreProductUpdated,
    SuccessResponse,
    SyncResult,
    TransferFulfilled,
    TransferRequestApproved,
    TransferRequestCreated,
    TransferRequestDetail,
    TransferRequestRejected,
)
from app.auth.schemas.schema import (
    CategoryCreate,
    CategoryUpdate,
    DistributeCancel,
    DistributeCreate,
    DistributeReceive,
    InventoryAdjust,
    ProductCreateForStore,
    SetMinStockLevel,
    StoreDistribute,
    StoreProductAdd,
    StoreProductUpdate,
    TransferRequestApprove,
    TransferRequestCreate,
    TransferRequestFulfill,
    TransferRequestReject,
)
from app.common import bridge, services
from app.core.approval import require_supervisor_approval
from app.core.dependencies import DbTenantDep, TenantDep, require_permission
from app.core.responses import DataResponse, PaginatedResponse, ok, paginated
from app.inventory.product_import_templates import (
    ProductImportTemplates,
    build_product_import_field_guide,
)
from app.inventory.product_import import (
    MAX_IMPORT_FILE_BYTES,
    ProductImportFileError,
    ProductImportStoreNotFound,
    ProductImportValidation,
    ProductImportValidationRequest,
    create_product_import_row,
    finish_product_import_row,
    parse_product_import_file,
    validate_product_import_rows,
)

router = APIRouter(prefix="/inventory", tags=["Inventory"])


@router.get(
    "/product-import/templates",
    response_model=DataResponse[ProductImportTemplates],
    dependencies=[Depends(require_permission("inventory:write"))],
)
async def product_import_templates(ctx: DbTenantDep):
    from sqlalchemy import select

    from app.inventory.models import ProductImportTemplate
    from app.tenancy.models import Tenant
    from app.tenancy.settings import currency_code

    result = await ctx.session.execute(select(ProductImportTemplate))
    urls = {row.format: row.url for row in result.scalars().all()}
    if any(not urls.get(template_format) for template_format in ("csv", "xlsx")):
        raise HTTPException(status_code=503, detail="Product import templates are not configured")

    tenant_result = await ctx.session.execute(
        select(Tenant.settings).where(Tenant.id == UUID(ctx.user.business_id))
    )
    tenant_currency = currency_code(tenant_result.scalar_one_or_none())
    data = ProductImportTemplates(
        csv_url=urls["csv"],
        xlsx_url=urls["xlsx"],
        currency_code=tenant_currency,
        fields=build_product_import_field_guide(tenant_currency),
    )
    return ok(data)


@router.post(
    "/{store_id}/products/import/preview",
    response_model=DataResponse[ProductImportValidation],
    dependencies=[Depends(require_permission("inventory:write"))],
)
async def preview_product_import(
    store_id: UUID,
    ctx: DbTenantDep,
    file: UploadFile = File(...),
):
    content = await file.read(MAX_IMPORT_FILE_BYTES + 1)
    await file.close()
    try:
        rows = parse_product_import_file(file.filename, content)
        prepared = await validate_product_import_rows(
            ctx.session,
            UUID(ctx.user.business_id),
            store_id,
            rows,
        )
    except ProductImportFileError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except ProductImportStoreNotFound as exc:
        raise HTTPException(status_code=404, detail="Store not found") from exc
    return ok(prepared.validation)


@router.post(
    "/{store_id}/products/import/validate",
    response_model=DataResponse[ProductImportValidation],
    dependencies=[Depends(require_permission("inventory:write"))],
)
async def validate_product_import(
    store_id: UUID,
    payload: ProductImportValidationRequest,
    ctx: DbTenantDep,
):
    try:
        prepared = await validate_product_import_rows(
            ctx.session,
            UUID(ctx.user.business_id),
            store_id,
            payload.rows,
        )
    except ProductImportStoreNotFound as exc:
        raise HTTPException(status_code=404, detail="Store not found") from exc
    return ok(prepared.validation)


def _ndjson_event(event: dict) -> str:
    import json

    return json.dumps(event, ensure_ascii=False, default=str) + "\n"


async def _product_import_events(prepared, *, tenant_id: UUID, store_id: UUID, actor_id: UUID):
    import logging

    logger = logging.getLogger(__name__)
    total = len(prepared.rows)
    counts = {"created": 0, "skipped": 0, "failed": 0}
    processed = 0
    yield _ndjson_event(
        {"event": "started", "total": total, "processed": processed, **counts}
    )

    for row in prepared.rows:
        source_row = row["source_row"]
        name = row["values"].get("name") or ""
        if row["status"] == "skipped":
            counts["skipped"] += 1
            processed += 1
            yield _ndjson_event(
                {
                    "event": "skipped",
                    "source_row": source_row,
                    "name": name,
                    "message": row["message"],
                    "processed": processed,
                    "total": total,
                    **counts,
                }
            )
            continue
        if row["status"] != "ready":
            counts["failed"] += 1
            processed += 1
            yield _ndjson_event(
                {
                    "event": "failed",
                    "source_row": source_row,
                    "name": name,
                    "issues": [issue.model_dump() for issue in row["issues"]],
                    "processed": processed,
                    "total": total,
                    **counts,
                }
            )
            continue

        yield _ndjson_event(
            {
                "event": "creating",
                "source_row": source_row,
                "name": name,
                "processed": processed,
                "total": total,
                **counts,
            }
        )
        try:
            product_id, sku = await create_product_import_row(
                tenant_id=tenant_id,
                store_id=store_id,
                actor_id=actor_id,
                values=row["values"],
                category_id=row["category_id"],
                tax_ids=row["tax_ids"],
            )
            await finish_product_import_row(
                tenant_id=tenant_id,
                store_id=store_id,
                product_id=product_id,
            )
            counts["created"] += 1
            event = {
                "event": "created",
                "source_row": source_row,
                "name": name,
                "product_id": str(product_id),
                "sku": sku,
            }
        except Exception:
            logger.exception(
                "Bulk product import row failed",
                extra={
                    "tenant_id": str(tenant_id),
                    "store_id": str(store_id),
                    "source_row": source_row,
                },
            )
            counts["failed"] += 1
            event = {
                "event": "failed",
                "source_row": source_row,
                "name": name,
                "message": "Product creation failed. Review this row and retry.",
            }
        processed += 1
        yield _ndjson_event(
            {**event, "processed": processed, "total": total, **counts}
        )

    yield _ndjson_event(
        {"event": "complete", "processed": processed, "total": total, **counts}
    )


async def _product_import_stream(
    prepared, *, tenant_id: UUID, store_id: UUID, actor_id: UUID, role: str
):
    from app.common.db.engine import reset_current_tenant, set_current_tenant

    tokens = set_current_tenant(str(actor_id), str(tenant_id), role)
    try:
        async for event in _product_import_events(
            prepared,
            tenant_id=tenant_id,
            store_id=store_id,
            actor_id=actor_id,
        ):
            yield event
    finally:
        reset_current_tenant(tokens)


@router.post(
    "/{store_id}/products/import",
    dependencies=[Depends(require_permission("inventory:write"))],
)
async def import_products(
    store_id: UUID,
    payload: ProductImportValidationRequest,
    ctx: DbTenantDep,
):
    try:
        prepared = await validate_product_import_rows(
            ctx.session,
            UUID(ctx.user.business_id),
            store_id,
            payload.rows,
        )
    except ProductImportStoreNotFound as exc:
        raise HTTPException(status_code=404, detail="Store not found") from exc

    validation = prepared.validation
    if validation.capacity.remaining is not None and (
        validation.capacity.requested > validation.capacity.remaining
    ):
        raise HTTPException(
            status_code=402,
            detail={
                "code": "product_limit_reached",
                "message": "There is not enough product capacity for this import.",
                "capacity": validation.capacity.model_dump(),
            },
        )
    if validation.capacity.requested == 0:
        raise HTTPException(status_code=422, detail="There are no valid new products to import.")

    return StreamingResponse(
        _product_import_stream(
            prepared,
            tenant_id=UUID(ctx.user.business_id),
            store_id=store_id,
            actor_id=UUID(ctx.user.user_id),
            role=ctx.user.role,
        ),
        media_type="application/x-ndjson",
    )


@router.post(
    "/{store_id}/categories",
    status_code=201,
    response_model=DataResponse[CategoryCreated],
    dependencies=[Depends(require_permission("categories:create"))],
)
async def create_category(store_id: str, payload: CategoryCreate, ctx: TenantDep):
    try:
        result = await bridge.create_category(
            tenant_id=ctx.user.business_id,
            store_id=store_id,
            name=payload.name,
            description=payload.description,
            actor_id=ctx.user.user_id,
        )
        return ok(result)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))


@router.get(
    "/{store_id}/categories",
    response_model=DataResponse[list[CategoryDetail]],
    dependencies=[Depends(require_permission("categories:read"))],
)
async def categories(store_id: str, ctx: TenantDep):
    from uuid import UUID

    from app.common.scope_cache import CATALOG, scope_read
    try:
        UUID(store_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid store_id")
    result = await scope_read(
        tenant_id=ctx.user.business_id,
        store_id=store_id,
        scope=CATALOG,
        fields={"categories": store_id},
        ttl=300,
        fetch=lambda: bridge.list_categories(store_id=store_id),
    )
    return ok(result)


@router.get(
    "/{store_id}/categories/{category_id}",
    response_model=DataResponse[CategoryDetail],
    dependencies=[Depends(require_permission("categories:read"))],
)
async def get_category(store_id: str, category_id: str, ctx: TenantDep):
    category = await bridge.get_category(store_id=store_id, category_id=category_id)
    if not category:
        raise HTTPException(status_code=404, detail="Category not found")
    return ok(category)


@router.patch(
    "/{store_id}/categories/{category_id}",
    response_model=DataResponse[SuccessResponse],
    dependencies=[Depends(require_permission("categories:update"))],
)
async def update_category(store_id: str, category_id: str, payload: CategoryUpdate, ctx: TenantDep):
    try:
        await bridge.update_category(
            tenant_id=ctx.user.business_id,
            store_id=store_id,
            category_id=category_id,
            **payload.model_dump(exclude_unset=True),
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return ok({"success": True})


@router.delete(
    "/{store_id}/categories/{category_id}",
    response_model=DataResponse[SuccessResponse],
    dependencies=[Depends(require_permission("categories:delete"))],
)
async def delete_category(store_id: str, category_id: str, ctx: TenantDep):
    try:
        await bridge.delete_category(
            tenant_id=ctx.user.business_id,
            store_id=store_id,
            category_id=category_id,
        )
    except ValueError as e:
        if str(e) == "category_has_products":
            raise HTTPException(
                status_code=409, detail="Cannot delete category with linked products"
            )
        raise HTTPException(status_code=404, detail=str(e))
    return ok({"success": True})


@router.post(
    "/{store_id}/products",
    status_code=201,
    response_model=DataResponse[StoreProductAdded],
    dependencies=[Depends(require_permission("inventory:write"))],
)
async def add_store_product(store_id: str, payload: StoreProductAdd, ctx: TenantDep):
    from app.billing.limits import PlanLimitError

    try:
        result = await bridge.add_product_to_store(
            tenant_id=ctx.user.business_id,
            store_id=store_id,
            product_id=payload.product_id,
            qty=payload.qty,
        )
        return ok(result)
    except PlanLimitError as e:
        raise HTTPException(
            status_code=402,
            detail=f"Product limit reached for this store ({e.limit} products). Upgrade your plan to add more.",
        )
    except ValueError as e:
        detail = str(e)
        if detail == "product_not_found":
            raise HTTPException(status_code=404, detail="Product not found")
        if detail == "product_already_in_store":
            raise HTTPException(status_code=409, detail="Product already exists in this store")
        raise HTTPException(status_code=400, detail=detail)


@router.post(
    "/{store_id}/products/create",
    status_code=201,
    response_model=DataResponse[ProductCreatedForStore],
    dependencies=[Depends(require_permission("inventory:write"))],
)
async def create_product_for_store(store_id: str, payload: ProductCreateForStore, ctx: TenantDep):
    from app.billing.limits import PlanLimitError

    try:
        result = await bridge.create_product_for_store(
            tenant_id=ctx.user.business_id,
            store_id=store_id,
            name=payload.name,
            description=payload.description,
            category_id=str(payload.category_id) if payload.category_id else None,
            unit=payload.unit,
            cost_price=payload.cost_price,
            selling_price=payload.selling_price,
            tax_ids=[str(t) for t in payload.tax_ids],
            auto_calc_tax=payload.auto_calc_tax,
            reorder_point=payload.reorder_point,
            image_url=payload.image_url,
            qty=payload.qty,
            created_by=ctx.user.user_id,
            expiry_date=payload.expiry_date,
            expiry_warning_days=payload.expiry_warning_days,
            block_sale_after_expiry=payload.block_sale_after_expiry,
        )
        return ok(result)
    except PlanLimitError as e:
        raise HTTPException(
            status_code=402,
            detail=f"Product limit reached for this store ({e.limit} products). Upgrade your plan to add more.",
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get(
    "/{store_id}/products",
    response_model=StoreProductsResponse,
    dependencies=[Depends(require_permission("inventory:read"))],
)
async def store_products(
    store_id: str,
    ctx: TenantDep,
    search: str | None = None,
    category: str | None = None,
    page: int = 1,
    page_size: int = 50,
    include_deleted: bool = False,
):
    from uuid import UUID

    from app.common.scope_cache import CATALOG, scope_read
    try:
        UUID(store_id)
        if category:
            UUID(category)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid store_id or category")
    result = await scope_read(
        tenant_id=ctx.user.business_id,
        store_id=store_id,
        scope=CATALOG,
        fields={
            "products": store_id,
            "search": search or "",
            "category": category or "",
            "page": page,
            "page_size": page_size,
            # The deleted tab asks for the hidden rows, so it needs its own
            # cache entry.
            "include_deleted": include_deleted,
        },
        ttl=60,
        fetch=lambda: bridge.get_store_products(
            tenant_id=ctx.user.business_id,
            store_id=store_id,
            search=search,
            category=category,
            page=page,
            page_size=page_size,
            include_deleted=include_deleted,
        ),
    )
    from app.billing.limits import product_limit_for_tenant

    limit = await product_limit_for_tenant(ctx.user.business_id)
    return paginated(
        result["items"],
        total=result["total"],
        page=result["page"],
        page_size=result["page_size"],
        catalog_total=result.get("catalog_total"),
        product_limit=limit,
    )


@router.get(
    "/{store_id}/products/{product_id}/stock-series",
    response_model=DataResponse[ProductStockSeries],
    dependencies=[Depends(require_permission("inventory:read"))],
)
async def product_stock_series_endpoint(
    store_id: str,
    product_id: str,
    ctx: DbTenantDep,
    from_date: str = Query(..., description="ISO 8601 date"),
    to_date: str = Query(..., description="ISO 8601 date"),
):
    return ok(
        await services.product_stock_series(
            session=ctx.session,
            business_id=ctx.user.business_id,
            store_id=store_id,
            product_id=product_id,
            from_date=from_date,
            to_date=to_date,
        )
    )


@router.get(
    "/{store_id}/products/{product_id}",
    response_model=DataResponse[StoreProductDetail],
    dependencies=[Depends(require_permission("inventory:read"))],
)
async def get_store_product(store_id: str, product_id: str, ctx: TenantDep):
    result = await bridge.get_store_product(
        tenant_id=ctx.user.business_id, store_id=store_id, product_id=product_id
    )
    if not result:
        raise HTTPException(status_code=404, detail="Product not found in this store")
    return ok(result)


@router.patch(
    "/{store_id}/products/{product_id}",
    response_model=DataResponse[StoreProductUpdated],
    dependencies=[Depends(require_permission("inventory:write"))],
)
async def update_store_product(store_id: str, product_id: str, payload: StoreProductUpdate, ctx: TenantDep):
    fields = payload.model_dump(exclude_unset=True)
    if not fields:
        raise HTTPException(status_code=400, detail="No fields to update")
    try:
        result = await bridge.update_store_product(
            tenant_id=ctx.user.business_id,
            store_id=store_id,
            product_id=product_id,
            **fields,
        )
    except ValueError as e:
        if str(e) == "store_not_found":
            raise HTTPException(status_code=404, detail="Store not found")
        if str(e) == "product_deleted":
            raise HTTPException(
                status_code=400,
                detail="This product was removed from this store. Restore it before editing.",
            )
        raise HTTPException(status_code=400, detail=str(e))
    if not result:
        raise HTTPException(status_code=404, detail="Product not found in this store")
    return ok(result)


@router.delete(
    "/{store_id}/products/{product_id}",
    response_model=DataResponse[StoreProductDeleted],
    dependencies=[Depends(require_permission("inventory:write"))],
)
async def delete_store_product(store_id: str, product_id: str, ctx: TenantDep):
    try:
        await bridge.delete_store_product(
            tenant_id=ctx.user.business_id,
            store_id=store_id,
            product_id=product_id,
            actor_id=ctx.user.user_id,
        )
    except ValueError as e:
        if str(e) == "product_not_in_store":
            raise HTTPException(status_code=404, detail="Product not found in this store")
        if str(e) == "has_reserved_stock":
            raise HTTPException(status_code=409, detail="Product has reserved stock and cannot be removed")
        raise HTTPException(status_code=400, detail=str(e))
    return ok({"success": True, "deleted": True})


@router.post(
    "/{store_id}/products/{product_id}/restore",
    response_model=DataResponse[StoreProductRestored],
    dependencies=[Depends(require_permission("inventory:write"))],
)
async def restore_store_product(store_id: str, product_id: str, ctx: TenantDep):
    try:
        await bridge.restore_store_product(
            tenant_id=ctx.user.business_id,
            store_id=store_id,
            product_id=product_id,
            actor_id=ctx.user.user_id,
        )
    except ValueError as e:
        if str(e) == "product_not_in_store":
            raise HTTPException(status_code=404, detail="Product not found in this store")
        raise HTTPException(status_code=400, detail=str(e))
    return ok({"success": True, "restored": True})


@router.get(
    "/{store_id}/products/{product_id}/qr",
    dependencies=[Depends(require_permission("inventory:read"))],
)
async def download_product_qr(
    store_id: str,
    product_id: str,
    ctx: TenantDep,
    size: str | None = None,
    box_size: int | None = None,
):
    from fastapi.responses import RedirectResponse, Response

    from app.common.bridge import SIZE_PRESETS

    if box_size is not None:
        bs = max(1, min(30, box_size))
    elif size and size in SIZE_PRESETS:
        bs = SIZE_PRESETS[size]
    else:
        bs = 6

    result = await bridge.get_product_qr_download(ctx.user.business_id, product_id, box_size=bs)
    if not result:
        raise HTTPException(status_code=404, detail="Product not found")
    if isinstance(result, str):
        download_url = result.replace("/upload/", "/upload/fl_attachment/")
        return RedirectResponse(url=download_url)
    png_bytes, public_id = result
    return Response(
        content=png_bytes,
        media_type="image/png",
        headers={"Content-Disposition": f'attachment; filename="{public_id}_qr.png"'},
    )


@router.post(
    "/{store_id}/adjust",
    response_model=DataResponse[StockAdjustmentResult],
    dependencies=[Depends(require_permission("inventory:adjust"))],
)
async def adjust(store_id: str, payload: InventoryAdjust, ctx: TenantDep):
    try:
        return ok(
            await bridge.adjust_stock(
                tenant_id=ctx.user.business_id,
                created_by=ctx.user.user_id,
                product_id=str(payload.product_id),
                store_id=store_id,
                reason=payload.reason,
                qty_change=payload.qty_change,
                unit_cost=payload.unit_cost,
                notes=payload.notes,
            )
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get(
    "/{store_id}/stock",
    response_model=PaginatedResponse[StockBalanceItem],
    dependencies=[Depends(require_permission("inventory:read"))],
)
async def stock_balances(
    store_id: str,
    ctx: TenantDep,
    product_id: str | None = None,
    page: int = 1,
    page_size: int = 50,
):
    result = await bridge.list_stock_balances(
        tenant_id=ctx.user.business_id,
        store_id=store_id,
        product_id=product_id,
        page=page,
        page_size=page_size,
    )
    return paginated(
        result["items"], total=result["total"], page=result["page"], page_size=result["page_size"]
    )


@router.get(
    "/{store_id}/history",
    response_model=PaginatedResponse[StockMovementItem],
    dependencies=[Depends(require_permission("inventory:read"))],
)
async def history(
    store_id: str,
    ctx: DbTenantDep,
    product_id: str | None = None,
    page: int = 1,
    page_size: int = 50,
):
    result = await services.inventory_history(
        session=ctx.session,
        business_id=ctx.user.business_id,
        product_id=product_id,
        store_id=store_id,
        page=page,
        page_size=page_size,
    )
    return paginated(
        result.get("data", []),
        total=result.get("total", 0),
        page=result.get("page", page),
        page_size=result.get("page_size", page_size),
    )


@router.get(
    "/{store_id}/low-stock",
    response_model=DataResponse[list[LowStockItem]],
    dependencies=[Depends(require_permission("inventory:read"))],
)
async def store_low_stock(store_id: str, ctx: DbTenantDep):
    return ok(
        await services.low_stock_report(session=ctx.session, business_id=ctx.user.business_id)
    )


@router.post(
    "/{store_id}/distribute",
    response_model=DataResponse[DistributeResult],
    dependencies=[Depends(require_permission("inventory:transfer"))],
)
async def distribute_stock(store_id: str, payload: StoreDistribute, ctx: TenantDep):
    from app.billing.limits import PlanLimitError

    try:
        result = await bridge.transfer_stock(
            tenant_id=ctx.user.business_id,
            product_id=str(payload.product_id),
            from_store_id=store_id,
            to_store_id=str(payload.to_store_id),
            qty=payload.qty,
            notes=payload.notes,
            created_by=ctx.user.user_id,
        )
        return ok(result)
    except PlanLimitError as e:
        raise HTTPException(
            status_code=402,
            detail=f"Product limit reached for this store ({e.limit} products). Upgrade your plan to add more.",
        )
    except ValueError as e:
        detail = str(e)
        if detail == "source_store_not_found" or detail == "destination_store_not_found":
            raise HTTPException(status_code=404, detail="Store not found")
        if detail == "same_store":
            raise HTTPException(status_code=400, detail="Cannot transfer to the same store")
        if detail == "source_balance_not_found":
            raise HTTPException(
                status_code=404,
                detail="No stock balance found for this product in source store",
            )
        if detail == "source_product_not_found":
            raise HTTPException(status_code=404, detail="Product not found in source store")
        if detail.startswith("insufficient_stock"):
            available = detail.rsplit("_", 1)[-1]
            raise HTTPException(
                status_code=400,
                detail=f"Not enough stock in this store. {available} available.",
            )
        raise HTTPException(status_code=400, detail=detail)


@router.post(
    "/distributions",
    status_code=201,
    response_model=DataResponse[DistributionCreated],
    dependencies=[Depends(require_permission("inventory:distribution_create"))],
)
async def create_distribution_endpoint(
    payload: DistributeCreate, ctx: TenantDep, request: Request
):
    pin_verified_by = None
    if not ctx.user.has_role("owner"):
        pin_verified_by = await require_supervisor_approval(
            ctx,
            permission="inventory:distribution_create",
            supervisor_pin=payload.supervisor_pin,
            request=request,
        )
    try:
        result = await bridge.create_distribution(
            tenant_id=ctx.user.business_id,
            from_store_id=str(payload.from_store_id),
            to_store_id=str(payload.to_store_id),
            lines=[
                {
                    "product_id": str(line.product_id),
                    "item_name": line.item_name,
                    "qty_dispatched": line.qty_dispatched,
                    "condition_dispatched": line.condition_dispatched,
                }
                for line in payload.lines
            ],
            notes=payload.notes,
            created_by=ctx.user.user_id,
            pin_verified_by=pin_verified_by,
        )
        return ok(result)
    except ValueError as e:
        detail = str(e)
        if detail in ("from_store_not_found", "to_store_not_found"):
            raise HTTPException(status_code=404, detail="Store not found")
        if detail == "from_store_not_warehouse":
            raise HTTPException(status_code=400, detail="The source store is not a warehouse")
        if detail == "cannot_distribute_to_self":
            raise HTTPException(status_code=400, detail="Cannot distribute to the same store")
        if detail == "warehouse_balance_missing":
            raise HTTPException(
                status_code=404, detail="No stock balance for a line item in the warehouse"
            )
        if detail.startswith("insufficient_stock"):
            raise HTTPException(status_code=400, detail=detail)
        if detail == "line_balance_mismatch":
            raise HTTPException(status_code=400, detail="Line does not match warehouse stock")
        raise HTTPException(status_code=400, detail=detail)


@router.get(
    "/distributions",
    response_model=PaginatedResponse[DistributionListItem],
    dependencies=[Depends(require_permission("inventory:distribution_read"))],
)
async def list_distributions_endpoint(
    ctx: TenantDep,
    store_id: str | None = None,
    direction: str | None = Query(default=None, pattern="^(incoming|outgoing)$"),
    status: str | None = None,
    page: int = 1,
    page_size: int = 50,
):
    result = await bridge.list_distributions(
        tenant_id=ctx.user.business_id,
        store_id=store_id,
        direction=direction,
        status=status,
        page=page,
        page_size=page_size,
    )
    return paginated(
        result["items"], total=result["total"], page=result["page"], page_size=result["page_size"]
    )


@router.get(
    "/distributions/{distribution_id}",
    response_model=DataResponse[DistributionRead],
    dependencies=[Depends(require_permission("inventory:distribution_read"))],
)
async def get_distribution_endpoint(distribution_id: str, ctx: TenantDep):
    result = await bridge.get_distribution(
        tenant_id=ctx.user.business_id, distribution_id=distribution_id
    )
    if not result:
        raise HTTPException(status_code=404, detail="Distribution not found")
    return ok(result)


@router.post(
    "/distributions/{distribution_id}/receive",
    response_model=DataResponse[DistributionReceived],
    dependencies=[Depends(require_permission("inventory:distribution_receive"))],
)
async def receive_distribution_endpoint(
    distribution_id: str,
    payload: DistributeReceive,
    ctx: TenantDep,
    request: Request,
):
    has_damage = any(line.qty_damaged > 0 for line in payload.lines)
    pin_verified_by = None
    if has_damage and not ctx.user.has_role("owner"):
        pin_verified_by = await require_supervisor_approval(
            ctx,
            permission="inventory:distribution_receive",
            supervisor_pin=payload.supervisor_pin,
            request=request,
        )
    from app.billing.limits import PlanLimitError

    try:
        result = await bridge.receive_distribution(
            tenant_id=ctx.user.business_id,
            distribution_id=distribution_id,
            lines=[
                {
                    "item_id": str(line.item_id),
                    "qty_received": line.qty_received,
                    "qty_damaged": line.qty_damaged,
                    "condition_received": line.condition_received,
                    "receive_notes": line.receive_notes,
                }
                for line in payload.lines
            ],
            actor_id=ctx.user.user_id,
            pin_verified_by=pin_verified_by,
        )
        return ok(result)
    except PlanLimitError as e:
        raise HTTPException(
            status_code=402,
            detail=f"Product limit reached for this store ({e.limit} products). Upgrade your plan to add more.",
        )
    except ValueError as e:
        detail = str(e)
        if detail == "distribution_not_found":
            raise HTTPException(status_code=404, detail="Distribution not found")
        if detail == "distribution_not_in_transit":
            raise HTTPException(status_code=400, detail="Distribution is not in transit")
        if detail == "distribution_item_not_found":
            raise HTTPException(status_code=404, detail="Distribution item not found")
        if detail in ("invalid_quantity",) or detail.startswith("Receive exceeds dispatched"):
            raise HTTPException(status_code=400, detail=detail)
        raise HTTPException(status_code=400, detail=detail)


@router.post(
    "/distributions/{distribution_id}/cancel",
    response_model=DataResponse[DistributionCancelled],
    dependencies=[Depends(require_permission("inventory:distribution_create"))],
)
async def cancel_distribution_endpoint(
    distribution_id: str,
    payload: DistributeCancel,
    ctx: TenantDep,
    request: Request,
):
    pin_verified_by = None
    if not ctx.user.has_role("owner"):
        pin_verified_by = await require_supervisor_approval(
            ctx,
            permission="inventory:distribution_create",
            supervisor_pin=payload.supervisor_pin,
            request=request,
        )
    try:
        result = await bridge.cancel_distribution(
            tenant_id=ctx.user.business_id,
            distribution_id=distribution_id,
            actor_id=ctx.user.user_id,
            cancel_reason=payload.cancel_reason,
            pin_verified_by=pin_verified_by,
        )
        return ok(result)
    except ValueError as e:
        detail = str(e)
        if detail == "distribution_not_found":
            raise HTTPException(status_code=404, detail="Distribution not found")
        if detail == "distribution_not_in_transit":
            raise HTTPException(status_code=400, detail="Distribution is not in transit")
        if detail == "warehouse_balance_missing":
            raise HTTPException(
                status_code=404, detail="No stock balance for a line item in the warehouse"
            )
        raise HTTPException(status_code=400, detail=detail)


@router.post(
    "/{store_id}/sync",
    response_model=DataResponse[SyncResult],
    dependencies=[Depends(require_permission("inventory:write"))],
)
async def sync_store_products(store_id: str, ctx: TenantDep):
    try:
        result = await bridge.sync_store_products(
            tenant_id=ctx.user.business_id,
            store_id=store_id,
        )
        return ok(result)
    except ValueError as e:
        detail = str(e)
        if detail == "no_warehouse":
            raise HTTPException(status_code=400, detail="No warehouse store found")
        if detail == "store_not_found":
            raise HTTPException(status_code=404, detail="Store not found")
        raise HTTPException(status_code=400, detail=detail)


@router.patch(
    "/{store_id}/min-level/{product_id}",
    response_model=DataResponse[MinStockLevelResult],
    dependencies=[Depends(require_permission("inventory:write"))],
)
async def set_min_stock_level(
    store_id: str, product_id: str, payload: SetMinStockLevel, ctx: TenantDep
):
    try:
        result = await bridge.set_min_stock_level(
            tenant_id=ctx.user.business_id,
            store_id=store_id,
            product_id=product_id,
            min_stock_level=payload.min_stock_level,
        )
        return ok(result)
    except ValueError as e:
        detail = str(e)
        if detail == "store_not_found":
            raise HTTPException(status_code=404, detail="Store not found")
        if detail == "stock_balance_not_found":
            raise HTTPException(status_code=404, detail="Stock balance not found for this product")
        raise HTTPException(status_code=400, detail=detail)


async def _actor_store_id(ctx) -> str | None:
    """Return the store the caller is assigned to, if any.

    Only users tied to a store are held to it. Owners and head-office staff
    have no store assignment and act across the tenant.
    """
    from sqlalchemy import select

    from app.identity.models import User

    result = await ctx.session.execute(
        select(User.store_id).where(User.id == UUID(ctx.user.user_id))
    )
    store_id = result.scalar_one_or_none()
    return str(store_id) if store_id else None


async def _assert_store_matches(ctx, expected_store_id: str, message: str) -> None:
    """Reject callers whose assigned store is a different one."""
    actor_store_id = await _actor_store_id(ctx)
    if actor_store_id and actor_store_id != str(expected_store_id):
        raise HTTPException(status_code=403, detail=message)


@router.post(
    "/{store_id}/transfer-requests",
    status_code=201,
    response_model=DataResponse[TransferRequestCreated],
    dependencies=[Depends(require_permission("inventory:transfer_request"))],
)
async def create_transfer_request(store_id: str, payload: TransferRequestCreate, ctx: DbTenantDep):
    await _assert_store_matches(
        ctx, store_id, "You can only request stock for your own store"
    )
    try:
        result = await bridge.create_transfer_request(
            tenant_id=ctx.user.business_id,
            item_name=payload.item_name,
            requesting_store_id=store_id,
            supplying_store_id=str(payload.supplying_store_id),
            requested_qty=payload.requested_qty,
            notes=payload.notes,
            created_by=ctx.user.user_id,
        )
        return ok(result)
    except ValueError as e:
        detail = str(e)
        if detail == "requesting_store_not_found" or detail == "supplying_store_not_found":
            raise HTTPException(status_code=404, detail="Store not found")
        if detail == "cannot_request_from_self":
            raise HTTPException(status_code=400, detail="Cannot request from the same store")
        if detail == "requesting_store_does_not_carry_item":
            raise HTTPException(
                status_code=400,
                detail=f"Your store does not carry an item called '{payload.item_name}'",
            )
        if detail == "supplying_store_does_not_carry_item":
            raise HTTPException(
                status_code=400,
                detail=f"The supplying store does not carry an item called '{payload.item_name}'",
            )
        if detail == "item_name_required":
            raise HTTPException(status_code=400, detail="Choose the item to request")
        if detail == "invalid_quantity":
            raise HTTPException(status_code=400, detail="Quantity must be greater than zero")
        raise HTTPException(status_code=400, detail=detail)


@router.get(
    "/{store_id}/transfer-requests",
    response_model=PaginatedResponse[TransferRequestDetail],
    dependencies=[Depends(require_permission("inventory:transfer_request"))],
)
async def list_transfer_requests(
    store_id: str,
    ctx: TenantDep,
    status: str | None = None,
    direction: str | None = Query(default=None, pattern="^(incoming|outgoing)$"),
    page: int = 1,
    page_size: int = 50,
):
    result = await bridge.list_transfer_requests(
        tenant_id=ctx.user.business_id,
        status=status,
        store_id=store_id,
        direction=direction,
        page=page,
        page_size=page_size,
    )
    return paginated(
        result["items"], total=result["total"], page=result["page"], page_size=result["page_size"]
    )


@router.get(
    "/transfer-requests/{request_id}",
    response_model=DataResponse[TransferRequestDetail],
    dependencies=[Depends(require_permission("inventory:transfer_request"))],
)
async def get_transfer_request(request_id: str, ctx: TenantDep):
    result = await bridge.get_transfer_request(
        tenant_id=ctx.user.business_id,
        request_id=request_id,
    )
    if not result:
        raise HTTPException(status_code=404, detail="Transfer request not found")
    return ok(result)


@router.patch(
    "/transfer-requests/{request_id}/approve",
    response_model=DataResponse[TransferRequestApproved],
    dependencies=[Depends(require_permission("inventory:transfer_approve"))],
)
async def approve_transfer_request(
    request_id: str, payload: TransferRequestApprove, ctx: DbTenantDep, request: Request
):
    existing = await bridge.get_transfer_request(
        tenant_id=ctx.user.business_id, request_id=request_id
    )
    if not existing:
        raise HTTPException(status_code=404, detail="Transfer request not found")
    if existing.get("created_by") and existing["created_by"] == ctx.user.user_id:
        raise HTTPException(
            status_code=400, detail="You cannot approve your own transfer request"
        )
    await _assert_store_matches(
        ctx,
        existing["supplying_store_id"],
        "Only staff of the supplying store can approve this transfer",
    )

    pin_verified_by = await require_supervisor_approval(
        ctx,
        permission="inventory:transfer_approve",
        supervisor_pin=payload.supervisor_pin,
        request=request,
    )

    try:
        result = await bridge.approve_transfer_request(
            tenant_id=ctx.user.business_id,
            request_id=request_id,
            approved_qty=payload.approved_qty,
            approved_by=ctx.user.user_id,
            pin_verified_by=pin_verified_by,
            notes=payload.notes,
        )
        return ok(result)
    except ValueError as e:
        detail = str(e)
        if detail == "request_not_found":
            raise HTTPException(status_code=404, detail="Transfer request not found")
        if detail.startswith("invalid_status"):
            raise HTTPException(
                status_code=400, detail="This request has already been decided"
            )
        if detail == "approved_qty_exceeds_requested":
            raise HTTPException(
                status_code=400, detail="You cannot approve more than was requested"
            )
        if detail == "approved_qty_must_be_positive":
            raise HTTPException(status_code=400, detail="Approved quantity must be greater than zero")
        if detail == "supplying_balance_not_found":
            raise HTTPException(
                status_code=400, detail="The supplying store no longer stocks this item"
            )
        if detail.startswith("insufficient_stock"):
            available = detail.rsplit("_", 1)[-1]
            raise HTTPException(
                status_code=400,
                detail=f"Not enough stock to approve. {available} available.",
            )
        raise HTTPException(status_code=400, detail=detail)


@router.patch(
    "/transfer-requests/{request_id}/reject",
    response_model=DataResponse[TransferRequestRejected],
    dependencies=[Depends(require_permission("inventory:transfer_approve"))],
)
async def reject_transfer_request(
    request_id: str, payload: TransferRequestReject, ctx: DbTenantDep, request: Request
):
    existing = await bridge.get_transfer_request(
        tenant_id=ctx.user.business_id, request_id=request_id
    )
    if not existing:
        raise HTTPException(status_code=404, detail="Transfer request not found")
    if existing.get("created_by") and existing["created_by"] == ctx.user.user_id:
        raise HTTPException(
            status_code=400, detail="Reject your own request by cancelling it, not rejecting it"
        )
    await _assert_store_matches(
        ctx,
        existing["supplying_store_id"],
        "Only staff of the supplying store can reject this transfer",
    )

    pin_verified_by = await require_supervisor_approval(
        ctx,
        permission="inventory:transfer_approve",
        supervisor_pin=payload.supervisor_pin,
        request=request,
    )

    try:
        result = await bridge.reject_transfer_request(
            tenant_id=ctx.user.business_id,
            request_id=request_id,
            rejected_by=ctx.user.user_id,
            pin_verified_by=pin_verified_by,
            rejection_reason=payload.rejection_reason,
            notes=payload.notes,
        )
        return ok(result)
    except ValueError as e:
        detail = str(e)
        if detail == "request_not_found":
            raise HTTPException(status_code=404, detail="Transfer request not found")
        if detail.startswith("invalid_status"):
            raise HTTPException(
                status_code=400, detail="This request has already been decided"
            )
        raise HTTPException(status_code=400, detail=detail)


@router.post(
    "/{store_id}/transfer-requests/{request_id}/fulfill",
    response_model=DataResponse[TransferFulfilled],
    dependencies=[Depends(require_permission("inventory:transfer_fulfill"))],
)
async def fulfill_transfer_request(
    store_id: str,
    request_id: str,
    ctx: DbTenantDep,
    request: Request,
    payload: TransferRequestFulfill | None = None,
):
    existing = await bridge.get_transfer_request(
        tenant_id=ctx.user.business_id, request_id=request_id
    )
    if not existing:
        raise HTTPException(status_code=404, detail="Transfer request not found")
    if str(existing["supplying_store_id"]) != store_id:
        raise HTTPException(
            status_code=400, detail="Only the supplying store can send this stock"
        )
    await _assert_store_matches(
        ctx,
        existing["supplying_store_id"],
        "Only staff of the supplying store can send this stock",
    )

    await require_supervisor_approval(
        ctx,
        permission="inventory:transfer_fulfill",
        supervisor_pin=payload.supervisor_pin if payload else None,
        request=request,
    )

    try:
        result = await bridge.fulfill_transfer_request(
            tenant_id=ctx.user.business_id,
            request_id=request_id,
            fulfilled_by=ctx.user.user_id,
        )
        return ok(result)
    except ValueError as e:
        detail = str(e)
        if detail == "request_not_found":
            raise HTTPException(status_code=404, detail="Transfer request not found")
        if detail.startswith("invalid_status"):
            raise HTTPException(
                status_code=400, detail="Only an approved request can be fulfilled"
            )
        if detail == "supplying_balance_not_found":
            raise HTTPException(
                status_code=400, detail="The supplying store no longer stocks this item"
            )
        if detail.startswith("insufficient_stock"):
            available = detail.rsplit("_", 1)[-1]
            raise HTTPException(
                status_code=400,
                detail=f"Not enough stock to send. {available} available.",
            )
        raise HTTPException(status_code=400, detail=detail)
