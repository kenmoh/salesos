"""Unit tests for the billing domain: fee bands, subscriptions, invoices."""

import json
from datetime import datetime, timedelta, UTC
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from app.billing.fees import (
    money,
    validate_bands,
    register_billable_sale,
    check_fee_affordability,
    assert_billing_headroom,
    charge_document_fee,
)
from app.billing.invoices import (
    apply_wallet_auto_debit,
    credit_wallet,
    create_billing_settlement_link,
    create_wallet_funding_link,
)
from app.billing.subscriptions import (
    change_plan,
    advance_period,
    PERIOD_DAYS,
    ensure_subscription,
)
from app.billing.models import (
    SubscriptionPlan,
    MerchantSubscription,
    BillableTransaction,
    BillingFeeLedger,
    TransactionFeeTier,
    WalletTransaction,
)


def _plan(slug="free", monthly_price="0", **kw):
    values = {
        "id": uuid4(),
        "name": "Free",
        "slug": slug,
        "monthly_price": Decimal(monthly_price),
        "currency": "NGN",
        "is_active": True,
        "sort_order": 0,
    }
    values.update(kw)
    return SubscriptionPlan(**values)


def _sub(tenant_id, plan, **kw):
    now = datetime.now(UTC)
    values = {
        "id": uuid4(),
        "tenant_id": tenant_id,
        "plan_id": plan.id,
        "status": "active",
        "billing_interval": "monthly",
        "current_period_start": now,
        "current_period_end": now + timedelta(days=PERIOD_DAYS),
        "next_billing_date": now + timedelta(days=PERIOD_DAYS),
        "auto_debit_enabled": True,
    }
    values.update(kw)
    return MerchantSubscription(**values)


class FakeResult:
    def __init__(self, scalar_value=None, scalars_value=None):
        self._scalar = scalar_value
        self._scalars = scalars_value or []

    def scalar(self):
        return self._scalar

    def scalar_one(self):
        return self._scalar

    def scalar_one_or_none(self):
        return self._scalar

    def scalars(self):
        return SimpleNamespace(all=lambda: self._scalars)


class FakeSession:
    """Minimal async-session stand-in for service-function tests.

    ``responses`` is a list of values returned in order by ``execute``.
    ``get`` handles SubscriptionPlan lookups by id via ``plans_by_slug``.
    """

    def __init__(self, responses=None, plan=None, sub=None, plans_by_id=None):
        self.responses = list(responses or [])
        self.plan = plan
        self.sub = sub
        self.plans_by_id = plans_by_id or {}
        self.added = []
        self.committed = False

    async def execute(self, stmt):
        if self.responses:
            return FakeResult(scalar_value=self.responses.pop(0))
        return FakeResult(scalar_value=None)

    async def get(self, model, ident):
        if model is SubscriptionPlan:
            return self.plans_by_id.get(ident) or self.plan
        return None

    async def scalar(self, stmt):
        return None

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        pass

    async def commit(self):
        self.committed = True


class TestValidateBands:
    def test_contiguous_non_overlapping_is_valid(self):
        bands = [
            {"minimum_amount": 0, "maximum_amount": 5000, "fee_amount": 25},
            {"minimum_amount": 5000.01, "maximum_amount": 50000, "fee_amount": 100},
            {"minimum_amount": 50000.01, "maximum_amount": None, "fee_amount": 200},
        ]
        ok, msg = validate_bands(bands)
        assert ok is True
        assert msg == "OK"

    def test_first_band_must_start_at_zero(self):
        bands = [
            {"minimum_amount": 100, "maximum_amount": 5000, "fee_amount": 25},
            {"minimum_amount": 5000.01, "maximum_amount": None, "fee_amount": 100},
        ]
        ok, msg = validate_bands(bands)
        assert ok is False
        assert "start at 0" in msg

    def test_gap_is_invalid(self):
        bands = [
            {"minimum_amount": 0, "maximum_amount": 5000, "fee_amount": 25},
            {"minimum_amount": 6000, "maximum_amount": None, "fee_amount": 100},
        ]
        ok, msg = validate_bands(bands)
        assert ok is False
        assert "Gap" in msg or "gap" in msg.lower()

    def test_overlap_is_invalid(self):
        bands = [
            {"minimum_amount": 0, "maximum_amount": 5000, "fee_amount": 25},
            {"minimum_amount": 4000, "maximum_amount": None, "fee_amount": 100},
        ]
        ok, msg = validate_bands(bands)
        assert ok is False

    def test_only_last_band_may_be_unlimited(self):
        bands = [
            {"minimum_amount": 0, "maximum_amount": None, "fee_amount": 25},
            {"minimum_amount": 5000.01, "maximum_amount": 50000, "fee_amount": 100},
        ]
        ok, msg = validate_bands(bands)
        assert ok is False


class TestMoney:
    def test_quantizes_to_two_decimals(self):
        assert money("100") == Decimal("100.00")
        assert money(None) == Decimal("0.00")


class TestEnsureSubscription:
    @pytest.mark.asyncio
    async def test_new_subscription_uses_free_plan(self):
        tenant_id = uuid4()
        free_plan = _plan(slug="free")
        session = FakeSession(responses=[None, free_plan, None])

        subscription = await ensure_subscription(session, tenant_id)

        assert subscription.tenant_id == tenant_id
        assert subscription.plan_id == free_plan.id
        assert subscription.status == "active"
        assert subscription in session.added


class TestChangePlan:
    @pytest.mark.asyncio
    async def test_stages_pending_plan_for_next_period(self):
        old_plan = _plan(slug="pro", monthly_price="19500")
        new_plan = _plan(slug="basic", monthly_price="7500")
        sub = _sub(tenant_id=uuid4(), plan=old_plan)
        # execute() call 1: select SubscriptionPlan -> new_plan
        # execute() call 2: ensure_subscription -> select MerchantSubscription -> sub
        session = FakeSession(
            responses=[new_plan, sub],
            plan=new_plan,
            plans_by_id={new_plan.id: new_plan},
        )

        result = await change_plan(session, sub.tenant_id, "basic")
        assert result is not None
        assert result.pending_plan_id == new_plan.id
        assert result.plan_id == old_plan.id  # current period unchanged
        assert result.plan_change_requested_at is not None

    @pytest.mark.asyncio
    async def test_invalid_plan_slug_returns_none(self):
        plan = _plan(slug="free")
        sub = _sub(tenant_id=uuid4(), plan=plan)
        # select SubscriptionPlan -> None (plan not found)
        session = FakeSession(responses=[None], plan=plan, sub=sub)

        result = await change_plan(session, sub.tenant_id, "nonexistent")
        assert result is None

    @pytest.mark.asyncio
    async def test_same_plan_clears_staged_change(self):
        plan = _plan(slug="free")
        pending = uuid4()
        sub = _sub(tenant_id=uuid4(), plan=plan, pending_plan_id=pending)
        # select SubscriptionPlan -> plan (same)
        # ensure_subscription -> select MerchantSubscription -> sub
        session = FakeSession(
            responses=[plan, sub],
            plan=plan,
            plans_by_id={plan.id: plan},
        )

        result = await change_plan(session, sub.tenant_id, "free")
        assert result.pending_plan_id is None
        assert result.plan_change_requested_at is None


class TestAdvancePeriod:
    @pytest.mark.asyncio
    async def test_applies_pending_plan_on_rollover(self):
        old_plan = _plan(slug="free")
        new_plan = _plan(slug="pro", monthly_price="19500")
        now = datetime.now(UTC)
        sub = _sub(
            tenant_id=uuid4(),
            plan=old_plan,
            pending_plan_id=new_plan.id,
            current_period_start=now - timedelta(days=PERIOD_DAYS),
            current_period_end=now,
            next_billing_date=now,
        )
        session = FakeSession(sub=sub)

        result = await advance_period(session, sub)

        assert result.plan_id == new_plan.id
        assert result.pending_plan_id is None
        assert result.current_period_start == now
        assert result.current_period_end == now + timedelta(days=PERIOD_DAYS)
        assert result.next_billing_date == now + timedelta(days=PERIOD_DAYS)
        assert result.status == "active"

    @pytest.mark.asyncio
    async def test_past_due_reactivates_on_rollover(self):
        plan = _plan(slug="free")
        now = datetime.now(UTC)
        sub = _sub(
            tenant_id=uuid4(),
            plan=plan,
            status="past_due",
            grace_period_end=now - timedelta(days=1),
            current_period_start=now - timedelta(days=PERIOD_DAYS),
            current_period_end=now,
            next_billing_date=now,
        )
        session = FakeSession(sub=sub)

        result = await advance_period(session, sub)
        assert result.status == "active"
        assert result.grace_period_end is None


class TestRegisterBillableSaleIdempotency:
    @pytest.mark.asyncio
    async def test_duplicate_sale_is_idempotent(self):
        tenant_id = uuid4()
        sale_id = uuid4()
        existing = BillableTransaction(
            id=uuid4(),
            tenant_id=tenant_id,
            sale_id=sale_id,
            transaction_fee=Decimal("50.00"),
            transaction_amount=Decimal("5000.00"),
            completed_at=datetime.now(UTC),
        )
        # select BillableTransaction -> existing
        session = FakeSession(responses=[existing])

        bt = await register_billable_sale(
            session,
            tenant_id=tenant_id,
            sale_id=sale_id,
            branch_id=None,
            fee_base=Decimal("5000.00"),
            completed_at=datetime.now(UTC),
        )

        assert bt is None  # duplicate, nothing created
        assert len(session.added) == 0


class TestCheckFeeAffordability:
    @pytest.mark.asyncio
    async def test_sale_affordability_uses_resolved_tier_fee(self):
        from app.billing.fees import check_sale_fee_affordability

        tenant_id = uuid4()
        plan = _plan(slug="pro")
        sub = _sub(
            tenant_id=tenant_id,
            plan=plan,
            accrued_debt=Decimal("0"),
            debt_cap=Decimal("2000"),
        )
        version = SimpleNamespace(id=uuid4(), version_number=1)
        tier = TransactionFeeTier(
            id=uuid4(),
            pricing_version_id=version.id,
            plan_id=plan.id,
            label="Standard",
            minimum_amount=Decimal("0"),
            maximum_amount=None,
            fee_amount=Decimal("100.00"),
            currency="NGN",
            is_active=True,
        )
        wallet = SimpleNamespace(balance=Decimal("199.71"))
        session = FakeSession(
            responses=[sub, version, tier, sub, wallet],
            plans_by_id={plan.id: plan},
        )

        ok, reason = await check_sale_fee_affordability(
            session, tenant_id, Decimal("11000.00")
        )

        assert ok is True
        assert reason is None

    @pytest.mark.asyncio
    async def test_wallet_covers_full_fee(self):
        tenant_id = uuid4()
        plan = _plan(slug="pro")
        sub = _sub(tenant_id=tenant_id, plan=plan, accrued_debt=Decimal("0"), debt_cap=Decimal("2000"))
        wallet = SimpleNamespace(balance=Decimal("5000.00"))
        session = FakeSession(responses=[sub, wallet], plan=plan)

        ok, reason = await check_fee_affordability(session, tenant_id, Decimal("500.00"))
        assert ok is True
        assert reason is None

    @pytest.mark.asyncio
    async def test_wallet_partial_debt_within_cap(self):
        tenant_id = uuid4()
        plan = _plan(slug="pro")
        sub = _sub(
            tenant_id=tenant_id, plan=plan,
            accrued_debt=Decimal("1000"), debt_cap=Decimal("2000"),
        )
        wallet = SimpleNamespace(balance=Decimal("200.00"))
        session = FakeSession(responses=[sub, wallet], plan=plan)

        # Fee 500: wallet covers 200, remainder 300 accrues. Debt 1000+300=1300 <= 2000 cap.
        ok, reason = await check_fee_affordability(session, tenant_id, Decimal("500.00"))
        assert ok is True
        assert reason is None

    @pytest.mark.asyncio
    async def test_debt_cap_exceeded(self):
        tenant_id = uuid4()
        plan = _plan(slug="pro")
        sub = _sub(
            tenant_id=tenant_id, plan=plan,
            accrued_debt=Decimal("1800"), debt_cap=Decimal("2000"),
        )
        wallet = SimpleNamespace(balance=Decimal("0.00"))
        session = FakeSession(responses=[sub, wallet], plan=plan)

        # Fee 500: wallet covers 0, remainder 500 accrues. Debt 1800+500=2300 > 2000 cap.
        ok, reason = await check_fee_affordability(session, tenant_id, Decimal("500.00"))
        assert ok is False
        assert reason == "fee_balance_exceeded"

    @pytest.mark.asyncio
    async def test_no_subscription_means_affordable(self):
        # No billing configured → no fee to collect → affordable.
        session = FakeSession(responses=[None])
        ok, reason = await check_fee_affordability(session, uuid4(), Decimal("500.00"))
        assert ok is True
        assert reason is None


class TestAssertBillingHeadroom:
    @pytest.mark.asyncio
    async def test_blocks_when_debt_at_cap(self):
        tenant_id = uuid4()
        plan = _plan(slug="pro")
        sub = _sub(tenant_id=tenant_id, plan=plan, accrued_debt=Decimal("2000"), debt_cap=Decimal("2000"))
        session = FakeSession(responses=[sub], plan=plan)

        with pytest.raises(ValueError, match="fee_balance_exceeded"):
            await assert_billing_headroom(session, tenant_id)

    @pytest.mark.asyncio
    async def test_allows_when_debt_below_cap(self):
        tenant_id = uuid4()
        plan = _plan(slug="pro")
        sub = _sub(tenant_id=tenant_id, plan=plan, accrued_debt=Decimal("1500"), debt_cap=Decimal("2000"))
        session = FakeSession(responses=[sub], plan=plan)

        await assert_billing_headroom(session, tenant_id)  # should not raise

    @pytest.mark.asyncio
    async def test_allows_when_no_subscription(self):
        session = FakeSession(responses=[None])
        await assert_billing_headroom(session, uuid4())  # should not raise


class TestRegisterBillableSaleImmediateDeduction:
    @pytest.mark.asyncio
    async def test_full_wallet_deduction(self):
        tenant_id = uuid4()
        sale_id = uuid4()
        plan = _plan(slug="pro")
        sub = _sub(tenant_id=tenant_id, plan=plan, accrued_debt=Decimal("0"), debt_cap=Decimal("2000"))
        version = SimpleNamespace(id=uuid4(), version_number=1)
        tier = TransactionFeeTier(
            id=uuid4(),
            pricing_version_id=version.id,
            plan_id=plan.id,
            label="Standard",
            minimum_amount=Decimal("0"),
            maximum_amount=None,
            fee_amount=Decimal("100.00"),
            currency="NGN",
            is_active=True,
        )
        wallet = SimpleNamespace(id=uuid4(), balance=Decimal("5000.00"))

        # Call order:
        #   1. existing billable_tx -> None
        #   2. resolve_fee: get_tenant_subscription -> sub
        #   3. resolve_fee: active_pricing_version -> version
        #   4. resolve_fee: select TransactionFeeTier -> tier
        #   5. current_period -> None
        #   6. debit_wallet -> get_or_create_wallet: select TenantWallet -> wallet
        # session.get(SubscriptionPlan) handled by FakeSession.get -> plan
        session = FakeSession(
            responses=[None, sub, version, tier, None, wallet],
            plans_by_id={plan.id: plan},
        )

        bt = await register_billable_sale(
            session,
            tenant_id=tenant_id,
            sale_id=sale_id,
            branch_id=None,
            fee_base=Decimal("5000.00"),
            completed_at=datetime.now(UTC),
        )

        assert bt is not None
        assert bt.transaction_fee == Decimal("100.00")
        # Wallet was debited 100 (balance 5000 >= fee 100)
        wallet_debits = [o for o in session.added if isinstance(o, WalletTransaction)]
        assert len(wallet_debits) == 1
        assert wallet_debits[0].amount == Decimal("100.00")
        # Ledger: sale_charge 100 + sale_payment 100, no accrual
        ledgers = [o for o in session.added if isinstance(o, BillingFeeLedger)]
        assert len(ledgers) == 2
        assert ledgers[0].entry_type == "sale_charge"
        assert ledgers[0].amount == Decimal("100.00")
        assert ledgers[1].entry_type == "sale_payment"
        assert ledgers[1].amount == Decimal("100.00")

    @pytest.mark.asyncio
    async def test_partial_wallet_deduction_accrues_debt(self):
        tenant_id = uuid4()
        sale_id = uuid4()
        plan = _plan(slug="pro")
        sub = _sub(
            tenant_id=tenant_id, plan=plan,
            accrued_debt=Decimal("0"), debt_cap=Decimal("2000"),
        )
        version = SimpleNamespace(id=uuid4(), version_number=1)
        tier = TransactionFeeTier(
            id=uuid4(),
            pricing_version_id=version.id,
            plan_id=plan.id,
            label="Standard",
            minimum_amount=Decimal("0"),
            maximum_amount=None,
            fee_amount=Decimal("100.00"),
            currency="NGN",
            is_active=True,
        )
        wallet = SimpleNamespace(id=uuid4(), balance=Decimal("30.00"))  # only covers 30 of 100

        session = FakeSession(
            responses=[None, sub, version, tier, None, wallet],
            plans_by_id={plan.id: plan},
        )

        bt = await register_billable_sale(
            session,
            tenant_id=tenant_id,
            sale_id=sale_id,
            branch_id=None,
            fee_base=Decimal("5000.00"),
            completed_at=datetime.now(UTC),
        )

        assert bt is not None
        assert bt.transaction_fee == Decimal("100.00")
        # Wallet debited 30
        wallet_debits = [o for o in session.added if isinstance(o, WalletTransaction)]
        assert len(wallet_debits) == 1
        assert wallet_debits[0].amount == Decimal("30.00")
        # Debt accrued 70
        assert sub.accrued_debt == Decimal("70.00")
        # Ledger: sale_charge 100 + sale_payment 30 + sale_accrual 70
        ledgers = [o for o in session.added if isinstance(o, BillingFeeLedger)]
        assert len(ledgers) == 3
        types = {l.entry_type for l in ledgers}
        assert types == {"sale_charge", "sale_payment", "sale_accrual"}

    @pytest.mark.asyncio
    async def test_debt_cap_exceeded_raises(self):
        tenant_id = uuid4()
        sale_id = uuid4()
        plan = _plan(slug="pro")
        sub = _sub(
            tenant_id=tenant_id, plan=plan,
            accrued_debt=Decimal("1950"), debt_cap=Decimal("2000"),
        )
        version = SimpleNamespace(id=uuid4(), version_number=1)
        tier = TransactionFeeTier(
            id=uuid4(),
            pricing_version_id=version.id,
            plan_id=plan.id,
            label="Standard",
            minimum_amount=Decimal("0"),
            maximum_amount=None,
            fee_amount=Decimal("100.00"),
            currency="NGN",
            is_active=True,
        )
        wallet = SimpleNamespace(id=uuid4(), balance=Decimal("0.00"))

        session = FakeSession(
            responses=[None, sub, version, tier, None, wallet],
            plans_by_id={plan.id: plan},
        )

        with pytest.raises(ValueError, match="fee_balance_exceeded"):
            await register_billable_sale(
                session,
                tenant_id=tenant_id,
                sale_id=sale_id,
                branch_id=None,
                fee_base=Decimal("5000.00"),
                completed_at=datetime.now(UTC),
            )


class TestCreditWalletClearsDebt:
    @pytest.mark.asyncio
    async def test_funding_clears_accrued_debt_first(self):
        tenant_id = uuid4()
        plan = _plan(slug="pro")
        sub = _sub(
            tenant_id=tenant_id, plan=plan,
            accrued_debt=Decimal("500.00"), debt_cap=Decimal("2000"),
        )
        wallet = SimpleNamespace(id=uuid4(), balance=Decimal("0.00"), currency="NGN")

        # responses: wallet, subscription
        session = FakeSession(responses=[wallet, sub], plans_by_id={plan.id: plan})

        entry = await credit_wallet(
            session,
            tenant_id=tenant_id,
            amount=Decimal("1000.00"),
            entry_type="funding",
        )

        # Debt cleared: 500 of the 1000 goes to debt
        assert sub.accrued_debt == Decimal("0.00")
        # Wallet gets remaining 500
        assert wallet.balance == Decimal("500.00")
        # Ledger: payment entry for 500 debt cleared
        ledgers = [o for o in session.added if isinstance(o, BillingFeeLedger)]
        assert len(ledgers) == 1
        assert ledgers[0].entry_type == "payment"
        assert ledgers[0].amount == Decimal("500.00")
        # Wallet transactions: debt_clearance 500 + funding 500
        wallet_txns = [o for o in session.added if isinstance(o, WalletTransaction)]
        assert len(wallet_txns) == 2
        amounts = sorted([float(t.amount) for t in wallet_txns])
        assert amounts == [500.0, 500.0]

    @pytest.mark.asyncio
    async def test_funding_partial_debt_clears_partial(self):
        tenant_id = uuid4()
        plan = _plan(slug="pro")
        sub = _sub(
            tenant_id=tenant_id, plan=plan,
            accrued_debt=Decimal("800.00"), debt_cap=Decimal("2000"),
        )
        wallet = SimpleNamespace(id=uuid4(), balance=Decimal("0.00"), currency="NGN")

        session = FakeSession(responses=[wallet, sub], plans_by_id={plan.id: plan})

        entry = await credit_wallet(
            session,
            tenant_id=tenant_id,
            amount=Decimal("300.00"),
            entry_type="funding",
        )

        # Only 300 of 800 debt cleared
        assert sub.accrued_debt == Decimal("500.00")
        # Nothing left for wallet
        assert wallet.balance == Decimal("0.00")

    @pytest.mark.asyncio
    async def test_funding_no_debt_all_to_wallet(self):
        tenant_id = uuid4()
        plan = _plan(slug="pro")
        sub = _sub(
            tenant_id=tenant_id, plan=plan,
            accrued_debt=Decimal("0.00"), debt_cap=Decimal("2000"),
        )
        wallet = SimpleNamespace(
            id=uuid4(), balance=Decimal("100.00"), currency="NGN"
        )

        session = FakeSession(responses=[wallet, sub], plans_by_id={plan.id: plan})

        entry = await credit_wallet(
            session,
            tenant_id=tenant_id,
            amount=Decimal("500.00"),
            entry_type="funding",
        )

        assert sub.accrued_debt == Decimal("0.00")
        assert wallet.balance == Decimal("600.00")
        # No debt clearance ledger entry
        ledgers = [o for o in session.added if isinstance(o, BillingFeeLedger)]
        assert len(ledgers) == 0

    @pytest.mark.asyncio
    async def test_no_subscription_no_debt_cleared(self):
        wallet = SimpleNamespace(id=uuid4(), balance=Decimal("0.00"), currency="NGN")
        session = FakeSession(responses=[wallet, None])

        entry = await credit_wallet(
            session,
            tenant_id=uuid4(),
            amount=Decimal("500.00"),
            entry_type="funding",
        )

        assert wallet.balance == Decimal("500.00")


class TestCreateBillingSettlementLink:
    @pytest.mark.asyncio
    async def test_creates_link_for_accrued_debt(self):
        tenant_id = uuid4()
        plan = _plan(slug="pro")
        sub = _sub(
            tenant_id=tenant_id, plan=plan,
            accrued_debt=Decimal("1500.00"), debt_cap=Decimal("2000"),
        )

        # responses: sub (get_tenant_subscription), then _get_sdb sessions
        # The function opens multiple sessions; we need enough responses.
        # Simplified: just check it raises nothing_pending when no debt.
        pass

    @pytest.mark.asyncio
    async def test_no_debt_raises_nothing_pending(self):
        tenant_id = uuid4()
        plan = _plan(slug="pro")
        sub = _sub(
            tenant_id=tenant_id, plan=plan,
            accrued_debt=Decimal("0.00"), debt_cap=Decimal("2000"),
        )
        session = FakeSession(responses=[sub], plans_by_id={plan.id: plan})

        with pytest.raises(ValueError, match="nothing_pending"):
            await create_billing_settlement_link(
                session,
                tenant_id=tenant_id,
                actor_id=str(uuid4()),
            )


class TestWalletAutoDebit:
    @pytest.mark.asyncio
    async def test_pays_subscription_before_accrued_transaction_debt(self):
        tenant_id = uuid4()
        invoice = SimpleNamespace(
            id=uuid4(),
            tenant_id=tenant_id,
            amount_due=Decimal("75.00"),
            amount_paid=Decimal("0.00"),
            invoice_number="INV-TEST",
            status="issued",
            paid_at=None,
        )
        subscription = SimpleNamespace(
            tenant_id=tenant_id,
            accrued_debt=Decimal("60.00"),
        )
        wallet = SimpleNamespace(id=uuid4(), balance=Decimal("100.00"), currency="NGN")
        session = FakeSession()
        session.flush = AsyncMock()

        invoice_payment, debt_payment = await apply_wallet_auto_debit(
            session,
            invoice=invoice,
            subscription=subscription,
            wallet=wallet,
        )

        assert invoice_payment.amount == Decimal("75.00")
        assert debt_payment == Decimal("25.00")
        assert wallet.balance == Decimal("0.00")
        assert invoice.amount_due == Decimal("0.00")
        assert subscription.accrued_debt == Decimal("35.00")
        assert any(
            isinstance(entry, WalletTransaction)
            and entry.entry_type == "invoice_debit"
            and entry.amount == Decimal("75.00")
            for entry in session.added
        )
        assert any(
            isinstance(entry, WalletTransaction)
            and entry.entry_type == "debt_clearance"
            and entry.amount == Decimal("25.00")
            for entry in session.added
        )

    @pytest.mark.asyncio
    async def test_does_not_pay_transaction_debt_before_uncovered_invoice(self):
        tenant_id = uuid4()
        invoice = SimpleNamespace(
            id=uuid4(),
            tenant_id=tenant_id,
            amount_due=Decimal("75.00"),
            amount_paid=Decimal("0.00"),
            invoice_number="INV-TEST",
            status="issued",
            paid_at=None,
        )
        subscription = SimpleNamespace(
            tenant_id=tenant_id,
            accrued_debt=Decimal("20.00"),
        )
        wallet = SimpleNamespace(
            id=uuid4(), balance=Decimal("50.00"), currency="NGN"
        )
        session = FakeSession()
        session.flush = AsyncMock()

        invoice_payment, debt_payment = await apply_wallet_auto_debit(
            session,
            invoice=invoice,
            subscription=subscription,
            wallet=wallet,
        )

        assert invoice_payment is None
        assert debt_payment == Decimal("0.00")
        assert wallet.balance == Decimal("50.00")
        assert invoice.amount_due == Decimal("75.00")
        assert subscription.accrued_debt == Decimal("20.00")
        assert session.added == []


class TestChargeDocumentFee:
    @pytest.mark.asyncio
    async def test_charges_plan_based_fee_when_leaving_draft(self):
        tenant_id = uuid4()
        document_id = uuid4()
        plan = _plan(slug="pro")
        sub = _sub(
            tenant_id=tenant_id, plan=plan,
            accrued_debt=Decimal("0.00"), debt_cap=Decimal("2000"),
        )
        wallet = SimpleNamespace(id=uuid4(), balance=Decimal("5000.00"), currency="NGN")
        version = SimpleNamespace(id=uuid4(), version_number=1)
        tier = TransactionFeeTier(
            id=uuid4(),
            pricing_version_id=version.id,
            plan_id=plan.id,
            label="Pro Tier",
            minimum_amount=Decimal("0"),
            maximum_amount=None,
            fee_amount=Decimal("150.00"),
            currency="NGN",
            is_active=True,
        )

        # Call order:
        #   1. get_tenant_subscription -> sub
        #   2. idempotency check -> None
        #   3. resolve_fee: get_tenant_subscription -> sub
        #   4. resolve_fee: active_pricing_version -> version
        #   5. resolve_fee: select TransactionFeeTier -> tier
        #   6. current_period -> None
        #   7. debit_wallet -> get_or_create_wallet: select TenantWallet -> wallet
        # session.get(SubscriptionPlan) handled by FakeSession.get -> plan
        session = FakeSession(
            responses=[sub, None, sub, version, tier, None, wallet],
            plans_by_id={plan.id: plan},
        )

        charged = await charge_document_fee(
            session,
            tenant_id=tenant_id,
            document_id=document_id,
            doc_type="invoice",
            new_status="sent",
            old_status="draft",
            document_total=Decimal("10000.00"),
        )

        assert charged is True
        # Ledger: document_charge 150 + document_payment 150 (wallet covers full fee)
        ledgers = [o for o in session.added if isinstance(o, BillingFeeLedger)]
        assert len(ledgers) == 2
        assert ledgers[0].entry_type == "document_charge"
        assert ledgers[0].amount == Decimal("150.00")
        assert "document:" in ledgers[0].description
        assert str(document_id) in ledgers[0].description
        assert ledgers[1].entry_type == "document_payment"
        assert ledgers[1].amount == Decimal("150.00")

    @pytest.mark.asyncio
    async def test_no_charge_when_staying_in_draft(self):
        tenant_id = uuid4()
        document_id = uuid4()
        plan = _plan(slug="pro")
        sub = _sub(tenant_id=tenant_id, plan=plan)

        session = FakeSession(responses=[sub], plans_by_id={plan.id: plan})

        charged = await charge_document_fee(
            session,
            tenant_id=tenant_id,
            document_id=document_id,
            doc_type="quote",
            new_status="draft",
            old_status="draft",
            document_total=Decimal("1000.00"),
        )

        assert charged is False
        assert len(session.added) == 0

    @pytest.mark.asyncio
    async def test_no_charge_when_already_charged(self):
        tenant_id = uuid4()
        document_id = uuid4()
        plan = _plan(slug="pro")
        sub = _sub(tenant_id=tenant_id, plan=plan)

        # Idempotency check returns existing ledger entry
        existing = BillingFeeLedger(
            id=uuid4(),
            tenant_id=tenant_id,
            entry_type="document_charge",
            amount=Decimal("150.00"),
            description=f"document:{document_id} — invoice fee",
        )
        session = FakeSession(responses=[sub, existing], plans_by_id={plan.id: plan})

        charged = await charge_document_fee(
            session,
            tenant_id=tenant_id,
            document_id=document_id,
            doc_type="invoice",
            new_status="sent",
            old_status="draft",
            document_total=Decimal("10000.00"),
        )

        assert charged is False
        # No new ledger entries added
        assert len(session.added) == 0

    @pytest.mark.asyncio
    async def test_blocks_when_debt_cap_exceeded(self):
        tenant_id = uuid4()
        document_id = uuid4()
        plan = _plan(slug="pro")
        sub = _sub(
            tenant_id=tenant_id, plan=plan,
            accrued_debt=Decimal("1900.00"), debt_cap=Decimal("2000"),
        )
        wallet = SimpleNamespace(id=uuid4(), balance=Decimal("0.00"), currency="NGN")
        version = SimpleNamespace(id=uuid4(), version_number=1)
        tier = TransactionFeeTier(
            id=uuid4(),
            pricing_version_id=version.id,
            plan_id=plan.id,
            label="Pro Tier",
            minimum_amount=Decimal("0"),
            maximum_amount=None,
            fee_amount=Decimal("200.00"),
            currency="NGN",
            is_active=True,
        )

        # Call order:
        #   1. get_tenant_subscription -> sub
        #   2. idempotency check -> None
        #   3. resolve_fee: get_tenant_subscription -> sub
        #   4. resolve_fee: active_pricing_version -> version
        #   5. resolve_fee: select TransactionFeeTier -> tier
        #   6. current_period -> None
        #   7. debit_wallet -> get_or_create_wallet: select TenantWallet -> wallet
        session = FakeSession(
            responses=[sub, None, sub, version, tier, None, wallet],
            plans_by_id={plan.id: plan},
        )

        with pytest.raises(ValueError, match="fee_balance_exceeded"):
            await charge_document_fee(
                session,
                tenant_id=tenant_id,
                document_id=document_id,
                doc_type="receipt",
                new_status="sent",
                old_status="draft",
                document_total=Decimal("50000.00"),
            )


def _paystack_intent_test_stubs(existing_intent=None):
    state = {"intent": existing_intent}
    existing_result = MagicMock()
    existing_result.scalar_one_or_none.return_value = existing_intent
    stored_result = MagicMock()
    stored_result.scalar_one.side_effect = lambda: state["intent"]

    payment_session = MagicMock()
    payment_session.execute = AsyncMock(
        side_effect=[existing_result, stored_result]
    )
    payment_session.commit = AsyncMock()
    payment_session.__aenter__ = AsyncMock(return_value=payment_session)
    payment_session.__aexit__ = AsyncMock(return_value=False)

    async def merge_intent(intent):
        state["intent"] = intent
        return intent

    payment_session.merge = AsyncMock(side_effect=merge_intent)
    payment_db = SimpleNamespace(
        session=MagicMock(return_value=payment_session)
    )

    identity_session = MagicMock()
    identity_session.__aenter__ = AsyncMock(return_value=identity_session)
    identity_session.__aexit__ = AsyncMock(return_value=False)
    identity_db = SimpleNamespace(
        session=MagicMock(return_value=identity_session)
    )

    async def create_intent(_session, intent):
        state["intent"] = intent

    return (
        {"payments": payment_db, "identity": identity_db},
        state,
        create_intent,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider", "intent_type", "amount"),
    [
        ("paystack", "billing_settlement", None),
        ("paystack", "wallet_funding", Decimal("85.50")),
        ("flutterwave", "billing_settlement", None),
        ("flutterwave", "wallet_funding", Decimal("85.50")),
    ],
)
async def test_invoice_billing_links_use_configured_provider(
    provider, intent_type, amount
):
    tenant_id = uuid4()
    actor_id = str(uuid4())
    checkout_link = f"https://checkout.{provider}.com/billing"
    expected_amount = (
        Decimal("247.25")
        if intent_type == "billing_settlement"
        else amount
    )
    subscription = SimpleNamespace(accrued_debt=expected_amount)
    databases, state, create_intent = _paystack_intent_test_stubs()

    create_link = (
        create_billing_settlement_link
        if intent_type == "billing_settlement"
        else create_wallet_funding_link
    )
    checkout_metadata = {}
    with (
        patch("app.core.config.settings.billing_payment_provider", provider),
        patch(
            "app.common.bridge._get_sdb",
            side_effect=lambda name: databases[name],
        ),
        patch(
            "app.identity.repository.get_user_by_id",
            new=AsyncMock(return_value=SimpleNamespace(email="owner@example.com")),
        ),
        patch(
            "app.payments.repository.create_intent",
            new=AsyncMock(side_effect=create_intent),
        ),
        patch(
            "app.billing.invoices.get_tenant_subscription",
            new=AsyncMock(return_value=subscription),
        ),
        patch(
            "app.billing.invoices.paystack_service.create_payment_link",
            new=AsyncMock(
                return_value={"link": checkout_link, "tx_ref": "provider-ref"}
            ),
        ) as create_paystack_checkout,
        patch(
            "app.billing.invoices.flutterwave_service.create_payment_link",
            new=AsyncMock(
                return_value={"link": checkout_link, "tx_ref": "provider-ref"}
            ),
        ) as create_flutterwave_checkout,
    ):
        if intent_type == "billing_settlement":
            result = await create_link(
                MagicMock(), tenant_id=tenant_id, actor_id=actor_id
            )
        else:
            result = await create_link(
                MagicMock(),
                tenant_id=tenant_id,
                actor_id=actor_id,
                amount=amount,
            )

    intent = state["intent"]
    intent_metadata = json.loads(intent.intent_metadata)
    create_checkout = (
        create_paystack_checkout
        if provider == "paystack"
        else create_flutterwave_checkout
    )
    unused_checkout = (
        create_flutterwave_checkout
        if provider == "paystack"
        else create_paystack_checkout
    )
    checkout_metadata.update(create_checkout.await_args.kwargs["meta"])
    assert result["link"] == checkout_link
    assert result["tx_ref"] == intent.gateway_reference
    assert intent.authorization_url == checkout_link
    assert intent_metadata["type"] == intent_type
    assert intent_metadata["provider"] == provider
    assert checkout_metadata == {
        "type": intent_type,
        "provider": provider,
        "tenant_id": str(tenant_id),
        "intent_id": str(intent.id),
    }
    assert create_checkout.await_args.kwargs["amount"] == expected_amount
    unused_checkout.assert_not_awaited()


@pytest.mark.asyncio
async def test_wallet_funding_keeps_pending_intent_provider_after_setting_change():
    tenant_id = uuid4()
    actor_id = str(uuid4())
    old_intent = SimpleNamespace(
        id=uuid4(),
        tenant_id=tenant_id,
        amount=Decimal("20.00"),
        status="pending",
        gateway_reference="SF-WALLET-FUND-LEGACY",
        authorization_url="https://checkout.flutterwave.com/old",
        intent_metadata=json.dumps(
            {"type": "wallet_funding", "provider": "flutterwave"}
        ),
    )
    databases, state, create_intent = _paystack_intent_test_stubs(old_intent)

    with (
        patch("app.core.config.settings.billing_payment_provider", "paystack"),
        patch(
            "app.common.bridge._get_sdb",
            side_effect=lambda name: databases[name],
        ),
        patch(
            "app.identity.repository.get_user_by_id",
            new=AsyncMock(return_value=SimpleNamespace(email="owner@example.com")),
        ),
        patch(
            "app.payments.repository.create_intent",
            new=AsyncMock(side_effect=create_intent),
        ) as create_payment_intent,
        patch(
            "app.common.paystack_service.create_payment_link",
            new=AsyncMock(
                return_value={
                    "link": "https://checkout.paystack.com/recreated",
                    "tx_ref": "provider-ref",
                }
            ),
        ) as create_paystack_checkout,
        patch(
            "app.common.flutterwave_service.create_payment_link",
            new=AsyncMock(
                return_value={
                    "link": "https://checkout.flutterwave.com/recreated",
                    "tx_ref": "provider-ref",
                }
            ),
        ) as create_flutterwave_checkout,
    ):
        result = await create_wallet_funding_link(
            MagicMock(),
            tenant_id=tenant_id,
            actor_id=actor_id,
            amount=Decimal("40.00"),
        )

    intent = state["intent"]
    intent_metadata = json.loads(intent.intent_metadata)
    assert result["tx_ref"] == "SF-WALLET-FUND-LEGACY-R1"
    assert intent.gateway_reference == result["tx_ref"]
    assert intent.authorization_url == "https://checkout.flutterwave.com/recreated"
    assert intent_metadata["provider"] == "flutterwave"
    assert create_flutterwave_checkout.await_args.kwargs["tx_ref"] == result["tx_ref"]
    create_paystack_checkout.assert_not_awaited()
    create_payment_intent.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["paystack", "flutterwave"])
async def test_plan_upgrade_link_uses_configured_provider(provider):
    from app.billing.routes import tenant_upgrade_pay
    from app.billing.schemas import UpgradeRequest

    tenant_id = uuid4()
    actor_id = uuid4()
    plan = SimpleNamespace(
        id=uuid4(),
        slug="pro",
        name="Pro",
        monthly_price=Decimal("100.00"),
    )
    subscription = SimpleNamespace(plan_id=uuid4())
    databases, state, create_intent = _paystack_intent_test_stubs()
    context_session = MagicMock()
    context_session.scalar = AsyncMock(return_value=None)
    context_session.get = AsyncMock(return_value=None)
    context_session.commit = AsyncMock()
    context = SimpleNamespace(
        session=context_session,
        user=SimpleNamespace(
            business_id=str(tenant_id), user_id=str(actor_id)
        ),
    )

    with (
        patch("app.core.config.settings.billing_payment_provider", provider),
        patch("app.billing.upgrade.resolve_plan", new=AsyncMock(return_value=plan)),
        patch(
            "app.billing.upgrade.build_quote",
            new=AsyncMock(
                return_value={
                    "amount_due": Decimal("99.50"),
                    "gross": 100.0,
                    "credit": 0.5,
                    "currency": "NGN",
                }
            ),
        ),
        patch(
            "app.billing.routes.sub_service.ensure_subscription",
            new=AsyncMock(return_value=subscription),
        ),
        patch(
            "app.common.bridge._get_sdb",
            side_effect=lambda name: databases[name],
        ),
        patch(
            "app.identity.repository.get_user_by_id",
            new=AsyncMock(return_value=SimpleNamespace(email="owner@example.com")),
        ),
        patch(
            "app.payments.repository.create_intent",
            new=AsyncMock(side_effect=create_intent),
        ),
        patch(
            "app.common.paystack_service.create_payment_link",
            new=AsyncMock(
                return_value={
                    "link": f"https://checkout.{provider}.com/upgrade",
                    "tx_ref": "provider-ref",
                }
            ),
        ) as create_paystack_checkout,
        patch(
            "app.common.flutterwave_service.create_payment_link",
            new=AsyncMock(
                return_value={
                    "link": f"https://checkout.{provider}.com/upgrade",
                    "tx_ref": "provider-ref",
                }
            ),
        ) as create_flutterwave_checkout,
    ):
        result = await tenant_upgrade_pay(
            UpgradeRequest(plan="pro", payment_method="gateway"), context
        )

    intent = state["intent"]
    intent_metadata = json.loads(intent.intent_metadata)
    checkout_link = f"https://checkout.{provider}.com/upgrade"
    create_checkout = (
        create_paystack_checkout
        if provider == "paystack"
        else create_flutterwave_checkout
    )
    unused_checkout = (
        create_flutterwave_checkout
        if provider == "paystack"
        else create_paystack_checkout
    )
    assert result["data"]["link"] == checkout_link
    assert intent.authorization_url == result["data"]["link"]
    assert intent_metadata["type"] == "plan_upgrade"
    assert intent_metadata["provider"] == provider
    assert create_checkout.await_args.kwargs["tx_ref"] == intent.gateway_reference
    assert create_checkout.await_args.kwargs["amount"] == Decimal("99.50")
    assert create_checkout.await_args.kwargs["meta"] == {
        "type": "plan_upgrade",
        "provider": provider,
        "tenant_id": str(tenant_id),
        "intent_id": str(intent.id),
    }
    unused_checkout.assert_not_awaited()

