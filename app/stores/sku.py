"""Auto-generated SKU utilities for tenant products and store links.

Generates unique SKUs per tenant in the format ``{PREFIX}-{RANDOM}``
where PREFIX is derived from the product name and RANDOM is a
cryptographically random alphanumeric string.

Whitespace and punctuation in the product name are normalized to hyphens.
The prefix is at most 11 characters, and the random component is 8 uppercase
letters or digits.

Uniqueness is validated against the database before returning.
"""

import re
import secrets
import string

_MAX_RETRIES = 3
_RANDOM_LENGTH = 8
_RANDOM_ALPHABET = string.ascii_uppercase + string.digits


def _extract_prefix(name: str) -> str:
    """Extract a normalized prefix of up to 11 characters from a product name.

    Runs of whitespace and punctuation become hyphens. The prefix falls
    back to ``SKU`` if no alphanumeric characters exist.

    Args:
        name: The product name to extract from.

    Returns:
        A normalized uppercase string suitable for use in a SKU.
    """
    normalized = re.sub(r"[\W_]+", "-", name, flags=re.UNICODE).strip("-").upper()
    prefix = normalized[:11].rstrip("-")
    return prefix if any(character.isalnum() for character in prefix) else "SKU"


def generate_sku(name: str = "SKU") -> str:
    """Generate a random SKU string.

    Returns a SKU with a name-derived prefix and 8 random alphanumeric
    characters.
    """
    prefix = _extract_prefix(name)
    random_part = "".join(secrets.choice(_RANDOM_ALPHABET) for _ in range(_RANDOM_LENGTH))
    return f"{prefix}-{random_part}"


async def generate_unique_sku(session, tenant_id, product_name: str = "SKU") -> str:
    """Generate a SKU guaranteed unique within the given tenant.

    Attempts up to ``_MAX_RETRIES`` times to generate a SKU that does
    not collide with a catalog or store product SKU for the tenant.

    Args:
        session: An async SQLAlchemy session for database queries.
        tenant_id: The tenant UUID to check uniqueness against.
        product_name: Product name used to derive the normalized prefix.

    Returns:
        A unique SKU string.

    Raises:
        RuntimeError: If a unique SKU could not be generated after
            all retry attempts.
    """
    from sqlalchemy import select

    from app.catalog.models import Product
    from app.stores.models import StoreProduct

    for _ in range(_MAX_RETRIES):
        candidate = generate_sku(product_name)
        product_result = await session.execute(
            select(Product.id).where(
                Product.tenant_id == tenant_id,
                Product.sku == candidate,
            )
        )
        if product_result.scalar_one_or_none() is not None:
            continue
        store_product_result = await session.execute(
            select(StoreProduct.id).where(
                StoreProduct.tenant_id == tenant_id,
                StoreProduct.sku == candidate,
            )
        )
        if store_product_result.scalar_one_or_none() is None:
            return candidate

    raise RuntimeError(
        f"Failed to generate a unique SKU after {_MAX_RETRIES} attempts"
    )
