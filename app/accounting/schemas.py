"""Pydantic schemas for accounting domain.

Two schema layers:
- Command schemas (with tenant_id) — used by bridge.py / service layer
- Request/Response schemas (without tenant_id) — used by route handlers
"""

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


# ═══════════════════════════════════════════════════════════════════════════════
#  SERVICE-LAYER COMMAND SCHEMAS (used by bridge.py / service)
# ═══════════════════════════════════════════════════════════════════════════════


class ChartOfAccountCreateCommand(BaseModel):
    tenant_id: UUID
    code: str = Field(..., min_length=1, max_length=20)
    name: str = Field(..., min_length=1, max_length=100)
    account_type: str = Field(..., min_length=1, max_length=30)
    parent_id: UUID | None = None
    cash_flow_class: str | None = None
    is_cash_equivalent: bool = False


class ChartOfAccountResult(BaseModel):
    id: UUID
    tenant_id: UUID
    code: str
    name: str
    account_type: str
    status: str


class JournalCreateCommand(BaseModel):
    tenant_id: UUID
    description: str = Field(..., min_length=1)
    accounting_date: date | None = None
    reference_id: UUID | None = None
    reference_type: str | None = None
    actor_id: UUID | None = None
    correlation_id: str | None = None
    store_id: UUID | None = None


class JournalEntryLine(BaseModel):
    account_id: UUID
    account_code: str = Field(..., min_length=1, max_length=20)
    debit: float = 0
    credit: float = 0
    description: str | None = None


class JournalPostCommand(BaseModel):
    journal_id: UUID
    actor_id: UUID | None = None
    correlation_id: str | None = None


class JournalResult(BaseModel):
    id: UUID
    tenant_id: UUID
    journal_number: str
    description: str
    status: str
    reference_id: str | None
    reference_type: str | None


class CommissionRecordCommand(BaseModel):
    tenant_id: UUID
    sale_id: UUID
    user_id: UUID
    amount: float
    rate_pct: float
    correlation_id: str | None = None


class CommissionResult(BaseModel):
    id: UUID
    tenant_id: UUID
    sale_id: UUID
    user_id: UUID
    amount: float
    rate_pct: float
    status: str


class AccountsReceivableCreateCommand(BaseModel):
    tenant_id: UUID
    invoice_id: UUID | None = None
    customer_id: UUID
    customer_name: str = Field(..., min_length=1, max_length=200)
    invoice_number: str = Field(..., min_length=1, max_length=50)
    amount: float = Field(..., gt=0)
    due_date: datetime
    store_id: UUID | None = None


class AccountsReceivableResult(BaseModel):
    id: UUID
    tenant_id: UUID
    customer_id: UUID
    customer_name: str
    invoice_number: str
    amount: float
    amount_paid: float
    balance: float
    due_date: datetime
    status: str
    store_id: UUID | None = None


class AccountsPayableCreateCommand(BaseModel):
    tenant_id: UUID
    bill_number: str = Field(..., min_length=1, max_length=50)
    vendor_name: str = Field(..., min_length=1, max_length=200)
    description: str | None = None
    amount: float = Field(..., gt=0)
    due_date: datetime
    store_id: UUID | None = None


class AccountsPayableResult(BaseModel):
    id: UUID
    tenant_id: UUID
    bill_number: str
    vendor_name: str
    description: str | None
    amount: float
    amount_paid: float
    balance: float
    due_date: datetime
    status: str
    store_id: UUID | None = None


class ExpenseCreateCommand(BaseModel):
    tenant_id: UUID
    category: str = Field(..., min_length=1, max_length=50)
    description: str = Field(..., min_length=1)
    amount: float = Field(..., gt=0)
    expense_date: datetime
    account_id: UUID | None = None
    created_by: UUID
    vendor: str | None = None
    receipt_url: str | None = None
    store_id: UUID | None = None


class ExpenseResult(BaseModel):
    id: UUID
    tenant_id: UUID
    expense_number: str
    category: str
    description: str
    amount: float
    vendor: str | None
    receipt_url: str | None
    expense_date: datetime
    account_id: UUID
    journal_id: UUID | None
    created_by: UUID
    store_id: UUID | None = None


class PaymentRecordCommand(BaseModel):
    tenant_id: UUID
    amount: float = Field(..., gt=0)
    payment_date: datetime
    notes: str | None = None


# ═══════════════════════════════════════════════════════════════════════════════
#  ROUTE REQUEST SCHEMAS (tenant_id injected from auth context)
# ═══════════════════════════════════════════════════════════════════════════════


class CreateAccountRequest(BaseModel):
    code: str = Field(..., min_length=1, max_length=20)
    name: str = Field(..., min_length=1, max_length=100)
    account_type: str = Field(..., min_length=1, max_length=30)
    parent_id: str | None = None
    cash_flow_class: Literal["operating", "investing", "financing", "excluded"] | None = None
    is_cash_equivalent: bool = False


class UpdateAccountRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    cash_flow_class: Literal["operating", "investing", "financing", "excluded"] | None = None
    is_cash_equivalent: bool | None = None


class ToggleAccountStatusRequest(BaseModel):
    status: str = Field(..., pattern=r"^(active|inactive)$")


class JournalEntryLineRequest(BaseModel):
    account_id: str
    account_code: str = Field(..., min_length=1, max_length=20)
    debit: float = 0
    credit: float = 0
    description: str | None = None


class CreateJournalRequest(BaseModel):
    description: str = Field(..., min_length=1)
    entries: list[JournalEntryLineRequest]
    accounting_date: date | None = None
    reference_id: str | None = None
    ref_type: str | None = None
    store_id: str | None = None


class CreateReceivableRequest(BaseModel):
    customer_id: str
    customer_name: str = Field(..., min_length=1, max_length=200)
    invoice_number: str = Field(..., min_length=1, max_length=50)
    amount: float = Field(..., gt=0)
    due_date: str
    invoice_id: str | None = None
    store_id: str | None = None


class RecordPaymentRequest(BaseModel):
    amount: float = Field(..., gt=0)
    payment_date: str
    notes: str | None = None


class MoveToStoreRequest(BaseModel):
    """Move a receivable or payable to another store.

    ``store_id = None`` means untagged / all stores.

    ``supervisor_pin`` is required only when the caller is not an owner (or
    otherwise holds ``accounting:write``) themselves: re-attributing a document
    rewrites the store-level cash and receivable history behind it.
    """

    store_id: str | None = None
    supervisor_pin: str | None = Field(default=None, min_length=4, max_length=6, pattern=r"^\d+$")


class PaymentResponse(BaseModel):
    """One row from the AR/AP payment ledger."""

    id: str = ""
    amount: float = 0
    payment_date: str = ""
    notes: str | None = None
    recorded_by: str | None = None
    created_at: str = ""


class CreatePayableRequest(BaseModel):
    bill_number: str = Field(..., min_length=1, max_length=50)
    vendor_name: str = Field(..., min_length=1, max_length=200)
    # Set when the vendor was picked from the vendor list rather than typed.
    vendor_id: str | None = None
    description: str | None = None
    amount: float = Field(..., gt=0)
    due_date: str
    store_id: str | None = None
    # Which expense the bill relates to. Drives the counterpart account of the
    # accrual journal (Dr expense / Cr 2000), resolved server-side.
    expense_category: str = "other"


class CreateExpenseRequest(BaseModel):
    category: str = Field(..., min_length=1, max_length=50)
    description: str = Field(..., min_length=1)
    amount: float = Field(..., gt=0)
    expense_date: str
    vendor: str | None = None
    receipt_url: str | None = None
    store_id: str | None = None


# ═══════════════════════════════════════════════════════════════════════════════
#  ROUTE RESPONSE SCHEMAS
# ═══════════════════════════════════════════════════════════════════════════════


class AccountResponse(BaseModel):
    id: str = ""
    tenant_id: str = ""
    code: str = ""
    name: str = ""
    account_type: str = ""
    status: str = "active"
    cash_flow_class: str | None = None
    is_cash_equivalent: bool = False


class JournalCreatedResponse(BaseModel):
    journal_id: str = ""


class JournalListItem(BaseModel):
    id: str = ""
    journal_number: str = ""
    description: str = ""
    status: str = "draft"
    entry_count: int = 0
    total_debit: float = 0
    total_credit: float = 0
    created_at: str | None = None


class TrialBalanceItem(BaseModel):
    account_id: str = ""
    account_code: str = ""
    account_name: str = ""
    account_type: str = ""
    debit: float = 0
    credit: float = 0


class PnLLineItem(BaseModel):
    account_id: str = ""
    account_code: str = ""
    account_name: str = ""
    amount: float = 0


class ProfitAndLossResponse(BaseModel):
    revenue: list[PnLLineItem] = []
    expenses: list[PnLLineItem] = []
    total_revenue: float = 0
    total_expenses: float = 0


class BalanceSheetResponse(BaseModel):
    assets: list[PnLLineItem] = []
    liabilities: list[PnLLineItem] = []
    equity: list[PnLLineItem] = []
    total_assets: float = 0
    total_liabilities: float = 0
    total_equity: float = 0

    # Equity build-up. Earnings are not closed to Retained Earnings, so they
    # stay in the revenue and expense accounts until a close is implemented.
    capital: float = 0
    current_earnings: float = 0
    total_revenue: float = 0
    total_expenses: float = 0

    # Assets - Liabilities - Equity. Zero means the books balance.
    balance_check: float = 0

    # Sub-ledger vs control account. A non-zero difference means a receivable
    # or payable exists without its general-ledger entry (or vice versa).
    receivable_subledger: float = 0
    receivable_control: float = 0
    receivable_difference: float = 0
    payable_subledger: float = 0
    payable_control: float = 0
    payable_difference: float = 0


class CashFlowLineItem(BaseModel):
    account_id: str = ""
    account_code: str = ""
    account_name: str = ""
    journal_number: str = ""
    date: str = ""
    description: str = ""
    amount: float = 0


class CashFlowCategoryResponse(BaseModel):
    inflows: list[CashFlowLineItem] = []
    outflows: list[CashFlowLineItem] = []
    net: float = 0


class CashFlowResponse(BaseModel):
    """Category totals and legacy flat fields for all cash movements."""

    period: dict[str, str] = {}
    operating: CashFlowCategoryResponse = CashFlowCategoryResponse()
    investing: CashFlowCategoryResponse = CashFlowCategoryResponse()
    financing: CashFlowCategoryResponse = CashFlowCategoryResponse()
    excluded: CashFlowCategoryResponse = CashFlowCategoryResponse()
    inflows: list[PnLLineItem] = []
    outflows: list[PnLLineItem] = []
    total_inflows: float = 0
    total_outflows: float = 0
    net_cash_flow: float = 0


class TaxCollectedItem(BaseModel):
    name: str = ""
    rate: float = 0
    amount: float = 0
    sale_count: int = 0


class TaxCollectedLine(BaseModel):
    sale_id: str = ""
    sale_number: str = ""
    date: str | None = None
    name: str = ""
    rate: float = 0
    amount: float = 0


class TaxesCollectedResponse(BaseModel):
    taxes: list[TaxCollectedItem] = []
    total_collected: float = 0
    zero_tax_sales: int = 0
    items: list[TaxCollectedLine] = []
    page: int = 1
    page_size: int = 20
    total_items: int = 0
    has_more: bool = False


class TaxOwedLine(BaseModel):
    """One tax liability account and what is still un-remitted on it."""

    account_code: str = ""
    account_name: str = ""
    collected: float = 0
    remitted: float = 0
    still_owed: float = 0
    tax_names: list[str] = []


class TaxRemitRequest(BaseModel):
    account_code: str = Field(..., min_length=1)
    amount: float = Field(..., gt=0)
    payment_date: date
    method: str = "cash"  # cash | bank
    store_id: str | None = None
    notes: str | None = None


class TaxRemitResponse(BaseModel):
    account_code: str = ""
    account_name: str = ""
    amount: float = 0
    still_owed: float = 0
    journal_number: str = ""


class TaxRemittanceItem(BaseModel):
    """One posted remittance, for the history lists."""

    journal_id: str = ""
    journal_number: str = ""
    description: str = ""
    payment_date: str | None = None
    account_code: str = ""
    account_name: str = ""
    amount: float = 0
    notes: str | None = None
    store_id: str | None = None


class ReceivableResponse(BaseModel):
    id: str = ""
    tenant_id: str = ""
    customer_id: str | None = None
    customer_name: str = ""
    invoice_number: str = ""
    amount: float = 0
    amount_paid: float = 0
    balance: float = 0
    due_date: str = ""
    status: str = "pending"
    store_id: str | None = None
    # Set when the row comes from a payment call: the ledger row just written.
    payment_id: str | None = None
    journal_id: str | None = None
    error: str | None = None


class PayableResponse(BaseModel):
    id: str = ""
    tenant_id: str = ""
    bill_number: str = ""
    vendor_name: str = ""
    description: str | None = None
    amount: float = 0
    amount_paid: float = 0
    balance: float = 0
    due_date: str = ""
    status: str = "pending"
    store_id: str | None = None
    payment_id: str | None = None
    journal_id: str | None = None


class ExpenseResponse(BaseModel):
    id: str = ""
    tenant_id: str = ""
    expense_number: str = ""
    category: str = ""
    description: str = ""
    amount: float = 0
    vendor: str | None = None
    receipt_url: str | None = None
    expense_date: str = ""
    account_id: str = ""
    journal_id: str | None = None
    created_by: str = ""
    store_id: str | None = None


class FinancialDashboardResponse(BaseModel):
    cash_balance: float = 0
    outstanding_receivable: float = 0
    outstanding_payable: float = 0
    total_expenses_this_month: float = 0
    expense_by_category: dict[str, float] = {}
