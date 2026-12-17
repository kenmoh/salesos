from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class _Base(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="ignore")


# ── Success responses ─────────────────────────────────────────────────────────


class SuccessResponse(_Base):
    success: bool = True


class PinStatusResponse(_Base):
    has_pin: bool = False
    expires_at: str | None = None


# ── Stores ────────────────────────────────────────────────────────────────────


class StoreCreated(_Base):
    id: str = ""
    name: str = ""
    address: str | None = None
    is_warehouse: bool = False
    status: str = "active"
    tax_enabled: bool = False
    created_at: str | None = None


class StoreSummary(_Base):
    id: str = ""
    name: str = ""
    address: str | None = None
    is_warehouse: bool = False
    status: str = "active"
    tax_enabled: bool = False
    created_at: str | None = None


class StoreCategory(_Base):
    id: str
    name: str
    description: str | None = None


class StoreProduct(_Base):
    id: str
    name: str
    sku: str | None = None
    selling_price: float = 0
    qty: float = 0
    reserved_qty: float = 0
    committed_qty: float = 0
    available: float = 0
    status: str = "active"


class StoreInventoryHealth(_Base):
    total_products: int = 0
    low_stock: int = 0
    out_of_stock: int = 0


class TopProductItem(_Base):
    product_id: str = ""
    product_name: str = ""
    total_qty: float = 0
    total_revenue: float = 0


class StoreStatsPeriod(_Base):
    from_date: str | None = None
    to_date: str | None = None


class StoreStats(_Base):
    revenue: float = 0
    sales_count: int = 0
    avg_order_value: float = 0
    top_products: list[TopProductItem] = []
    inventory_health: StoreInventoryHealth = StoreInventoryHealth()
    period: StoreStatsPeriod = StoreStatsPeriod()


class StoreDetails(_Base):
    store: StoreSummary | None = None
    categories: list[StoreCategory] = []
    products: list[StoreProduct] = []
    stats: StoreStats | None = None


# ── Categories ────────────────────────────────────────────────────────────────


class CategoryCreated(_Base):
    category_id: str = ""
    name: str = ""


class CategoryDetail(_Base):
    id: str = ""
    name: str = ""
    description: str | None = None


# ── Store Products ────────────────────────────────────────────────────────────


class StoreProductAdded(_Base):
    product_id: str = ""
    store_id: str = ""
    name: str | None = None
    sku: str | None = None
    selling_price: float | None = None
    qty: float = 0


class ProductCreatedForStore(_Base):
    product_id: str = ""
    store_id: str = ""
    name: str = ""
    sku: str | None = None
    selling_price: float = 0
    qty: float = 0
    auto_calc_tax: bool = False


class StoreProductsResponse(_Base):
    """Store product list with the current store's product quota."""

    data: list["StoreProductListItem"] = []
    total: int = 0
    page: int = 1
    page_size: int = 0
    catalog_total: int | None = None
    product_limit: int | None = None


class StoreProductListItem(_Base):
    id: str = ""
    #: Short public identifier the cart/checkout API uses for line items.
    public_id: str = ""
    name: str = ""
    sku: str | None = None
    selling_price: float = 0
    reorder_point: int = 0
    qty: float = 0
    available: float = 0
    status: str = "active"
    category: str | None = None
    qr_url: str | None = None
    expiry_date: date | None = None
    expiry_warning_days: int | None = None
    block_sale_after_expiry: bool = False
    auto_calc_tax: bool = False
    #: The taxes this product carries -- name, rate, account -- so a cart can
    #: show what it will be charged before the customer pays for it.
    taxes: list[dict] = []
    #: True when the product was removed from this store. The row and its
    #: quantity are kept so it can be restored.
    deleted: bool = False
    deleted_at: str | None = None


class StoreProductUpdated(_Base):
    product_id: str = ""
    store_id: str = ""
    name: str = ""
    sku: str | None = None
    description: str | None = None
    unit: str | None = None
    selling_price: float = 0
    cost_price: float = 0
    status: str = "active"
    expiry_date: date | None = None


class StoreProductDeleted(_Base):
    """The answer to a store scoped product removal.

    The removal is scoped to one store, so the answer says what happened to
    that store's copy. The quantity is kept on the stock row and comes back
    with the product when it is restored.
    """

    success: bool = True
    deleted: bool = True


class StoreProductRestored(_Base):
    """The answer to a restore. The product comes back with the quantity it
    had when it was removed."""

    success: bool = True
    restored: bool = True


# ── Stock ─────────────────────────────────────────────────────────────────────


class StockAdjustmentResult(_Base):
    adjustment_id: str = ""
    new_balance: float = 0


class StockBalanceItem(_Base):
    product_id: str = ""
    product_name: str | None = None
    sku: str | None = None
    qty: float = 0
    reserved_qty: float = 0
    committed_qty: float = 0
    available: float = 0
    min_stock_level: float = 0
    unit_cost: float | None = None
    auto_calc_tax: bool = False


class StockMovementItem(_Base):
    id: str
    product_id: str
    product_name: str | None = None
    product_sku: str | None = None
    store_id: str
    store_name: str | None = None
    movement_type: str
    qty_change: float
    balance_before: float
    balance_after: float
    reference_type: str | None = None
    reference_id: str | None = None
    reason: str | None = None
    unit_cost: float | None = None
    notes: str | None = None
    created_by: str | None = None
    created_at: datetime


class StoreProductDetail(_Base):
    id: str = ""
    #: Short public identifier the cart/checkout API uses for line items.
    public_id: str = ""
    name: str = ""
    sku: str | None = None
    description: str | None = None
    selling_price: float = 0
    cost_price: float = 0
    reorder_point: int = 0
    qty: float = 0
    reserved_qty: float = 0
    committed_qty: float = 0
    available: float = 0
    min_stock_level: float = 0
    unit_cost: float | None = None
    status: str = "active"
    image_url: str | None = None
    qr_url: str | None = None
    category: str | None = None
    category_id: str | None = None
    expiry_date: date | None = None
    expiry_warning_days: int | None = None
    block_sale_after_expiry: bool = False
    auto_calc_tax: bool = False
    unit: str = "unit"
    taxes: list[dict] = []
    history: list[StockMovementItem] = []
    #: True when the product was removed from this store. The quantity is kept
    #: on the stock row so a restore brings it back as it was.
    deleted: bool = False
    deleted_at: str | None = None


class LowStockItem(_Base):
    product_id: str = ""
    product_name: str = ""
    sku: str | None = None
    store_id: str = ""
    store_name: str | None = None
    qty: float = 0
    min_stock_level: float = 0
    available: float = 0


class DistributeResult(_Base):
    from_adjustment_id: str = ""
    to_adjustment_id: str = ""
    from_new_balance: float = 0
    to_new_balance: float = 0


class SyncResult(_Base):
    synced: int
    skipped: int


class MinStockLevelResult(_Base):
    store_id: str = ""
    product_id: str = ""
    min_stock_level: float = 0


# ── Transfer Requests ─────────────────────────────────────────────────────────


class TransferRequestDetail(_Base):
    id: str = ""
    request_number: str | None = None
    item_name: str | None = None
    product_id: str = ""
    supplying_product_id: str | None = None
    requesting_store_id: str = ""
    supplying_store_id: str = ""
    requesting_store_name: str | None = None
    supplying_store_name: str | None = None
    requested_qty: float = 0
    approved_qty: float | None = None
    fulfilled_qty: float | None = None
    status: str = "pending"
    notes: str | None = None
    decision_note: str | None = None
    rejection_reason: str | None = None
    created_by: str | None = None
    created_by_name: str | None = None
    approved_by: str | None = None
    approved_by_name: str | None = None
    fulfilled_by: str | None = None
    fulfilled_by_name: str | None = None
    pin_verified_by: str | None = None
    pin_verified_by_name: str | None = None
    approved_at: datetime | None = None
    rejected_at: datetime | None = None
    fulfilled_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class TransferRequestCreated(TransferRequestDetail):
    pass


class TransferRequestApproved(_Base):
    request_id: str = ""
    request_number: str | None = None
    status: str = "pending"
    approved_qty: float | None = None


class TransferRequestRejected(_Base):
    request_id: str = ""
    request_number: str | None = None
    status: str = "rejected"
    rejection_reason: str | None = None


class TransferFulfilled(_Base):
    request_id: str = ""
    request_number: str | None = None
    status: str = "fulfilled"
    from_adjustment_id: str = ""
    to_adjustment_id: str = ""
    from_new_balance: float = 0
    to_new_balance: float = 0
    fulfilled_qty: float = 0


# ── Distributions ────────────────────────────────────────────────────────────


class DistributionItemRead(_Base):
    id: str = ""
    item_name: str = ""
    source_product_id: str = ""
    destination_product_id: str | None = None
    qty_dispatched: float = 0
    qty_received: float = 0
    qty_damaged: float = 0
    shortage: float = 0
    condition_dispatched: str | None = None
    condition_received: str | None = None
    damage_notes: str | None = None
    receive_notes: str | None = None
    notes: str | None = None
    created_at: datetime | None = None


class DistributionRead(_Base):
    id: str = ""
    distribution_number: str | None = None
    from_store_id: str = ""
    to_store_id: str = ""
    from_store_name: str | None = None
    to_store_name: str | None = None
    status: str = "in_transit"
    notes: str | None = None
    dispatched_by: str | None = None
    dispatched_at: datetime | None = None
    received_by: str | None = None
    received_at: datetime | None = None
    cancelled_by: str | None = None
    cancelled_at: datetime | None = None
    cancel_reason: str | None = None
    pin_verified_by: str | None = None
    created_by: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    items: list[DistributionItemRead] = []
    qty_dispatched: float = 0
    qty_received: float = 0
    qty_damaged: float = 0
    shortage: float = 0


class DistributionListItem(_Base):
    id: str = ""
    distribution_number: str | None = None
    from_store_id: str = ""
    to_store_id: str = ""
    from_store_name: str | None = None
    to_store_name: str | None = None
    status: str = "in_transit"
    notes: str | None = None
    qty_dispatched: float = 0
    qty_received: float = 0
    qty_damaged: float = 0
    shortage: float = 0
    created_at: datetime | None = None
    updated_at: datetime | None = None


class DistributionCreated(DistributionRead):
    pass


class DistributionReceived(_Base):
    distribution_id: str = ""
    distribution_number: str | None = None
    status: str = "received"
    qty_received: float = 0
    qty_damaged: float = 0
    shortage: float = 0


class DistributionCancelled(_Base):
    distribution_id: str = ""
    distribution_number: str | None = None
    status: str = "cancelled"


# ── Auth ──────────────────────────────────────────────────────────────────────


class TokenPair(_Base):
    access_token: str = ""
    refresh_token: str = ""


class AuthUser(_Base):
    id: str = ""
    user_id: str = ""
    email: str = ""
    full_name: str | None = None
    role: str | None = None
    business_id: str | None = None
    status: str | None = None
    permissions: list[str] = []
    totp_enabled: bool | None = None
    auto_create_cart: bool | None = None
    last_login_at: str | None = None
    last_device_type: str | None = None
    last_browser: str | None = None
    last_seen_at: str | None = None
    last_ip_address: str | None = None
    avatar_url: str | None = None
    store_id: str | None = None


class LoginResponse(_Base):
    tokens: TokenPair | None = None
    user: AuthUser | None = None
    requires_totp: bool = False


class RegistrationResponse(_Base):
    tenant: dict = {}
    user: AuthUser | None = None


class SessionInfo(_Base):
    id: str = ""
    user_id: str = ""
    employee_name: str | None = None
    email: str | None = None
    status: str | None = None
    device_name: str | None = None
    user_agent: str | None = None
    ip_address: str | None = None
    created_at: str | None = None
    last_active_at: str | None = None


class TOTPSetupResponse(_Base):
    secret: str = ""
    otpauth_url: str = ""
    issuer: str | None = None


class EmployeeCreated(_Base):
    id: str = ""
    email: str = ""
    full_name: str | None = None
    phone: str | None = None
    roles: list[str] = []
    store_id: str | None = None


class EmployeeListItem(_Base):
    id: str = ""
    email: str = ""
    full_name: str | None = None
    role: str | None = None
    roles: list[str] = []
    is_active: bool = True
    status: str = "active"
    phone: str | None = None
    store_id: str | None = None
    last_login_at: str | None = None
    last_device_type: str | None = None
    last_browser: str | None = None
    last_seen_at: str | None = None
    last_ip_address: str | None = None
    created_at: str | None = None
    deleted: bool = False
    deleted_at: str | None = None


class EmployeeDeleted(_Base):
    """The answer to an employee removal.

    The row stays, so the answer carries the moment of the removal: a client
    can show it without reading the list back.
    """

    success: bool = True
    id: str = ""
    deleted: bool = True
    deleted_at: str | None = None


class RoleCreated(_Base):
    id: str = ""
    name: str = ""
    description: str | None = None


class RoleDetail(_Base):
    id: str = ""
    name: str = ""
    rank: int = 0
    # True for the roles every tenant is seeded with; clients render them
    # read-only and tenants compose custom roles instead.
    builtin: bool = False
    description: str | None = None
    permissions: list[str] = []


class PermissionItem(_Base):
    id: str = ""
    name: str = ""
    description: str | None = None


class UserRoleResult(_Base):
    user_id: str = ""
    role: str = ""


class AuditLogItem(_Base):
    id: str = ""
    user_id: str | None = None
    action: str = ""
    resource: str | None = None
    details: dict | None = None
    created_at: str | None = None


# ── Cart ──────────────────────────────────────────────────────────────────────


# ── Sales ─────────────────────────────────────────────────────────────────────


class SaleCreated(_Base):
    id: str = ""
    sale_number: str = ""
    total: float = 0
    amount_paid: float = 0
    status: str = "pending"


class SaleDetail(_Base):
    id: str = ""
    sale_number: str = ""
    status: str = "pending"
    customer_name: str | None = None
    customer_phone: str | None = None
    store_id: str | None = None
    subtotal: float = 0
    discount: float = 0
    tax: float = 0
    tax_breakdown: list[dict] = []
    total: float = 0
    amount_paid: float = 0
    payment_methods: dict | None = None
    notes: str | None = None
    items: list[dict] = []
    created_at: datetime | None = None


class SaleListItem(_Base):
    id: str = ""
    sale_number: str = ""
    status: str = "pending"
    customer_name: str | None = None
    total: float = 0
    amount_paid: float = 0
    item_count: int = 0
    created_at: datetime | None = None


class SaleReturnResult(_Base):
    sale_id: str = ""
    status: str = "pending"
    refund_amount: float = 0


# ── Payments ──────────────────────────────────────────────────────────────────


class CashPaymentResult(_Base):
    payment_id: str = ""
    sale_id: str = ""
    amount: float = 0
    method: str = "cash"


class CardPaymentResult(_Base):
    payment_id: str = ""
    sale_id: str = ""
    amount: float = 0
    status: str = "pending"
    method: str = "card"
    flutterwave_ref: str | None = None
    payment_link: str | None = None
    payment_url: str | None = None
    qr_code_base64: str | None = None
    tx_ref: str | None = None


class TransferPaymentResult(_Base):
    payment_id: str = ""
    sale_id: str = ""
    amount: float = 0
    status: str = "pending"
    method: str = "transfer"
    account_number: str | None = None
    bank_name: str | None = None
    tx_ref: str | None = None
    expiry_date: str | None = None


class SplitSuggestion(_Base):
    cash: float = 0
    card: float = 0
    transfer: float = 0
    total: float = 0


class SplitPaymentResult(_Base):
    payment_id: str = ""
    sale_id: str = ""
    splits: dict = {}
    sale_status: str | None = None
    balance: float | None = None


class SubaccountCreated(_Base):
    id: str = ""
    account_number: str | None = None
    bank_name: str | None = None
    status: str = "active"


class BankInfo(_Base):
    name: str = ""
    code: str = ""


class ResolvedAccount(_Base):
    account_number: str = ""
    account_name: str = ""
    bank_code: str = ""
    bank_name: str | None = None


class PaymentIntentStatus(_Base):
    method: str = ""
    status: str = ""
    tx_ref: str | None = None
    amount: float = 0


class PaymentStatusResponse(_Base):
    sale_id: str = ""
    status: str = "pending"
    amount_paid: float = 0
    total: float = 0
    intents: list[PaymentIntentStatus] = []


class PendingPaymentSummary(_Base):
    intent_id: str = ""
    sale_id: str = ""
    sale_number: str = ""
    method: str = ""
    amount: float = 0
    created_at: str = ""
    authorization_url: str | None = None
    qr_code_base64: str | None = None
    account_number: str | None = None
    bank_name: str | None = None
    tx_ref: str | None = None
    expiry_date: str | None = None


# ── Reports ───────────────────────────────────────────────────────────────────


class _MetricDelta(_Base):
    current: float = 0
    previous: float = 0
    change_pct: float = 0


class DashboardSummary(_Base):
    revenue: _MetricDelta = _MetricDelta()
    sales_count: _MetricDelta = _MetricDelta()
    avg_order_value: _MetricDelta = _MetricDelta()
    top_product: dict | None = None
    low_stock_count: int = 0
    active_users: int = 0
    pending_documents: int = 0
    payment_collection_rate: float = 0


class SalesSummary(_Base):
    items: list[dict] = []
    totals: dict = {}


class ProductStockSeries(_Base):
    items: list[dict] = []
    totals: dict = {}


class ProductSalesSeries(_Base):
    items: list[dict] = []
    totals: dict = {}


class TopProduct(_Base):
    product_id: str
    product_name: str
    sku: str = ""
    qty_sold: float = 0
    revenue: float = 0
    avg_selling_price: float = 0
    margin_pct: float = 0


class PaymentBreakdown(_Base):
    cash: float = 0
    card: float = 0
    transfer: float = 0
    total: float = 0


class CashierPerformanceItem(_Base):
    user_id: str
    sales_count: int = 0
    total_revenue: float = 0
    avg_transaction: float = 0
    void_count: int = 0


class InventoryAlertsSummary(_Base):
    total_products: int = 0
    low_stock: int = 0
    out_of_stock: int = 0


class InventoryAlertsResult(_Base):
    summary: InventoryAlertsSummary
    items: list[dict] = []


class ProfitLossResult(_Base):
    revenue: float = 0
    cost_of_goods: float = 0
    gross_profit: float = 0
    expenses: float = 0
    net_profit: float = 0
    items: list[dict] = []
    totals: dict = {}


class CustomerInsightsResult(_Base):
    summary: dict = {}
    top_customers: list[dict] = []


class DocumentSummaryResult(_Base):
    summary: dict = {}
    aging: list[dict] = []


# ── Documents ─────────────────────────────────────────────────────────────────


class DocumentCreated(_Base):
    doc_id: str = ""
    doc_type: str = ""
    doc_number: str = ""
    status: str = "draft"


class DocumentDetail(_Base):
    id: str = ""
    doc_type: str = ""
    doc_number: str = ""
    status: str = "draft"
    customer_id: str | None = None
    customer_name: str | None = None
    customer_email: str | None = None
    customer_phone: str | None = None
    customer_address: str | None = None
    due_date: datetime | None = None
    store_id: str | None = None
    subtotal: float = 0
    discount: float = 0
    tax: float = 0
    #: Tax snapshots from the line items, grouped by tax for display.
    tax_breakdown: list[dict] = []
    total: float = 0
    items: list[dict] = []
    notes: str | None = None
    terms: str | None = None
    show_bank_details: bool = False
    created_at: datetime | None = None
    source_invoice_id: str | None = None
    invoice_number: str | None = None
    payment_date: str | None = None


class DocumentListItem(_Base):
    id: str = ""
    doc_type: str = ""
    doc_number: str = ""
    status: str = "draft"
    customer_id: str | None = None
    customer_name: str | None = None
    due_date: datetime | None = None
    store_id: str | None = None
    total: float = 0
    item_count: int = 0
    created_at: datetime | None = None
    source_invoice_id: str | None = None
    invoice_number: str | None = None
    payment_date: str | None = None


class DocumentStatusUpdated(_Base):
    doc_id: str = ""
    status: str = ""


class DocumentConverted(_Base):
    sale_id: str = ""
    sale_number: str = ""
    total: float = 0


class DocumentPdf(_Base):
    filename: str = ""
    mime_type: str = "application/pdf"
    pdf_base64: str = ""


# ── Sync ──────────────────────────────────────────────────────────────────────


class SyncBatchResult(_Base):
    processed: int = 0
    failed: int = 0
    errors: list[dict] = []


class SyncPendingItem(_Base):
    id: str
    event_type: str
    payload: dict
    source: str | None = None
    created_at: datetime | None = None


class BusinessSettings(_Base):
    name: str | None = None
    business_description: str | None = None
    phone: str | None = None
    address: str | None = None
    country: str | None = None
    tax_rate: float | None = None
    currency: str | None = None
    logo_url: str | None = None
    account_number: str | None = None
    account_name: str | None = None
    bank_name: str | None = None
    allow_price_override: bool = False
    #: Whether cashiers see their tips (POS icon, My Tips views). Owner-managed.
    show_tips: bool = False
    settings: dict = {}


class PermissionDetail(_Base):
    id: str
    name: str
    description: str | None = None


# ── Admin Security ────────────────────────────────────────────────────────────


class AuditEvent(_Base):
    id: str = ""
    user_id: str | None = None
    action: str = ""
    resource: str | None = None
    details: dict | None = None
    ip: str | None = None
    created_at: str | None = None


class IPBanResult(_Base):
    ip: str = ""
    banned: bool = False
    reason: str | None = None
    banned_at: str | None = None


class RateLimitInfo(_Base):
    ip: str
    windows: list[str] = []


class RateLimitResetResult(_Base):
    success: bool = True
    ip: str
    reset: int = 0


# ── Accounting ────────────────────────────────────────────────────────────────


class AccountCreated(_Base):
    id: str = ""
    code: str = ""
    name: str = ""
    account_type: str = ""


class AccountDetail(_Base):
    id: str = ""
    code: str = ""
    name: str = ""
    account_type: str = ""
    balance: float = 0


class JournalCreated(_Base):
    journal_id: str = ""
    description: str = ""
    status: str = "posted"


class JournalListItem(_Base):
    id: str = ""
    description: str = ""
    status: str = "posted"
    reference_id: str | None = None
    created_at: datetime | None = None


class TrialBalanceResult(_Base):
    accounts: list[dict] = []
    total_debit: float = 0
    total_credit: float = 0


class ProfitAndLossResult(_Base):
    revenue: float = 0
    expenses: float = 0
    net_income: float = 0
    period: dict = {}


class BalanceSheetResult(_Base):
    assets: list[dict] = []
    liabilities: list[dict] = []
    equity: list[dict] = []
    total_assets: float = 0
    total_liabilities: float = 0
    total_equity: float = 0


class CashFlowResult(_Base):
    operating: list[dict] = []
    investing: list[dict] = []
    financing: list[dict] = []
    net_cash: float = 0


class AccountsReceivableItem(_Base):
    id: str
    customer_name: str | None = None
    amount: float = 0
    due_date: str | None = None
    status: str = "pending"


class ARCreated(_Base):
    id: str = ""
    customer_name: str | None = None
    amount: float = 0
    due_date: str | None = None


class ARPaymentResult(_Base):
    id: str = ""
    amount_paid: float = 0
    balance_remaining: float = 0


class AccountsPayableItem(_Base):
    id: str
    vendor_name: str | None = None
    amount: float = 0
    due_date: str | None = None
    status: str = "pending"


class APCreated(_Base):
    id: str = ""
    vendor_name: str | None = None
    amount: float = 0
    due_date: str | None = None


class APPaymentResult(_Base):
    id: str = ""
    amount_paid: float = 0
    balance_remaining: float = 0


class ExpenseItem(_Base):
    id: str = ""
    description: str = ""
    amount: float = 0
    category: str | None = None
    created_at: datetime | None = None


class ExpenseCreated(_Base):
    id: str = ""
    description: str = ""
    amount: float = 0
    category: str | None = None


class ExpenseSummary(_Base):
    total_expenses: float = 0
    by_category: list[dict] = []


class FinancialDashboard(_Base):
    total_revenue: float = 0
    total_expenses: float = 0
    net_income: float = 0
    accounts_receivable: float = 0
    accounts_payable: float = 0


class CommissionRecorded(_Base):
    sale_id: str = ""
    commission_amount: float = 0
    status: str = "pending"


# ── AI ────────────────────────────────────────────────────────────────────────


class ConversationDeleted(_Base):
    conversation_id: str
    deleted: bool = True


# ── Scan ──────────────────────────────────────────────────────────────────────


class ScannedProduct(_Base):
    id: str = ""
    name: str = ""
    sku: str | None = None
    selling_price: float = 0
    store_id: str | None = None
    stock_qty: float | None = None


# ── Offline Sync Extensions ──────────────────────────────────────────────────


class SyncEntityItem(_Base):
    """Single entity record in a snapshot."""
    entity_type: str
    id: str
    data: dict
    version: int = 1
    updated_at: datetime | None = None


class SyncSnapshotResult(_Base):
    """Full data snapshot for initial sync."""
    entities: list[SyncEntityItem] = []
    cursor: str = ""
    total: int = 0


class FullSyncResult(_Base):
    """Comprehensive sync result: processed client events + server events since cursor."""
    processed: int = 0
    failed: int = 0
    errors: list[dict] = []
    server_events: list[SyncPendingItem] = []
    cursor: str = ""


class SyncCursorResult(_Base):
    """Sync cursor status for a device."""
    device_id: str
    last_cursor: str = ""
    updated_at: datetime | None = None
