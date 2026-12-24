import csv
import io
import re
import zipfile
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import PurePath
from typing import Any
from uuid import UUID

from openpyxl import load_workbook
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.catalog.models import Category, Product
from app.inventory.product_import_templates import PRODUCT_IMPORT_HEADERS
from app.stores.models import Store, StoreProduct
from app.taxes.models import Tax

MAX_IMPORT_FILE_BYTES = 5 * 1024 * 1024
MAX_EXPANDED_WORKBOOK_BYTES = 25 * 1024 * 1024
MAX_IMPORT_ROWS = 500
_DECIMAL_RE = re.compile(r"^\d+(?:\.\d{1,2})?$")
_INTEGER_RE = re.compile(r"^\d+$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_BOOLEAN_VALUES = {"true": True, "false": False}
_MAX_PRICE = Decimal("9999999999999.99")
_MAX_QUANTITY = Decimal("9999999999.99")
_MAX_INTEGER = 2_147_483_647


class ProductImportFileError(ValueError):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


class ProductImportStoreNotFound(ValueError):
    pass


class ProductImportIssue(BaseModel):
    field: str
    message: str


ImportScalar = str | int | float | bool | Decimal | None


class ProductImportRowInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_row: int = Field(ge=2)
    name: ImportScalar = None
    selling_price: ImportScalar = None
    cost_price: ImportScalar = None
    unit: ImportScalar = None
    description: ImportScalar = None
    category: ImportScalar = None
    tax_names: ImportScalar = None
    initial_quantity: ImportScalar = None
    reorder_point: ImportScalar = None
    expiry_date: ImportScalar = None
    expiry_warning_days: ImportScalar = None
    block_sale_after_expiry: ImportScalar = None
    auto_calc_tax: ImportScalar = None

    def import_values(self) -> dict[str, ImportScalar]:
        return self.model_dump(exclude={"source_row"})


class ProductImportValidationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rows: list[ProductImportRowInput] = Field(min_length=1, max_length=MAX_IMPORT_ROWS)


class ProductImportRowResult(BaseModel):
    source_row: int
    values: dict[str, Any]
    issues: list[ProductImportIssue]
    status: str
    message: str | None = None


class ProductImportCapacity(BaseModel):
    limit: int | None
    used: int
    remaining: int | None
    requested: int


class ProductImportValidation(BaseModel):
    rows: list[ProductImportRowResult]
    capacity: ProductImportCapacity
    can_import: bool


@dataclass(frozen=True)
class ProductImportPreparation:
    validation: ProductImportValidation
    rows: list[dict[str, Any]]


@dataclass(frozen=True)
class ParsedProductImportRow:
    source_row: int
    values: dict[str, Any]
    issues: tuple[ProductImportIssue, ...] = ()


def _validate_headers(headers: list[Any]) -> list[str]:
    normalized = [value if isinstance(value, str) else "" for value in headers]
    if (
        len(normalized) != len(PRODUCT_IMPORT_HEADERS)
        or len(set(normalized)) != len(normalized)
        or set(normalized) != set(PRODUCT_IMPORT_HEADERS)
    ):
        raise ProductImportFileError(
            "Invalid product import headers. Download the current template and use each canonical header once."
        )
    return normalized


def _xlsx_cell_value(cell) -> Any:
    value = cell.value
    if value is None:
        return None
    if isinstance(value, (datetime, date)):
        return value.isoformat()[:10]
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    return value


def _parse_csv(content: bytes) -> list[ParsedProductImportRow]:
    try:
        source = content.decode("utf-8-sig")
        reader = csv.reader(io.StringIO(source, newline=""), strict=True)
        headers = _validate_headers(next(reader, []))
        rows = []
        for source_row, cells in enumerate(reader, start=2):
            if not cells or all(not cell.strip() for cell in cells):
                continue
            if len(cells) > len(headers) and any(cell.strip() for cell in cells[len(headers) :]):
                raise ProductImportFileError(
                    f"Row {source_row} has values outside the canonical columns."
                )
            rows.append(
                ParsedProductImportRow(
                    source_row=source_row,
                    values={
                        header: cells[index] if index < len(cells) else None
                        for index, header in enumerate(headers)
                    },
                )
            )
            if len(rows) > MAX_IMPORT_ROWS:
                raise ProductImportFileError(
                    f"Product import files may contain at most {MAX_IMPORT_ROWS} data rows.",
                    status_code=413,
                )
        return rows
    except UnicodeDecodeError as exc:
        raise ProductImportFileError("CSV files must use UTF-8 encoding.") from exc
    except csv.Error as exc:
        raise ProductImportFileError("The CSV file is malformed.") from exc


def _parse_xlsx(content: bytes) -> list[ParsedProductImportRow]:
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            if sum(item.file_size for item in archive.infolist()) > MAX_EXPANDED_WORKBOOK_BYTES:
                raise ProductImportFileError(
                    "Expanded Excel workbooks may not exceed 25 MB.", status_code=413
                )
    except zipfile.BadZipFile as exc:
        raise ProductImportFileError("The Excel workbook is malformed.") from exc

    try:
        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=False)
    except Exception as exc:
        raise ProductImportFileError("The Excel workbook is malformed or unsupported.") from exc

    try:
        if "Products" not in workbook.sheetnames:
            raise ProductImportFileError("The Excel workbook must contain a Products sheet.")
        sheet = workbook["Products"]
        header_cells = next(sheet.iter_rows(min_row=1, max_row=1), ())
        headers = _validate_headers([cell.value for cell in header_cells])
        rows = []
        for source_row, cells in enumerate(sheet.iter_rows(min_row=2), start=2):
            if not cells or all(
                cell.value is None
                or (isinstance(cell.value, str) and not cell.value.strip())
                for cell in cells
            ):
                continue
            if len(cells) > len(headers) and any(
                cell.value is not None for cell in cells[len(headers) :]
            ):
                raise ProductImportFileError(
                    f"Row {source_row} has values outside the canonical columns."
                )

            values = {}
            issues = []
            for index, header in enumerate(headers):
                cell = cells[index] if index < len(cells) else None
                if cell is not None and cell.data_type == "f":
                    values[header] = None
                    issues.append(
                        ProductImportIssue(
                            field=header,
                            message="Formula cells are not allowed. Replace this with a fixed value.",
                        )
                    )
                else:
                    values[header] = _xlsx_cell_value(cell) if cell is not None else None
            rows.append(ParsedProductImportRow(source_row, values, tuple(issues)))
            if len(rows) > MAX_IMPORT_ROWS:
                raise ProductImportFileError(
                    f"Product import files may contain at most {MAX_IMPORT_ROWS} data rows.",
                    status_code=413,
                )
        return rows
    finally:
        workbook.close()


def parse_product_import_file(filename: str | None, content: bytes) -> list[ParsedProductImportRow]:
    if len(content) > MAX_IMPORT_FILE_BYTES:
        raise ProductImportFileError("Product import files may not exceed 5 MB.", status_code=413)
    suffix = PurePath(filename or "").suffix.lower()
    if suffix == ".csv":
        return _parse_csv(content)
    if suffix == ".xlsx":
        return _parse_xlsx(content)
    raise ProductImportFileError("Only comma-delimited CSV and modern XLSX files are supported.", 415)


def _as_text(value: Any) -> str | None:
    if value is None:
        return None
    return value if isinstance(value, str) else None


def _decimal_value(
    value: Any,
    field: str,
    issues: list[ProductImportIssue],
    *,
    maximum: Decimal,
) -> Decimal | None:
    text = str(value).strip() if value is not None else ""
    if not text or not _DECIMAL_RE.fullmatch(text):
        issues.append(
            ProductImportIssue(
                field=field,
                message="Enter a nonnegative decimal with no more than two decimal places.",
            )
        )
        return None
    try:
        number = Decimal(text)
    except InvalidOperation:
        issues.append(ProductImportIssue(field=field, message="Enter a valid decimal value."))
        return None
    if number > maximum:
        issues.append(
            ProductImportIssue(field=field, message=f"Value may not exceed {maximum:.2f}.")
        )
        return None
    return number


def _integer_value(
    value: Any,
    field: str,
    issues: list[ProductImportIssue],
    *,
    maximum: int | None = None,
) -> int | None:
    text = str(value).strip() if value is not None else ""
    if not text or not _INTEGER_RE.fullmatch(text):
        issues.append(ProductImportIssue(field=field, message="Enter a nonnegative whole number."))
        return None
    number = int(text)
    if maximum is not None and number > maximum:
        issues.append(
            ProductImportIssue(field=field, message=f"Enter a whole number from 0 to {maximum}.")
        )
        return None
    return number


def _boolean_value(value: Any, field: str, issues: list[ProductImportIssue]) -> bool | None:
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower() if value is not None else ""
    if text in _BOOLEAN_VALUES:
        return _BOOLEAN_VALUES[text]
    issues.append(
        ProductImportIssue(field=field, message="Enter TRUE or FALSE.")
    )
    return None


def validate_product_import_values(
    raw_values: dict[str, Any],
    parser_issues: tuple[ProductImportIssue, ...] | list[ProductImportIssue] = (),
) -> tuple[dict[str, Any], list[ProductImportIssue]]:
    values = dict(raw_values)
    issues = list(parser_issues)
    formula_fields = {issue.field for issue in parser_issues}

    def add_issue(field: str, message: str) -> None:
        issues.append(ProductImportIssue(field=field, message=message))

    name = _as_text(values.get("name"))
    if "name" not in formula_fields:
        name = name.strip() if name else ""
        if not name:
            add_issue("name", "Product name is required.")
        elif len(name) > 200:
            add_issue("name", "Product name may not exceed 200 characters.")
        values["name"] = name

    for field in ("selling_price", "cost_price", "initial_quantity"):
        if field in formula_fields:
            continue
        raw = values.get(field)
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            if field == "selling_price":
                add_issue(field, "Selling price is required.")
                continue
            values[field] = Decimal("0")
            continue
        values[field] = _decimal_value(
            raw,
            field,
            issues,
            maximum=_MAX_QUANTITY if field == "initial_quantity" else _MAX_PRICE,
        )

    text_fields = {
        "unit": ("unit", 20),
        "description": ("", 1000),
        "category": (None, 80),
        "tax_names": (None, None),
    }
    for field, (default, maximum) in text_fields.items():
        if field in formula_fields:
            continue
        raw = values.get(field)
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            values[field] = default
            continue
        text = _as_text(raw)
        if text is None:
            add_issue(field, "Enter text for this field.")
            continue
        text = text.strip() if field != "description" else text
        if maximum is not None and len(text) > maximum:
            add_issue(field, f"This field may not exceed {maximum} characters.")
        if field == "tax_names":
            tax_names = [name.strip() for name in text.split("|") if name.strip()]
            if any(len(name) > 50 for name in tax_names):
                add_issue(field, "Each tax name may not exceed 50 characters.")
            values[field] = "|".join(tax_names)
        else:
            values[field] = text

    for field in ("reorder_point", "expiry_warning_days"):
        if field in formula_fields:
            continue
        raw = values.get(field)
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            values[field] = None if field == "expiry_warning_days" else 0
            continue
        values[field] = _integer_value(
            raw,
            field,
            issues,
            maximum=(
                3650
                if field == "expiry_warning_days"
                else _MAX_INTEGER
            ),
        )

    if "expiry_date" not in formula_fields:
        raw_expiry = values.get("expiry_date")
        if raw_expiry is None or (isinstance(raw_expiry, str) and not raw_expiry.strip()):
            values["expiry_date"] = None
        else:
            text = str(raw_expiry).strip()
            try:
                if not _DATE_RE.fullmatch(text):
                    raise ValueError
                values["expiry_date"] = date.fromisoformat(text)
            except ValueError:
                add_issue("expiry_date", "Enter a date in YYYY-MM-DD format.")

    for field in ("block_sale_after_expiry", "auto_calc_tax"):
        if field in formula_fields:
            continue
        raw = values.get(field)
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            values[field] = field == "auto_calc_tax" and False
            continue
        values[field] = _boolean_value(raw, field, issues)

    if (
        values.get("expiry_warning_days") is not None
        and values.get("expiry_date") is None
        and "expiry_warning_days" not in formula_fields
    ):
        add_issue("expiry_warning_days", "Expiry warning days require an expiry date.")
    if values.get("block_sale_after_expiry") is True and values.get("expiry_date") is None:
        add_issue("block_sale_after_expiry", "An expiry date is required when sale blocking is enabled.")

    return values, issues


def _name_key(name: str) -> str:
    return name.strip().casefold()


async def validate_product_import_rows(
    session,
    tenant_id: UUID,
    store_id: UUID,
    rows: list[ParsedProductImportRow | ProductImportRowInput],
) -> ProductImportPreparation:
    from app.billing.limits import count_store_products, product_limit_for_tenant

    tenant = UUID(str(tenant_id))
    store = UUID(str(store_id))
    store_result = await session.execute(
        select(Store.id).where(Store.id == store, Store.tenant_id == tenant)
    )
    if store_result.scalar_one_or_none() is None:
        raise ProductImportStoreNotFound("store_not_found")

    categories = (
        await session.execute(
            select(Category).where(Category.tenant_id == tenant, Category.store_id == store)
        )
    ).scalars().all()
    category_index: dict[str, list[Category]] = {}
    for category in categories:
        category_index.setdefault(_name_key(category.name), []).append(category)

    taxes = (
        await session.execute(
            select(Tax).where(Tax.tenant_id == tenant, Tax.is_active == True)  # noqa: E712
        )
    ).scalars().all()
    tax_index: dict[str, list[Tax]] = {}
    for tax in taxes:
        tax_index.setdefault(_name_key(tax.name), []).append(tax)

    existing_result = await session.execute(
        select(StoreProduct.name, Product.unit)
        .join(Product, Product.id == StoreProduct.product_id)
        .where(
            StoreProduct.tenant_id == tenant,
            StoreProduct.store_id == store,
            Product.tenant_id == tenant,
        )
    )
    existing_keys = {
        (_name_key(name), _name_key(unit)) for name, unit in existing_result.all()
    }

    analyzed_rows = []
    seen_keys = set()
    requested = 0
    for parsed in rows:
        if isinstance(parsed, ParsedProductImportRow):
            source_row = parsed.source_row
            raw_values = parsed.values
            parser_issues = parsed.issues
        else:
            source_row = parsed.source_row
            raw_values = parsed.import_values()
            parser_issues = ()
        values, issues = validate_product_import_values(raw_values, parser_issues)

        category_id = None
        category_name = values.get("category")
        if category_name and "category" not in {issue.field for issue in issues}:
            matches = category_index.get(_name_key(category_name), [])
            if len(matches) != 1:
                issues.append(
                    ProductImportIssue(
                        field="category",
                        message=("Category name is ambiguous in this store." if matches else "Category not found in this store."),
                    )
                )
            else:
                category_id = matches[0].id

        tax_ids = []
        tax_names = values.get("tax_names")
        if tax_names and "tax_names" not in {issue.field for issue in issues}:
            for tax_name in tax_names.split("|"):
                matches = tax_index.get(_name_key(tax_name), [])
                if len(matches) != 1:
                    issues.append(
                        ProductImportIssue(
                            field="tax_names",
                            message=(f"Tax name '{tax_name}' is ambiguous." if matches else f"Active tax '{tax_name}' was not found."),
                        )
                    )
                elif matches[0].id not in tax_ids:
                    tax_ids.append(matches[0].id)

        row_status = "invalid"
        message = None
        if not issues:
            key = (_name_key(values["name"]), _name_key(values["unit"]))
            if key in existing_keys:
                row_status = "skipped"
                message = "A product with this name and unit already exists in the selected store."
            elif key in seen_keys:
                row_status = "skipped"
                message = "An earlier valid row has the same product name and unit."
            else:
                row_status = "ready"
                seen_keys.add(key)
                requested += 1
        analyzed_rows.append(
            {
                "source_row": source_row,
                "values": values,
                "issues": issues,
                "status": row_status,
                "message": message,
                "category_id": category_id,
                "tax_ids": tax_ids,
            }
        )

    limit = await product_limit_for_tenant(str(tenant), session=session)
    used = await count_store_products(str(tenant), str(store), session)
    remaining = None if limit is None else max(limit - used, 0)
    capacity = ProductImportCapacity(
        limit=limit,
        used=used,
        remaining=remaining,
        requested=requested,
    )
    can_import = requested > 0 and (remaining is None or requested <= remaining)
    result_rows = [
        ProductImportRowResult(
            source_row=row["source_row"],
            values=row["values"],
            issues=row["issues"],
            status=row["status"],
            message=row["message"],
        )
        for row in analyzed_rows
    ]
    return ProductImportPreparation(
        validation=ProductImportValidation(
            rows=result_rows, capacity=capacity, can_import=can_import
        ),
        rows=analyzed_rows,
    )


async def create_product_import_row(
    *,
    tenant_id: UUID,
    store_id: UUID,
    actor_id: UUID,
    values: dict[str, Any],
    category_id: UUID | None,
    tax_ids: list[UUID],
) -> tuple[UUID, str]:
    from app.catalog.ids import new_product_public_id
    from app.inventory.models import StockAdjustment, StockBalance, StockMovement
    from app.stores.sku import generate_unique_sku

    from app.common.bridge import _get_sdb

    tenant = UUID(str(tenant_id))
    store = UUID(str(store_id))
    async with _get_sdb("catalog").session() as session:
        sku = await generate_unique_sku(session, tenant, values["name"])
        product = Product(
            tenant_id=tenant,
            public_id=new_product_public_id(),
            name=values["name"],
            sku=sku,
            description=values["description"],
            category_id=category_id,
            unit=values["unit"],
            cost_price=values["cost_price"],
            selling_price=values["selling_price"],
            tax_ids=[str(tax_id) for tax_id in tax_ids],
            reorder_point=values["reorder_point"],
            expiry_date=values["expiry_date"],
            expiry_warning_days=values["expiry_warning_days"],
            block_sale_after_expiry=values["block_sale_after_expiry"],
            auto_calc_tax=values["auto_calc_tax"],
            status="active",
        )
        session.add(product)
        await session.flush()
        session.add(
            StoreProduct(
                tenant_id=tenant,
                store_id=store,
                product_id=product.id,
                name=values["name"],
                sku=sku,
                selling_price=values["selling_price"],
                cost_price=values["cost_price"],
                tax_id=tax_ids[0] if tax_ids else None,
                reorder_point=values["reorder_point"],
                status="active",
                auto_calc_tax=values["auto_calc_tax"],
            )
        )
        quantity = values["initial_quantity"]
        unit_cost = values["cost_price"] if values["cost_price"] else None
        session.add(
            StockBalance(
                tenant_id=tenant,
                product_id=product.id,
                store_id=store,
                qty=quantity,
                reserved_qty=Decimal("0"),
                min_stock_level=Decimal("0"),
                unit_cost=unit_cost,
            )
        )
        if quantity > 0:
            adjustment = StockAdjustment(
                tenant_id=tenant,
                product_id=product.id,
                store_id=store,
                reason="initial_stock",
                qty_change=quantity,
                unit_cost=unit_cost,
                notes="Initial stock from bulk product import",
                created_by=actor_id,
            )
            session.add(adjustment)
            await session.flush()
            session.add(
                StockMovement(
                    tenant_id=tenant,
                    product_id=product.id,
                    store_id=store,
                    movement_type="adjustment",
                    qty_change=quantity,
                    balance_before=Decimal("0"),
                    balance_after=quantity,
                    reference_type="adjustment",
                    reference_id=adjustment.id,
                    reason="initial_stock",
                    unit_cost=unit_cost,
                    notes="Initial stock from bulk product import",
                    created_by=actor_id,
                )
            )
        await session.commit()
        product_id = product.id

    return product_id, sku


async def finish_product_import_row(
    *, tenant_id: UUID, store_id: UUID, product_id: UUID
) -> None:
    import logging

    from app.common import bridge
    from app.core.config import settings

    logger = logging.getLogger(__name__)
    try:
        from app.catalog.cloudinary_upload import upload_qr_png
        from app.catalog.qr import build_product_qr_url, generate_qr_png

        qr_payload = build_product_qr_url(
            base_url=settings.api_base_url,
            store_id=str(store_id),
            product_id=str(product_id),
        )
        upload = upload_qr_png(
            tenant_id=str(tenant_id),
            product_id=str(product_id),
            png_bytes=generate_qr_png(qr_payload, box_size=5, border=2),
        )
        if upload.get("url"):
            async with bridge._get_sdb("catalog").session() as session:
                product = await session.get(Product, product_id)
                if product:
                    product.qr_url = upload["url"]
                    product.qr_asset_id = upload.get("public_id")
                    product.qr_payload = qr_payload
                    await session.commit()
    except Exception:
        logger.exception("QR generation failed for imported product %s", product_id)

    try:
        await bridge.cache.delete_pattern(
            f"sf:cache:store_products:list:{tenant_id}:{store_id}*"
        )
        await bridge.scope_bump(tenant_id, store_id, (bridge.CATALOG,))
    except Exception:
        logger.exception("Cache invalidation failed for imported product %s", product_id)