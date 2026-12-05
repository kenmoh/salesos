"""enforce validated journal posting and tenant matched ledger links"""

from typing import Sequence, Union

from alembic import op


revision: str = "b3c9e7a1d5f2"
down_revision: Union[str, None] = "d73a1f0c4b8e"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_PREFLIGHT_SQL = """
DO $preflight$
DECLARE
    v_issues TEXT;
BEGIN
    SELECT string_agg(issue, E'\\n' ORDER BY issue)
    INTO v_issues
    FROM (
        SELECT issue
        FROM (
            SELECT format(
                'journal entry %s has missing or cross-tenant journal %s',
                e.id, e.journal_id
            ) AS issue
            FROM journal_entries e
            LEFT JOIN journals j ON j.id = e.journal_id
            WHERE j.id IS NULL OR j.tenant_id IS DISTINCT FROM e.tenant_id

            UNION ALL

            SELECT format(
                'journal entry %s has missing or cross-tenant account %s',
                e.id, e.account_id
            )
            FROM journal_entries e
            LEFT JOIN chart_of_accounts a ON a.id = e.account_id
            WHERE a.id IS NULL OR a.tenant_id IS DISTINCT FROM e.tenant_id

            UNION ALL

            SELECT format(
                'journal %s has invalid status %s', j.id, j.status
            )
            FROM journals j
            WHERE j.status NOT IN ('draft', 'posted')

            UNION ALL

            SELECT format(
                'journal entry %s has invalid status %s', e.id, e.status
            )
            FROM journal_entries e
            WHERE e.status NOT IN ('draft', 'posted')

            UNION ALL

            SELECT format(
                'journal entry %s has invalid debit/credit sides', e.id
            )
            FROM journal_entries e
            WHERE e.debit < 0 OR e.credit < 0
               OR e.debit::TEXT IN ('NaN', 'Infinity', '-Infinity')
               OR e.credit::TEXT IN ('NaN', 'Infinity', '-Infinity')
               OR NOT (
                    (e.debit > 0 AND e.credit = 0)
                    OR (e.credit > 0 AND e.debit = 0)
               )

            UNION ALL

            SELECT format(
                'posted journal %s has fewer than two entries (%s)',
                j.id, COUNT(e.id)
            )
            FROM journals j
            LEFT JOIN journal_entries e
              ON e.journal_id = j.id AND e.tenant_id = j.tenant_id
            WHERE j.status = 'posted'
            GROUP BY j.id
            HAVING COUNT(e.id) < 2

            UNION ALL

            SELECT format(
                'posted journal %s is unbalanced (debits=%s, credits=%s)',
                j.id, COALESCE(SUM(e.debit), 0), COALESCE(SUM(e.credit), 0)
            )
            FROM journals j
            LEFT JOIN journal_entries e
              ON e.journal_id = j.id AND e.tenant_id = j.tenant_id
            WHERE j.status = 'posted'
            GROUP BY j.id
            HAVING COALESCE(SUM(e.debit), 0) <> COALESCE(SUM(e.credit), 0)

            UNION ALL

            SELECT format(
                'posted journal %s contains non-posted entry %s', j.id, e.id
            )
            FROM journals j
            JOIN journal_entries e
              ON e.journal_id = j.id AND e.tenant_id = j.tenant_id
            WHERE j.status = 'posted' AND e.status <> 'posted'

            UNION ALL

            SELECT format(
                'journal %s has missing or cross-tenant store %s',
                j.id, j.store_id
            )
            FROM journals j
            LEFT JOIN stores s
              ON s.id = j.store_id AND s.tenant_id = j.tenant_id
            WHERE j.store_id IS NOT NULL AND s.id IS NULL
        ) findings
        ORDER BY issue
        LIMIT 50
    ) first_findings;

    IF v_issues IS NOT NULL THEN
        RAISE EXCEPTION USING
            MESSAGE = 'Journal posting guardrail migration stopped before changing ledger data',
            DETAIL = v_issues,
            HINT = 'Reconcile the listed journal or entry identifiers, then retry the migration.';
    END IF;
END
$preflight$;
"""


_JOURNAL_GUARD_SQL = """
CREATE OR REPLACE FUNCTION fn_guard_journal_write()
RETURNS TRIGGER AS $$
DECLARE
    v_line_count BIGINT;
    v_total_debit NUMERIC;
    v_total_credit NUMERIC;
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.status = 'posted' THEN
            RAISE EXCEPTION 'Posted journals must be created through fn_post_journal';
        END IF;
        RETURN NEW;
    END IF;

    IF TG_OP = 'DELETE' THEN
        IF OLD.status = 'posted' THEN
            RAISE EXCEPTION 'Posted journal % is immutable', OLD.id;
        END IF;
        RETURN OLD;
    END IF;

    IF OLD.status = 'posted' THEN
        RAISE EXCEPTION 'Posted journal % is immutable', OLD.id;
    END IF;

    IF NEW.status = 'posted' THEN
        IF OLD.status <> 'draft' THEN
            RAISE EXCEPTION 'Journal % can only be posted from draft status', OLD.id;
        END IF;

        SELECT COUNT(*), COALESCE(SUM(e.debit), 0), COALESCE(SUM(e.credit), 0)
        INTO v_line_count, v_total_debit, v_total_credit
        FROM journal_entries e
        WHERE e.journal_id = OLD.id AND e.tenant_id = OLD.tenant_id;

        IF v_line_count < 2 THEN
            RAISE EXCEPTION 'Posted journal % requires at least two entries', OLD.id;
        END IF;
        IF v_total_debit <> v_total_credit THEN
            RAISE EXCEPTION 'Posted journal % is unbalanced: debits %, credits %',
                OLD.id, v_total_debit, v_total_credit;
        END IF;
        IF EXISTS (
            SELECT 1
            FROM journal_entries e
            LEFT JOIN chart_of_accounts a ON a.id = e.account_id
            WHERE e.journal_id = OLD.id
              AND (
                    e.tenant_id IS DISTINCT FROM NEW.tenant_id
                    OR a.id IS NULL
                    OR a.tenant_id IS DISTINCT FROM NEW.tenant_id
                    OR a.status <> 'active'
                    OR e.account_code IS DISTINCT FROM a.code
                    OR e.type IS DISTINCT FROM a.account_type
                    OR e.status <> 'posted'
                    OR e.debit::TEXT IN ('NaN', 'Infinity', '-Infinity')
                    OR e.credit::TEXT IN ('NaN', 'Infinity', '-Infinity')
              )
        ) THEN
            RAISE EXCEPTION 'Posted journal % has invalid tenant, account metadata, or entry status',
                OLD.id;
        END IF;
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""


_JOURNAL_TRIGGER_SQL = """
CREATE TRIGGER trg_journals_posting_guard
BEFORE INSERT OR UPDATE OR DELETE ON journals
FOR EACH ROW EXECUTE FUNCTION fn_guard_journal_write();
"""


_ENTRY_GUARD_SQL = """
CREATE OR REPLACE FUNCTION fn_guard_journal_entry_write()
RETURNS TRIGGER AS $$
DECLARE
    v_status TEXT;
BEGIN
    IF TG_OP = 'DELETE' THEN
        SELECT j.status INTO v_status
        FROM journals j
        WHERE j.id = OLD.journal_id
        FOR UPDATE;
        IF v_status = 'posted' THEN
            RAISE EXCEPTION 'Entries for posted journal % are immutable', OLD.journal_id;
        END IF;
        RETURN OLD;
    END IF;

    IF TG_OP = 'UPDATE' THEN
        SELECT j.status INTO v_status
        FROM journals j
        WHERE j.id = OLD.journal_id
        FOR UPDATE;
        IF v_status = 'posted' THEN
            RAISE EXCEPTION 'Entries for posted journal % are immutable', OLD.journal_id;
        END IF;
    END IF;

    SELECT j.status INTO v_status
    FROM journals j
    WHERE j.id = NEW.journal_id
    FOR UPDATE;
    IF v_status = 'posted' THEN
        RAISE EXCEPTION 'Entries cannot be added to posted journal %', NEW.journal_id;
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""


_ENTRY_TRIGGER_SQL = """
CREATE TRIGGER trg_journal_entries_posting_guard
BEFORE INSERT OR UPDATE OR DELETE ON journal_entries
FOR EACH ROW EXECUTE FUNCTION fn_guard_journal_entry_write();
"""


_POST_JOURNAL_FUNCTION_SQL = """
CREATE OR REPLACE FUNCTION fn_post_journal(
    p_tenant_id UUID,
    p_uid UUID,
    p_desc TEXT,
    p_entries JSONB,
    p_ref_id UUID DEFAULT NULL,
    p_ref_type VARCHAR DEFAULT NULL,
    p_store_id UUID DEFAULT NULL,
    p_accounting_date DATE DEFAULT NULL
) RETURNS UUID AS $$
DECLARE
    j_id UUID := gen_random_uuid();
    j_number VARCHAR;
    entry JSONB;
    v_account_id UUID;
    v_account_code VARCHAR;
    v_account_type VARCHAR;
    v_debit NUMERIC;
    v_credit NUMERIC;
    total_debit NUMERIC := 0;
    total_credit NUMERIC := 0;
BEGIN
    IF p_tenant_id IS NULL THEN
        RAISE EXCEPTION 'A tenant is required to post a journal';
    END IF;
    IF p_desc IS NULL OR length(btrim(p_desc)) = 0 THEN
        RAISE EXCEPTION 'A journal description is required';
    END IF;
    IF p_entries IS NULL OR jsonb_typeof(p_entries) <> 'array' THEN
        RAISE EXCEPTION 'Journal entries must be a JSON array';
    END IF;
    IF jsonb_array_length(p_entries) < 2 THEN
        RAISE EXCEPTION 'Posted journals require at least two journal entry lines';
    END IF;

    IF p_store_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM stores s
        WHERE s.id = p_store_id AND s.tenant_id = p_tenant_id
    ) THEN
        RAISE EXCEPTION 'Store % does not belong to tenant %', p_store_id, p_tenant_id;
    END IF;

    FOR entry IN SELECT value FROM jsonb_array_elements(p_entries)
    LOOP
        IF jsonb_typeof(entry) <> 'object' THEN
            RAISE EXCEPTION 'Each journal entry must be a JSON object';
        END IF;

        v_account_id := NULLIF(btrim(entry->>'account_id'), '')::UUID;
        IF v_account_id IS NULL THEN
            RAISE EXCEPTION 'Journal entry has no account_id';
        END IF;

        v_debit := COALESCE(NULLIF(entry->>'debit', '')::NUMERIC, 0);
        v_credit := COALESCE(NULLIF(entry->>'credit', '')::NUMERIC, 0);
        IF v_debit::TEXT IN ('NaN', 'Infinity', '-Infinity')
           OR v_credit::TEXT IN ('NaN', 'Infinity', '-Infinity') THEN
            RAISE EXCEPTION 'Journal entry amounts must be finite';
        END IF;
        IF v_debit < 0 OR v_credit < 0
           OR v_debit <> round(v_debit, 2)
           OR v_credit <> round(v_credit, 2)
           OR NOT (
                (v_debit > 0 AND v_credit = 0)
                OR (v_credit > 0 AND v_debit = 0)
           ) THEN
            RAISE EXCEPTION 'Each journal line must have exactly one positive debit or credit amount with at most two decimal places';
        END IF;

        SELECT a.code, a.account_type
        INTO v_account_code, v_account_type
        FROM chart_of_accounts a
        WHERE a.id = v_account_id
          AND a.tenant_id = p_tenant_id
          AND a.status = 'active'
        FOR SHARE OF a;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Account % is missing, inactive, or does not belong to tenant %',
                v_account_id, p_tenant_id;
        END IF;

        total_debit := total_debit + v_debit;
        total_credit := total_credit + v_credit;
    END LOOP;

    IF total_debit <> total_credit THEN
        RAISE EXCEPTION 'Debits (%) must equal credits (%)', total_debit, total_credit;
    END IF;

    j_number := 'JRN-' || TO_CHAR(NOW(), 'YYYYMMDD') || '-'
                || UPPER(SUBSTR(j_id::TEXT, 1, 8));

    INSERT INTO journals (
        id, tenant_id, journal_number, description, reference_id,
        reference_type, status, store_id, accounting_date, created_at
    )
    VALUES (
        j_id, p_tenant_id, j_number, p_desc, p_ref_id,
        p_ref_type, 'draft', p_store_id,
        COALESCE(p_accounting_date, CURRENT_DATE), NOW()
    );

    FOR entry IN SELECT value FROM jsonb_array_elements(p_entries)
    LOOP
        v_account_id := (entry->>'account_id')::UUID;
        v_debit := COALESCE(NULLIF(entry->>'debit', '')::NUMERIC, 0);
        v_credit := COALESCE(NULLIF(entry->>'credit', '')::NUMERIC, 0);

        SELECT a.code, a.account_type
        INTO v_account_code, v_account_type
        FROM chart_of_accounts a
        WHERE a.id = v_account_id AND a.tenant_id = p_tenant_id;

        INSERT INTO journal_entries (
            id, journal_id, tenant_id, account_id, account_code,
            debit, credit, description, type, status, posted_at, amount
        )
        VALUES (
            gen_random_uuid(), j_id, p_tenant_id, v_account_id, v_account_code,
            v_debit, v_credit, entry->>'description', v_account_type,
            'posted', NOW(), v_debit + v_credit
        );
    END LOOP;

    UPDATE journals
    SET status = 'posted', posted_by = p_uid, posted_at = NOW()
    WHERE id = j_id AND tenant_id = p_tenant_id;

    RETURN j_id;
END;
$$ LANGUAGE plpgsql;
"""


def upgrade() -> None:
    tenant_tables = (
        "chart_of_accounts",
        "journal_entries",
        "journals",
        "stores",
    )
    for table in tenant_tables:
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")

    op.execute(_PREFLIGHT_SQL)
    op.execute(
        """
        UPDATE journal_entries e
        SET account_code = a.code,
            type = a.account_type
        FROM chart_of_accounts a
        WHERE a.id = e.account_id
          AND a.tenant_id = e.tenant_id
          AND (
                e.account_code IS DISTINCT FROM a.code
                OR e.type IS DISTINCT FROM a.account_type
          )
        """
    )

    op.create_unique_constraint(
        "uq_chart_of_accounts_id_tenant",
        "chart_of_accounts",
        ["id", "tenant_id"],
    )
    op.create_unique_constraint(
        "uq_journals_id_tenant", "journals", ["id", "tenant_id"]
    )
    op.create_unique_constraint("uq_stores_id_tenant", "stores", ["id", "tenant_id"])
    op.create_foreign_key(
        "fk_journal_entries_journal_tenant",
        "journal_entries",
        "journals",
        ["journal_id", "tenant_id"],
        ["id", "tenant_id"],
    )
    op.create_foreign_key(
        "fk_journal_entries_account_tenant",
        "journal_entries",
        "chart_of_accounts",
        ["account_id", "tenant_id"],
        ["id", "tenant_id"],
    )
    op.create_foreign_key(
        "fk_journals_store_tenant",
        "journals",
        "stores",
        ["store_id", "tenant_id"],
        ["id", "tenant_id"],
    )
    op.create_check_constraint(
        "ck_journals_status_valid", "journals", "status IN ('draft', 'posted')"
    )
    op.create_check_constraint(
        "ck_journal_entries_status_valid",
        "journal_entries",
        "status IN ('draft', 'posted')",
    )
    op.create_check_constraint(
        "ck_journal_entries_finite_amounts",
        "journal_entries",
        "debit::text NOT IN ('NaN', 'Infinity', '-Infinity') "
        "AND credit::text NOT IN ('NaN', 'Infinity', '-Infinity')",
    )

    op.execute(_JOURNAL_GUARD_SQL)
    op.execute(_JOURNAL_TRIGGER_SQL)
    op.execute(_ENTRY_GUARD_SQL)
    op.execute(_ENTRY_TRIGGER_SQL)
    op.execute(_POST_JOURNAL_FUNCTION_SQL)

    for table in tenant_tables:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS trg_journal_entries_posting_guard ON journal_entries"
    )
    op.execute("DROP TRIGGER IF EXISTS trg_journals_posting_guard ON journals")
    op.execute("DROP FUNCTION IF EXISTS fn_guard_journal_entry_write()")
    op.execute("DROP FUNCTION IF EXISTS fn_guard_journal_write()")
    op.drop_constraint("ck_journal_entries_finite_amounts", "journal_entries", type_="check")
    op.drop_constraint("ck_journal_entries_status_valid", "journal_entries", type_="check")
    op.drop_constraint("ck_journals_status_valid", "journals", type_="check")
    op.drop_constraint("fk_journals_store_tenant", "journals", type_="foreignkey")
    op.drop_constraint(
        "fk_journal_entries_account_tenant", "journal_entries", type_="foreignkey"
    )
    op.drop_constraint(
        "fk_journal_entries_journal_tenant", "journal_entries", type_="foreignkey"
    )
    op.drop_constraint("uq_stores_id_tenant", "stores", type_="unique")
    op.drop_constraint("uq_journals_id_tenant", "journals", type_="unique")
    op.drop_constraint(
        "uq_chart_of_accounts_id_tenant", "chart_of_accounts", type_="unique"
    )