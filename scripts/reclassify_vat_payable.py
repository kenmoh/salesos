"""Reclassify source verified historical VAT from Other Taxes Payable.

The command is tenant scoped and prints a dry run unless --apply is supplied.
It uses saved sale item tax snapshots and the posted sale journal as joint
evidence. Remittances posted to 2400 have no per tax allocation in the source
records, so they are reported for manual review and are never inferred.

    python -m scripts.reclassify_vat_payable --tenant <uuid>
    python -m scripts.reclassify_vat_payable --tenant <uuid> --apply
"""

import argparse
import asyncio
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.accounting.models import ChartOfAccount, Journal, JournalEntry
from app.common.db.session import SessionLocal, set_rls_context
from app.sales.models import Sale, SaleItem
from app.stores.models import Store
from app.taxes.calc import DEFAULT_TAX_ACCOUNT, VAT_PAYABLE, default_account_for

_CENT = Decimal("0.01")
_SYSTEM_USER_ID = "00000000-0000-0000-0000-000000000000"


@dataclass(frozen=True)
class CollectionCorrection:
    sale_id: UUID
    sale_number: str
    source_journal_id: UUID
    store_id: UUID
    amount: Decimal


@dataclass(frozen=True)
class AmbiguousSale:
    sale_id: UUID | None
    sale_number: str
    reason: str


@dataclass(frozen=True)
class RemittanceReview:
    journal_id: UUID
    journal_number: str
    accounting_date: date
    store_id: UUID | None
    amount: Decimal
    reason: str


@dataclass
class RepairReport:
    collections: list[CollectionCorrection] = field(default_factory=list)
    already_corrected: list[UUID] = field(default_factory=list)
    ambiguous_sales: list[AmbiguousSale] = field(default_factory=list)
    remittances: list[RemittanceReview] = field(default_factory=list)
    posted_journals: list[UUID] = field(default_factory=list)


def _money(value: object) -> Decimal:
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError("tax amount is not numeric") from exc
    if not amount.is_finite() or amount < 0 or amount.quantize(_CENT) != amount:
        raise ValueError("tax amount is not a nonnegative amount in cents")
    return amount


def _source_amount(
    sale: Sale,
    items: list[SaleItem],
    entries: list[JournalEntry],
) -> Decimal:
    if not items or any(item.tax_breakdown is None for item in items):
        raise ValueError("one or more sale items are missing tax snapshots")

    expected: dict[str, Decimal] = defaultdict(Decimal)
    snapshot_total = Decimal("0.00")
    vat_on_other_taxes = Decimal("0.00")
    for item in items:
        if not isinstance(item.tax_breakdown, list):
            raise ValueError("sale item tax snapshot is not a list")
        for tax in item.tax_breakdown:
            if not isinstance(tax, dict) or not tax.get("name"):
                raise ValueError("sale item tax snapshot is missing a tax name")
            account_code = str(tax.get("account_code") or "")
            if not account_code:
                raise ValueError("sale item tax snapshot is missing its account code")
            amount = _money(tax.get("amount"))
            expected[account_code] += amount
            snapshot_total += amount
            if default_account_for(str(tax["name"])) == VAT_PAYABLE:
                if account_code == DEFAULT_TAX_ACCOUNT:
                    vat_on_other_taxes += amount
                elif account_code != VAT_PAYABLE:
                    raise ValueError(
                        f"VAT snapshot uses unexpected account {account_code}"
                    )

    sale_tax = _money(sale.tax or 0)
    if abs(snapshot_total - sale_tax) > _CENT:
        raise ValueError(
            f"item tax snapshots total {snapshot_total} but sale tax is {sale_tax}"
        )

    actual_credits: dict[str, Decimal] = defaultdict(Decimal)
    for entry in entries:
        actual_credits[entry.account_code] += _money(entry.credit or 0)
    for code in set(expected) | {VAT_PAYABLE, DEFAULT_TAX_ACCOUNT}:
        if actual_credits[code] != expected.get(code, Decimal("0.00")):
            raise ValueError(
                f"sale journal credit on {code} does not match tax snapshots"
            )

    if vat_on_other_taxes <= 0:
        return Decimal("0.00")
    return vat_on_other_taxes


async def _build_report(
    session: AsyncSession, tenant_id: UUID
) -> RepairReport:
    report = RepairReport()
    source_journals = list(
        (
            await session.execute(
                select(Journal)
                .where(
                    Journal.tenant_id == tenant_id,
                    Journal.reference_type == "sale",
                    Journal.status == "posted",
                )
                .order_by(Journal.posted_at, Journal.id)
            )
        )
        .scalars()
        .all()
    )
    journals_by_sale: dict[UUID, list[Journal]] = defaultdict(list)
    for journal in source_journals:
        if journal.reference_id is None:
            report.ambiguous_sales.append(
                AmbiguousSale(None, journal.journal_number, "sale journal has no source sale id")
            )
        else:
            journals_by_sale[journal.reference_id].append(journal)

    sale_ids = list(journals_by_sale)
    sales = {}
    items_by_sale: dict[UUID, list[SaleItem]] = defaultdict(list)
    journal_entries: dict[UUID, list[JournalEntry]] = defaultdict(list)
    if sale_ids:
        sales = {
            sale.id: sale
            for sale in (
                await session.execute(
                    select(Sale).where(
                        Sale.tenant_id == tenant_id,
                        Sale.id.in_(sale_ids),
                    )
                )
            )
            .scalars()
            .all()
        }
        items = (
            await session.execute(
                select(SaleItem).where(SaleItem.sale_id.in_(sale_ids))
            )
        ).scalars().all()
        for item in items:
            items_by_sale[item.sale_id].append(item)
        source_journal_ids = [journal.id for journal in source_journals]
        entries = (
            await session.execute(
                select(JournalEntry).where(
                    JournalEntry.tenant_id == tenant_id,
                    JournalEntry.status == "posted",
                    JournalEntry.journal_id.in_(source_journal_ids),
                )
            )
        ).scalars().all()
        for entry in entries:
            journal_entries[entry.journal_id].append(entry)

    existing_collection_refs = set(
        (
            await session.execute(
                select(Journal.reference_id).where(
                    Journal.tenant_id == tenant_id,
                    Journal.reference_type == "vat_collection_reclassification",
                    Journal.status == "posted",
                    Journal.reference_id.is_not(None),
                )
            )
        )
        .scalars()
        .all()
    )
    store_ids = {
        sale.store_id for sale in sales.values() if sale.store_id is not None
    }
    valid_store_ids = set()
    if store_ids:
        valid_store_ids = set(
            (
                await session.execute(
                    select(Store.id).where(
                        Store.tenant_id == tenant_id,
                        Store.id.in_(store_ids),
                    )
                )
            )
            .scalars()
            .all()
        )

    for sale_id, journals in journals_by_sale.items():
        sale = sales.get(sale_id)
        sale_number = sale.sale_number if sale else str(sale_id)
        if sale_id in existing_collection_refs:
            report.already_corrected.append(sale_id)
            continue
        if sale is None:
            report.ambiguous_sales.append(
                AmbiguousSale(sale_id, sale_number, "source sale is missing or belongs to another tenant")
            )
            continue
        if len(journals) != 1:
            report.ambiguous_sales.append(
                AmbiguousSale(sale_id, sale_number, "multiple posted sale journals reference this sale")
            )
            continue
        source_journal = journals[0]
        source_entries = journal_entries[source_journal.id]
        try:
            sale_tax = _money(sale.tax or 0)
        except ValueError as exc:
            report.ambiguous_sales.append(
                AmbiguousSale(sale_id, sale_number, str(exc))
            )
            continue
        has_other_tax_credit = any(
            entry.account_code == DEFAULT_TAX_ACCOUNT and _money(entry.credit or 0) > 0
            for entry in source_entries
        )
        if sale_tax <= 0 and not has_other_tax_credit:
            continue
        if sale.store_id is None or sale.store_id not in valid_store_ids:
            report.ambiguous_sales.append(
                AmbiguousSale(sale_id, sale_number, "source sale has no valid tenant store")
            )
            continue
        if source_journal.store_id != sale.store_id:
            report.ambiguous_sales.append(
                AmbiguousSale(
                    sale_id,
                    sale_number,
                    "source sale and posted journal have different stores",
                )
            )
            continue
        try:
            amount = _source_amount(sale, items_by_sale[sale_id], source_entries)
        except ValueError as exc:
            report.ambiguous_sales.append(
                AmbiguousSale(sale_id, sale_number, str(exc))
            )
            continue
        if amount > 0:
            report.collections.append(
                CollectionCorrection(
                    sale_id=sale_id,
                    sale_number=sale_number,
                    source_journal_id=source_journal.id,
                    store_id=sale.store_id,
                    amount=amount,
                )
            )

    remittance_journals = list(
        (
            await session.execute(
                select(Journal).where(
                    Journal.tenant_id == tenant_id,
                    Journal.reference_type == "tax_remittance",
                    Journal.status == "posted",
                )
            )
        )
        .scalars()
        .all()
    )
    if remittance_journals:
        remittance_entries = (
            await session.execute(
                select(JournalEntry).where(
                    JournalEntry.tenant_id == tenant_id,
                    JournalEntry.status == "posted",
                    JournalEntry.journal_id.in_([journal.id for journal in remittance_journals]),
                )
            )
        ).scalars().all()
        entries_by_journal: dict[UUID, list[JournalEntry]] = defaultdict(list)
        for entry in remittance_entries:
            entries_by_journal[entry.journal_id].append(entry)
        existing_remittance_refs = set(
            (
                await session.execute(
                    select(Journal.reference_id).where(
                        Journal.tenant_id == tenant_id,
                        Journal.reference_type == "vat_remittance_reclassification",
                        Journal.status == "posted",
                        Journal.reference_id.is_not(None),
                    )
                )
            )
            .scalars()
            .all()
        )
        for journal in remittance_journals:
            amount = sum(
                (
                    _money(entry.debit or 0)
                    for entry in entries_by_journal[journal.id]
                    if entry.account_code == DEFAULT_TAX_ACCOUNT
                ),
                Decimal("0.00"),
            )
            if amount <= 0:
                continue
            reason = (
                "a VAT remittance reclassification already exists"
                if journal.id in existing_remittance_refs
                else "source remittance has no per tax VAT allocation"
            )
            report.remittances.append(
                RemittanceReview(
                    journal_id=journal.id,
                    journal_number=journal.journal_number,
                    accounting_date=journal.accounting_date,
                    store_id=journal.store_id,
                    amount=amount,
                    reason=reason,
                )
            )
    return report


async def repair_tenant(
    session: AsyncSession,
    tenant_id: UUID,
    *,
    apply: bool = False,
) -> RepairReport:
    await set_rls_context(session, _SYSTEM_USER_ID, str(tenant_id), "owner")
    report = await _build_report(session, tenant_id)
    if not apply or not report.collections:
        return report

    from app.accounting import rpc

    accounts = {}
    for code in (DEFAULT_TAX_ACCOUNT, VAT_PAYABLE):
        account = (
            await session.execute(
                select(ChartOfAccount).where(
                    ChartOfAccount.tenant_id == tenant_id,
                    ChartOfAccount.code == code,
                    ChartOfAccount.status == "active",
                )
            )
        ).scalar_one_or_none()
        if account is None:
            raise ValueError(f"tenant has no active chart account {code}")
        accounts[code] = account

    correction_date = datetime.now(UTC).date()
    for correction in report.collections:
        journal_id = await rpc.post_journal(
            session=session,
            business_id=str(tenant_id),
            user_id=None,
            description=(
                f"VAT collection reclassification for sale {correction.sale_number}"
            ),
            entries=[
                {
                    "account_id": str(accounts[DEFAULT_TAX_ACCOUNT].id),
                    "account_code": DEFAULT_TAX_ACCOUNT,
                    "debit": float(correction.amount),
                    "credit": 0,
                    "description": f"Reclassify VAT from {DEFAULT_TAX_ACCOUNT}",
                    "type": accounts[DEFAULT_TAX_ACCOUNT].account_type,
                },
                {
                    "account_id": str(accounts[VAT_PAYABLE].id),
                    "account_code": VAT_PAYABLE,
                    "debit": 0,
                    "credit": float(correction.amount),
                    "description": f"Reclassify VAT to {VAT_PAYABLE}",
                    "type": accounts[VAT_PAYABLE].account_type,
                },
            ],
            ref_id=str(correction.sale_id),
            ref_type="vat_collection_reclassification",
            store_id=str(correction.store_id),
            accounting_date=correction_date,
        )
        report.posted_journals.append(UUID(journal_id))
    return report


def _print_report(report: RepairReport, tenant_id: UUID, apply: bool) -> None:
    print(f"tenant: {tenant_id}")
    print(f"verified VAT collection corrections: {len(report.collections)}")
    for item in report.collections:
        print(
            f"  sale={item.sale_number} id={item.sale_id} amount={item.amount} "
            f"store={item.store_id} source_journal={item.source_journal_id}"
        )
    print(f"already corrected sales: {len(report.already_corrected)}")
    for sale_id in report.already_corrected:
        print(f"  sale={sale_id}")
    print(f"ambiguous sales: {len(report.ambiguous_sales)}")
    for item in report.ambiguous_sales:
        print(f"  sale={item.sale_number} id={item.sale_id}: {item.reason}")
    print(f"2400 remittances requiring VAT allocation review: {len(report.remittances)}")
    for item in report.remittances:
        print(
            f"  journal={item.journal_number} id={item.journal_id} "
            f"accounting_date={item.accounting_date} amount={item.amount} "
            f"store={item.store_id}: {item.reason}"
        )
    if apply:
        print(f"posted correction journals: {len(report.posted_journals)}")
    else:
        print("dry run only; pass --apply to post verified collection corrections")


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", type=UUID, required=True, help="tenant to reclassify")
    parser.add_argument("--apply", action="store_true", help="post verified corrections")
    args = parser.parse_args()

    async with SessionLocal() as session:
        report = await repair_tenant(session, args.tenant, apply=args.apply)
        _print_report(report, args.tenant, args.apply)
        if args.apply:
            await session.commit()
        else:
            await session.rollback()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))