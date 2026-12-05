"""use source transaction dates for automatic accounting journals"""

from typing import Sequence, Union

from alembic import op


revision: str = "c4a8f6d2e1b7"
down_revision: Union[str, None] = "b3c9e7a1d5f2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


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
    v_accounting_date DATE := p_accounting_date;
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

    IF v_accounting_date IS NULL AND p_ref_type = 'receivable' THEN
        SELECT (ar.created_at AT TIME ZONE 'UTC')::DATE
        INTO v_accounting_date
        FROM accounts_receivable ar
        WHERE ar.id = p_ref_id AND ar.tenant_id = p_tenant_id;
    ELSIF v_accounting_date IS NULL AND p_ref_type = 'payable' THEN
        SELECT (ap.created_at AT TIME ZONE 'UTC')::DATE
        INTO v_accounting_date
        FROM accounts_payable ap
        WHERE ap.id = p_ref_id AND ap.tenant_id = p_tenant_id;
    ELSIF v_accounting_date IS NULL AND p_ref_type = 'sale' THEN
        SELECT (s.created_at AT TIME ZONE 'UTC')::DATE
        INTO v_accounting_date
        FROM sales s
        WHERE s.id = p_ref_id AND s.tenant_id = p_tenant_id;
    ELSIF v_accounting_date IS NULL AND p_ref_type = 'invoice_sent' THEN
        SELECT (d.updated_at AT TIME ZONE 'UTC')::DATE
        INTO v_accounting_date
        FROM documents d
        WHERE d.id = p_ref_id AND d.tenant_id = p_tenant_id;
    ELSIF v_accounting_date IS NULL AND p_ref_type = 'invoice_paid' THEN
        SELECT (d.updated_at AT TIME ZONE 'UTC')::DATE
        INTO v_accounting_date
        FROM documents d
        WHERE d.id = p_ref_id AND d.tenant_id = p_tenant_id;
    END IF;
    v_accounting_date := COALESCE(
        v_accounting_date,
        (NOW() AT TIME ZONE 'UTC')::DATE
    );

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
        p_ref_type, 'draft', p_store_id, v_accounting_date, NOW()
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


_CREATE_EXPENSE_FUNCTION_SQL = """
CREATE OR REPLACE FUNCTION fn_create_expense(
    p_tenant_id UUID,
    p_category VARCHAR,
    p_description TEXT,
    p_amount NUMERIC,
    p_expense_date TEXT,
    p_created_by UUID,
    p_vendor VARCHAR DEFAULT NULL,
    p_receipt_url TEXT DEFAULT NULL
) RETURNS TABLE (
    out_id UUID,
    out_tenant_id UUID,
    expense_number VARCHAR,
    category VARCHAR,
    description TEXT,
    amount NUMERIC,
    expense_date TIMESTAMPTZ,
    vendor VARCHAR,
    receipt_url TEXT,
    account_id UUID,
    journal_id UUID,
    created_by UUID
) AS $$
DECLARE
    v_id UUID := gen_random_uuid();
    exp_number VARCHAR := 'EXP-' || TO_CHAR(NOW(), 'YYYYMMDD') || '-'
        || UPPER(SUBSTR(v_id::TEXT, 1, 8));
    exp_account_code VARCHAR;
    exp_account_id UUID;
    cash_account_id UUID;
    new_journal_id UUID;
BEGIN
    exp_account_code := CASE p_category
        WHEN 'rent' THEN '5100'
        WHEN 'utilities' THEN '5200'
        WHEN 'salaries' THEN '5300'
        WHEN 'supplies' THEN '5400'
        WHEN 'transport' THEN '5500'
        WHEN 'marketing' THEN '5600'
        WHEN 'bank_charges' THEN '5700'
        WHEN 'phone_internet' THEN '5800'
        ELSE '5900'
    END;

    SELECT id INTO exp_account_id
    FROM chart_of_accounts
    WHERE tenant_id = p_tenant_id AND code = exp_account_code
    LIMIT 1;
    IF exp_account_id IS NULL THEN
        RAISE EXCEPTION 'Expense account % not found for tenant %',
            exp_account_code, p_tenant_id;
    END IF;

    SELECT id INTO cash_account_id
    FROM chart_of_accounts
    WHERE tenant_id = p_tenant_id AND code = '1000'
    LIMIT 1;
    IF cash_account_id IS NULL THEN
        RAISE EXCEPTION 'Cash account 1000 not found for tenant %', p_tenant_id;
    END IF;

    new_journal_id := fn_post_journal(
        p_tenant_id := p_tenant_id,
        p_uid := p_created_by,
        p_desc := 'Expense: ' || p_category || ' - ' || p_description,
        p_entries := jsonb_build_array(
            jsonb_build_object(
                'account_id', exp_account_id::TEXT,
                'account_code', exp_account_code,
                'debit', p_amount,
                'credit', 0,
                'description', p_description,
                'type', 'expense'
            ),
            jsonb_build_object(
                'account_id', cash_account_id::TEXT,
                'account_code', '1000',
                'debit', 0,
                'credit', p_amount,
                'description', p_description,
                'type', 'asset'
            )
        ),
        p_ref_id := v_id,
        p_ref_type := 'expense',
        p_accounting_date := p_expense_date::DATE
    );

    INSERT INTO expenses (
        id, tenant_id, expense_number, category, description, amount,
        vendor, receipt_url, expense_date, account_id, journal_id,
        created_by, created_at
    )
    VALUES (
        v_id, p_tenant_id, exp_number, p_category, p_description,
        p_amount, p_vendor, p_receipt_url, p_expense_date::DATE,
        exp_account_id, new_journal_id, p_created_by, NOW()
    );

    RETURN QUERY
    SELECT ex.id, ex.tenant_id, ex.expense_number, ex.category,
           ex.description, ex.amount, ex.expense_date, ex.vendor,
           ex.receipt_url, ex.account_id, ex.journal_id, ex.created_by
    FROM expenses ex
    WHERE ex.id = v_id;
END;
$$ LANGUAGE plpgsql;
"""


def upgrade() -> None:
    op.execute(_POST_JOURNAL_FUNCTION_SQL)
    op.execute(_CREATE_EXPENSE_FUNCTION_SQL)


def downgrade() -> None:
    pass