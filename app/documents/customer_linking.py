from uuid import UUID, uuid4

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.customers.models import Customer, CustomerType


async def _matching_customers(
    session: AsyncSession,
    tenant_id: UUID,
    email: str | None,
    phone: str | None,
) -> list[Customer]:
    contacts = []
    if email:
        contacts.append(func.lower(Customer.email) == email.lower())
    if phone:
        contacts.append(Customer.phone == phone)
    if not contacts:
        return []

    result = await session.execute(
        select(Customer).where(
            Customer.tenant_id == tenant_id,
            or_(*contacts),
        )
    )
    return list(result.scalars().all())


def _unique_match(
    matches: list[Customer], customer_type: CustomerType
) -> Customer | None:
    by_id = {customer.id: customer for customer in matches}
    if not by_id:
        return None
    if len(by_id) != 1:
        raise ValueError("customer_contact_conflict")

    customer = next(iter(by_id.values()))
    if customer.type != customer_type:
        raise ValueError("customer_contact_conflict")
    return customer


async def get_or_create_document_customer(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    doc_type: str,
    customer_id: UUID | None,
    name: str | None,
    email: str | None,
    phone: str | None,
    address: str | None,
) -> UUID | None:
    if customer_id:
        return customer_id

    name = (name or "").strip()
    if not name:
        return None

    customer_type = (
        CustomerType.VENDOR if doc_type == "purchase_order" else CustomerType.CUSTOMER
    )
    email = (email or "").strip().lower() or None
    phone = (phone or "").strip() or None
    address = (address or "").strip() or None

    matches = await _matching_customers(session, tenant_id, email, phone)
    existing = _unique_match(matches, customer_type)
    if existing:
        return existing.id

    customer = Customer(
        id=uuid4(),
        tenant_id=tenant_id,
        name=name,
        type=customer_type,
        email=email,
        phone=phone,
        address=address,
    )
    try:
        async with session.begin_nested():
            session.add(customer)
            await session.flush()
    except IntegrityError:
        matches = await _matching_customers(session, tenant_id, email, phone)
        existing = _unique_match(matches, customer_type)
        if existing:
            return existing.id
        raise

    return customer.id