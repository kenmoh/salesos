import asyncio

import cloudinary
import cloudinary.uploader
from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.common.db.session import SessionLocal
from app.common.settings import get_common_settings
from app.inventory.models import ProductImportTemplate
from app.inventory.product_import_templates import generate_template_assets


def upload_product_import_templates() -> dict[str, str]:
    settings = get_common_settings()
    if not (
        settings.cloudinary_cloud_name
        and settings.cloudinary_api_key
        and settings.cloudinary_api_secret
    ):
        raise RuntimeError("Cloudinary credentials are required to upload product templates")

    cloudinary.config(
        cloud_name=settings.cloudinary_cloud_name,
        api_key=settings.cloudinary_api_key,
        api_secret=settings.cloudinary_api_secret,
        secure=True,
    )

    urls = {}
    for asset in generate_template_assets():
        result = cloudinary.uploader.upload(
            asset.content,
            public_id=f"storeflow/product-import-templates/{asset.filename}",
            resource_type="raw",
            overwrite=True,
            invalidate=True,
        )
        secure_url = result.get("secure_url")
        if not secure_url:
            raise RuntimeError(f"Cloudinary did not return a secure URL for {asset.filename}")
        urls[asset.format] = str(secure_url)
    return urls


async def upsert_template_urls(session, urls: dict[str, str]) -> None:
    required_formats = {"csv", "xlsx"}
    if set(urls) != required_formats or any(not urls[format_] for format_ in required_formats):
        raise ValueError("Both non-empty CSV and XLSX template URLs are required")

    statement = pg_insert(ProductImportTemplate).values(
        [{"format": format_, "url": urls[format_]} for format_ in sorted(required_formats)]
    )
    statement = statement.on_conflict_do_update(
        index_elements=[ProductImportTemplate.format],
        set_={"url": statement.excluded.url, "updated_at": func.now()},
    )
    await session.execute(statement)
    await session.commit()


async def main() -> None:
    urls = upload_product_import_templates()
    async with SessionLocal() as session:
        await upsert_template_urls(session, urls)
    print("Uploaded CSV and XLSX product templates and updated their URLs")


if __name__ == "__main__":
    asyncio.run(main())