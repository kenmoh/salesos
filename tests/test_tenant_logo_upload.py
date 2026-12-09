import io
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import UploadFile

from app.catalog import cloudinary_upload
from app.stores import routes_sync


@pytest.mark.asyncio
async def test_upload_business_logo_uses_live_cloudinary_configuration(monkeypatch):
    monkeypatch.setattr(cloudinary_upload, "_configured", False)
    monkeypatch.setattr(
        cloudinary_upload,
        "get_common_settings",
        lambda: SimpleNamespace(
            cloudinary_cloud_name="test-cloud",
            cloudinary_api_key="test-key",
            cloudinary_api_secret="test-secret",
        ),
    )
    monkeypatch.setattr("cloudinary.config", Mock())
    upload = Mock(return_value={"secure_url": "https://cdn.example.com/new-logo.png"})
    monkeypatch.setattr("cloudinary.uploader.upload", upload)

    tenant = SimpleNamespace(
        business_name="Test business",
        business_description="",
        owner_phone="",
        account_number="",
        account_name="",
        bank_name="",
        settings=json.dumps({"logo_url": "https://cdn.example.com/old-logo.png"}),
    )
    result = SimpleNamespace(scalar_one_or_none=lambda: tenant)
    session = SimpleNamespace(
        execute=AsyncMock(return_value=result),
        flush=AsyncMock(),
    )
    ctx = SimpleNamespace(
        session=session,
        user=SimpleNamespace(business_id="tenant-123"),
    )
    image = UploadFile(filename="logo.png", file=io.BytesIO(b"new image"))

    await routes_sync.upload_business_logo(ctx=ctx, file=image)

    upload.assert_called_once_with(
        b"new image",
        public_id="storeflow/tenant-123/logo",
        resource_type="image",
        overwrite=True,
    )
    assert json.loads(tenant.settings)["logo_url"] == "https://cdn.example.com/new-logo.png"
    session.flush.assert_awaited_once()