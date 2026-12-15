"""Repository layer for accounting domain database operations.

This module provides async database CRUD (Create, Read, Update, Delete) operations
for all accounting domain models. All functions accept an AsyncSession and follow
the repository pattern -- they handle SQL queries and return model instances or
 dictionaries, keeping the service layer free of database concerns.

Abbreviations Used in This Module
----------------------------------
- AR: Accounts Receivable -- money owed TO the business by customers.
- AP: Accounts Payable -- money the business OWES to vendors/suppliers.
- COA: Chart of Accounts -- the complete list of all financial accounts.
- JE: Journal Entry -- a record of a financial transaction (debit/credit line).
- CRUD: Create, Read, Update, Delete -- the four basic database operations.
- FK: Foreign Key -- a reference from one table to another.
- UUID: Universally Unique Identifier -- a 128-bit identifier for primary keys.
- NGN: Nigerian Naira -- the base currency for all financial amounts.
- SQL: Structured Query Language -- the language used to query databases.
- ASC: Ascending order -- smallest to largest (A-Z, 0-9).
- DESC: Descending order -- largest to smallest (Z-A, 9-0).
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import Date, and_, case, cast, desc, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.accounting.models import (
    AccountPayable,
    AccountReceivable,
    ApPayment,
    ArPayment,
    ChartOfAccount,
    CommissionLedger,
    Expense,
    Journal,
    JournalEntry,
)
from app.sales.models import Sale

# from app.accounting.models import (
#     AccountPayable,
#     AccountReceivable,
#     ChartOfAccount,
#     CommissionLedger,
#     Expense,
#     Journal,
#     JournalEntry,
# )


# ═══════════════════════════════════════════════════════════════════════════════
#  CHART OF ACCOUNTS (COA) REPOSITORY
# ═══════════════════════════════════════════════════════════════════════════════


async def create_account(
    session: AsyncSession,
    account: ChartOfAccount,
) -> ChartOfAccount:
    """Insert a new account into the Chart of Accounts.

    Args:
        session: The async SQLAlchemy database session to use.
        account: The ChartOfAccount model instance to persist.

    Returns:
        The same ChartOfAccount instance with the database-assigned ID.
    """
    session.add(account)
    await session.flush()
    return account


async def get_account_by_code(
    session: AsyncSession,
    tenant_id: UUID,
    code: str,
) -> ChartOfAccount | None:
    """Retrieve a single account by its code and tenant.

    Args:
        session: The async SQLAlchemy database session to use.
        tenant_id: The business tenant to filter by.
        code: The account code to look up (e.g., "1000" for Cash).

    Returns:
        The ChartOfAccount if found, or None if no matching account exists.
    """
    result = await session.execute(
        select(ChartOfAccount).where(
            ChartOfAccount.tenant_id == tenant_id,
            ChartOfAccount.code == code,
        )
    )
    return result.scalar_one_or_none()


async def get_account_by_id(
    session: AsyncSession,
    account_id: UUID,
) -> ChartOfAccount | None:
    """Retrieve a single account by its UUID.

    Args:
        session: The async SQLAlchemy database session to use.
        account_id: The UUID of the account to retrieve.

    Returns:
        The ChartOfAccount if found, or None if no matching account exists.
    """
    result = await session.execute(
        select(ChartOfAccount).where(ChartOfAccount.id == account_id)
    )
    return result.scalar_one_or_none()


async def list_accounts(
    session: AsyncSession,
    tenant_id: UUID,
) -> list[ChartOfAccount]:
    """List all accounts in the Chart of Accounts for a tenant.

    Results are ordered by account code in ascending order (1xxx before 2xxx, etc.).

    Args:
        session: The async SQLAlchemy database session to use.
        tenant_id: The business tenant to filter by.

    Returns:
        A list of ChartOfAccount instances, ordered by code.
    """
    result = await session.execute(
        select(ChartOfAccount)
        .where(ChartOfAccount.tenant_id == tenant_id)
        .order_by(ChartOfAccount.code)
    )
    return list(result.scalars().all())


async def update_account(
    session: AsyncSession,
    account_id: UUID,
    tenant_id: UUID,
    name: str,
    cash_flow_class: str | None = None,
    is_cash_equivalent: bool | None = None,
) -> ChartOfAccount | None:
    result = await session.execute(
        select(ChartOfAccount).where(
            ChartOfAccount.id == account_id,
            ChartOfAccount.tenant_id == tenant_id,
        )
    )
    account = result.scalar_one_or_none()
    if not account:
        return None
    account.name = name
    if cash_flow_class is not None:
        account.cash_flow_class = cash_flow_class
    if is_cash_equivalent is not None:
        account.is_cash_equivalent = is_cash_equivalent
    await session.flush()
    return account


async def toggle_account_status(
    session: AsyncSession,
    account_id: UUID,
    tenant_id: UUID,
    status: str,
) -> ChartOfAccount | None:
    result = await session.execute(
        select(ChartOfAccount).where(
            ChartOfAccount.id == account_id,
            ChartOfAccount.tenant_id == tenant_id,
        )
    )
    account = result.scalar_one_or_none()
    if not account:
        return None
    account.status = status
    await session.flush()
    return account


async def delete_account(
    session: AsyncSession,
    account_id: UUID,
    tenant_id: UUID,
) -> tuple[bool, str]:
    result = await session.execute(
        select(ChartOfAccount).where(
            ChartOfAccount.id == account_id,
            ChartOfAccount.tenant_id == tenant_id,
        )
    )
    account = result.scalar_one_or_none()
    if not account:
        return False, "Account not found"

    je_count = await session.execute(
        select(func.count(JournalEntry.id)).where(
            JournalEntry.account_id == account_id,
        )
    )
    if (je_count.scalar() or 0) > 0:
        return False, "Cannot delete account with journal entries"

    await session.delete(account)
    await session.flush()
    return True, ""


# ═══════════════════════════════════════════════════════════════════════════════
#  JOURNAL REPOSITORY
# ═══════════════════════════════════════════════════════════════════════════════


async def get_journal_by_id(
    session: AsyncSession,
    journal_id: UUID,
) -> Journal | None:
    """Retrieve a single journal by its UUID.

    Args:
        session: The async SQLAlchemy database session to use.
        journal_id: The UUID of the journal to retrieve.

    Returns:
        The Journal if found, or None if no matching journal exists.
    """
    result = await session.execute(
        select(Journal).where(Journal.id == journal_id)
    )
    return result.scalar_one_or_none()


async def list_journals(
    session: AsyncSession,
    tenant_id: UUID,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[Journal], int]:
    """List journals for a tenant with pagination.

    Args:
        session: The async SQLAlchemy database session to use.
        tenant_id: The business tenant to filter by.
        limit: Maximum number of journals to return (default: 50).
        offset: Number of journals to skip for pagination (default: 0).

    Returns:
        A tuple of (list of Journal instances, total count for pagination).
    """
    count_result = await session.execute(
        select(func.count(Journal.id)).where(Journal.tenant_id == tenant_id)
    )
    total = count_result.scalar() or 0

    result = await session.execute(
        select(Journal)
        .where(Journal.tenant_id == tenant_id)
        .order_by(desc(Journal.created_at))
        .limit(limit)
        .offset(offset)
    )
    journals = list(result.scalars().all())
    return journals, total


# ═══════════════════════════════════════════════════════════════════════════════
#  JOURNAL ENTRY REPOSITORY
# ═══════════════════════════════════════════════════════════════════════════════


async def get_journal_entries(
    session: AsyncSession,
    journal_id: UUID,
) -> list[JournalEntry]:
    """List all journal entries for a specific journal.

    Args:
        session: The async SQLAlchemy database session to use.
        journal_id: The UUID of the parent journal.

    Returns:
        A list of JournalEntry instances belonging to the journal.
    """
    result = await session.execute(
        select(JournalEntry)
        .where(JournalEntry.journal_id == journal_id)
        .order_by(JournalEntry.id)
    )
    return list(result.scalars().all())


# ═══════════════════════════════════════════════════════════════════════════════
#  COMMISSION LEDGER REPOSITORY
# ═══════════════════════════════════════════════════════════════════════════════


async def create_commission(
    session: AsyncSession,
    commission: CommissionLedger,
) -> CommissionLedger:
    """Insert a new commission record.

    Args:
        session: The async SQLAlchemy database session to use.
        commission: The CommissionLedger model instance to persist.

    Returns:
        The same CommissionLedger instance with the database-assigned ID.
    """
    session.add(commission)
    await session.flush()
    return commission


async def mark_commission_paid(
    session: AsyncSession,
    commission_id: UUID,
) -> CommissionLedger:
    """Mark a commission as paid.

    Args:
        session: The async SQLAlchemy database session to use.
        commission_id: The UUID of the commission to mark as paid.

    Returns:
        The updated CommissionLedger instance with status="paid" and paid_at set.

    Raises:
        ZeroFetch: If no commission with the given ID exists.
    """
    result = await session.execute(
        select(CommissionLedger).where(CommissionLedger.id == commission_id)
    )
    commission = result.scalar_one()
    commission.status = "paid"
    commission.paid_at = datetime.now(UTC)
    await session.flush()
    return commission


# ═══════════════════════════════════════════════════════════════════════════════
#  ACCOUNTS RECEIVABLE (AR) REPOSITORY
# ═══════════════════════════════════════════════════════════════════════════════


async def create_accounts_receivable(
    session: AsyncSession,
    ar: AccountReceivable,
) -> AccountReceivable:
    """Insert a new Accounts Receivable record.

    Args:
        session: The async SQLAlchemy database session to use.
        ar: The AccountReceivable model instance to persist.

    Returns:
        The same AccountReceivable instance with the database-assigned ID.
    """
    session.add(ar)
    await session.flush()
    return ar


async def get_accounts_receivable_by_id(
    session: AsyncSession,
    ar_id: UUID,
) -> AccountReceivable | None:
    """Retrieve a single AR record by its UUID.

    Args:
        session: The async SQLAlchemy database session to use.
        ar_id: The UUID of the AR record to retrieve.

    Returns:
        The AccountReceivable if found, or None if no matching record exists.
    """
    result = await session.execute(
        select(AccountReceivable).where(AccountReceivable.id == ar_id)
    )
    return result.scalar_one_or_none()


async def list_accounts_receivable(
    session: AsyncSession,
    tenant_id: UUID,
    status_filter: str | None = None,
) -> list[AccountReceivable]:
    """List all Accounts Receivable records for a tenant.

    Optionally filters by status (e.g., "pending", "overdue", "partial", "paid").
    Results are ordered by due_date in ascending order (earliest due first).

    Args:
        session: The async SQLAlchemy database session to use.
        tenant_id: The business tenant to filter by.
        status_filter: Optional status to filter by. If None, returns all statuses.

    Returns:
        A list of AccountReceivable instances, ordered by due_date ascending.
    """
    query = select(AccountReceivable).where(AccountReceivable.tenant_id == tenant_id)
    if status_filter:
        query = query.where(AccountReceivable.status == status_filter)
    query = query.order_by(AccountReceivable.due_date)
    result = await session.execute(query)
    return list(result.scalars().all())


async def update_ar_payment(
    session: AsyncSession,
    ar_id: UUID,
    payment_amount: float,
) -> AccountReceivable:
    """Record a payment against an AR record and update its status.

    This function:
        1. Adds the payment_amount to amount_paid
        2. Subtracts the payment_amount from balance
        3. Updates status to "partial" or "paid" based on remaining balance

    Args:
        session: The async SQLAlchemy database session to use.
        ar_id: The UUID of the AR record to update.
        payment_amount: The payment amount in NGN to apply.

    Returns:
        The updated AccountReceivable instance.

    Raises:
        ZeroFetch: If no AR record with the given ID exists.
        ValueError: If payment_amount exceeds the outstanding balance.
    """
    result = await session.execute(
        select(AccountReceivable).where(AccountReceivable.id == ar_id)
    )
    ar = result.scalar_one()

    if payment_amount > ar.balance:
        raise ValueError(
            f"Payment amount ({payment_amount}) exceeds outstanding balance ({ar.balance})"
        )

    ar.amount_paid = float(ar.amount_paid) + payment_amount
    ar.balance = float(ar.amount) - float(ar.amount_paid)

    if ar.balance <= 0:
        ar.status = "paid"
    else:
        ar.status = "partial"

    await session.flush()
    return ar


# ═══════════════════════════════════════════════════════════════════════════════
#  ACCOUNTS PAYABLE (AP) REPOSITORY
# ═══════════════════════════════════════════════════════════════════════════════


async def create_accounts_payable(
    session: AsyncSession,
    ap: AccountPayable,
) -> AccountPayable:
    """Insert a new Accounts Payable record.

    Args:
        session: The async SQLAlchemy database session to use.
        ap: The AccountPayable model instance to persist.

    Returns:
        The same AccountPayable instance with the database-assigned ID.
    """
    session.add(ap)
    await session.flush()
    return ap


async def get_accounts_payable_by_id(
    session: AsyncSession,
    ap_id: UUID,
) -> AccountPayable | None:
    """Retrieve a single AP record by its UUID.

    Args:
        session: The async SQLAlchemy database session to use.
        ap_id: The UUID of the AP record to retrieve.

    Returns:
        The AccountPayable if found, or None if no matching record exists.
    """
    result = await session.execute(
        select(AccountPayable).where(AccountPayable.id == ap_id)
    )
    return result.scalar_one_or_none()


async def list_accounts_payable(
    session: AsyncSession,
    tenant_id: UUID,
    status_filter: str | None = None,
) -> list[AccountPayable]:
    """List all Accounts Payable records for a tenant.

    Optionally filters by status (e.g., "pending", "overdue", "partial", "paid").
    Results are ordered by due_date in ascending order (earliest due first).

    Args:
        session: The async SQLAlchemy database session to use.
        tenant_id: The business tenant to filter by.
        status_filter: Optional status to filter by. If None, returns all statuses.

    Returns:
        A list of AccountPayable instances, ordered by due_date ascending.
    """
    query = select(AccountPayable).where(AccountPayable.tenant_id == tenant_id)
    if status_filter:
        query = query.where(AccountPayable.status == status_filter)
    query = query.order_by(AccountPayable.due_date)
    result = await session.execute(query)
    return list(result.scalars().all())


async def update_ap_payment(
    session: AsyncSession,
    ap_id: UUID,
    payment_amount: float,
) -> AccountPayable:
    """Record a payment against an AP record and update its status.

    This function:
        1. Adds the payment_amount to amount_paid
        2. Subtracts the payment_amount from balance
        3. Updates status to "partial" or "paid" based on remaining balance

    Args:
        session: The async SQLAlchemy database session to use.
        ap_id: The UUID of the AP record to update.
        payment_amount: The payment amount in NGN to apply.

    Returns:
        The updated AccountPayable instance.

    Raises:
        ZeroFetch: If no AP record with the given ID exists.
        ValueError: If payment_amount exceeds the outstanding balance.
    """
    result = await session.execute(
        select(AccountPayable).where(AccountPayable.id == ap_id)
    )
    ap = result.scalar_one()

    if payment_amount > ap.balance:
        raise ValueError(
            f"Payment amount ({payment_amount}) exceeds outstanding balance ({ap.balance})"
        )

    ap.amount_paid = float(ap.amount_paid) + payment_amount
    ap.balance = float(ap.amount) - float(ap.amount_paid)

    if ap.balance <= 0:
        ap.status = "paid"
    else:
        ap.status = "partial"

    await session.flush()
    return ap


# ═══════════════════════════════════════════════════════════════════════════════
#  EXPENSE REPOSITORY
# ═══════════════════════════════════════════════════════════════════════════════


async def create_expense(
    session: AsyncSession,
    expense: Expense,
) -> Expense:
    """Insert a new expense record.

    Args:
        session: The async SQLAlchemy database session to use.
        expense: The Expense model instance to persist.

    Returns:
        The same Expense instance with the database-assigned ID.
    """
    session.add(expense)
    await session.flush()
    return expense


async def list_expenses(
    session: AsyncSession,
    tenant_id: UUID,
    category: str | None = None,
    from_date: datetime | None = None,
    to_date: datetime | None = None,
) -> list[Expense]:
    """List expenses for a tenant with optional filtering.

    Supports filtering by:
        - category: Filter by expense category (e.g., "rent", "utilities").
        - from_date: Only include expenses on or after this date.
        - to_date: Only include expenses on or before this date.

    Results are ordered by expense_date in descending order (newest first).

    Args:
        session: The async SQLAlchemy database session to use.
        tenant_id: The business tenant to filter by.
        category: Optional expense category to filter by.
        from_date: Optional start date for date range filtering.
        to_date: Optional end date for date range filtering.

    Returns:
        A list of Expense instances matching the filters, ordered by date descending.
    """
    query = select(Expense).where(Expense.tenant_id == tenant_id)

    if category:
        query = query.where(Expense.category == category)
    if from_date:
        query = query.where(Expense.expense_date >= from_date)
    if to_date:
        query = query.where(Expense.expense_date <= to_date)

    query = query.order_by(desc(Expense.expense_date))
    result = await session.execute(query)
    return list(result.scalars().all())


async def get_expense_summary(
    session: AsyncSession,
    tenant_id: UUID,
    from_date: datetime | None = None,
    to_date: datetime | None = None,
) -> dict[str, float]:
    """Get a summary of expenses grouped by category.

    Returns a dictionary where keys are category names and values are the
    total amount spent in that category. Useful for the expense breakdown
    chart on the financial dashboard.

    Args:
        session: The async SQLAlchemy database session to use.
        tenant_id: The business tenant to filter by.
        from_date: Optional start date for date range filtering.
        to_date: Optional end date for date range filtering.

    Returns:
        A dictionary mapping category names to total amounts.
        Example: {"rent": 500000.0, "utilities": 120000.0, "supplies": 45000.0}
    """
    query = select(
        Expense.category,
        func.sum(Expense.amount).label("total"),
    ).where(Expense.tenant_id == tenant_id)

    if from_date:
        query = query.where(Expense.expense_date >= from_date)
    if to_date:
        query = query.where(Expense.expense_date <= to_date)

    query = query.group_by(Expense.category)
    result = await session.execute(query)

    return {row.category: float(row.total) for row in result.all()}


# ═══════════════════════════════════════════════════════════════════════════════
#  BALANCE SHEET REPOSITORY
# ═══════════════════════════════════════════════════════════════════════════════


async def get_balance_sheet(
    session: AsyncSession,
    tenant_id: UUID,
    as_at_date: datetime | None = None,
    store_id: UUID | None = None,
) -> dict:
    """Calculate the Balance Sheet as of a specific date.

    The Balance Sheet shows the business's financial position at a point in time:
        Assets = Liabilities + Equity

    Equity is reported honestly as:

        Owner's Capital (posted to 3xxx equity accounts)
          + current earnings (revenue accounts - expense accounts)

    It used to be computed as ``assets - liabilities`` — a plug that made the
    balance check a tautology: A - L - (A - L) is always zero, so the check
    could never reveal an imbalance. The plug also silently absorbed anything
    the sub-ledgers and the general ledger disagreed about.

    Because this system never posts year-end closing entries, earnings live in
    the revenue and expense accounts rather than being transferred to Retained
    Earnings, so they belong in equity until a close is implemented.

    Args:
        session: The async SQLAlchemy database session to use.
        tenant_id: The business tenant to calculate for.
        as_at_date: The date to calculate the balance sheet for. If None,
            uses the current date.
        store_id: When given, only journals tagged with this store are
            counted (NULL = all stores, the historical behaviour).

    Returns:
        A dictionary containing the three sections with their account
        breakdowns, the equity build-up, ``balance_check``
        (assets - liabilities - equity, which must be zero) and the
        receivable/payable control reconciliations.
    """
    if as_at_date is None:
        as_at_date = datetime.now(UTC)

    accounts = await list_accounts(session, tenant_id)

    # Side -> running total and per-account detail.
    totals: dict[str, float] = {}
    details: dict[str, list[dict]] = {}

    for account_type in ("asset", "liability", "equity", "revenue", "expense"):
        totals[account_type] = 0.0
        details[account_type] = []

    for account in [a for a in accounts if a.account_type in totals]:
        balance = await _get_account_balance(
            session=session,
            account_id=account.id,
            account_type=account.account_type,
            as_at_date=as_at_date,
            store_id=store_id,
        )
        if balance == 0:
            continue
        totals[account.account_type] += balance
        details[account.account_type].append({
            "account_id": str(account.id),
            "code": account.code,
            "name": account.name,
            "balance": round(balance, 2),
        })

    capital = round(totals["equity"], 2)
    current_earnings = round(totals["revenue"] - totals["expense"], 2)
    equity_total = round(capital + current_earnings, 2)
    asset_total = round(totals["asset"], 2)
    liability_total = round(totals["liability"], 2)

    # The sub-ledgers (accounts_receivable / accounts_payable) must agree with
    # their general-ledger control accounts. When a receivable or payable is
    # created without the offsetting journal, or a payment lands on a row that
    # was never booked, these two drift apart and the difference is the size of
    # the hole in the books.
    receivable_subledger = await _sum_ar_balances(
        session, tenant_id, store_id, as_at_date
    )
    payable_subledger = await _sum_ap_balances(
        session, tenant_id, store_id, as_at_date
    )
    receivable_control = await _control_account_balance(
        session, tenant_id, "1100", as_at_date, store_id
    )
    payable_control = await _control_account_balance(
        session, tenant_id, "2000", as_at_date, store_id
    )

    return {
        "as_at_date": as_at_date.date().isoformat() if hasattr(as_at_date, "date") else str(as_at_date),
        "assets": asset_total,
        "liabilities": liability_total,
        "equity": equity_total,
        "capital": capital,
        "current_earnings": current_earnings,
        "revenue": round(totals["revenue"], 2),
        "expenses": round(totals["expense"], 2),
        "balance_check": round(asset_total - liability_total - equity_total, 2),
        "receivable_subledger": receivable_subledger,
        "receivable_control": receivable_control,
        "receivable_difference": round(receivable_subledger - receivable_control, 2),
        "payable_subledger": payable_subledger,
        "payable_control": payable_control,
        "payable_difference": round(payable_subledger - payable_control, 2),
        "asset_accounts": details["asset"],
        "liability_accounts": details["liability"],
        "equity_accounts": details["equity"],
    }


async def _sum_ar_balances(
    session: AsyncSession,
    tenant_id: UUID,
    store_id: UUID | None = None,
    as_at_date: datetime | None = None,
) -> float:
    """Total of every receivable's outstanding balance.

    ``store_id`` scopes the sum to one store so it compares like-for-like with
    the store-filtered control account; without it the sum is tenant-wide
    (NULL-store rows included), which makes store views report a phantom
    difference against a control account that only counts that store's
    journals.
    """
    cutoff = (as_at_date or datetime.now(UTC)).date()
    opening_date = (
        select(Journal.accounting_date)
        .select_from(Journal)
        .outerjoin(
            Sale,
            and_(Sale.id == Journal.reference_id, Sale.tenant_id == Journal.tenant_id),
        )
        .where(
            Journal.tenant_id == AccountReceivable.tenant_id,
            Journal.status == "posted",
            or_(
                and_(
                    Journal.reference_type == "receivable",
                    Journal.reference_id == AccountReceivable.id,
                ),
                and_(
                    Journal.reference_type == "invoice_sent",
                    Journal.reference_id == AccountReceivable.invoice_id,
                ),
                and_(
                    Journal.reference_type == "sale",
                    Sale.sale_number == AccountReceivable.invoice_number,
                ),
            ),
        )
        .order_by(
            case(
                (Journal.reference_type == "receivable", 0),
                (Journal.reference_type == "invoice_sent", 1),
                else_=2,
            ),
            Journal.created_at,
            Journal.id,
        )
        .limit(1)
        .correlate(AccountReceivable)
        .scalar_subquery()
    )
    payments = (
        select(func.coalesce(func.sum(ArPayment.amount), 0))
        .where(
            ArPayment.tenant_id == tenant_id,
            ArPayment.ar_id == AccountReceivable.id,
            cast(func.timezone("UTC", ArPayment.payment_date), Date) <= cutoff,
        )
    )
    if store_id is not None:
        opening_date = (
            select(Journal.accounting_date)
            .select_from(Journal)
            .outerjoin(
                Sale,
                and_(
                    Sale.id == Journal.reference_id,
                    Sale.tenant_id == Journal.tenant_id,
                ),
            )
            .where(
                Journal.tenant_id == AccountReceivable.tenant_id,
                Journal.status == "posted",
                Journal.store_id == store_id,
                or_(
                    and_(
                        Journal.reference_type == "receivable",
                        Journal.reference_id == AccountReceivable.id,
                    ),
                    and_(
                        Journal.reference_type == "invoice_sent",
                        Journal.reference_id == AccountReceivable.invoice_id,
                    ),
                    and_(
                        Journal.reference_type == "sale",
                        Sale.sale_number == AccountReceivable.invoice_number,
                    ),
                ),
            )
            .order_by(
                case(
                    (Journal.reference_type == "receivable", 0),
                    (Journal.reference_type == "invoice_sent", 1),
                    else_=2,
                ),
                Journal.created_at,
                Journal.id,
            )
            .limit(1)
            .correlate(AccountReceivable)
            .scalar_subquery()
        )
        payments = payments.where(ArPayment.store_id == store_id)
    stmt = select(
        func.coalesce(
            func.sum(
                AccountReceivable.amount
                - func.coalesce(
                    payments.scalar_subquery(),
                    0,
                )
            ),
            0,
        )
    ).where(
        AccountReceivable.tenant_id == tenant_id,
        opening_date.is_not(None),
        opening_date <= cutoff,
    )
    if store_id is not None:
        stmt = stmt.where(AccountReceivable.store_id == store_id)
    total = await session.execute(stmt)
    return round(float(total.scalar() or 0), 2)


async def _sum_ap_balances(
    session: AsyncSession,
    tenant_id: UUID,
    store_id: UUID | None = None,
    as_at_date: datetime | None = None,
) -> float:
    """Total of every payable's outstanding balance. Store-scoped like AR."""
    cutoff = (as_at_date or datetime.now(UTC)).date()
    opening_date = (
        select(Journal.accounting_date)
        .where(
            Journal.tenant_id == AccountPayable.tenant_id,
            Journal.status == "posted",
            Journal.reference_type == "payable",
            Journal.reference_id == AccountPayable.id,
        )
        .order_by(Journal.created_at, Journal.id)
        .limit(1)
        .correlate(AccountPayable)
        .scalar_subquery()
    )
    payments = (
        select(func.coalesce(func.sum(ApPayment.amount), 0))
        .where(
            ApPayment.tenant_id == tenant_id,
            ApPayment.ap_id == AccountPayable.id,
            cast(func.timezone("UTC", ApPayment.payment_date), Date) <= cutoff,
        )
    )
    if store_id is not None:
        opening_date = (
            select(Journal.accounting_date)
            .where(
                Journal.tenant_id == AccountPayable.tenant_id,
                Journal.status == "posted",
                Journal.store_id == store_id,
                Journal.reference_type == "payable",
                Journal.reference_id == AccountPayable.id,
            )
            .order_by(Journal.created_at, Journal.id)
            .limit(1)
            .correlate(AccountPayable)
            .scalar_subquery()
        )
        payments = payments.where(ApPayment.store_id == store_id)
    stmt = select(
        func.coalesce(
            func.sum(
                AccountPayable.amount
                - func.coalesce(
                    payments.scalar_subquery(),
                    0,
                )
            ),
            0,
        )
    ).where(
        AccountPayable.tenant_id == tenant_id,
        opening_date.is_not(None),
        opening_date <= cutoff,
    )
    if store_id is not None:
        stmt = stmt.where(AccountPayable.store_id == store_id)
    total = await session.execute(stmt)
    return round(float(total.scalar() or 0), 2)


async def _control_account_balance(
    session: AsyncSession,
    tenant_id: UUID,
    code: str,
    as_at_date: datetime,
    store_id: UUID | None = None,
) -> float:
    """Balance of the general-ledger control account backing a sub-ledger.

    Asset/liability control accounts carry their natural sign: 1100 is a debit
    balance, 2000 a credit balance.
    """
    account = await get_account_by_code(session, tenant_id, code)
    if account is None:
        return 0.0
    return round(
        await _get_account_balance(
            session=session,
            account_id=account.id,
            account_type=account.account_type,
            as_at_date=as_at_date,
            store_id=store_id,
        ),
        2,
    )


async def _get_account_balance(
    session: AsyncSession,
    account_id: UUID,
    account_type: str,
    as_at_date: datetime,
    store_id: UUID | None = None,
) -> float:
    """Calculate the balance of a single account as of a specific date.

    For asset and expense accounts: balance = total debits - total credits
    For liability, equity, and revenue accounts: balance = total credits - total debits

    Args:
        session: The async SQLAlchemy database session to use.
        account_id: The UUID of the account to calculate balance for.
        account_type: The type of account ("asset", "liability", "equity", etc.).
        as_at_date: The date to calculate the balance for.
        store_id: When given, only entries whose journal is tagged with this
            store are counted (NULL = all stores).

    Returns:
        The account balance as a float in NGN.
    """
    query = select(
        func.coalesce(func.sum(JournalEntry.debit), 0).label("total_debit"),
        func.coalesce(func.sum(JournalEntry.credit), 0).label("total_credit"),
    ).join(
        Journal, Journal.id == JournalEntry.journal_id
    ).where(
        JournalEntry.account_id == account_id,
        JournalEntry.status == "posted",
        Journal.accounting_date <= as_at_date.date(),
    )
    if store_id is not None:
        query = query.where(Journal.store_id == store_id)

    result = await session.execute(query)
    row = result.one()

    total_debit = float(row.total_debit)
    total_credit = float(row.total_credit)

    # Asset/Expense: debit increases, credit decreases
    # Liability/Equity/Revenue: credit increases, debit decreases
    if account_type in ("asset", "expense"):
        return total_debit - total_credit
    else:
        return total_credit - total_debit


# ═══════════════════════════════════════════════════════════════════════════════
#  CASH FLOW REPOSITORY
# ═══════════════════════════════════════════════════════════════════════════════


async def get_cash_flow(
    session: AsyncSession,
    tenant_id: UUID,
    from_date: datetime | None = None,
    to_date: datetime | None = None,
    store_id: UUID | None = None,
) -> dict:
    """Calculate the Cash Flow Statement for a period.

    The Cash Flow Statement shows how cash moved in and out of the business
    during a specific period, separating operating, investing, financing, and
    excluded movements.

    Each cash-equivalent movement is attributed to its noncash counterpart's
    configured class. Cash-equivalent transfers are omitted from category totals.

    Args:
        session: The async SQLAlchemy database session to use.
        tenant_id: The business tenant to calculate for.
        from_date: The start of the period. If None, defaults to 30 days ago.
        to_date: The end of the period. If None, defaults to today.
        store_id: When given, only journals tagged with this store are
            counted (NULL = all stores, the historical behaviour).

    Returns category details and legacy operating lines. Unclassified movements
    raise a ValueError that identifies the account and journal.
    """
    if from_date is None:
        from_date = datetime.now(UTC) - timedelta(days=30)
    if to_date is None:
        to_date = datetime.now(UTC)

    cash_accounts = (
        await session.execute(
            select(ChartOfAccount).where(
                ChartOfAccount.tenant_id == tenant_id,
                ChartOfAccount.status == "active",
                ChartOfAccount.is_cash_equivalent.is_(True),
            )
        )
    ).scalars().all()
    cash_ids = {account.id for account in cash_accounts}
    if not cash_ids:
        return {
            "period": {
                "from": from_date.date().isoformat(),
                "to": to_date.date().isoformat(),
            },
            "operating": {"inflows": [], "outflows": [], "net": 0.0},
            "investing": {"inflows": [], "outflows": [], "net": 0.0},
            "financing": {"inflows": [], "outflows": [], "net": 0.0},
            "excluded": {"inflows": [], "outflows": [], "net": 0.0},
            "inflows": [],
            "outflows": [],
            "total_inflows": 0.0,
            "total_outflows": 0.0,
            "net_cash_flow": 0.0,
        }

    journal_ids = (
        await session.execute(
            select(Journal.id).join(
                JournalEntry, JournalEntry.journal_id == Journal.id
            ).where(
                Journal.tenant_id == tenant_id,
                Journal.status == "posted",
                Journal.accounting_date >= from_date.date(),
                Journal.accounting_date <= to_date.date(),
                JournalEntry.tenant_id == tenant_id,
                JournalEntry.account_id.in_(cash_ids),
                JournalEntry.status == "posted",
                (Journal.store_id == store_id) if store_id is not None else True,
            ).distinct()
        )
    ).scalars().all()

    categories = ("operating", "investing", "financing", "excluded")
    totals = {
        category: {"inflows": [], "outflows": [], "net": 0.0}
        for category in categories
    }
    inflows: list[dict] = []
    outflows: list[dict] = []

    for journal_id in journal_ids:
        journal = (
            await session.execute(
                select(Journal).where(Journal.id == journal_id)
            )
        ).scalar_one()
        entries = (
            await session.execute(
                select(JournalEntry).where(
                    JournalEntry.journal_id == journal_id,
                    JournalEntry.tenant_id == tenant_id,
                    JournalEntry.status == "posted",
                )
            )
        ).scalars().all()

        cash_entries = [entry for entry in entries if entry.account_id in cash_ids]
        noncash_entries = [entry for entry in entries if entry.account_id not in cash_ids]
        if not cash_entries or not noncash_entries:
            continue
        if all(entry.account_id in cash_ids for entry in entries):
            continue

        account_ids = {entry.account_id for entry in noncash_entries}
        counterpart_accounts = (
            await session.execute(
                select(ChartOfAccount).where(
                    ChartOfAccount.tenant_id == tenant_id,
                    ChartOfAccount.id.in_(account_ids),
                )
            )
        ).scalars().all()
        accounts_by_id = {account.id: account for account in counterpart_accounts}

        for counterpart in noncash_entries:
            counterpart_account = accounts_by_id.get(counterpart.account_id)
            if counterpart_account is None:
                raise ValueError(
                    f"Unclassified cash movement: account {counterpart.account_id} "
                    f"is missing for journal {journal.id}"
                )
            category = counterpart_account.cash_flow_class
            if category is None:
                raise ValueError(
                    f"Unclassified cash movement: account "
                    f"{counterpart_account.code} ({counterpart_account.id}) "
                    f"has no cash flow category in journal {journal.id}"
                )
            if category not in totals:
                raise ValueError(
                    f"Unclassified cash movement: account "
                    f"{counterpart_account.code} ({counterpart_account.id}) "
                    f"has invalid cash flow category {category!r} in journal {journal.id}"
                )
            if counterpart.debit > 0:
                movement = float(counterpart.debit)
                direction = "outflows"
            elif counterpart.credit > 0:
                movement = float(counterpart.credit)
                direction = "inflows"
            else:
                continue

            item = {
                "account_id": str(counterpart_account.id),
                "account_code": counterpart_account.code,
                "account_name": counterpart_account.name,
                "journal_number": journal.journal_number,
                "date": journal.accounting_date.isoformat(),
                "description": counterpart.description or journal.description,
                "amount": round(movement, 2),
            }
            totals[category][direction].append(item)
            if direction == "inflows":
                inflows.append(item)
            else:
                outflows.append(item)

    for category in categories:
        inflow_total = sum(item["amount"] for item in totals[category]["inflows"])
        outflow_total = sum(item["amount"] for item in totals[category]["outflows"])
        totals[category]["net"] = round(inflow_total - outflow_total, 2)

    total_inflows = sum(
        item["amount"]
        for category in categories
        for item in totals[category]["inflows"]
    )
    total_outflows = sum(
        item["amount"]
        for category in categories
        for item in totals[category]["outflows"]
    )

    return {
        "period": {
            "from": from_date.date().isoformat()
            if hasattr(from_date, "date")
            else str(from_date),
            "to": to_date.date().isoformat()
            if hasattr(to_date, "date")
            else str(to_date),
        },
        "operating": totals["operating"],
        "investing": totals["investing"],
        "financing": totals["financing"],
        "excluded": totals["excluded"],
        "inflows": inflows,
        "outflows": outflows,
        "total_inflows": round(total_inflows, 2),
        "total_outflows": round(total_outflows, 2),
        "net_cash_flow": round(total_inflows - total_outflows, 2),
    }


async def get_taxes_owed(
    session: AsyncSession, tenant_id: UUID, store_id: UUID | None = None
) -> list[dict]:
    """Per tax liability account: collected, remitted and still owed.

    Sales credit the account each time a tax is charged, and every remittance
    journal (reference_type ``tax_remittance``) debits it back. So both sums
    come from the ledger itself and can never disagree with what a later
    posting would refund: ``still_owed`` is exactly what remains, and the
    remittance route refuses an amount past it -- a second remittance of tax
    that already left the books is refused, not silently re-paid. VAT
    reclassification journals transfer collected and remitted totals between
    liability accounts without counting the transfer as a new tax event.

    With ``store_id``, only journals tagged with that store count: liabilities
    with no store are invisible to it, which is the store-switcher contract
    elsewhere in accounting.
    """
    from app.taxes.calc import account_code_for
    from app.taxes.models import Tax

    rows = (
        await session.execute(
            select(Tax).where(Tax.tenant_id == tenant_id, Tax.is_active == True)  # noqa: E712
        )
    ).scalars().all()

    codes: dict[str, set[str]] = {}
    for tax in rows:
        code = account_code_for(tax.name, tax.account_code)
        codes.setdefault(code, set()).add(tax.name)
    if not codes:
        return []

    now = datetime.now(UTC)
    lines: list[dict] = []
    for code, names in codes.items():
        account = await get_account_by_code(session, tenant_id, code)
        if account is None:
            continue

        base = (
            select(
                func.coalesce(func.sum(JournalEntry.credit), 0).label("credits"),
                func.coalesce(func.sum(JournalEntry.debit), 0).label("debits_all"),
                func.coalesce(
                    func.sum(
                        case(
                            (
                                Journal.reference_type.in_(
                                    ("tax_remittance", "vat_remittance_reclassification")
                                ),
                                JournalEntry.debit,
                            ),
                            else_=0,
                        )
                    ),
                    0,
                ).label("debits_remittance"),
                func.coalesce(
                    func.sum(
                        case(
                            (
                                Journal.reference_type
                                == "vat_collection_reclassification",
                                JournalEntry.debit,
                            ),
                            else_=0,
                        )
                    ),
                    0,
                ).label("debits_collection_reclassification"),
                func.coalesce(
                    func.sum(
                        case(
                            (
                                Journal.reference_type
                                == "vat_remittance_reclassification",
                                JournalEntry.credit,
                            ),
                            else_=0,
                        )
                    ),
                    0,
                ).label("credits_remittance_reclassification"),
            )
            .select_from(JournalEntry)
            .join(Journal, JournalEntry.journal_id == Journal.id)
            .where(
                JournalEntry.account_id == account.id,
                JournalEntry.tenant_id == tenant_id,
                JournalEntry.status == "posted",
            )
        )
        if store_id is not None:
            base = base.where(Journal.store_id == store_id)
        totals = (await session.execute(base)).one()
        collected = float(
            totals.credits
            - totals.debits_collection_reclassification
            - totals.credits_remittance_reclassification
        )
        remitted = float(
            totals.debits_remittance - totals.credits_remittance_reclassification
        )
        still_owed = float(totals.credits - totals.debits_all)
        lines.append(
            {
                "account_code": code,
                "account_name": account.name,
                "collected": round(collected, 2),
                "remitted": round(remitted, 2),
                "still_owed": round(still_owed, 2),
                "tax_names": sorted(names),
            }
        )
    lines.sort(key=lambda item: item["account_code"])
    return lines


async def get_tax_remittances(
    session: AsyncSession,
    tenant_id: UUID,
    page: int = 1,
    page_size: int = 20,
    store_id: UUID | None = None,
    from_date: datetime | None = None,
    to_date: datetime | None = None,
) -> dict:
    """Paginated remittance journals, newest first.

    Amount lands on the debit leg against the tax account, so the account
    itself tells any other part of the reporting what left the business.
    ``store_id`` limits the history to remittances tagged with that store;
    ``from_date``/``to_date`` bound the record time (posted_at) inclusive of
    ``to_date``'s day.
    """
    base = (
        select(Journal, JournalEntry)
        .join(
            JournalEntry,
            (JournalEntry.journal_id == Journal.id)
            & (JournalEntry.debit > 0)
            & (JournalEntry.status == "posted"),
        )
        .where(
            Journal.tenant_id == tenant_id,
            Journal.reference_type == "tax_remittance",
            Journal.status == "posted",
            Journal.posted_at.isnot(None),
        )
    )
    if store_id is not None:
        base = base.where(Journal.store_id == store_id)
    if from_date is not None:
        base = base.where(Journal.posted_at >= from_date)
    if to_date is not None:
        base = base.where(Journal.posted_at <= to_date)
    total_count = (
        await session.execute(
            select(func.count()).select_from(base.subquery())
        )
    ).scalar() or 0

    rows = (
        await session.execute(
            base.order_by(Journal.posted_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()

    remittances = []
    codes = {entry.account_code for _, entry in rows}
    account_names: dict[str, str] = {}
    if codes:
        acct_rows = (
            await session.execute(
                select(ChartOfAccount).where(
                    ChartOfAccount.tenant_id == tenant_id,
                    ChartOfAccount.code.in_(codes),
                )
            )
        ).scalars().all()
        account_names = {a.code: a.name for a in acct_rows}
    for journal, entry in rows:
        remittances.append(
            {
                "journal_id": str(journal.id),
                "journal_number": journal.journal_number,
                "description": journal.description,
                "payment_date": (
                    journal.posted_at.isoformat() if journal.posted_at else None
                ),
                "account_code": entry.account_code,
                "account_name": account_names.get(entry.account_code, ""),
                "amount": float(entry.debit),
                "notes": entry.description,
                "store_id": str(journal.store_id) if journal.store_id else None,
            }
        )
    return {
        "remittances": remittances,
        "total": total_count,
        "page": page,
        "page_size": page_size,
    }


async def get_taxes_collected(
    session: AsyncSession,
    tenant_id: UUID,
    from_date: datetime | None = None,
    to_date: datetime | None = None,
    store_id: UUID | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict:
    """Report the tax collected per tax type over a period, plus a
    paginated list of the taxed sales behind the sums.

    The source of truth is the tax snapshot each sale carries in
    ``sales.tax_breakdown`` (name, rate, amount, account_code), so the
    report matches what was actually charged to customers even after a
    tax is renamed or repriced. Voided sales are excluded.

    Args:
        session: The async SQLAlchemy database session to use.
        tenant_id: The business tenant to calculate for.
        from_date: The start of the period. If None, defaults to 30 days ago.
        to_date: The end of the period. If None, defaults to now.
        store_id: When given, only sales at this store are counted.
        page: 1-based page of taxed sale lines.
        page_size: Lines per page.

    Returns:
        A dictionary with "taxes" (list of name/rate/amount/sale_count),
        "total_collected", "zero_tax_sales", and "items" (paginated sale
        lines with "sale_id", "sale_number", "date", "name", "rate",
        "amount"), plus "page", "page_size", "total_items", "has_more".
    """
    from app.sales.models import Sale

    if from_date is None:
        from_date = datetime.now(UTC) - timedelta(days=30)
    if to_date is None:
        to_date = datetime.now(UTC)

    base_filters = [
        Sale.tenant_id == tenant_id,
        Sale.status != "voided",
        Sale.created_at >= from_date,
        Sale.created_at <= to_date,
    ]
    if store_id is not None:
        base_filters.append(Sale.store_id == store_id)

    summary = await session.execute(
        select(Sale.id, Sale.tax_breakdown).where(*base_filters)
    )
    aggregate: dict[tuple[str, float], dict] = {}
    total = 0.0
    zero_tax_sales = 0

    for row in summary.all():
        breakdown = row.tax_breakdown if isinstance(row.tax_breakdown, list) else None
        if not breakdown:
            zero_tax_sales += 1
            continue
        for line in breakdown:
            if not isinstance(line, dict):
                continue
            try:
                amount = float(line.get("amount") or 0)
                rate = float(line.get("rate") or 0)
            except (TypeError, ValueError):
                continue
            name = str(line.get("name") or "Tax")
            key = (name, rate)
            entry = aggregate.get(key)
            if entry is None:
                entry = aggregate[key] = {
                    "name": name,
                    "rate": rate,
                    "amount": 0.0,
                    "sales": set(),
                }
            entry["amount"] += amount
            entry["sales"].add(row.id)

    taxes = []
    for key, entry in sorted(aggregate.items()):
        amount = round(entry["amount"], 2)
        taxes.append({
            "name": entry["name"],
            "rate": entry["rate"],
            "amount": amount,
            "sale_count": len(entry["sales"]),
        })
        total += amount

    lines_query = (
        select(Sale.id, Sale.sale_number, Sale.created_at, Sale.tax_breakdown)
        .where(*base_filters)
        .order_by(desc(Sale.created_at))
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    lines = await session.execute(lines_query)
    count_query = (
        select(func.count())
        .select_from(Sale)
        .where(*base_filters, Sale.tax_breakdown.isnot(None))
    )
    total_rows = (await session.execute(count_query)).scalar() or 0
    total_items = int(total_rows)
    items = []
    for row in lines.all():
        breakdown = row.tax_breakdown if isinstance(row.tax_breakdown, list) else None
        for line in breakdown or []:
            if not isinstance(line, dict):
                continue
            try:
                amount = float(line.get("amount") or 0)
                rate = float(line.get("rate") or 0)
            except (TypeError, ValueError):
                continue
            name = str(line.get("name") or "Tax")
            items.append({
                "sale_id": str(row.id),
                "sale_number": row.sale_number,
                "date": row.created_at.isoformat() if row.created_at else None,
                "name": name,
                "rate": rate,
                "amount": round(amount, 2),
            })

    return {
        "taxes": taxes,
        "total_collected": round(total, 2),
        "zero_tax_sales": zero_tax_sales,
        "items": items,
        "page": page,
        "page_size": page_size,
        "total_items": total_items,
        "has_more": page * page_size < total_items,
    }


# ═══════════════════════════════════════════════════════════════════════════════
#  FINANCIAL DASHBOARD REPOSITORY
# ═══════════════════════════════════════════════════════════════════════════════


async def get_financial_dashboard(
    session: AsyncSession,
    tenant_id: UUID,
) -> dict:
    """Get key financial metrics for the dashboard.

    This function aggregates multiple financial metrics into a single response
    for display on the financial dashboard. It provides a quick overview of the
    business's financial health.

    Metrics included:
        1. Total Revenue (this month)
        2. Total Expenses (this month)
        3. Net Profit (this month)
        4. Cash Balance (current)
        5. Outstanding AR (total owed by customers)
        6. Outstanding AP (total owed to vendors)
        7. Top Expense Categories (this month)

    Args:
        session: The async SQLAlchemy database session to use.
        tenant_id: The business tenant to calculate for.

    Returns:
        A dictionary containing all dashboard metrics.
    """
    now = datetime.now(UTC)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    # Cash balance from journal entries
    cash_balance = await _get_account_balance(
        session=session,
        account_id=await _get_account_id_by_code(session, tenant_id, "1000"),
        account_type="asset",
        as_at_date=now,
    )

    # Outstanding AR
    ar_result = await session.execute(
        select(func.coalesce(func.sum(AccountReceivable.balance), 0)).where(
            AccountReceivable.tenant_id == tenant_id,
            AccountReceivable.status.in_(["pending", "overdue", "partial"]),
        )
    )
    outstanding_ar = float(ar_result.scalar() or 0)

    # Outstanding AP
    ap_result = await session.execute(
        select(func.coalesce(func.sum(AccountPayable.balance), 0)).where(
            AccountPayable.tenant_id == tenant_id,
            AccountPayable.status.in_(["pending", "overdue", "partial"]),
        )
    )
    outstanding_ap = float(ap_result.scalar() or 0)

    # Expense summary this month
    expense_summary = await get_expense_summary(
        session=session,
        tenant_id=tenant_id,
        from_date=month_start,
        to_date=now,
    )
    total_expenses = sum(expense_summary.values())

    return {
        "cash_balance": round(cash_balance, 2),
        "outstanding_receivable": round(outstanding_ar, 2),
        "outstanding_payable": round(outstanding_ap, 2),
        "total_expenses_this_month": round(total_expenses, 2),
        "expense_by_category": {k: round(v, 2) for k, v in expense_summary.items()},
    }


async def _get_account_id_by_code(
    session: AsyncSession,
    tenant_id: UUID,
    code: str,
) -> UUID:
    """Helper to get account ID by code. Raises if not found.

    Args:
        session: The async SQLAlchemy database session to use.
        tenant_id: The business tenant to filter by.
        code: The account code to look up.

    Returns:
        The UUID of the account.

    Raises:
        ValueError: If no account with the given code exists for the tenant.
    """
    account = await get_account_by_code(session, tenant_id, code)
    if not account:
        raise ValueError(f"Account with code '{code}' not found for tenant {tenant_id}")
    return account.id
