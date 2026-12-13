import csv
import io
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.core.dependencies import (
    TenantContext,
    TokenData,
    get_tenant_context,
    get_tenant_db_context,
)
from app.inventory.product_import_templates import (
    PRODUCT_IMPORT_FIELDS,
    generate_csv_template,
    generate_xlsx_template,
)
from app.inventory.routes import router

EXPECTED_HEADERS = [
    "name",
    "selling_price",
    "cost_price",
    "unit",
    "description",
    "category",
    "tax_names",
    "initial_quantity",
    "reorder_point",
    "expiry_date",
    "expiry_warning_days",
    "block_sale_after_expiry",
    "auto_calc_tax",
]


def test_csv_template_uses_canonical_headers_without_sku():
    content = generate_csv_template()

    rows = list(csv.reader(io.StringIO(content.decode("utf-8-sig"))))

    assert rows == [EXPECTED_HEADERS]
    assert all(field.header in EXPECTED_HEADERS for field in PRODUCT_IMPORT_FIELDS)


def test_xlsx_template_has_products_and_instructions_sheets():
    from openpyxl import load_workbook

    workbook = load_workbook(io.BytesIO(generate_xlsx_template()), read_only=True)

    assert workbook.sheetnames == ["Products", "Instructions"]
    assert list(next(workbook["Products"].iter_rows(values_only=True))) == EXPECTED_HEADERS
    instruction_rows = list(workbook["Instructions"].iter_rows(values_only=True))
    assert instruction_rows[0] == (
        "Header",
        "Required",
        "Type and validation",
        "Blank value",
        "Accepted values",
    )
    assert len(instruction_rows) == len(EXPECTED_HEADERS) + 1
    workbook.close()


def _context(*, permissions, session):
    user = TokenData(
        {
            "sub": str(uuid4()),
            "bid": str(uuid4()),
            "role": "admin",
            "perms": permissions,
            "jti": str(uuid4()),
            "exp": 9999999999,
        }
    )
    return TenantContext(user=user, session=session)


async def _get_template_response(context):
    app = FastAPI()
    app.include_router(router)

    async def override_context():
        yield context

    app.dependency_overrides[get_tenant_context] = override_context
    app.dependency_overrides[get_tenant_db_context] = override_context

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.get("/inventory/product-import/templates")


def _template_rows_result(rows):
    return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: rows))


def _tenant_settings_result(settings):
    return SimpleNamespace(scalar_one_or_none=lambda: settings)


@pytest.mark.asyncio
async def test_template_endpoint_returns_urls_and_currency_guide():
    from unittest.mock import AsyncMock

    session = SimpleNamespace(
        execute=AsyncMock(
            side_effect=[
                _template_rows_result(
                    [
                        SimpleNamespace(format="csv", url="https://cdn.test/products.csv"),
                        SimpleNamespace(format="xlsx", url="https://cdn.test/products.xlsx"),
                    ]
                ),
                _tenant_settings_result('{"currency":"USD"}'),
            ]
        )
    )

    response = await _get_template_response(
        _context(permissions=["inventory:write"], session=session)
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["csv_url"] == "https://cdn.test/products.csv"
    assert data["xlsx_url"] == "https://cdn.test/products.xlsx"
    assert data["currency_code"] == "USD"
    assert [field["header"] for field in data["fields"]] == EXPECTED_HEADERS
    selling_price = next(field for field in data["fields"] if field["header"] == "selling_price")
    assert selling_price["required"] is True
    assert "USD" in selling_price["accepted_values"]


@pytest.mark.asyncio
async def test_template_endpoint_returns_503_until_both_urls_are_configured():
    from unittest.mock import AsyncMock

    session = SimpleNamespace(
        execute=AsyncMock(
            return_value=_template_rows_result(
                [SimpleNamespace(format="csv", url="https://cdn.test/products.csv")]
            )
        )
    )

    response = await _get_template_response(
        _context(permissions=["inventory:write"], session=session)
    )

    assert response.status_code == 503
    assert session.execute.await_count == 1


@pytest.mark.asyncio
async def test_template_endpoint_requires_inventory_write_permission():
    from unittest.mock import AsyncMock

    session = SimpleNamespace(execute=AsyncMock())

    response = await _get_template_response(_context(permissions=[], session=session))

    assert response.status_code == 403
    session.execute.assert_not_awaited()


def test_release_uploader_uploads_public_raw_template_assets(monkeypatch):
    from unittest.mock import Mock

    from scripts import upload_product_import_templates as uploader

    monkeypatch.setattr(
        uploader,
        "get_common_settings",
        lambda: SimpleNamespace(
            cloudinary_cloud_name="cloud",
            cloudinary_api_key="key",
            cloudinary_api_secret="secret",
        ),
    )
    cloudinary_config = Mock()
    upload = Mock(
        side_effect=[
            {"secure_url": "https://cdn.test/products.csv"},
            {"secure_url": "https://cdn.test/products.xlsx"},
        ]
    )
    monkeypatch.setattr(uploader.cloudinary, "config", cloudinary_config)
    monkeypatch.setattr(uploader.cloudinary.uploader, "upload", upload)

    urls = uploader.upload_product_import_templates()

    assert urls == {
        "csv": "https://cdn.test/products.csv",
        "xlsx": "https://cdn.test/products.xlsx",
    }
    assert [call.kwargs["resource_type"] for call in upload.call_args_list] == ["raw", "raw"]
    assert [call.kwargs["public_id"] for call in upload.call_args_list] == [
        "storeflow/product-import-templates/products.csv",
        "storeflow/product-import-templates/products.xlsx",
    ]


@pytest.mark.asyncio
async def test_release_uploader_upserts_template_urls_by_format():
    from unittest.mock import AsyncMock

    from sqlalchemy.dialects import postgresql

    from scripts.upload_product_import_templates import upsert_template_urls

    session = SimpleNamespace(execute=AsyncMock(), commit=AsyncMock())

    await upsert_template_urls(
        session,
        {
            "csv": "https://cdn.test/products.csv",
            "xlsx": "https://cdn.test/products.xlsx",
        },
    )

    statement = session.execute.await_args.args[0]
    sql = str(statement.compile(dialect=postgresql.dialect()))
    assert "ON CONFLICT (format) DO UPDATE" in sql
    assert "url = excluded.url" in sql
    session.commit.assert_awaited_once()