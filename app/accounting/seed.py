"""Default Chart of Accounts seed data for Nigerian small businesses.

This module provides a pre-configured set of financial accounts that are
automatically created when a new business tenant is onboarded. The accounts
follow Nigerian small business accounting conventions and cover all major
financial categories: assets, liabilities, equity, revenue, and expenses.

Abbreviations Used in This Module
----------------------------------
- COA: Chart of Accounts -- the complete list of all financial accounts.
- NGN: Nigerian Naira -- the base currency for all financial amounts.
- COGS: Cost of Goods Sold -- the direct cost of products sold by the business.
- FK: Foreign Key -- a reference from one table to another.
- UUID: Universally Unique Identifier -- a 128-bit identifier for primary keys.

Account Code Conventions:
    - 1xxx: Asset accounts (things the business owns)
    - 2xxx: Liability accounts (things the business owes)
    - 3xxx: Equity accounts (owner's stake in the business)
    - 4xxx: Revenue accounts (money earned from sales)
    - 5xxx: Expense accounts (money spent on operations)
"""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import ChartOfAccount
from .schemas import ChartOfAccountCreateCommand


# ═══════════════════════════════════════════════════════════════════════════════
#  DEFAULT ACCOUNT DEFINITIONS
# ═══════════════════════════════════════════════════════════════════════════════

DEFAULT_ACCOUNTS: list[dict[str, str]] = [
    # ─────────────────────────────────────────────────────────────────────────
    #  ASSET ACCOUNTS (1xxx)
    #  Assets are resources owned by the business that have future economic value.
    #  Debit = increase asset, Credit = decrease asset.
    # ─────────────────────────────────────────────────────────────────────────
    {
        "code": "1000",
        "name": "Cash",
        "account_type": "asset",
    },
    {
        "code": "1010",
        "name": "Bank Account",
        "account_type": "asset",
    },
    {
        "code": "1100",
        "name": "Accounts Receivable",
        "account_type": "asset",
    },
    {
        "code": "1200",
        "name": "Inventory",
        "account_type": "asset",
    },
    {
        "code": "1300",
        "name": "Prepaid Expenses",
        "account_type": "asset",
    },
    {
        "code": "1500",
        "name": "Equipment",
        "account_type": "asset",
    },
    # ─────────────────────────────────────────────────────────────────────────
    #  LIABILITY ACCOUNTS (2xxx)
    #  Liabilities are obligations the business owes to external parties.
    #  Debit = decrease liability, Credit = increase liability.
    # ─────────────────────────────────────────────────────────────────────────
    {
        "code": "2000",
        "name": "Accounts Payable",
        "account_type": "liability",
    },
    {
        "code": "2100",
        "name": "Loans Payable",
        "account_type": "liability",
    },
    {
        "code": "2200",
        "name": "Unearned Revenue",
        "account_type": "liability",
    },
    {
        "code": "2300",
        "name": "VAT Payable",
        "account_type": "liability",
    },
    {
        # Tax that is not VAT still has to be owed to someone. Naming accounts
        # after a tax type we cannot know does not scale past VAT, so every tax
        # that is not VAT books here unless its creator says otherwise.
        "code": "2400",
        "name": "Other Taxes Payable",
        "account_type": "liability",
    },
    # ─────────────────────────────────────────────────────────────────────────
    #  EQUITY ACCOUNTS (3xxx)
    #  Equity represents the owner's claim on the business assets.
    #  Debit = decrease equity, Credit = increase equity.
    # ─────────────────────────────────────────────────────────────────────────
    {
        "code": "3000",
        "name": "Owner's Capital",
        "account_type": "equity",
    },
    {
        "code": "3100",
        "name": "Retained Earnings",
        "account_type": "equity",
    },
    # ─────────────────────────────────────────────────────────────────────────
    #  REVENUE ACCOUNTS (4xxx)
    #  Revenue is income earned from selling goods or providing services.
    #  Debit = decrease revenue, Credit = increase revenue.
    # ─────────────────────────────────────────────────────────────────────────
    {
        "code": "4000",
        "name": "Sales Revenue",
        "account_type": "revenue",
    },
    {
        "code": "4100",
        "name": "Service Revenue",
        "account_type": "revenue",
    },
    {
        "code": "4200",
        "name": "Other Income",
        "account_type": "revenue",
    },
    # ─────────────────────────────────────────────────────────────────────────
    #  EXPENSE ACCOUNTS (5xxx)
    #  Expenses are costs incurred to operate the business.
    #  Debit = increase expense, Credit = decrease expense.
    # ─────────────────────────────────────────────────────────────────────────
    {
        "code": "5000",
        "name": "Cost of Goods Sold",
        "account_type": "expense",
    },
    {
        "code": "5100",
        "name": "Rent",
        "account_type": "expense",
    },
    {
        "code": "5200",
        "name": "Utilities",
        "account_type": "expense",
    },
    {
        "code": "5300",
        "name": "Salaries",
        "account_type": "expense",
    },
    {
        "code": "5400",
        "name": "Supplies",
        "account_type": "expense",
    },
    {
        "code": "5500",
        "name": "Transportation",
        "account_type": "expense",
    },
    {
        "code": "5600",
        "name": "Marketing",
        "account_type": "expense",
    },
    {
        "code": "5700",
        "name": "Bank Charges",
        "account_type": "expense",
    },
    {
        "code": "5800",
        "name": "Phone & Internet",
        "account_type": "expense",
    },
    {
        "code": "5900",
        "name": "Miscellaneous",
        "account_type": "expense",
    },
]

DEFAULT_CASH_FLOW_CLASSES: dict[str, str] = {
    "1000": "excluded",
    "1010": "excluded",
    "1100": "operating",
    "1200": "operating",
    "1300": "operating",
    "1500": "investing",
    "2000": "operating",
    "2100": "financing",
    "2200": "operating",
    "2300": "operating",
    "2400": "operating",
    "3000": "financing",
    "3100": "financing",
    "4000": "operating",
    "4100": "operating",
    "4200": "operating",
    "5000": "operating",
    "5100": "operating",
    "5200": "operating",
    "5300": "operating",
    "5400": "operating",
    "5500": "operating",
    "5600": "operating",
    "5700": "operating",
    "5800": "operating",
    "5900": "operating",
}


# ═══════════════════════════════════════════════════════════════════════════════
#  EXPENSE CATEGORY MAPPING
# ═══════════════════════════════════════════════════════════════════════════════

EXPENSE_CATEGORY_ACCOUNT_MAP: dict[str, str] = {
    """Maps expense categories to their corresponding account codes.

    When an expense is recorded with a specific category, this mapping determines
    which expense account in the Chart of Accounts should be debited.

    Example:
        If expense category is "rent", account code "5100" (Rent) is debited.
        If expense category is "utilities", account code "5200" (Utilities) is debited.
    """
    "rent": "5100",
    "utilities": "5200",
    "salaries": "5300",
    "supplies": "5400",
    "transport": "5500",
    "marketing": "5600",
    "bank_charges": "5700",
    "phone_internet": "5800",
    "maintenance": "5900",
    "insurance": "5900",
    "taxes": "5900",
    "other": "5900",
}


# ═══════════════════════════════════════════════════════════════════════════════
#  SEED FUNCTION
# ═══════════════════════════════════════════════════════════════════════════════


async def seed_chart_of_accounts(
    tenant_id: UUID,
    session: AsyncSession,
) -> list[dict[str, str]]:
    """Seed the default Chart of Accounts for a new business tenant.

    This function creates all predefined accounts for a tenant. It skips any
    accounts that already exist (identified by tenant_id + code uniqueness).
    This makes the function idempotent -- safe to call multiple times.

    Args:
        tenant_id: The UUID of the business tenant to seed accounts for.
        session: The async SQLAlchemy database session to use for persistence.

    Returns:
        A list of dictionaries representing the accounts that were created.
        Each dictionary contains "code", "name", and "account_type" keys.
        Returns an empty list if all accounts already exist.

    Example:
        >>> created = await seed_chart_of_accounts(tenant_id=uuid4(), session=session)
        >>> print(f"Created {len(created)} accounts")
        Created 22 accounts
    """
    created_accounts: list[dict[str, str]] = []

    # One roundtrip for the idempotency check, then a single flush at the
    # end; per-account SELECT/INSERT pairs dominate registration latency on
    # high-RTT database links.
    existing_codes = set(
        (
            await session.execute(
                select(ChartOfAccount.code).where(ChartOfAccount.tenant_id == tenant_id)
            )
        ).scalars()
    )

    # Import here to avoid circular imports at module level
    from .service import plan_create_account

    for account_def in DEFAULT_ACCOUNTS:
        if account_def["code"] in existing_codes:
            continue

        command = ChartOfAccountCreateCommand(
            tenant_id=tenant_id,
            code=account_def["code"],
            name=account_def["name"],
            account_type=account_def["account_type"],
            cash_flow_class=DEFAULT_CASH_FLOW_CLASSES[account_def["code"]],
            is_cash_equivalent=account_def["code"] in {"1000", "1010"},
        )

        _, account_model = plan_create_account(command)
        session.add(account_model)
        created_accounts.append(account_def)

    if created_accounts:
        await session.flush()

    return created_accounts
