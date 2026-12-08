"""Platform service database models.

This module defines the models for the platform administration domain:
- PlatformAdmin: Platform administrator accounts
- PlatformAuditLog: Audit trail for platform actions
- PlatformCommission: Fee rules for platform commission
- PlatformFeeLedger: Tracks cash fee deductions per sale

The platform service manages:
- Commission/fee calculation and tracking
- Audit logging for compliance
- Cash debt tracking for unpaid fees
"""

from datetime import UTC, datetime
from enum import Enum
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.common.db.base import StoreFlowBase


class FeeType(str, Enum):
    """Fee calculation type for platform commissions.

    Attributes:
        FLAT: Fixed amount in Nigerian Naira.
        PERCENTAGE: Percentage of sale total (0-100).
    """

    FLAT = "flat"
    PERCENTAGE = "percentage"


class PlatformAdmin(StoreFlowBase):
    """Represents a platform administrator account.

    Platform admins can manage all tenants, view reports, and
    configure platform-wide settings.

    Attributes:
        email: Unique admin email address.
        password_hash: Hashed admin password.
        full_name: Admin's full name.
        role: Admin role (e.g., "admin", "super_admin").
        status: Account status ("active", "inactive", "suspended").
        last_login_at: Timestamp of last successful login.
        last_device_type: Device the admin last signed in from ("ios",
            "android", "browser", "unknown").
        last_browser: Browser the admin last signed in with, when it was a
            browser.
        last_seen_at: When the device was last recorded.
        last_user_agent: User-Agent header of the last sign-in.
        last_ip_address: IP address of the last sign-in.
    """

    __tablename__ = "platform_admins"


    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    full_name: Mapped[str] = mapped_column(String(100), nullable=False)
    role: Mapped[str] = mapped_column(String(30), nullable=False, default="admin")
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="active")
    totp_secret: Mapped[str | None] = mapped_column(String(64), nullable=True)
    totp_enabled: Mapped[bool] = mapped_column(nullable=False, default=False, server_default="0")
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_device_type: Mapped[str | None] = mapped_column(String(20), nullable=True)
    last_browser: Mapped[str | None] = mapped_column(String(50), nullable=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_user_agent: Mapped[str | None] = mapped_column(String(500), nullable=True)
    last_ip_address: Mapped[str | None] = mapped_column(String(45), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class PlatformRole(StoreFlowBase):
    """Role definitions for platform administrator accounts."""

    __tablename__ = "platform_roles"
    __table_args__ = (UniqueConstraint("name", name="uq_platform_roles_name"),)

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(50), nullable=False)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_system: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class PlatformPermission(StoreFlowBase):
    """A platform-scoped resource and action permission."""

    __tablename__ = "platform_permissions"
    __table_args__ = (
        UniqueConstraint("key", name="uq_platform_permissions_key"),
        UniqueConstraint("resource", "action", name="uq_platform_permissions_resource_action"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    key: Mapped[str] = mapped_column(String(100), nullable=False)
    resource: Mapped[str] = mapped_column(String(60), nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(40), nullable=False)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)


class PlatformRolePermission(StoreFlowBase):
    """Join table assigning platform permissions to platform roles."""

    __tablename__ = "platform_role_permissions"

    role_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("platform_roles.id", ondelete="CASCADE"),
        primary_key=True,
    )
    permission_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("platform_permissions.id", ondelete="CASCADE"),
        primary_key=True,
    )


class PlatformAdminRole(StoreFlowBase):
    """Join table assigning platform roles to accounts with an audit actor."""

    __tablename__ = "platform_admin_roles"
    __table_args__ = (Index("ix_platform_admin_roles_role_id", "role_id"),)

    admin_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("platform_admins.id", ondelete="CASCADE"),
        primary_key=True,
    )
    role_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("platform_roles.id", ondelete="RESTRICT"),
        primary_key=True,
    )
    assigned_by: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("platform_admins.id", ondelete="SET NULL"), nullable=True
    )
    assigned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class PlatformAuditLog(StoreFlowBase):
    """Audit trail for platform administrative actions.

    Records all significant actions performed by platform admins,
    including commission changes, tenant management, and fee adjustments.

    Attributes:
        admin_identifier: Reference to the admin who performed the action.
        action: Action type (e.g., "created", "updated", "deleted").
        resource: Resource type affected (e.g., "commission", "tenant").
        resource_identifier: Specific resource identifier.
        details: JSON string with additional action details.
        ip_address: Admin's IP address for security tracking.
    """

    __tablename__ = "platform_audit_log"


    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    admin_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True, index=True)
    action: Mapped[str] = mapped_column(String(50), nullable=False)
    resource: Mapped[str] = mapped_column(String(50), nullable=False)
    resource_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    details: Mapped[dict | None] = mapped_column(Text, nullable=True)
    ip_address: Mapped[str | None] = mapped_column(String(45), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class PlatformCommission(StoreFlowBase):
    """Fee rule for platform commission calculation.

    Defines how platform fees are calculated for sales. Multiple rules
    can be created with different thresholds, and the system selects
    the first matching rule based on `min_threshold`.

    Example rules:
    - Fee 1: flat, 100 NGN, min 0 NGN (applies to all sales)
    - Fee 2: percentage, 1.8%, min 5000 NGN (applies to larger sales)

    Attributes:
        label: Human-readable fee rule name.
        fee_type: Calculation type (flat or percentage).
        amount: Fee amount (flat: NGN, percentage: 0-100) for payments an
            external processor handled (card, transfer).
        cash_amount: Fee amount charged when the money arrives without an
            external processor (cash at the counter, a converted document, a
            standalone receipt). The full rate bundles the processor's share,
            which a processorless collection never incurred. None falls back
            to ``amount``.
        min_threshold: Minimum sale total for this rule to apply.
        max_pending_balance: Cash fee threshold before blocking (default 1000 NGN).
        document_fee: Flat NGN charge booked on every document created
            (quote, invoice, receipt, purchase order). 0 disables it. The
            newest rule's value wins.
    """

    __tablename__ = "platform_commissions"


    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    label: Mapped[str] = mapped_column(String(40), nullable=False)
    fee_type: Mapped[str] = mapped_column(String(10), nullable=False, default=FeeType.FLAT.value)
    amount: Mapped[float] = mapped_column(Numeric(12, 2), nullable=False)
    cash_amount: Mapped[float | None] = mapped_column(Numeric(12, 2), nullable=True)
    min_threshold: Mapped[float] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    max_pending_balance: Mapped[float] = mapped_column(Numeric(12, 2), nullable=False, default=1000)
    document_fee: Mapped[float | None] = mapped_column(Numeric(12, 2), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class PlatformFeeLedger(StoreFlowBase):
    """Tracks platform fee deductions for cash payments.

    When a sale includes a cash payment, the platform fee portion
    is recorded here as a "pending" debt. This debt is deducted
    when the tenant receives their next settlement, or manually
    cleared by a platform admin.

    The `max_pending_balance` field in PlatformCommission determines
    when new sales are blocked (fees too high).

    Status values:
    - pending: Fee not yet deducted
    - deducted: Fee deducted from tenant settlement

    fee_category separates what a row bills for: "commission" is the share
    of a sale's value, "document" is the flat rate charged per document
    created. Both settle through the same settlement flow.

    Attributes:
        tenant_identifier: Reference to the tenant business.
        sale_identifier: Reference to the sale that generated this fee.
        amount: Fee amount in Nigerian Naira.
        fee_type: Fee calculation type (flat or percentage).
        rate: The rate/amount used for calculation.
        payment_method: Payment method that generated this fee (cash/card/transfer).
        status: Deduction status (pending or deducted).
        settled_at: Timestamp when fee was deducted from settlement.
    """

    __tablename__ = "platform_fee_ledger"


    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False, index=True)
    # A fee belongs to a sale, or to a document that never became one: a
    # converted document leaves its sale pending forever, and a standalone
    # receipt has no sale at all. Exactly one is set.
    sale_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True, index=True)
    document_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), nullable=True, index=True
    )
    fee_category: Mapped[str] = mapped_column(String(20), nullable=False, default="commission")
    amount: Mapped[float] = mapped_column(Numeric(12, 2), nullable=False)
    fee_type: Mapped[str] = mapped_column(String(10), nullable=False)
    rate: Mapped[float] = mapped_column(Numeric(12, 2), nullable=False)
    payment_method: Mapped[str] = mapped_column(String(10), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class PlatformSetting(StoreFlowBase):
    """Platform-wide settings stored as key-value pairs.

    Only super_admins may create or update these. Tenant-scoped settings
    (e.g. per-tenant debt_cap) live on the subscription model; this table
    holds platform-level defaults and toggles.

    Attributes:
        key: Unique setting key (e.g. "default_debt_cap", "annual_discount_pct").
        value: JSON-encoded setting value.
        description: Human-readable description of the setting.
    """

    __tablename__ = "platform_settings"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    key: Mapped[str] = mapped_column(String(80), unique=True, nullable=False, index=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class PlatformTenantNote(StoreFlowBase):
    """An internal support note attached to a tenant.

    Notes are visible only to platform admins; tenants never see them. They
    carry the admin who wrote them so the team can see who already followed up.
    """

    __tablename__ = "platform_tenant_notes"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False, index=True)
    admin_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True, index=True)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    category: Mapped[str] = mapped_column(String(30), nullable=False, default="general")
    is_pinned: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class PlatformTenantTag(StoreFlowBase):
    """A free-form label on a tenant (vip, watchlist, onboarding, ...)."""

    __tablename__ = "platform_tenant_tags"
    __table_args__ = (UniqueConstraint("tenant_id", "tag", name="uq_platform_tenant_tag"),)

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False, index=True)
    tag: Mapped[str] = mapped_column(String(50), nullable=False)
    created_by: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class PlatformTenantStatusHistory(StoreFlowBase):
    """One tenant status transition, with the reason and the admin behind it."""

    __tablename__ = "platform_tenant_status_history"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False, index=True)
    from_status: Mapped[str | None] = mapped_column(String(30), nullable=True)
    to_status: Mapped[str] = mapped_column(String(30), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    admin_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class PlatformImpersonationLog(StoreFlowBase):
    """Audit row for a platform admin viewing a tenant as one of its users."""

    __tablename__ = "platform_impersonation_log"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    admin_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False, index=True)
    tenant_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False, index=True)
    user_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    read_only: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    ip_address: Mapped[str | None] = mapped_column(String(45), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class PlatformSettingHistory(StoreFlowBase):
    """Previous value of a platform setting, kept for change review."""

    __tablename__ = "platform_setting_history"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    key: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    old_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    new_value: Mapped[str] = mapped_column(Text, nullable=False)
    admin_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class PlatformDataRequest(StoreFlowBase):
    """A tenant data export or deletion request handled by the platform team."""

    __tablename__ = "platform_data_requests"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False, index=True)
    request_type: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    requested_by: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AppRelease(StoreFlowBase):
    """A published mobile app build and the oldest build it supports.

    Releases are platform wide, not tenant scoped. Exactly one release per
    platform may be active; the partial unique index enforces that rule while
    the activation transaction keeps draft and retired history intact.
    """

    __tablename__ = "app_releases"
    __table_args__ = (
        UniqueConstraint(
            "platform", "version_code", name="uq_app_releases_platform_version_code"
        ),
        CheckConstraint("platform IN ('android', 'ios')", name="ck_app_releases_platform"),
        CheckConstraint("version_code >= 1", name="ck_app_releases_version_code"),
        CheckConstraint(
            "minimum_version_code >= 1 AND minimum_version_code <= version_code",
            name="ck_app_releases_minimum_version_code",
        ),
        Index("ix_app_releases_platform_is_active", "platform", "is_active"),
        Index(
            "uq_app_releases_active_platform",
            "platform",
            unique=True,
            postgresql_where=text("is_active"),
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    platform: Mapped[str] = mapped_column(String(16), nullable=False)
    version_name: Mapped[str] = mapped_column(String(32), nullable=False)
    version_code: Mapped[int] = mapped_column(Integer, nullable=False)
    minimum_version_code: Mapped[int] = mapped_column(Integer, nullable=False)
    release_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("platform_admins.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )
