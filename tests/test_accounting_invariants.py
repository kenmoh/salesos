"""Accounting invariants.

These are the rules a set of books must never break. They failed in this
codebase before (receivables and payables were recorded without a journal, so
their general-ledger control accounts drifted, and equity was computed as a
plug that made the balance check meaningless), so each one is pinned here.

The tests run against the real Postgres in a transaction that is always rolled
back, because the invariants are about SQL behaviour across tables and
functions — mocking them away would test nothing.
"""

import json
import os
from decimal import Decimal
from uuid import uuid4

import pytest
from dotenv import load_dotenv
import asyncpg

load_dotenv(os.path.join(os.path.dirname(__file__), "..", ".env"))

pytestmark = pytest.mark.skipif(
    not os.getenv("DATABASE_URL"), reason="needs DATABASE_URL for invariant tests"
)


class Ledger:
    """A connection pinned to one tenant, inside a rolled-back transaction.

    asyncpg's Connection uses __slots__, so the tenant travels alongside it.
    """

    def __init__(self, conn, tenant_id):
        self.conn = conn
        self.tenant_id = tenant_id

    def __getattr__(self, name):
        return getattr(self.conn, name)


@pytest.fixture
async def db():
    conn = await asyncpg.connect(
        os.environ["DATABASE_URL"].replace("postgresql+asyncpg://", "postgresql://")
    )
    tenant = await conn.fetchval("SELECT id FROM tenants LIMIT 1")
    if tenant is None:
        await conn.close()
        pytest.skip("no tenant seeded")

    await conn.execute("BEGIN")
    # RLS is FORCEd on the tenant tables: without these the fixtures see nothing.
    for key, value in (
        ("app.business_id", str(tenant)),
        ("app.user_id", str(tenant)),
        ("app.role", "admin"),
    ):
        await conn.execute(f"SELECT set_config('{key}', $1, true)", value)

    try:
        yield Ledger(conn, tenant)
    finally:
        await conn.execute("ROLLBACK")
        await conn.close()


async def account_balance(conn, code: str, account_type: str) -> Decimal:
    """Natural-sign balance of a single account from posted journal lines."""
    total = await conn.fetchval(
        """
        SELECT COALESCE(SUM(e.debit), 0) - COALESCE(SUM(e.credit), 0)
        FROM journal_entries e
        JOIN chart_of_accounts a ON a.id = e.account_id
        WHERE e.tenant_id = $1
          AND e.status = 'posted'
          AND a.code = $2
        """,
        conn.tenant_id,
        code,
    )
    net = Decimal(total or 0)
    return net if account_type in ("asset", "expense") else -net


async def type_total(conn, account_type: str) -> Decimal:
    """Natural-sign total for a whole account type."""
    total = await conn.fetchval(
        """
        SELECT COALESCE(SUM(e.debit), 0) - COALESCE(SUM(e.credit), 0)
        FROM journal_entries e
        JOIN chart_of_accounts a ON a.id = e.account_id
        WHERE e.tenant_id = $1
          AND e.status = 'posted'
          AND a.account_type = $2
        """,
        conn.tenant_id,
        account_type,
    )
    net = Decimal(total or 0)
    return net if account_type in ("asset", "expense") else -net


async def assert_books_balance(conn) -> Decimal:
    assets = await type_total(conn, "asset")
    liabilities = await type_total(conn, "liability")
    capital = await type_total(conn, "equity")
    revenue = await type_total(conn, "revenue")
    expenses = await type_total(conn, "expense")

    equity = capital + revenue - expenses
    difference = assets - liabilities - equity
    assert difference == 0, (
        f"balance sheet does not balance by {difference}: "
        f"A={assets} L={liabilities} E={equity} "
        f"(capital {capital}, revenue {revenue}, expenses {expenses})"
    )
    return difference


class TestBookkeepingInvariants:
    async def test_every_journal_balances(self, db):
        unbalanced = await db.fetch(
            """
            SELECT j.journal_number, j.description,
                   SUM(e.debit) AS dr, SUM(e.credit) AS cr
            FROM journals j
            JOIN journal_entries e ON e.journal_id = j.id
            WHERE j.tenant_id = $1
            GROUP BY j.id
            HAVING ABS(COALESCE(SUM(e.debit), 0) - COALESCE(SUM(e.credit), 0)) > 0.01
            """,
            db.tenant_id,
        )
        assert not unbalanced, [
            f"{r['journal_number']}: Dr {r['dr']} vs Cr {r['cr']}" for r in unbalanced
        ]

    async def test_no_entry_points_at_a_missing_account(self, db):
        """A uuid that is not in the chart of accounts means a silent void."""
        orphans = await db.fetch(
            """
            SELECT e.account_code, e.description
            FROM journal_entries e
            WHERE e.tenant_id = $1
              AND e.status = 'posted'
              AND NOT EXISTS (
                  SELECT 1 FROM chart_of_accounts a
                  WHERE a.id = e.account_id AND a.tenant_id = e.tenant_id
              )
            LIMIT 5
            """,
            db.tenant_id,
        )
        assert not orphans, [
            f"{r['account_code']} ({r['description']}) has no chart-of-accounts row"
            for r in orphans
        ]

    async def test_balance_sheet_identity_holds(self, db):
        """Assets = Liabilities + (capital + revenue - expenses).

        This only holds when every journal is balanced, which is why it is the
        control that would have caught the old equity plug.
        """
        await assert_books_balance(db)


class TestReceivableSubledgerReconciliation:
    """AR rows and account 1100 must agree, to the naira."""

    async def test_receivables_have_an_opening_journal(self, db):
        """Every receivable row must be backed by something that debited 1100.

        An invoice-backed row is opened by its own `receivable` journal. A
        receivable that came from an unpaid sale is opened by that sale's
        journal instead, so both count as backing — otherwise the row looks
        unsupported when the ledger is fine.
        """
        missing = await db.fetch(
            """
            SELECT ar.invoice_number, ar.amount
            FROM accounts_receivable ar
            WHERE ar.tenant_id = $1
              AND NOT EXISTS (
                  SELECT 1 FROM journals j
                  WHERE j.tenant_id = ar.tenant_id
                    AND j.reference_type = 'receivable'
                    AND j.reference_id = ar.id
              )
              AND NOT EXISTS (
                  -- A sale journal references the sale's id, so the match to
                  -- the receivable row goes through the sale's number.
                  SELECT 1
                  FROM journals j
                  JOIN sales s ON s.id = j.reference_id
                  JOIN journal_entries e ON e.journal_id = j.id
                  WHERE j.tenant_id = ar.tenant_id
                    AND j.reference_type = 'sale'
                    AND j.status = 'posted'
                    AND s.sale_number = ar.invoice_number
                    AND e.account_code = '1100'
                    AND e.debit > 0
              )
            """,
            db.tenant_id,
        )
        assert not missing, [
            f"receivable {r['invoice_number']} ({r['amount']}) has no Dr 1100 journal"
            for r in missing
        ]

    async def test_control_account_matches_subledger(self, db):
        subledger = Decimal(
            await db.fetchval(
                "SELECT COALESCE(SUM(balance), 0) FROM accounts_receivable "
                "WHERE tenant_id = $1",
                db.tenant_id,
            )
            or 0
        )
        control = await account_balance(db, "1100", "asset")
        assert subledger == control, (
            f"receivable sub-ledger {subledger} != GL 1100 {control} "
            f"(difference {subledger - control})"
        )


class TestPayableSubledgerReconciliation:
    async def test_payables_have_an_opening_journal(self, db):
        missing = await db.fetch(
            """
            SELECT ap.bill_number, ap.amount
            FROM accounts_payable ap
            WHERE ap.tenant_id = $1
              AND NOT EXISTS (
                  SELECT 1 FROM journals j
                  WHERE j.tenant_id = ap.tenant_id
                    AND j.reference_type = 'payable'
                    AND j.reference_id = ap.id
              )
            """,
            db.tenant_id,
        )
        assert not missing, [
            f"payable {r['bill_number']} ({r['amount']}) has no Cr 2000 journal"
            for r in missing
        ]

    async def test_control_account_matches_subledger(self, db):
        subledger = Decimal(
            await db.fetchval(
                "SELECT COALESCE(SUM(balance), 0) FROM accounts_payable "
                "WHERE tenant_id = $1",
                db.tenant_id,
            )
            or 0
        )
        control = await account_balance(db, "2000", "liability")
        assert subledger == control, (
            f"payable sub-ledger {subledger} != GL 2000 {control} "
            f"(difference {subledger - control})"
        )

    async def test_liability_and_asset_accounts_are_not_negative(self, db):
        """1100 and 2000 are assets and liabilities: both are positive when
        money is owed. A negative balance means a payment hit an account that
        was never booked."""
        for code, account_type in (("1100", "asset"), ("2000", "liability")):
            balance = await account_balance(db, code, account_type)
            assert balance >= 0, f"GL {code} has a negative balance: {balance}"


class TestBalanceSheetFunction:
    """Exercises the real get_balance_sheet, not just the underlying SQL.

    The route's numbers are what users read, so they get their own test: an
    earlier version of this function accumulated every account's balance into
    the expense bucket because it reused a loop variable, which left assets,
    liabilities and revenue at zero while still "balancing".

    Everything happens inside one transaction on one session. Reading the
    sheet on a separate connection from the ledger made the comparison race
    against any write landing in between -- on a live database that fails
    intermittently for no reason.
    """

    async def _compare(self, store_scoped: bool = False):
        from sqlalchemy import text as sql
        from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

        from app.accounting.repository import get_balance_sheet
        from app.common.db.session import set_rls_context
        from app.core.config import settings

        engine = create_async_engine(settings.database_url)
        factory = async_sessionmaker(bind=engine, expire_on_commit=False)
        try:
            async with factory() as session:
                transaction = await session.begin()
                try:
                    tenant = (
                        await session.execute(sql("SELECT id FROM tenants LIMIT 1"))
                    ).scalar()
                    tenant_id = str(tenant)
                    await set_rls_context(session, tenant_id, tenant_id, "admin")
                    store_id = None
                    if store_scoped:
                        store_id = (
                            await session.execute(
                                sql(
                                    "SELECT id FROM stores "
                                    "WHERE tenant_id = :tenant_id LIMIT 1"
                                ),
                                {"tenant_id": tenant_id},
                            )
                        ).scalar()
                        if store_id is None:
                            pytest.skip("no store seeded")

                    async def ledger(account_type: str) -> Decimal:
                        net = Decimal(
                            await session.scalar(
                                sql(
                                    """
                                    SELECT COALESCE(SUM(e.debit), 0)
                                         - COALESCE(SUM(e.credit), 0)
                                    FROM journal_entries e
                                    JOIN chart_of_accounts a ON a.id = e.account_id
                                    WHERE e.tenant_id = :t
                                      AND e.status = 'posted'
                                      AND a.account_type = :kind
                                    """
                                ),
                                {"t": tenant_id, "kind": account_type},
                            )
                            or 0
                        )
                        # Assets and expenses read debit-positive; the others
                        # are credit-positive.
                        return net if account_type in ("asset", "expense") else -net

                    sheet = await get_balance_sheet(
                        session, tenant, store_id=store_id
                    )

                    return sheet, {
                        "asset": await ledger("asset"),
                        "liability": await ledger("liability"),
                        "equity": await ledger("equity"),
                        "revenue": await ledger("revenue"),
                        "expense": await ledger("expense"),
                    }
                finally:
                    await transaction.rollback()
        finally:
            await engine.dispose()

    async def test_sections_match_the_ledger(self):
        sheet, ledger = await self._compare()

        assert sheet["assets"] == ledger["asset"], (
            f"reported assets {sheet['assets']} != ledger {ledger['asset']}"
        )
        assert sheet["liabilities"] == ledger["liability"]
        assert sheet["capital"] == ledger["equity"]
        assert sheet["revenue"] == ledger["revenue"]
        assert sheet["expenses"] == ledger["expense"]

    async def test_equity_is_capital_plus_earnings(self):
        sheet, _ = await self._compare()
        assert sheet["equity"] == sheet["capital"] + sheet["current_earnings"]

    async def test_balance_check_is_zero(self):
        sheet, _ = await self._compare()
        assert sheet["balance_check"] == 0, (
            f"balance check is {sheet['balance_check']}"
        )

    async def test_reconciliations_are_reported(self):
        sheet, _ = await self._compare()
        assert sheet["receivable_difference"] == 0
        assert sheet["payable_difference"] == 0

    async def test_store_scoped_balance_sheet_query_executes(self):
        sheet, _ = await self._compare(store_scoped=True)
        assert "balance_check" in sheet


class TestPaymentBooking:
    async def test_every_payment_has_a_journal(self, db):
        """Each AR/AP payment must be matched by a cash journal, otherwise the
        balance moves without the ledger."""
        unbooked_ar = await db.fetchval(
            """
            SELECT COUNT(*) FROM ar_payments p
            WHERE p.tenant_id = $1
              AND NOT EXISTS (
                  SELECT 1 FROM journals j
                  WHERE j.id = p.journal_id
                    AND j.tenant_id = p.tenant_id
                    AND j.reference_type = 'ar_payment'
                    AND j.reference_id = p.id
                    AND j.status = 'posted'
              )
            """,
            db.tenant_id,
        )
        assert not unbooked_ar, (
            f"{unbooked_ar} receivable payments have no cash journal"
        )

    async def test_every_payable_payment_has_its_exact_journal(self, db):
        unbooked_ap = await db.fetchval(
            """
            SELECT COUNT(*) FROM ap_payments p
            WHERE p.tenant_id = $1
              AND NOT EXISTS (
                  SELECT 1 FROM journals j
                  WHERE j.id = p.journal_id
                    AND j.tenant_id = p.tenant_id
                    AND j.reference_type = 'ap_payment'
                    AND j.reference_id = p.id
                    AND j.status = 'posted'
              )
            """,
            db.tenant_id,
        )
        assert not unbooked_ap, (
            f"{unbooked_ap} payable payments have no exact cash journal link"
        )

    async def test_payment_ledger_totals_match_amount_paid(self, db):
        mismatch = await db.fetch(
            """
            SELECT ar.invoice_number, ar.amount_paid, COALESCE(SUM(p.amount), 0) AS paid
            FROM accounts_receivable ar
            LEFT JOIN ar_payments p ON p.ar_id = ar.id AND p.tenant_id = ar.tenant_id
            WHERE ar.tenant_id = $1
            GROUP BY ar.id, ar.invoice_number, ar.amount_paid
            HAVING ar.amount_paid <> COALESCE(SUM(p.amount), 0)
            """,
            db.tenant_id,
        )
        assert not mismatch, [
            f"{r['invoice_number']}: amount_paid {r['amount_paid']} "
            f"vs ledger {r['paid']}"
            for r in mismatch
        ]


class TestJournalPostingFunction:
    async def _account_ids(self, db):
        asset = await db.fetchrow(
            """
            SELECT id, code, account_type
            FROM chart_of_accounts
            WHERE tenant_id = $1 AND account_type = 'asset' AND status = 'active'
            ORDER BY code
            LIMIT 1
            """,
            db.tenant_id,
        )
        revenue = await db.fetchrow(
            """
            SELECT id, code, account_type
            FROM chart_of_accounts
            WHERE tenant_id = $1 AND account_type = 'revenue' AND status = 'active'
            ORDER BY code
            LIMIT 1
            """,
            db.tenant_id,
        )
        assert asset is not None, "tenant needs an active asset account for posting tests"
        assert revenue is not None, "tenant needs an active revenue account for posting tests"
        return asset, revenue

    async def _post(self, db, entries):
        return await db.fetchval(
            """
            SELECT fn_post_journal(
                $1, $2, $3, $4::jsonb, NULL, NULL, NULL, NULL
            )
            """,
            db.tenant_id,
            db.tenant_id,
            "Posting invariant integration test",
            json.dumps(entries),
        )

    async def test_posting_uses_chart_metadata_and_writes_a_balanced_journal(self, db):
        asset, revenue = await self._account_ids(db)
        journal_id = await self._post(
            db,
            [
                {
                    "account_id": str(asset["id"]),
                    "account_code": "forged-code",
                    "type": "expense",
                    "debit": 12.5,
                    "credit": 0,
                    "description": "test debit",
                },
                {
                    "account_id": str(revenue["id"]),
                    "account_code": "forged-code",
                    "type": "asset",
                    "debit": 0,
                    "credit": 12.5,
                    "description": "test credit",
                },
            ],
        )

        journal = await db.fetchrow(
            "SELECT status, tenant_id FROM journals WHERE id = $1", journal_id
        )
        entries = await db.fetch(
            """
            SELECT e.account_id, e.account_code, e.type, e.debit, e.credit
            FROM journal_entries e
            WHERE e.journal_id = $1
            ORDER BY e.debit DESC
            """,
            journal_id,
        )

        assert journal["status"] == "posted"
        assert journal["tenant_id"] == db.tenant_id
        assert len(entries) == 2
        assert (entries[0]["account_code"], entries[0]["type"]) == (
            asset["code"],
            asset["account_type"],
        )
        assert (entries[1]["account_code"], entries[1]["type"]) == (
            revenue["code"],
            revenue["account_type"],
        )

    async def test_posting_rejects_unbalanced_lines(self, db):
        asset, revenue = await self._account_ids(db)
        with pytest.raises(asyncpg.PostgresError):
            await self._post(
                db,
                [
                    {"account_id": str(asset["id"]), "debit": 10, "credit": 0},
                    {"account_id": str(revenue["id"]), "debit": 0, "credit": 9.98},
                ],
            )

    async def test_posting_rejects_a_line_with_both_sides(self, db):
        asset, revenue = await self._account_ids(db)
        with pytest.raises(asyncpg.PostgresError):
            await self._post(
                db,
                [
                    {"account_id": str(asset["id"]), "debit": 10, "credit": 1},
                    {"account_id": str(revenue["id"]), "debit": 0, "credit": 11},
                ],
            )

    async def test_posting_rejects_fewer_than_two_lines(self, db):
        asset, _ = await self._account_ids(db)
        with pytest.raises(asyncpg.PostgresError):
            await self._post(
                db,
                [{"account_id": str(asset["id"]), "debit": 10, "credit": 0}],
            )


async def test_create_expense_with_store_posts_journal():
    import importlib.util
    from pathlib import Path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    migration_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "e4f6a8c0d2b1_drop_stale_post_journal_overload.py"
    )
    spec = importlib.util.spec_from_file_location(
        "drop_stale_post_journal_overload", migration_path
    )
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    engine = create_async_engine(os.environ["DATABASE_URL"])
    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()
            try:
                tenant_id = await connection.scalar(text("SELECT id FROM tenants LIMIT 1"))
                if tenant_id is None:
                    pytest.skip("no tenant seeded")

                await connection.execute(
                    text(
                        """
                        SELECT set_config('app.business_id', :tenant_id, true),
                               set_config('app.user_id', :tenant_id, true),
                               set_config('app.role', 'admin', true)
                        """
                    ),
                    {"tenant_id": str(tenant_id)},
                )

                can_drop_overload = await connection.scalar(
                    text(
                        """
                        SELECT EXISTS (
                            SELECT 1 FROM pg_proc p
                            WHERE p.oid = to_regprocedure(
                                'fn_post_journal(uuid,uuid,text,jsonb,uuid,varchar,uuid)'
                            )
                              AND p.proowner = (
                                  SELECT oid FROM pg_roles WHERE rolname = current_user
                              )
                        ) OR (
                            SELECT rolsuper FROM pg_roles WHERE rolname = current_user
                        )
                        """
                    )
                )
                if not can_drop_overload:
                    pytest.skip(
                        "configured PostgreSQL role cannot apply the journal overload migration"
                    )

                def apply_overload_cleanup(sync_connection):
                    context = MigrationContext.configure(sync_connection)
                    with Operations.context(context):
                        migration.upgrade()

                await connection.run_sync(apply_overload_cleanup)

                store_id = await connection.scalar(
                    text("SELECT id FROM stores WHERE tenant_id = :tenant_id LIMIT 1"),
                    {"tenant_id": tenant_id},
                )
                created_by = await connection.scalar(
                    text("SELECT id FROM users WHERE tenant_id = :tenant_id LIMIT 1"),
                    {"tenant_id": tenant_id},
                )
                required_accounts = (
                    await connection.execute(
                        text(
                            """
                            SELECT code FROM chart_of_accounts
                            WHERE tenant_id = :tenant_id AND code IN ('1000', '5100')
                            """
                        ),
                        {"tenant_id": tenant_id},
                    )
                ).scalars().all()
                if store_id is None or created_by is None or set(required_accounts) != {
                    "1000",
                    "5100",
                }:
                    pytest.skip(
                        "tenant needs a store, an expense creator, and seeded cash and rent accounts"
                    )

                expense = (
                    await connection.execute(
                        text(
                            """
                            SELECT * FROM fn_create_expense(
                                :p_tenant_id, :p_category, :p_description, :p_amount,
                                :p_expense_date, :p_created_by, :p_vendor,
                                :p_receipt_url, :p_store_id
                            )
                            """
                        ),
                        {
                            "p_tenant_id": tenant_id,
                            "p_category": "rent",
                            "p_description": "Journal overload regression",
                            "p_amount": Decimal("1.00"),
                            "p_expense_date": "2099-12-15",
                            "p_created_by": created_by,
                            "p_vendor": None,
                            "p_receipt_url": None,
                            "p_store_id": store_id,
                        },
                    )
                ).mappings().one()

                assert expense["journal_id"] is not None
                assert await connection.scalar(
                    text("SELECT store_id FROM journals WHERE id = :journal_id"),
                    {"journal_id": expense["journal_id"]},
                ) == store_id
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()


async def test_posting_guardrails_reject_direct_or_unbalanced_posts():
    import importlib.util
    from pathlib import Path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError
    from sqlalchemy.ext.asyncio import create_async_engine

    migration_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "b3c9e7a1d5f2_journal_posting_guardrails.py"
    )
    spec = importlib.util.spec_from_file_location(
        "journal_posting_guardrails", migration_path
    )
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    engine = create_async_engine(os.environ["DATABASE_URL"])
    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()
            try:
                tenant_id = await connection.scalar(text("SELECT id FROM tenants LIMIT 1"))
                if tenant_id is None:
                    pytest.skip("no tenant seeded")
                await connection.execute(
                    text(
                        """
                        SELECT set_config('app.business_id', :tenant_id, true),
                               set_config('app.user_id', :tenant_id, true),
                               set_config('app.role', 'admin', true)
                        """
                    ),
                    {"tenant_id": str(tenant_id)},
                )
                await connection.execute(text(migration._PREFLIGHT_SQL))

                guardrails_installed = await connection.scalar(
                    text(
                        """
                        SELECT EXISTS (
                            SELECT 1 FROM pg_constraint
                            WHERE conname = 'fk_journal_entries_journal_tenant'
                        )
                        """
                    )
                )
                if not guardrails_installed:
                    can_alter_accounting_tables = await connection.scalar(
                        text(
                            """
                            SELECT current_role = pg_get_userbyid(c.relowner)
                                OR r.rolsuper
                            FROM pg_class c
                            JOIN pg_roles r ON r.rolname = current_role
                            WHERE c.oid = 'journals'::regclass
                            """
                        )
                    )
                    if not can_alter_accounting_tables:
                        pytest.skip(
                            "the configured PostgreSQL role cannot apply the guardrail migration"
                        )

                    def apply_guardrail_migration(sync_connection):
                        context = MigrationContext.configure(sync_connection)
                        with Operations.context(context):
                            migration.upgrade()

                    await connection.run_sync(apply_guardrail_migration)

                accounts = (
                    await connection.execute(
                        text(
                            """
                            SELECT id, code, account_type
                            FROM chart_of_accounts
                            WHERE tenant_id = :tenant_id
                              AND status = 'active'
                              AND account_type IN ('asset', 'revenue')
                            ORDER BY account_type, code
                            """
                        ),
                        {"tenant_id": tenant_id},
                    )
                ).mappings().all()
                asset = next((account for account in accounts if account["account_type"] == "asset"), None)
                revenue = next(
                    (account for account in accounts if account["account_type"] == "revenue"),
                    None,
                )
                assert asset is not None, "tenant needs an active asset account"
                assert revenue is not None, "tenant needs an active revenue account"
                store_id = await connection.scalar(
                    text("SELECT id FROM stores WHERE tenant_id = :tenant_id LIMIT 1"),
                    {"tenant_id": tenant_id},
                )
                journal_id = await connection.scalar(
                    text(
                        """
                        SELECT fn_post_journal(
                            :tenant_id, NULL, :description, CAST(:entries AS jsonb),
                            NULL, NULL, :store_id, NULL
                        )
                        """
                    ),
                    {
                        "tenant_id": tenant_id,
                        "description": "Posting guardrail integration test",
                        "entries": json.dumps(
                            [
                                {
                                    "account_id": str(asset["id"]),
                                    "account_code": "forged-code",
                                    "debit": 20,
                                    "credit": 0,
                                },
                                {
                                    "account_id": str(revenue["id"]),
                                    "account_code": "forged-code",
                                    "debit": 0,
                                    "credit": 20,
                                },
                            ]
                        ),
                        "store_id": store_id,
                    },
                )
                posted = (
                    await connection.execute(
                        text(
                            "SELECT status, store_id FROM journals WHERE id = :journal_id"
                        ),
                        {"journal_id": journal_id},
                    )
                ).mappings().one()
                assert posted["status"] == "posted"
                assert posted["store_id"] == store_id

                with pytest.raises(DBAPIError):
                    async with connection.begin_nested():
                        await connection.execute(
                            text(
                                """
                                UPDATE journals
                                SET description = 'unauthorized edit'
                                WHERE id = :journal_id
                                """
                            ),
                            {"journal_id": journal_id},
                        )

                with pytest.raises(DBAPIError):
                    async with connection.begin_nested():
                        await connection.execute(
                            text(
                                """
                                INSERT INTO journals (
                                    id, tenant_id, journal_number, description,
                                    status, accounting_date, created_at
                                ) VALUES (
                                    :journal_id, :tenant_id, :journal_number,
                                    'direct posted header', 'posted', CURRENT_DATE, NOW()
                                )
                                """
                            ),
                            {
                                "journal_id": uuid4(),
                                "tenant_id": tenant_id,
                                "journal_number": f"TST-{uuid4().hex[:20]}",
                            },
                        )

                with pytest.raises(DBAPIError):
                    async with connection.begin_nested():
                        draft_id = uuid4()
                        await connection.execute(
                            text(
                                """
                                INSERT INTO journals (
                                    id, tenant_id, journal_number, description,
                                    status, accounting_date, created_at
                                ) VALUES (
                                    :journal_id, :tenant_id, :journal_number,
                                    'unbalanced draft', 'draft', CURRENT_DATE, NOW()
                                )
                                """
                            ),
                            {
                                "journal_id": draft_id,
                                "tenant_id": tenant_id,
                                "journal_number": f"TST-{uuid4().hex[:20]}",
                            },
                        )
                        for account, debit, credit in (
                            (asset, 20, 0),
                            (revenue, 0, 19),
                        ):
                            await connection.execute(
                                text(
                                    """
                                    INSERT INTO journal_entries (
                                        id, journal_id, tenant_id, account_id,
                                        account_code, debit, credit, type, status, amount
                                    ) VALUES (
                                        :id, :journal_id, :tenant_id, :account_id,
                                        :account_code, :debit, :credit, :account_type,
                                        'posted', :amount
                                    )
                                    """
                                ),
                                {
                                    "id": uuid4(),
                                    "journal_id": draft_id,
                                    "tenant_id": tenant_id,
                                    "account_id": account["id"],
                                    "account_code": account["code"],
                                    "debit": debit,
                                    "credit": credit,
                                    "account_type": account["account_type"],
                                    "amount": debit + credit,
                                },
                            )
                        await connection.execute(
                            text(
                                "UPDATE journals SET status = 'posted' WHERE id = :journal_id"
                            ),
                            {"journal_id": draft_id},
                        )
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()


async def test_historical_ar_ap_cutoff_uses_opening_dates_and_utc_payment_days():
    from datetime import UTC, date, datetime
    from uuid import UUID

    from sqlalchemy import select, text
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.accounting.models import (
        AccountPayable,
        AccountReceivable,
        ApPayment,
        ArPayment,
        ChartOfAccount,
    )
    from app.accounting.repository import _sum_ap_balances, _sum_ar_balances
    from app.accounting.rpc import post_journal
    from app.common.db.session import set_rls_context
    from app.core.config import settings
    from app.sales.models import Sale

    engine = create_async_engine(settings.database_url)
    factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    try:
        async with factory() as session:
            transaction = await session.begin()
            try:
                tenant_id = (
                    await session.execute(text("SELECT id FROM tenants LIMIT 1"))
                ).scalar_one()
                await set_rls_context(session, str(tenant_id), str(tenant_id), "admin")
                store_id = (
                    await session.execute(
                        text("SELECT id FROM stores WHERE tenant_id = :tenant_id LIMIT 1"),
                        {"tenant_id": tenant_id},
                    )
                ).scalar_one_or_none()
                assert store_id is not None, "tenant needs a store for store cutoff coverage"

                accounts = {}
                for code in ("1000", "1100", "2000", "4000", "5100"):
                    account = (
                        await session.execute(
                            select(ChartOfAccount).where(
                                ChartOfAccount.tenant_id == tenant_id,
                                ChartOfAccount.code == code,
                                ChartOfAccount.status == "active",
                            )
                        )
                    ).scalar_one_or_none()
                    assert account is not None, f"tenant needs active account {code}"
                    accounts[code] = account

                sale_id = uuid4()
                sale_number = f"SALE-CUTOFF-{sale_id.hex[:12]}"
                sale = Sale(
                    id=sale_id,
                    tenant_id=tenant_id,
                    sale_number=sale_number,
                    status="completed",
                    store_id=store_id,
                    subtotal=35,
                    discount=0,
                    tax=0,
                    total=35,
                    amount_paid=0,
                    created_at=datetime(2024, 5, 1, tzinfo=UTC),
                )
                session.add(sale)
                account_rows = []
                ar_records = []
                ap_records = []
                for label, amount, store in (
                    ("ar-open", 100, store_id),
                    ("ar-sale-open", 35, store_id),
                    ("ar-future", 70, store_id),
                    ("ar-unscoped", 40, None),
                    ("ar-unscoped-future", 50, None),
                    ("ap-open", 100, store_id),
                    ("ap-future", 70, store_id),
                    ("ap-unscoped", 40, None),
                    ("ap-unscoped-future", 50, None),
                ):
                    if label.startswith("ar-"):
                        row = AccountReceivable(
                            tenant_id=tenant_id,
                            customer_name="Cutoff test",
                            invoice_number=(
                                sale_number
                                if label == "ar-sale-open"
                                else f"{label}-{uuid4().hex[:12]}"
                            ),
                            amount=amount,
                            amount_paid=0,
                            balance=amount,
                            due_date=datetime(2024, 6, 1, tzinfo=UTC),
                            status="pending",
                            store_id=store,
                        )
                        ar_records.append((label, row, amount, store))
                    else:
                        row = AccountPayable(
                            tenant_id=tenant_id,
                            bill_number=f"{label}-{uuid4().hex[:12]}",
                            vendor_name="Cutoff test",
                            amount=amount,
                            amount_paid=0,
                            balance=amount,
                            due_date=datetime(2024, 6, 1, tzinfo=UTC),
                            status="pending",
                            store_id=store,
                        )
                        ap_records.append((label, row, amount, store))
                    account_rows.append(row)
                session.add_all(account_rows)
                await session.flush()

                async def post_opening(row, label, amount, store, as_at):
                    is_ar = label.startswith("ar-")
                    debit_code, credit_code = ("1100", "4000") if is_ar else ("5100", "2000")
                    await post_journal(
                        session,
                        business_id=str(tenant_id),
                        user_id=None,
                        description=f"Cutoff opening {label}",
                        entries=[
                            {
                                "account_id": str(accounts[debit_code].id),
                                "debit": amount,
                                "credit": 0,
                            },
                            {
                                "account_id": str(accounts[credit_code].id),
                                "debit": 0,
                                "credit": amount,
                            },
                        ],
                        ref_id=(
                            str(sale_id)
                            if label == "ar-sale-open"
                            else str(row.id)
                        ),
                        ref_type=(
                            "sale"
                            if label == "ar-sale-open"
                            else "receivable" if is_ar else "payable"
                        ),
                        store_id=str(store) if store else None,
                        accounting_date=as_at,
                    )

                cutoff_day = datetime(2024, 5, 10, tzinfo=UTC)
                next_day = datetime(2024, 5, 11, tzinfo=UTC)
                for label, row, amount, store in ar_records:
                    await post_opening(
                        row,
                        label,
                        amount,
                        store,
                        next_day if "future" in label else datetime(2024, 5, 1, tzinfo=UTC),
                    )
                for label, row, amount, store in ap_records:
                    await post_opening(
                        row,
                        label,
                        amount,
                        store,
                        next_day if "future" in label else datetime(2024, 5, 1, tzinfo=UTC),
                    )

                def payment_time(day, hour, minute):
                    return datetime(2024, 5, day, hour, minute, tzinfo=UTC)

                ar_open = next(row for label, row, _, _ in ar_records if label == "ar-open")
                ar_future = next(row for label, row, _, _ in ar_records if label == "ar-future")
                ap_open = next(row for label, row, _, _ in ap_records if label == "ap-open")
                ap_future = next(row for label, row, _, _ in ap_records if label == "ap-future")
                async def add_payment(model, parent, amount, payment_date, is_ar):
                    payment_id = uuid4()
                    if is_ar:
                        debit_code, credit_code, ref_type = "1000", "1100", "ar_payment"
                        parent_field = "ar_id"
                    else:
                        debit_code, credit_code, ref_type = "2000", "1000", "ap_payment"
                        parent_field = "ap_id"
                    journal_id = await post_journal(
                        session,
                        business_id=str(tenant_id),
                        user_id=None,
                        description=f"Cutoff test payment {payment_id}",
                        entries=[
                            {
                                "account_id": str(accounts[debit_code].id),
                                "debit": amount,
                                "credit": 0,
                            },
                            {
                                "account_id": str(accounts[credit_code].id),
                                "debit": 0,
                                "credit": amount,
                            },
                        ],
                        ref_id=str(payment_id),
                        ref_type=ref_type,
                        store_id=str(store_id),
                        accounting_date=payment_date,
                    )
                    session.add(
                        model(
                            id=payment_id,
                            tenant_id=tenant_id,
                            **{parent_field: parent.id},
                            amount=amount,
                            payment_date=payment_date,
                            idempotency_key=str(payment_id),
                            request_fingerprint=payment_id.hex.ljust(64, "0"),
                            store_id=store_id,
                            journal_id=UUID(journal_id),
                        )
                    )

                await add_payment(ArPayment, ar_open, 20, payment_time(10, 23, 59), True)
                await add_payment(ArPayment, ar_open, 30, payment_time(11, 0, 1), True)
                await add_payment(ArPayment, ar_future, 10, payment_time(9, 12, 0), True)
                await add_payment(ApPayment, ap_open, 25, payment_time(10, 23, 59), False)
                await add_payment(ApPayment, ap_open, 15, payment_time(11, 0, 1), False)
                await add_payment(ApPayment, ap_future, 10, payment_time(9, 12, 0), False)
                await session.flush()

                as_at = datetime(2024, 5, 10, 23, 59, tzinfo=UTC)
                assert await _sum_ar_balances(session, tenant_id, as_at_date=as_at) == 155
                assert (
                    await _sum_ar_balances(
                        session, tenant_id, store_id=store_id, as_at_date=as_at
                    )
                    == 115
                )
                assert await _sum_ap_balances(session, tenant_id, as_at_date=as_at) == 115
                assert (
                    await _sum_ap_balances(
                        session, tenant_id, store_id=store_id, as_at_date=as_at
                    )
                    == 75
                )
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()


async def test_cash_flow_categories_count_each_counterpart_and_skip_cash_transfers():
    from datetime import UTC, date, datetime, time
    from uuid import UUID

    from sqlalchemy import select, text
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.accounting.models import ChartOfAccount, Journal
    from app.accounting.repository import get_cash_flow
    from app.accounting.rpc import post_journal
    from app.common.db.session import set_rls_context
    from app.core.config import settings

    engine = create_async_engine(settings.database_url)
    factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    try:
        async with factory() as session:
            transaction = await session.begin()
            try:
                tenant_id = (
                    await session.execute(text("SELECT id FROM tenants LIMIT 1"))
                ).scalar_one()
                await set_rls_context(session, str(tenant_id), str(tenant_id), "admin")
                accounts = {}
                for code in ("1000", "1010", "4000", "4200", "1500", "2100", "2300"):
                    account = (
                        await session.execute(
                            select(ChartOfAccount).where(
                                ChartOfAccount.tenant_id == tenant_id,
                                ChartOfAccount.code == code,
                                ChartOfAccount.status == "active",
                            )
                        )
                    ).scalar_one_or_none()
                    assert account is not None, f"tenant needs active account {code}"
                    accounts[code] = account

                for code in ("1000", "1010"):
                    accounts[code].cash_flow_class = "excluded"
                    accounts[code].is_cash_equivalent = True
                for code, category in (
                    ("4000", "operating"),
                    ("4200", "operating"),
                    ("1500", "investing"),
                    ("2100", "financing"),
                    ("2300", "excluded"),
                ):
                    accounts[code].cash_flow_class = category
                await session.flush()

                journal_ids = []
                async def post(description, entries):
                    journal_id = await post_journal(
                        session,
                        business_id=str(tenant_id),
                        user_id=None,
                        description=description,
                        entries=[
                            {
                                "account_id": str(accounts[code].id),
                                "debit": debit,
                                "credit": credit,
                                "description": f"{description} {code}",
                            }
                            for code, debit, credit in entries
                        ],
                        accounting_date=date(2099, 12, 30),
                    )
                    journal_ids.append(UUID(journal_id))
                    return journal_id

                await post(
                    "two operating counterparts",
                    [("1000", 100, 0), ("4000", 0, 60), ("4200", 0, 40)],
                )
                await post(
                    "investing outflow", [("1500", 25, 0), ("1010", 0, 25)]
                )
                await post(
                    "financing inflow", [("1000", 10, 0), ("2100", 0, 10)]
                )
                await post(
                    "excluded inflow", [("1000", 5, 0), ("2300", 0, 5)]
                )
                await post(
                    "internal cash transfer", [("1000", 50, 0), ("1010", 0, 50)]
                )

                posted_dates = (
                    await session.execute(
                        select(Journal.accounting_date).where(
                            Journal.id.in_(journal_ids),
                        )
                    )
                ).scalars().all()
                assert posted_dates == [date(2099, 12, 30)] * 5

                start = datetime.combine(date(2099, 12, 30), time.min, tzinfo=UTC)
                end = datetime.combine(date(2099, 12, 30), time.max, tzinfo=UTC)
                result = await get_cash_flow(session, tenant_id, start, end)

                assert sum(row["amount"] for row in result["operating"]["inflows"]) == 100
                assert len(result["operating"]["inflows"]) == 2
                assert sum(row["amount"] for row in result["investing"]["outflows"]) == 25
                assert sum(row["amount"] for row in result["financing"]["inflows"]) == 10
                assert sum(row["amount"] for row in result["excluded"]["inflows"]) == 5
                assert result["total_inflows"] == 115
                assert result["total_outflows"] == 25
                assert result["net_cash_flow"] == 90
                assert sum(row["amount"] for row in result["inflows"]) == 115
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()


async def test_cash_flow_unclassified_error_identifies_account_and_journal():
    from datetime import UTC, date, datetime, time

    from sqlalchemy import select, text
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.accounting.models import ChartOfAccount
    from app.accounting.repository import get_cash_flow
    from app.accounting.rpc import post_journal
    from app.common.db.session import set_rls_context
    from app.core.config import settings

    engine = create_async_engine(settings.database_url)
    factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    try:
        async with factory() as session:
            transaction = await session.begin()
            try:
                tenant_id = (
                    await session.execute(text("SELECT id FROM tenants LIMIT 1"))
                ).scalar_one()
                await set_rls_context(session, str(tenant_id), str(tenant_id), "admin")
                accounts = {}
                for code in ("1000", "4000"):
                    account = (
                        await session.execute(
                            select(ChartOfAccount).where(
                                ChartOfAccount.tenant_id == tenant_id,
                                ChartOfAccount.code == code,
                                ChartOfAccount.status == "active",
                            )
                        )
                    ).scalar_one()
                    accounts[code] = account
                accounts["1000"].is_cash_equivalent = True
                accounts["1000"].cash_flow_class = "excluded"
                accounts["4000"].cash_flow_class = None
                await session.flush()
                journal_id = await post_journal(
                    session,
                    business_id=str(tenant_id),
                    user_id=None,
                    description="unclassified counterpart",
                    entries=[
                        {"account_id": str(accounts["1000"].id), "debit": 5, "credit": 0},
                        {"account_id": str(accounts["4000"].id), "debit": 0, "credit": 5},
                    ],
                    accounting_date=date(2099, 12, 30),
                )
                with pytest.raises(ValueError) as error:
                    await get_cash_flow(
                        session,
                        tenant_id,
                        datetime.combine(date(2099, 12, 30), time.min, tzinfo=UTC),
                        datetime.combine(date(2099, 12, 30), time.max, tzinfo=UTC),
                    )
                assert accounts["4000"].code in str(error.value)
                assert journal_id in str(error.value)
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()


async def test_payment_retry_functions_return_one_exact_journal_link(db):
    ar_signature = "fn_record_ar_payment(uuid,uuid,numeric,text,text,uuid,text,text,uuid)"
    ap_signature = "fn_record_ap_payment(uuid,uuid,numeric,text,text,uuid,text,text,uuid)"
    ar_function = await db.fetchval("SELECT to_regprocedure($1)", ar_signature)
    ap_function = await db.fetchval("SELECT to_regprocedure($1)", ap_signature)
    if not ar_function or not ap_function:
        pytest.skip("requires the payment journal link migration")
    ar_definition = await db.fetchval("SELECT pg_get_functiondef($1::regprocedure)", ar_signature)
    ap_definition = await db.fetchval("SELECT pg_get_functiondef($1::regprocedure)", ap_signature)
    if "fn_post_journal" not in ar_definition or "fn_post_journal" not in ap_definition:
        pytest.skip("database still has the pre-integrity payment functions")

    store_id = await db.fetchval(
        "SELECT id FROM stores WHERE tenant_id = $1 LIMIT 1", db.tenant_id
    )
    assert store_id is not None, "tenant needs a store for payment journal integration tests"
    now = await db.fetchval("SELECT NOW()")
    ar_id, ap_id = uuid4(), uuid4()
    await db.execute(
        """
        INSERT INTO accounts_receivable (
            id, tenant_id, customer_name, invoice_number, amount, amount_paid,
            balance, due_date, status, store_id, created_at
        ) VALUES ($1, $2, 'Payment retry test', $3, 100, 0, 100, $4, 'pending', $5, $6)
        """,
        ar_id,
        db.tenant_id,
        f"AR-RETRY-{ar_id.hex[:12]}",
        now,
        store_id,
        now,
    )
    await db.execute(
        """
        INSERT INTO accounts_payable (
            id, tenant_id, bill_number, vendor_name, amount, amount_paid,
            balance, due_date, status, store_id, expense_category, created_at
        ) VALUES ($1, $2, $3, 'Payment retry test', 100, 0, 100, $4,
                  'pending', $5, 'other', $6)
        """,
        ap_id,
        db.tenant_id,
        f"AP-RETRY-{ap_id.hex[:12]}",
        now,
        store_id,
        now,
    )

    async def record(function_name, parent_id, amount, key, fingerprint):
        return await db.fetchrow(
            f"""
            SELECT * FROM {function_name}(
                $1, $2, $3, $4, NULL, $5, $6, $7, $8
            )
            """,
            db.tenant_id,
            parent_id,
            amount,
            "2024-05-10",
            db.tenant_id,
            key,
            fingerprint,
            store_id,
        )

    for function_name, payment_table, parent_id, amount, idempotency_key in (
        ("fn_record_ar_payment", "ar_payments", ar_id, Decimal("25.00"), "ar-retry-key"),
        ("fn_record_ap_payment", "ap_payments", ap_id, Decimal("30.00"), "ap-retry-key"),
    ):
        fingerprint = "a" * 64
        first = await record(function_name, parent_id, amount, idempotency_key, fingerprint)
        replay = await record(function_name, parent_id, amount, idempotency_key, fingerprint)
        conflict = await record(
            function_name, parent_id, amount + Decimal("1.00"), idempotency_key, "b" * 64
        )

        assert first["out_error"] is None
        assert first["out_replayed"] is False
        assert replay["out_replayed"] is True
        assert replay["out_payment_id"] == first["out_payment_id"]
        assert replay["out_journal_id"] == first["out_journal_id"]
        assert conflict["out_error"] == "Idempotency-Key has already been used with a different request"
        assert await db.fetchval(
            f"SELECT COUNT(*) FROM {payment_table} WHERE id = $1",
            first["out_payment_id"],
        ) == 1
        linked_journal = await db.fetchrow(
            """
            SELECT j.id, j.reference_id, j.reference_type, j.tenant_id, j.store_id,
                   j.status, e.debit, e.credit
            FROM journals j
            JOIN journal_entries e ON e.journal_id = j.id AND e.tenant_id = j.tenant_id
            WHERE j.id = $1
            """,
            first["out_journal_id"],
        )
        assert linked_journal["reference_id"] == first["out_payment_id"]
        assert linked_journal["reference_type"] == (
            "ar_payment" if payment_table == "ar_payments" else "ap_payment"
        )
        assert linked_journal["tenant_id"] == db.tenant_id
        assert linked_journal["store_id"] == store_id
        assert linked_journal["status"] == "posted"

    payments_before = await db.fetchval("SELECT COUNT(*) FROM ar_payments")
    journals_before = await db.fetchval(
        "SELECT COUNT(*) FROM journals WHERE reference_type = 'ar_payment'"
    )
    await db.execute("SAVEPOINT failed_payment_post")
    with pytest.raises(asyncpg.PostgresError):
        await record("fn_record_ar_payment", ar_id, Decimal("1.001"), "bad-amount", "c" * 64)
    await db.execute("ROLLBACK TO SAVEPOINT failed_payment_post")
    assert await db.fetchval("SELECT COUNT(*) FROM ar_payments") == payments_before
    assert await db.fetchval(
        "SELECT COUNT(*) FROM journals WHERE reference_type = 'ar_payment'"
    ) == journals_before
    assert await db.fetchval(
        "SELECT balance FROM accounts_receivable WHERE id = $1", ar_id
    ) == Decimal("75.00")


async def test_concurrent_identical_ar_payment_retries_share_one_payment_and_journal():
    import asyncio
    import importlib.util
    from pathlib import Path

    schema = f"acct_retry_{uuid4().hex[:16]}"
    database_url = os.environ["DATABASE_URL"].replace(
        "postgresql+asyncpg://", "postgresql://"
    )
    first = await asyncpg.connect(database_url)
    second = await asyncpg.connect(database_url)
    schema_created = False
    try:
        try:
            await first.execute(f'CREATE SCHEMA "{schema}"')
            schema_created = True
        except asyncpg.PostgresError:
            pytest.skip("configured PostgreSQL role cannot create an isolated concurrency schema")

        await first.execute(f'SET search_path TO "{schema}", public')
        await first.execute("BEGIN")
        await first.execute(
            """
            CREATE TABLE stores (id UUID PRIMARY KEY, tenant_id UUID NOT NULL);
            """
        )
        await first.execute(
            """
            CREATE TABLE chart_of_accounts (
                id UUID PRIMARY KEY,
                tenant_id UUID NOT NULL,
                code VARCHAR(20) NOT NULL,
                account_type VARCHAR(30) NOT NULL,
                status VARCHAR(30) NOT NULL
            )
            """
        )
        await first.execute(
            """
            CREATE TABLE journals (
                id UUID PRIMARY KEY,
                tenant_id UUID NOT NULL,
                journal_number VARCHAR(30) NOT NULL,
                description TEXT NOT NULL,
                reference_id UUID,
                reference_type VARCHAR(100),
                status VARCHAR(30) NOT NULL,
                store_id UUID,
                accounting_date DATE NOT NULL,
                created_at TIMESTAMPTZ NOT NULL,
                posted_by UUID,
                posted_at TIMESTAMPTZ
            )
            """
        )
        await first.execute(
            """
            CREATE TABLE journal_entries (
                id UUID PRIMARY KEY,
                journal_id UUID NOT NULL,
                tenant_id UUID NOT NULL,
                account_id UUID NOT NULL,
                account_code VARCHAR(20) NOT NULL,
                debit NUMERIC(15, 2) NOT NULL,
                credit NUMERIC(15, 2) NOT NULL,
                description TEXT,
                type VARCHAR(30) NOT NULL,
                status VARCHAR(30) NOT NULL,
                posted_at TIMESTAMPTZ,
                amount NUMERIC(15, 2) NOT NULL
            )
            """
        )
        await first.execute(
            """
            CREATE TABLE accounts_receivable (
                id UUID PRIMARY KEY,
                tenant_id UUID NOT NULL,
                customer_id UUID,
                customer_name VARCHAR(200) NOT NULL,
                invoice_number VARCHAR(50) NOT NULL,
                amount NUMERIC(15, 2) NOT NULL,
                amount_paid NUMERIC(15, 2) NOT NULL,
                balance NUMERIC(15, 2) NOT NULL,
                due_date TIMESTAMPTZ NOT NULL,
                status VARCHAR(30) NOT NULL,
                store_id UUID,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )
        await first.execute(
            """
            CREATE TABLE ar_payments (
                id UUID PRIMARY KEY,
                tenant_id UUID NOT NULL,
                ar_id UUID NOT NULL,
                amount NUMERIC(15, 2) NOT NULL,
                payment_date TIMESTAMPTZ NOT NULL,
                notes TEXT,
                recorded_by UUID,
                idempotency_key VARCHAR(255) NOT NULL,
                request_fingerprint VARCHAR(64) NOT NULL,
                store_id UUID,
                journal_id UUID NOT NULL
            )
            """
        )

        root = Path(__file__).resolve().parents[1] / "alembic" / "versions"
        loaded = []
        for module_name, filename in (
            ("accounting_source_dates", "c4a8f6d2e1b7_accounting_source_dates.py"),
            (
                "payment_journal_links",
                "e7b3c2a9f604_required_payment_journal_links.py",
            ),
        ):
            spec = importlib.util.spec_from_file_location(module_name, root / filename)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            loaded.append(module)
        await first.execute(loaded[0]._POST_JOURNAL_FUNCTION_SQL)
        await first.execute(loaded[1]._AR_PAYMENT_FUNCTION_SQL)

        tenant_id, store_id, ar_id = uuid4(), uuid4(), uuid4()
        cash_id, receivable_id = uuid4(), uuid4()
        await first.execute("INSERT INTO stores VALUES ($1, $2)", store_id, tenant_id)
        await first.execute(
            "INSERT INTO chart_of_accounts VALUES ($1, $2, '1000', 'asset', 'active')",
            cash_id,
            tenant_id,
        )
        await first.execute(
            "INSERT INTO chart_of_accounts VALUES ($1, $2, '1100', 'asset', 'active')",
            receivable_id,
            tenant_id,
        )
        await first.execute(
            """
            INSERT INTO accounts_receivable (
                id, tenant_id, customer_name, invoice_number, amount,
                amount_paid, balance, due_date, status, store_id
            ) VALUES ($1, $2, 'Concurrent retry', 'AR-CONCURRENT', 100, 0,
                      100, NOW() + INTERVAL '30 days', 'pending', $3)
            """,
            ar_id,
            tenant_id,
            store_id,
        )
        await first.execute("COMMIT")

        await second.execute(f'SET search_path TO "{schema}", public')
        await first.execute("BEGIN")
        first_result = await first.fetchrow(
            """
            SELECT * FROM fn_record_ar_payment(
                $1, $2, 25, '2024-05-10', NULL, $1,
                'same-key', $3, $4
            )
            """,
            tenant_id,
            ar_id,
            "a" * 64,
            store_id,
        )

        async def retry_on_second_connection():
            await second.execute("BEGIN")
            result = await second.fetchrow(
                """
                SELECT * FROM fn_record_ar_payment(
                    $1, $2, 25, '2024-05-10', NULL, $1,
                    'same-key', $3, $4
                )
                """,
                tenant_id,
                ar_id,
                "a" * 64,
                store_id,
            )
            await second.execute("COMMIT")
            return result

        retry_task = asyncio.create_task(retry_on_second_connection())
        await asyncio.sleep(0.1)
        await first.execute("COMMIT")
        second_result = await asyncio.wait_for(retry_task, timeout=10)

        assert first_result["out_replayed"] is False
        assert second_result["out_replayed"] is True
        assert second_result["out_payment_id"] == first_result["out_payment_id"]
        assert second_result["out_journal_id"] == first_result["out_journal_id"]
        assert await first.fetchval("SELECT COUNT(*) FROM ar_payments") == 1
        assert await first.fetchval("SELECT COUNT(*) FROM journals") == 1
        assert await first.fetchval(
            "SELECT balance FROM accounts_receivable WHERE id = $1", ar_id
        ) == Decimal("75.00")

        other_store_id, other_ar_id = uuid4(), uuid4()
        await first.execute(
            "INSERT INTO stores VALUES ($1, $2)", other_store_id, tenant_id
        )
        await first.execute(
            """
            INSERT INTO accounts_receivable (
                id, tenant_id, customer_name, invoice_number, amount,
                amount_paid, balance, due_date, status, store_id
            ) VALUES ($1, $2, 'Store scope retry', 'AR-STORE-SCOPE', 100, 0,
                      100, NOW() + INTERVAL '30 days', 'pending', $3)
            """,
            other_ar_id,
            tenant_id,
            other_store_id,
        )
        store_scoped = await first.fetchrow(
            """
            SELECT * FROM fn_record_ar_payment(
                $1, $2, 25, '2024-05-10', NULL, $1,
                'same-key', $3, $4
            )
            """,
            tenant_id,
            other_ar_id,
            "a" * 64,
            other_store_id,
        )
        assert store_scoped["out_error"] is None
        assert store_scoped["out_payment_id"] != first_result["out_payment_id"]
        assert await first.fetchval("SELECT COUNT(*) FROM ar_payments") == 2
        assert await first.fetchval("SELECT COUNT(*) FROM journals") == 2
    finally:
        for connection in (first, second):
            if not connection.is_closed():
                try:
                    await connection.execute("ROLLBACK")
                except asyncpg.PostgresError:
                    pass
        if schema_created and not first.is_closed():
            await first.execute("SET search_path TO public")
            await first.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        await first.close()
        await second.close()