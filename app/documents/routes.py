from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from datetime import datetime
from uuid import UUID

from app.core.dependencies import DbTenantDep, TenantDep, require_permission
from app.billing.limits import PlanLimitError
from app.core.responses import DataResponse, PaginatedResponse, ok, paginated
from app.auth.schemas.schema import DocumentCreate, DocumentStatusUpdate, DocumentUpdate
from app.auth.schemas.responses import (
    DocumentConverted,
    DocumentCreated,
    DocumentDetail,
    DocumentListItem,
    DocumentPdf,
    DocumentStatusUpdated,
)
from app.common.scope_cache import (
    ACCOUNTING,
    CUSTOMERS,
    DOCUMENTS,
    REPORTS,
    SALES,
    TENANT_SCOPE,
    scope_bump,
    scope_read,
)
from app.common.bridge import (
    create_document,
    convert_document_to_sale,
    get_document_by_id,
    list_documents,
    update_document,
    update_document_status,
)

router = APIRouter(prefix="/documents", tags=["Documents"])


async def _resolve_document_store(ctx, requested: UUID | None) -> str | None:
    """Decide which store a new document belongs to.

    A document drives accounting: it becomes an AR record, a payable or a
    journal, all of which are attributed to a store. So the store is not a
    free-text choice, and it is not the client's to pick.

    An owner picks, because they are responsible for the whole business. Anyone
    else is bound to the store on their own account — a cashier must not be able
    to book a sale into a store they do not work in, and relying on the client
    to hide the picker would leave that one request away from happening.

    A non-owner naming a different store is refused rather than quietly
    corrected: silently writing to one store what the caller asked to file
    against another is worse than telling them no.
    """
    from app.identity.repository import get_user_by_id

    user = await get_user_by_id(ctx.session, UUID(ctx.user.user_id))
    own_store_id = str(user.store_id) if user and user.store_id else None

    if await ctx.user.min_role(session=ctx.session, role="owner"):
        # The owner may also file a business-wide document, which has no store.
        return str(requested) if requested else None

    if requested and own_store_id and str(requested) != own_store_id:
        raise HTTPException(
            status_code=403,
            detail="You can only create documents for your own store",
        )
    return own_store_id


@router.post(
    "",
    status_code=201,
    response_model=DataResponse[DocumentCreated],
    dependencies=[Depends(require_permission("documents:create"))],
)
async def create_document_endpoint(payload: DocumentCreate, ctx: DbTenantDep):
    store_id = await _resolve_document_store(ctx, payload.store_id)
    try:
        result = await _create_document(payload, ctx, store_id)
    except PlanLimitError as exc:
        raise HTTPException(
            status_code=402,
            detail=f"Document limit reached for your plan ({exc.limit} per billing period). Upgrade your plan to create more.",
        )
    except ValueError as exc:
        if str(exc) == "fee_balance_exceeded":
            raise HTTPException(
                status_code=402,
                detail=(
                    "Subscription billing debt limit reached. Add funds or settle "
                    "outstanding subscription charges before creating a document."
                ),
            )
        if str(exc) == "customer_contact_conflict":
            raise HTTPException(
                status_code=409,
                detail="Customer contact details match conflicting customer records",
            )
        raise
    await scope_bump(
        ctx.user.business_id,
        TENANT_SCOPE,
        (CUSTOMERS, DOCUMENTS, ACCOUNTING, REPORTS),
    )
    return result


async def _create_document(payload: DocumentCreate, ctx, store_id: str | None):
    return ok(
        await create_document(
            tenant_id=ctx.user.business_id,
            actor_id=ctx.user.user_id,
            doc_type=payload.doc_type,
            customer_id=str(payload.customer_id) if payload.customer_id else None,
            customer_name=payload.customer_name,
            customer_email=payload.customer_email,
            customer_phone=payload.customer_phone,
            customer_address=payload.customer_addr,
            due_date=payload.due_date,
            notes=payload.notes,
            terms=payload.terms,
            items=[
                {
                    "product_id": str(i.product_id) if i.product_id else None,
                    "description": i.description,
                    "qty": float(i.qty),
                    "unit_price": float(i.unit_price),
                    "discount_pct": float(i.discount_pct),
                    "tax_rate": float(i.tax_rate) if i.tax_rate else None,
                    "tax_ids": [str(t) for t in i.tax_ids],
                }
                for i in payload.items
            ],
            linked_sale_id=str(payload.sale_id) if payload.sale_id else None,
            store_id=store_id,
            show_bank_details=payload.show_bank_details,
        )
    )


@router.get(
    "",
    response_model=PaginatedResponse[DocumentListItem],
    dependencies=[Depends(require_permission("documents:read"))],
)
async def list_documents_endpoint(
    ctx: TenantDep,
    doc_type: str | None = None,
    status: str | None = None,
    customer_id: str | None = Query(None, description="Filter to one customer"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
):
    if customer_id:
        try:
            UUID(customer_id)
        except ValueError:
            raise HTTPException(status_code=400, detail="customer_id must be a valid UUID")
    result = await scope_read(
        tenant_id=ctx.user.business_id,
        store_id=TENANT_SCOPE,
        scope=DOCUMENTS,
        fields={"list": 1, "type": doc_type or "", "status": status or "", "customer": customer_id or "", "page": page, "page_size": page_size},
        ttl=45,
        fetch=lambda: list_documents(
            tenant_id=ctx.user.business_id,
            doc_type=doc_type,
            status=status,
            customer_id=customer_id,
            page=page,
            page_size=page_size,
        ),
    )
    return paginated(
        result["items"], total=result["total"], page=result["page"], page_size=result["page_size"]
    )


@router.get(
    "/{doc_id}",
    response_model=DataResponse[DocumentDetail],
    dependencies=[Depends(require_permission("documents:read"))],
)
async def get_document_endpoint(doc_id: str, ctx: TenantDep):
    doc = await get_document_by_id(tenant_id=ctx.user.business_id, document_id=doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    return ok(doc)


@router.patch(
    "/{doc_id}/status",
    response_model=DataResponse[DocumentStatusUpdated],
    dependencies=[Depends(require_permission("documents:update"))],
)
async def update_document_status_endpoint(
    doc_id: str, payload: DocumentStatusUpdate, ctx: TenantDep
):
    try:
        result = ok(
            await update_document_status(
                tenant_id=ctx.user.business_id,
                document_id=doc_id,
                actor_id=ctx.user.user_id,
                new_status=payload.status,
            )
        )
    except ValueError as exc:
        message = str(exc)
        if message == "document_not_found":
            raise HTTPException(status_code=404, detail="Document not found")
        # An invalid transition is the caller's mistake. It used to surface as a
        # 500, which told the user nothing and looked like a server fault.
        raise HTTPException(status_code=400, detail=message)
    await scope_bump(ctx.user.business_id, TENANT_SCOPE, (DOCUMENTS, ACCOUNTING, REPORTS))
    return result


@router.patch(
    "/{doc_id}",
    response_model=DataResponse[DocumentDetail],
    dependencies=[Depends(require_permission("documents:update"))],
)
async def update_document_endpoint(doc_id: str, payload: DocumentUpdate, ctx: TenantDep):
    """Update a draft document's header and/or line items.

    Only documents in ``draft`` status can be edited. Finalized documents
    (sent, issued, paid, ...) are locked and return 400.
    """
    try:
        result = await update_document(
            tenant_id=ctx.user.business_id,
            actor_id=ctx.user.user_id,
            doc_id=doc_id,
            customer_id=str(payload.customer_id) if payload.customer_id else None,
            customer_name=payload.customer_name,
            customer_email=payload.customer_email,
            customer_phone=payload.customer_phone,
            customer_address=payload.customer_addr,
            due_date=payload.due_date,
            notes=payload.notes,
            terms=payload.terms,
            store_id=str(payload.store_id) if payload.store_id else None,
            show_bank_details=bool(payload.show_bank_details),
            items=[
                {
                    "product_id": str(i.product_id) if i.product_id else None,
                    "description": i.description,
                    "qty": float(i.qty),
                    "unit_price": float(i.unit_price),
                    "discount_pct": float(i.discount_pct),
                    "tax_rate": float(i.tax_rate) if i.tax_rate else None,
                    "tax_ids": [str(t) for t in i.tax_ids],
                }
                for i in payload.items
            ]
            if payload.items is not None
            else None,
        )
    except ValueError as exc:
        message = str(exc)
        if message == "document_not_found":
            raise HTTPException(status_code=404, detail="Document not found")
        if message == "document_not_draft":
            raise HTTPException(status_code=400, detail="Only draft documents can be edited")
        raise HTTPException(status_code=400, detail=message)
    await scope_bump(ctx.user.business_id, TENANT_SCOPE, (DOCUMENTS, ACCOUNTING, REPORTS))
    return ok(result)


@router.post(
    "/{doc_id}/convert-to-sale",
    status_code=201,
    response_model=DataResponse[DocumentConverted],
    dependencies=[Depends(require_permission("documents:create"))],
)
async def convert_to_sale_endpoint(doc_id: str, ctx: TenantDep):
    try:
        result = ok(
            await convert_document_to_sale(
                tenant_id=ctx.user.business_id,
                document_id=doc_id,
                cashier_id=ctx.user.user_id,
                actor_id=ctx.user.user_id,
            )
        )
    except ValueError as exc:
        message = str(exc)
        if message == "document_not_found":
            raise HTTPException(status_code=404, detail="Document not found")
        # A rejected conversion is the caller's situation to resolve, not a
        # server fault, so it answers 400 and says what was wrong.
        raise HTTPException(status_code=400, detail=message)
    await scope_bump(ctx.user.business_id, TENANT_SCOPE, (SALES, DOCUMENTS, ACCOUNTING, REPORTS))
    return result


def _ensure_pdf_bytes(data) -> bytes:
    """Coerce fpdf2 output to bytes.

    Depending on the fpdf2 version, ``FPDF.output()`` returns ``str``
    (one char per byte) or ``bytes``/``bytearray``. Latin-1 maps bytes
    0-255 one-to-one, so it restores the exact PDF bytes from str.
    """
    if isinstance(data, str):
        return data.encode("latin-1")
    pdf_bytes = bytes(data)
    if not pdf_bytes.startswith(b"%PDF"):
        raise RuntimeError("PDF generator produced invalid output")
    return pdf_bytes


def _build_document_pdf(doc: dict, business: dict | None = None) -> tuple[str, str, bytes]:
    """Generate PDF bytes for a document dict.

    ``business`` carries the tenant profile: name, logo bytes, address,
    phone, business description and email, and the settlement bank details.
    The document's ``show_bank_details`` flag decides whether the bank block
    is printed. Any piece may be missing; the generator falls back to plain
    output.
    Returns (doc_type, doc_number, pdf_bytes).
    """
    from app.common.pdf_service import (
        generate_invoice_pdf,
        generate_receipt_pdf,
        generate_quote_pdf,
    )

    business = business or {}
    doc_type = doc.get("doc_type", "invoice")
    doc_number = doc.get("doc_number", "")
    customer_name = doc.get("customer_name", "")
    items = doc.get("items", [])
    subtotal = float(doc.get("subtotal", 0))
    tax = float(doc.get("tax") or 0)
    total = float(doc.get("total") or 0)
    due_date = _format_due_date(doc.get("due_date"))
    notes = doc.get("notes") or ""
    terms = doc.get("terms") or ""
    tax_breakdown = doc.get("tax_breakdown") or None
    business_kwargs = dict(
        business_name=business.get("name") or "StoreFlow",
        logo_bytes=business.get("logo_bytes"),
        address=business.get("address") or "",
        phone=business.get("phone") or "",
        currency=business.get("currency"),
        business_description=business.get("business_description") or "",
        business_email=business.get("business_email") or "",
        account_number=business.get("account_number") or "",
        account_name=business.get("account_name") or "",
        bank_name=business.get("bank_name") or "",
        show_bank_details=bool(doc.get("show_bank_details")),
    )
    customer_kwargs = dict(
        customer_phone=doc.get("customer_phone") or "",
        customer_email=doc.get("customer_email") or "",
        customer_address=doc.get("customer_address") or "",
    )

    if doc_type == "receipt":
        receipt_kwargs = {}
        if doc.get("source_invoice_id"):
            receipt_kwargs = {
                "payment_method": None,
                "invoice_number": doc.get("invoice_number"),
                "payment_date": _format_due_date(doc.get("payment_date")),
            }
        pdf_bytes = generate_receipt_pdf(
            sale_number=doc_number,
            customer_name=customer_name,
            items=items,
            subtotal=subtotal,
            total=total,
            tax=tax,
            notes=notes,
            tax_breakdown=tax_breakdown,
            **business_kwargs,
            **customer_kwargs,
            **receipt_kwargs,
        )
    elif doc_type == "quote":
        pdf_bytes = generate_quote_pdf(
            doc_number=doc_number,
            customer_name=customer_name,
            items=items,
            subtotal=subtotal,
            tax=tax,
            total=total,
            notes=notes,
            terms=terms,
            tax_breakdown=tax_breakdown,
            **business_kwargs,
            **customer_kwargs,
        )
    else:
        pdf_bytes = generate_invoice_pdf(
            doc_number=doc_number,
            customer_name=customer_name,
            items=items,
            subtotal=subtotal,
            tax=tax,
            total=total,
            due_date=due_date,
            notes=notes,
            terms=terms,
            tax_breakdown=tax_breakdown,
            title="Purchase Order" if doc_type == "purchase_order" else "Invoice",
            **business_kwargs,
            **customer_kwargs,
        )
    return doc_type, doc_number, _ensure_pdf_bytes(pdf_bytes)


def _format_due_date(value) -> str:
    """Render the due date as a human date, never a raw datetime."""
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%d %b %Y")
    text = str(value)
    try:
        return datetime.fromisoformat(text).strftime("%d %b %Y")
    except ValueError:
        return text


async def _business_profile(ctx) -> dict:
    """Collect tenant branding for the PDF: name, contacts, logo, note.

    Also carries the settlement bank details. Whether they are printed is the
    document's decision (``show_bank_details``), not this function's.
    """
    import base64
    import json

    import httpx
    from sqlalchemy import select

    from app.common.db.session import tenant_session
    from app.tenancy.models import Tenant

    user = ctx.user
    async with tenant_session(user.user_id, str(user.business_id), getattr(user, "role", "")) as session:
        result = await session.execute(select(Tenant).where(Tenant.id == user.business_id))
        tenant = result.scalar_one_or_none()
    if not tenant:
        return {}

    settings: dict = {}
    if tenant.settings:
        try:
            settings = json.loads(tenant.settings) if isinstance(tenant.settings, str) else tenant.settings
        except (ValueError, TypeError):
            settings = {}

    logo_url = settings.get("logo_url") or ""
    logo_bytes = None
    if logo_url.startswith("data:"):
        try:
            logo_bytes = base64.b64decode(logo_url.partition(",")[2])
        except (ValueError, TypeError):
            logo_bytes = None
    elif logo_url:
        try:
            async with httpx.AsyncClient(timeout=5, follow_redirects=True) as client:
                resp = await client.get(logo_url)
                head = resp.content[:4]
                is_image = head == b"\x89PNG" or head[:3] == b"\xff\xd8\xff"
                if resp.status_code == 200 and is_image:
                    logo_bytes = resp.content
        except Exception:
            logo_bytes = None

    from app.tenancy.settings import currency_code

    return {
        "name": tenant.business_name,
        "business_description": tenant.business_description or "",
        "business_email": tenant.business_email or "",
        "address": settings.get("address") or "",
        "phone": tenant.owner_phone or "",
        "logo_bytes": logo_bytes,
        "currency": currency_code(settings),
        "account_number": tenant.account_number or "",
        "account_name": tenant.account_name or tenant.business_name or "",
        "bank_name": tenant.bank_name or "",
    }


@router.get(
    "/{doc_id}/pdf",
    response_model=DataResponse[DocumentPdf],
    dependencies=[Depends(require_permission("documents:read"))],
)
async def document_pdf(doc_id: str, ctx: TenantDep):
    """Return the document PDF as base64 JSON (binary-safe for any proxy)."""
    import base64

    doc = await get_document_by_id(tenant_id=ctx.user.business_id, document_id=doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")

    business = await _business_profile(ctx)
    doc_type, doc_number, pdf_bytes = _build_document_pdf(doc, business)
    return ok(
        {
            "filename": f"{doc_type}_{doc_number}.pdf",
            "mime_type": "application/pdf",
            "pdf_base64": base64.b64encode(pdf_bytes).decode("ascii"),
        }
    )


@router.get(
    "/{doc_id}/download",
    response_class=Response,
    dependencies=[Depends(require_permission("documents:read"))],
)
async def download_document(doc_id: str, ctx: TenantDep):
    doc = await get_document_by_id(tenant_id=ctx.user.business_id, document_id=doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")

    business = await _business_profile(ctx)
    doc_type, doc_number, pdf_bytes = _build_document_pdf(doc, business)

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{doc_type}_{doc_number}.pdf"'},
    )
