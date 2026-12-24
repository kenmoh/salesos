import csv
import io
from contextlib import asynccontextmanager
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from openpyxl import load_workbook

from app.inventory.product_import import (
    ParsedProductImportRow,
    ProductImportCapacity,
    ProductImportFileError,
    ProductImportIssue,
    ProductImportPreparation,
    ProductImportStoreNotFound,
    ProductImportValidation,
    create_product_import_row,
    parse_product_import_file,
    validate_product_import_rows,
    validate_product_import_values,
)
from app.inventory.product_import_templates import PRODUCT_IMPORT_HEADERS, generate_xlsx_template
from app.stores.sku import generate_sku, generate_unique_sku


def _csv_content(headers=PRODUCT_IMPORT_HEADERS, rows=()):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(headers)
    writer.writerows(rows)
    return output.getvalue().encode("utf-8")


def test_csv_import_parses_canonical_headers_and_preserves_source_row_numbers():
    content = _csv_content(
        rows=[
            ["Widget", "12.50", "4.25", "box", "", "", "", "3", "0", "", "", "FALSE", "FALSE"],
            ["", "", "", "", "", "", "", "", "", "", "", "", ""],
            ["Cable", "5", "", "unit", "", "", "", "0", "", "", "", "FALSE", "FALSE"],
        ]
    )

    rows = parse_product_import_file("products.csv", content)

    assert [row.source_row for row in rows] == [2, 4]
    assert rows[0].values["name"] == "Widget"
    assert rows[0].values["selling_price"] == "12.50"


def test_csv_import_rejects_unknown_or_duplicate_headers():
    with pytest.raises(ProductImportFileError, match="header"):
        parse_product_import_file("products.csv", _csv_content(headers=["name", "sku"]))

    with pytest.raises(ProductImportFileError, match="header"):
        parse_product_import_file("products.csv", _csv_content(headers=["name", "name"]))


def test_csv_import_rejects_more_than_500_nonblank_rows():
    row = ["Widget", "1", "", "", "", "", "", "", "", "", "", "", ""]
    content = _csv_content(rows=[row] * 501)

    with pytest.raises(ProductImportFileError) as error:
        parse_product_import_file("products.csv", content)

    assert error.value.status_code == 413


def test_import_rejects_uploads_over_five_megabytes():
    content = b"x" * (5 * 1024 * 1024 + 1)

    with pytest.raises(ProductImportFileError) as error:
        parse_product_import_file("products.csv", content)

    assert error.value.status_code == 413


def test_xlsx_import_flags_formula_cells_without_evaluating_them():
    workbook = load_workbook(io.BytesIO(generate_xlsx_template()))
    products = workbook["Products"]
    products.append(["Widget", 12.5, "=1+1", "unit", None, None, None, 0, 0, None, None, "FALSE", "FALSE"])
    output = io.BytesIO()
    workbook.save(output)
    workbook.close()

    rows = parse_product_import_file("products.xlsx", output.getvalue())

    assert rows[0].values["name"] == "Widget"
    assert [issue.field for issue in rows[0].issues] == ["cost_price"]


def test_import_values_apply_defaults_and_validate_decimal_and_expiry_rules():
    values, issues = validate_product_import_values(
        {
            "name": "  Widget  ",
            "selling_price": "1.239",
            "cost_price": "",
            "expiry_warning_days": "30",
            "block_sale_after_expiry": "TRUE",
        }
    )

    assert values["name"] == "Widget"
    assert str(values["cost_price"]) == "0"
    assert {issue.field for issue in issues} == {
        "selling_price",
        "expiry_warning_days",
        "block_sale_after_expiry",
    }


def test_generated_sku_uses_normalized_product_name_prefix(monkeypatch):
    monkeypatch.setattr("app.stores.sku.secrets.choice", lambda alphabet: "X")

    sku = generate_sku("  red  blue & bundle  ")

    assert sku == "RED-BLUE-BU-XXXXXXXX"


@pytest.mark.asyncio
async def test_unique_sku_checks_both_catalog_and_store_skus_and_retries(monkeypatch):
    from unittest.mock import AsyncMock

    class Result:
        def __init__(self, value):
            self.value = value

        def scalar_one_or_none(self):
            return self.value

    session = SimpleNamespace(
        execute=AsyncMock(
            side_effect=[Result(uuid4()), Result(None), Result(None)]
        )
    )
    random_values = iter("AAAAAAAA" + "BBBBBBBB")
    monkeypatch.setattr(
        "app.stores.sku.secrets.choice", lambda alphabet: next(random_values)
    )

    sku = await generate_unique_sku(session, uuid4(), "Widget")

    assert sku == "WIDGET-BBBBBBBB"
    assert session.execute.await_count == 3


def _valid_values(name="Widget", **overrides):
    values = {
        "name": name,
        "selling_price": "10.00",
        "cost_price": "4.00",
        "unit": "unit",
        "description": "",
        "category": "Food",
        "tax_names": "VAT",
        "initial_quantity": "2",
        "reorder_point": "1",
        "expiry_date": "",
        "expiry_warning_days": "",
        "block_sale_after_expiry": "FALSE",
        "auto_calc_tax": "FALSE",
    }
    values.update(overrides)
    return values


def _result(*, scalar=None, scalars=None, rows=None):
    result = SimpleNamespace()
    result.scalar_one_or_none = lambda: scalar
    result.scalars = lambda: SimpleNamespace(all=lambda: scalars or [])
    result.all = lambda: rows or []
    return result


@pytest.mark.asyncio
async def test_validation_marks_existing_and_in_file_duplicates_and_checks_capacity(monkeypatch):
    from unittest.mock import AsyncMock

    tenant_id = uuid4()
    store_id = uuid4()
    category_id = uuid4()
    tax_id = uuid4()
    session = SimpleNamespace(
        execute=AsyncMock(
            side_effect=[
                _result(scalar=store_id),
                _result(scalars=[SimpleNamespace(id=category_id, name="Food")]),
                _result(scalars=[SimpleNamespace(id=tax_id, name="VAT")]),
                _result(rows=[("Already there", "unit")]),
            ]
        )
    )
    monkeypatch.setattr(
        "app.billing.limits.product_limit_for_tenant", AsyncMock(return_value=2)
    )
    monkeypatch.setattr(
        "app.billing.limits.count_store_products", AsyncMock(return_value=1)
    )
    rows = [
        ParsedProductImportRow(2, _valid_values("Already there")),
        ParsedProductImportRow(3, _valid_values("Widget")),
        ParsedProductImportRow(4, _valid_values("widget", unit="UNIT")),
        ParsedProductImportRow(5, _valid_values("Missing price", selling_price="")),
    ]

    prepared = await validate_product_import_rows(session, tenant_id, store_id, rows)

    assert [row.status for row in prepared.validation.rows] == [
        "skipped",
        "ready",
        "skipped",
        "invalid",
    ]
    assert prepared.validation.capacity.model_dump() == {
        "limit": 2,
        "used": 1,
        "remaining": 1,
        "requested": 1,
    }
    assert prepared.validation.can_import is True
    assert prepared.rows[1]["category_id"] == category_id
    assert prepared.rows[1]["tax_ids"] == [tax_id]


@pytest.mark.asyncio
async def test_validation_rejects_a_store_outside_the_authenticated_tenant():
    from unittest.mock import AsyncMock

    session = SimpleNamespace(execute=AsyncMock(return_value=_result(scalar=None)))

    with pytest.raises(ProductImportStoreNotFound):
        await validate_product_import_rows(session, uuid4(), uuid4(), [])

    session.execute.assert_awaited_once()


class _FakeSession:
    def __init__(self):
        self.added = []
        self.commits = 0
        self.rollbacks = 0

    def add(self, row):
        self.added.append(row)

    async def flush(self):
        for row in self.added:
            if getattr(row, "id", None) is None:
                row.id = uuid4()

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        self.rollbacks += 1


class _FakeServiceDatabase:
    def __init__(self, session):
        self.fake_session = session

    @asynccontextmanager
    async def session(self):
        try:
            yield self.fake_session
        except Exception:
            await self.fake_session.rollback()
            raise


@pytest.mark.asyncio
async def test_product_import_row_commits_product_link_and_opening_stock_together(monkeypatch):
    from unittest.mock import AsyncMock

    from app.catalog.models import Product
    from app.inventory.models import StockAdjustment, StockBalance, StockMovement
    from app.stores.models import StoreProduct

    fake_session = _FakeSession()
    monkeypatch.setattr(
        "app.common.bridge._get_sdb",
        lambda service: _FakeServiceDatabase(fake_session),
    )
    monkeypatch.setattr(
        "app.stores.sku.generate_unique_sku",
        AsyncMock(return_value="WIDGET-12345678"),
    )

    product_id, sku = await create_product_import_row(
        tenant_id=uuid4(),
        store_id=uuid4(),
        actor_id=uuid4(),
        values={
            "name": "Widget",
            "description": "",
            "unit": "unit",
            "cost_price": Decimal("4.00"),
            "selling_price": Decimal("10.00"),
            "reorder_point": 1,
            "expiry_date": None,
            "expiry_warning_days": None,
            "block_sale_after_expiry": False,
            "auto_calc_tax": False,
            "initial_quantity": Decimal("2"),
        },
        category_id=None,
        tax_ids=[],
    )

    assert isinstance(product_id, type(uuid4()))
    assert sku == "WIDGET-12345678"
    assert [type(row) for row in fake_session.added] == [
        Product,
        StoreProduct,
        StockBalance,
        StockAdjustment,
        StockMovement,
    ]
    assert fake_session.commits == 1
    assert fake_session.rollbacks == 0


def _request_app(context):
    app = FastAPI()
    from app.core.dependencies import get_tenant_context, get_tenant_db_context
    from app.inventory.routes import router

    app.include_router(router)

    async def override_context():
        yield context

    app.dependency_overrides[get_tenant_context] = override_context
    app.dependency_overrides[get_tenant_db_context] = override_context
    return app


def _tenant_context():
    from app.core.dependencies import TenantContext, TokenData

    user = TokenData(
        {
            "sub": str(uuid4()),
            "bid": str(uuid4()),
            "role": "admin",
            "perms": ["inventory:write"],
            "jti": str(uuid4()),
            "exp": 9999999999,
        }
    )
    return TenantContext(user=user, session=SimpleNamespace())


@pytest.mark.asyncio
async def test_preview_endpoint_accepts_sample_upload_and_returns_validation(monkeypatch):
    from unittest.mock import AsyncMock

    from app.inventory import routes

    context = _tenant_context()
    store_id = uuid4()
    validation = ProductImportValidation(
        rows=[],
        capacity=ProductImportCapacity(limit=5, used=0, remaining=5, requested=1),
        can_import=True,
    )
    monkeypatch.setattr(
        routes,
        "validate_product_import_rows",
        AsyncMock(return_value=ProductImportPreparation(validation, [])),
    )
    content = _csv_content(rows=[list(_valid_values().values())])
    app = _request_app(context)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            f"/inventory/{store_id}/products/import/preview",
            files={"file": ("products.csv", content, "text/csv")},
        )

    assert response.status_code == 200
    assert response.json()["data"]["capacity"]["requested"] == 1


@pytest.mark.asyncio
async def test_validate_endpoint_rechecks_edited_rows_and_rejects_client_skus(monkeypatch):
    from unittest.mock import AsyncMock

    from app.inventory import routes

    context = _tenant_context()
    store_id = uuid4()
    validation = ProductImportValidation(
        rows=[],
        capacity=ProductImportCapacity(limit=5, used=0, remaining=5, requested=1),
        can_import=True,
    )
    validate_rows = AsyncMock(
        return_value=ProductImportPreparation(validation, [])
    )
    monkeypatch.setattr(routes, "validate_product_import_rows", validate_rows)
    app = _request_app(context)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        invalid = await client.post(
            f"/inventory/{store_id}/products/import/validate",
            json={"rows": [{"source_row": 2, **_valid_values(), "sku": "CLIENT-SKU"}]},
        )
        valid = await client.post(
            f"/inventory/{store_id}/products/import/validate",
            json={"rows": [{"source_row": 2, **_valid_values(selling_price="12.50")}]},
        )

    assert invalid.status_code == 422
    assert valid.status_code == 200
    validate_rows.assert_awaited_once()


@pytest.mark.asyncio
async def test_import_endpoint_blocks_full_batch_before_creating_any_rows(monkeypatch):
    from unittest.mock import AsyncMock

    from app.inventory import routes

    context = _tenant_context()
    store_id = uuid4()
    validation = ProductImportValidation(
        rows=[],
        capacity=ProductImportCapacity(limit=1, used=1, remaining=0, requested=1),
        can_import=False,
    )
    monkeypatch.setattr(
        routes,
        "validate_product_import_rows",
        AsyncMock(return_value=ProductImportPreparation(validation, [])),
    )
    create_row = AsyncMock()
    monkeypatch.setattr(routes, "create_product_import_row", create_row)
    app = _request_app(context)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            f"/inventory/{store_id}/products/import",
            json={"rows": [{"source_row": 2, **_valid_values()}]},
        )

    assert response.status_code == 402
    create_row.assert_not_awaited()


@pytest.mark.asyncio
async def test_import_stream_reports_created_failed_skipped_and_complete(monkeypatch):
    from unittest.mock import AsyncMock

    from app.inventory import routes

    product_id = uuid4()
    prepared = ProductImportPreparation(
        validation=ProductImportValidation(
            rows=[],
            capacity=ProductImportCapacity(limit=None, used=0, remaining=None, requested=1),
            can_import=True,
        ),
        rows=[
            {
                "source_row": 2,
                "values": _valid_values(),
                "issues": [],
                "status": "ready",
                "message": None,
                "category_id": None,
                "tax_ids": [],
            },
            {
                "source_row": 3,
                "values": _valid_values("Bad"),
                "issues": [ProductImportIssue(field="name", message="invalid")],
                "status": "invalid",
                "message": None,
                "category_id": None,
                "tax_ids": [],
            },
            {
                "source_row": 4,
                "values": _valid_values("Duplicate"),
                "issues": [],
                "status": "skipped",
                "message": "duplicate",
                "category_id": None,
                "tax_ids": [],
            },
        ],
    )
    monkeypatch.setattr(
        routes,
        "create_product_import_row",
        AsyncMock(return_value=(product_id, "WIDGET-12345678")),
    )
    monkeypatch.setattr(routes, "finish_product_import_row", AsyncMock())

    chunks = [
        chunk
        async for chunk in routes._product_import_stream(
            prepared,
            tenant_id=uuid4(),
            store_id=uuid4(),
            actor_id=uuid4(),
            role="admin",
        )
    ]
    events = [__import__("json").loads(chunk) for chunk in chunks]

    assert [event["event"] for event in events] == [
        "started",
        "creating",
        "created",
        "failed",
        "skipped",
        "complete",
    ]
    assert events[-1]["created"] == 1
    assert events[-1]["failed"] == 1
    assert events[-1]["skipped"] == 1