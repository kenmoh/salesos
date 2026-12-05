"""require immutable tenant matched payment journal links"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "e7b3c2a9f604"
down_revision: Union[str, None] = "c4a8f6d2e1b7"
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
                'AR payment %s has an invalid journal link %s', p.id, p.journal_id
            ) AS issue
            FROM ar_payments p
            LEFT JOIN journals j ON j.id = p.journal_id
            WHERE p.journal_id IS NULL
               OR j.id IS NULL
               OR j.tenant_id IS DISTINCT FROM p.tenant_id
               OR j.reference_type IS DISTINCT FROM 'ar_payment'
               OR j.reference_id IS DISTINCT FROM p.id
               OR j.status IS DISTINCT FROM 'posted'
               OR j.store_id IS DISTINCT FROM p.store_id
               OR NOT EXISTS (
                    SELECT 1 FROM journal_entries e
                    WHERE e.journal_id = j.id
                      AND e.tenant_id = p.tenant_id
                      AND e.account_code = '1000'
                      AND e.debit = p.amount
               )
               OR NOT EXISTS (
                    SELECT 1 FROM journal_entries e
                    WHERE e.journal_id = j.id
                      AND e.tenant_id = p.tenant_id
                      AND e.account_code = '1100'
                      AND e.credit = p.amount
               )

            UNION ALL

            SELECT format(
                'AP payment %s has an invalid journal link %s', p.id, p.journal_id
            )
            FROM ap_payments p
            LEFT JOIN journals j ON j.id = p.journal_id
            WHERE p.journal_id IS NULL
               OR j.id IS NULL
               OR j.tenant_id IS DISTINCT FROM p.tenant_id
               OR j.reference_type IS DISTINCT FROM 'ap_payment'
               OR j.reference_id IS DISTINCT FROM p.id
               OR j.status IS DISTINCT FROM 'posted'
               OR j.store_id IS DISTINCT FROM p.store_id
               OR NOT EXISTS (
                    SELECT 1 FROM journal_entries e
                    WHERE e.journal_id = j.id
                      AND e.tenant_id = p.tenant_id
                      AND e.account_code = '2000'
                      AND e.debit = p.amount
               )
               OR NOT EXISTS (
                    SELECT 1 FROM journal_entries e
                    WHERE e.journal_id = j.id
                      AND e.tenant_id = p.tenant_id
                      AND e.account_code = '1000'
                      AND e.credit = p.amount
               )

            UNION ALL

            SELECT format(
                'AR payment %s has %s journal headers referring to it',
                p.id, COUNT(j.id)
            )
            FROM ar_payments p
            LEFT JOIN journals j
              ON j.tenant_id = p.tenant_id
             AND j.reference_type = 'ar_payment'
             AND j.reference_id = p.id
            GROUP BY p.id
            HAVING COUNT(j.id) <> 1

            UNION ALL

            SELECT format(
                'AP payment %s has %s journal headers referring to it',
                p.id, COUNT(j.id)
            )
            FROM ap_payments p
            LEFT JOIN journals j
              ON j.tenant_id = p.tenant_id
             AND j.reference_type = 'ap_payment'
             AND j.reference_id = p.id
            GROUP BY p.id
            HAVING COUNT(j.id) <> 1

            UNION ALL

            SELECT format('AR payment %s has partial or invalid idempotency data', p.id)
            FROM ar_payments p
            WHERE (p.idempotency_key IS NULL) <> (p.request_fingerprint IS NULL)
               OR (p.idempotency_key IS NOT NULL AND (
                    length(btrim(p.idempotency_key)) = 0
                    OR length(p.idempotency_key) > 255
                    OR p.request_fingerprint !~ '^[0-9a-f]{64}$'
               ))

            UNION ALL

            SELECT format('AP payment %s has partial or invalid idempotency data', p.id)
            FROM ap_payments p
            WHERE (p.idempotency_key IS NULL) <> (p.request_fingerprint IS NULL)
               OR (p.idempotency_key IS NOT NULL AND (
                    length(btrim(p.idempotency_key)) = 0
                    OR length(p.idempotency_key) > 255
                    OR p.request_fingerprint !~ '^[0-9a-f]{64}$'
               ))

            UNION ALL

            SELECT format('AR payment %s has a cross-tenant or missing receivable', p.id)
            FROM ar_payments p
            LEFT JOIN accounts_receivable ar
              ON ar.id = p.ar_id AND ar.tenant_id = p.tenant_id
            WHERE ar.id IS NULL

            UNION ALL

            SELECT format('AP payment %s has a cross-tenant or missing payable', p.id)
            FROM ap_payments p
            LEFT JOIN accounts_payable ap
              ON ap.id = p.ap_id AND ap.tenant_id = p.tenant_id
            WHERE ap.id IS NULL
        ) findings
        ORDER BY issue
        LIMIT 50
    ) first_findings;

    IF v_issues IS NOT NULL THEN
        RAISE EXCEPTION USING
            MESSAGE = 'Payment journal link migration stopped before changing payment data',
            DETAIL = v_issues,
            HINT = 'Reconcile the listed payment, journal, or parent identifiers, then retry.';
    END IF;
END
$preflight$;
"""


_PAYMENT_GUARD_SQL = """
CREATE OR REPLACE FUNCTION fn_guard_payment_journal_link()
RETURNS TRIGGER AS $$
DECLARE
    v_reference_type TEXT;
    v_journal journals%ROWTYPE;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Payments with journal links are immutable';
    END IF;

    IF TG_OP = 'UPDATE' AND OLD.journal_id IS NOT NULL AND NEW IS DISTINCT FROM OLD THEN
        RAISE EXCEPTION 'Payments with journal links are immutable';
    END IF;

    v_reference_type := CASE TG_TABLE_NAME
        WHEN 'ar_payments' THEN 'ar_payment'
        WHEN 'ap_payments' THEN 'ap_payment'
        ELSE NULL
    END;
    IF v_reference_type IS NULL THEN
        RAISE EXCEPTION 'Unsupported payment table %', TG_TABLE_NAME;
    END IF;

    SELECT * INTO v_journal
    FROM journals j
    WHERE j.id = NEW.journal_id AND j.tenant_id = NEW.tenant_id;

    IF NOT FOUND
       OR v_journal.status <> 'posted'
       OR v_journal.reference_type IS DISTINCT FROM v_reference_type
       OR v_journal.reference_id IS DISTINCT FROM NEW.id
       OR v_journal.store_id IS DISTINCT FROM NEW.store_id
       OR NOT EXISTS (
            SELECT 1 FROM journal_entries e
            WHERE e.journal_id = v_journal.id
              AND e.tenant_id = NEW.tenant_id
              AND e.account_code = CASE v_reference_type
                    WHEN 'ar_payment' THEN '1000' ELSE '2000' END
              AND e.debit = NEW.amount
       )
       OR NOT EXISTS (
            SELECT 1 FROM journal_entries e
            WHERE e.journal_id = v_journal.id
              AND e.tenant_id = NEW.tenant_id
              AND e.account_code = CASE v_reference_type
                    WHEN 'ar_payment' THEN '1100' ELSE '1000' END
              AND e.credit = NEW.amount
       ) THEN
        RAISE EXCEPTION 'Payment % has no matching posted % journal',
            NEW.id, v_reference_type;
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""


_AR_PAYMENT_FUNCTION_SQL = """
CREATE OR REPLACE FUNCTION fn_record_ar_payment(
    p_tenant_id UUID,
    p_ar_id UUID,
    p_amount NUMERIC,
    p_payment_date TEXT,
    p_notes TEXT,
    p_recorded_by UUID,
    p_idempotency_key TEXT,
    p_request_fingerprint TEXT,
    p_store_id UUID
) RETURNS TABLE (
    out_id UUID,
    out_tenant_id UUID,
    customer_id UUID,
    customer_name VARCHAR,
    invoice_number VARCHAR,
    amount NUMERIC,
    amount_paid NUMERIC,
    balance NUMERIC,
    due_date TIMESTAMPTZ,
    status VARCHAR,
    out_store_id UUID,
    out_payment_id UUID,
    out_journal_id UUID,
    out_replayed BOOLEAN,
    out_error TEXT
) AS $$
DECLARE
    v_row accounts_receivable%ROWTYPE;
    v_existing ar_payments%ROWTYPE;
    v_payment_id UUID := gen_random_uuid();
    v_journal_id UUID;
    v_cash_account_id UUID;
    v_ar_account_id UUID;
    v_date DATE;
    v_new_paid NUMERIC;
    v_new_balance NUMERIC;
    v_new_status VARCHAR;
    v_error TEXT;
BEGIN
    SELECT * INTO v_row
    FROM accounts_receivable
    WHERE id = p_ar_id AND tenant_id = p_tenant_id
    FOR UPDATE;

    IF NOT FOUND THEN
        RETURN QUERY SELECT
            p_ar_id, p_tenant_id, NULL::UUID, NULL::VARCHAR, NULL::VARCHAR,
            NULL::NUMERIC, NULL::NUMERIC, NULL::NUMERIC, NULL::TIMESTAMPTZ,
            NULL::VARCHAR, NULL::UUID, NULL::UUID, NULL::UUID, false,
            'Receivable not found'::TEXT;
        RETURN;
    END IF;

    IF p_idempotency_key IS NULL
       OR length(btrim(p_idempotency_key)) = 0
       OR length(p_idempotency_key) > 255
       OR p_request_fingerprint IS NULL
       OR p_request_fingerprint !~ '^[0-9a-f]{64}$' THEN
        v_error := 'Idempotency-Key or request fingerprint is invalid';
    END IF;

    IF v_error IS NOT NULL THEN
        RETURN QUERY SELECT
            v_row.id, v_row.tenant_id, v_row.customer_id, v_row.customer_name,
            v_row.invoice_number, v_row.amount, v_row.amount_paid, v_row.balance,
            v_row.due_date, v_row.status, v_row.store_id, NULL::UUID,
            NULL::UUID, false, v_error;
        RETURN;
    END IF;

    PERFORM pg_advisory_xact_lock(
        hashtext(p_tenant_id::TEXT || '|' || p_idempotency_key || '|' || COALESCE(p_store_id::TEXT, ''))
    );

    SELECT * INTO v_existing
    FROM ar_payments p
    WHERE p.tenant_id = p_tenant_id
      AND p.idempotency_key = p_idempotency_key
      AND p.store_id IS NOT DISTINCT FROM p_store_id
    LIMIT 1;

    IF FOUND THEN
        IF v_existing.ar_id <> p_ar_id
           OR v_existing.request_fingerprint IS DISTINCT FROM p_request_fingerprint THEN
            v_error := 'Idempotency-Key has already been used with a different request';
            RETURN QUERY SELECT
                v_row.id, v_row.tenant_id, v_row.customer_id, v_row.customer_name,
                v_row.invoice_number, v_row.amount, v_row.amount_paid, v_row.balance,
                v_row.due_date, v_row.status, v_existing.store_id,
                v_existing.id, v_existing.journal_id, false, v_error;
            RETURN;
        END IF;

        RETURN QUERY SELECT
            v_row.id, v_row.tenant_id, v_row.customer_id, v_row.customer_name,
            v_row.invoice_number, v_row.amount, v_row.amount_paid, v_row.balance,
            v_row.due_date, v_row.status, v_existing.store_id,
            v_existing.id, v_existing.journal_id, true, NULL::TEXT;
        RETURN;
    END IF;

    IF p_store_id IS DISTINCT FROM v_row.store_id THEN
        RETURN QUERY SELECT
            v_row.id, v_row.tenant_id, v_row.customer_id, v_row.customer_name,
            v_row.invoice_number, v_row.amount, v_row.amount_paid, v_row.balance,
            v_row.due_date, v_row.status, v_row.store_id, NULL::UUID,
            NULL::UUID, false, 'Receivable store changed while recording payment'::TEXT;
        RETURN;
    END IF;

    IF p_amount IS NULL OR p_amount <= 0 THEN
        v_error := 'Payment amount must be greater than 0';
    ELSIF p_amount > v_row.balance THEN
        v_error := 'Payment amount exceeds the remaining balance of ' || v_row.balance::TEXT;
    END IF;

    IF v_error IS NOT NULL THEN
        RETURN QUERY SELECT
            v_row.id, v_row.tenant_id, v_row.customer_id, v_row.customer_name,
            v_row.invoice_number, v_row.amount, v_row.amount_paid, v_row.balance,
            v_row.due_date, v_row.status, v_row.store_id, NULL::UUID,
            NULL::UUID, false, v_error;
        RETURN;
    END IF;

    v_date := p_payment_date::DATE;
    SELECT id INTO v_cash_account_id
    FROM chart_of_accounts
    WHERE tenant_id = p_tenant_id AND code = '1000' AND status = 'active'
    LIMIT 1;
    SELECT id INTO v_ar_account_id
    FROM chart_of_accounts
    WHERE tenant_id = p_tenant_id AND code = '1100' AND status = 'active'
    LIMIT 1;
    IF v_cash_account_id IS NULL OR v_ar_account_id IS NULL THEN
        RAISE EXCEPTION 'Cash or accounts receivable control account is missing for tenant %',
            p_tenant_id;
    END IF;

    v_journal_id := fn_post_journal(
        p_tenant_id := p_tenant_id,
        p_uid := p_recorded_by,
        p_desc := 'AR payment: ' || v_row.invoice_number,
        p_entries := jsonb_build_array(
            jsonb_build_object(
                'account_id', v_cash_account_id::TEXT,
                'debit', p_amount,
                'credit', 0,
                'description', 'AR payment: ' || v_row.invoice_number
            ),
            jsonb_build_object(
                'account_id', v_ar_account_id::TEXT,
                'debit', 0,
                'credit', p_amount,
                'description', 'AR payment: ' || v_row.invoice_number
            )
        ),
        p_ref_id := v_payment_id,
        p_ref_type := 'ar_payment',
        p_store_id := v_row.store_id,
        p_accounting_date := v_date
    );

    v_new_paid := v_row.amount_paid + p_amount;
    v_new_balance := v_row.balance - p_amount;
    v_new_status := CASE WHEN v_new_balance <= 0 THEN 'paid' ELSE 'partial' END;

    INSERT INTO ar_payments (
        id, tenant_id, ar_id, amount, payment_date, notes, recorded_by,
        idempotency_key, request_fingerprint, store_id, journal_id
    ) VALUES (
        v_payment_id, p_tenant_id, p_ar_id, p_amount,
        v_date::TIMESTAMP AT TIME ZONE 'UTC', p_notes, p_recorded_by,
        p_idempotency_key, p_request_fingerprint, v_row.store_id, v_journal_id
    );

    UPDATE accounts_receivable
    SET amount_paid = v_new_paid,
        balance = v_new_balance,
        status = v_new_status
    WHERE id = p_ar_id AND tenant_id = p_tenant_id;

    RETURN QUERY SELECT
        v_row.id, v_row.tenant_id, v_row.customer_id, v_row.customer_name,
        v_row.invoice_number, v_row.amount, v_new_paid, v_new_balance,
        v_row.due_date, v_new_status, v_row.store_id, v_payment_id,
        v_journal_id, false, NULL::TEXT;
END;
$$ LANGUAGE plpgsql;
"""


_AP_PAYMENT_FUNCTION_SQL = """
CREATE OR REPLACE FUNCTION fn_record_ap_payment(
    p_tenant_id UUID,
    p_ap_id UUID,
    p_amount NUMERIC,
    p_payment_date TEXT,
    p_notes TEXT,
    p_recorded_by UUID,
    p_idempotency_key TEXT,
    p_request_fingerprint TEXT,
    p_store_id UUID
) RETURNS TABLE (
    out_id UUID,
    out_tenant_id UUID,
    bill_number VARCHAR,
    vendor_name VARCHAR,
    description TEXT,
    amount NUMERIC,
    amount_paid NUMERIC,
    balance NUMERIC,
    due_date TIMESTAMPTZ,
    status VARCHAR,
    out_store_id UUID,
    out_payment_id UUID,
    out_journal_id UUID,
    out_replayed BOOLEAN,
    out_error TEXT
) AS $$
DECLARE
    v_row accounts_payable%ROWTYPE;
    v_existing ap_payments%ROWTYPE;
    v_payment_id UUID := gen_random_uuid();
    v_journal_id UUID;
    v_cash_account_id UUID;
    v_ap_account_id UUID;
    v_date DATE;
    v_new_paid NUMERIC;
    v_new_balance NUMERIC;
    v_new_status VARCHAR;
    v_error TEXT;
BEGIN
    SELECT * INTO v_row
    FROM accounts_payable
    WHERE id = p_ap_id AND tenant_id = p_tenant_id
    FOR UPDATE;

    IF NOT FOUND THEN
        RETURN QUERY SELECT
            p_ap_id, p_tenant_id, NULL::VARCHAR, NULL::VARCHAR, NULL::TEXT,
            NULL::NUMERIC, NULL::NUMERIC, NULL::NUMERIC, NULL::TIMESTAMPTZ,
            NULL::VARCHAR, NULL::UUID, NULL::UUID, NULL::UUID, false,
            'Payable not found'::TEXT;
        RETURN;
    END IF;

    IF p_idempotency_key IS NULL
       OR length(btrim(p_idempotency_key)) = 0
       OR length(p_idempotency_key) > 255
       OR p_request_fingerprint IS NULL
       OR p_request_fingerprint !~ '^[0-9a-f]{64}$' THEN
        v_error := 'Idempotency-Key or request fingerprint is invalid';
    END IF;

    IF v_error IS NOT NULL THEN
        RETURN QUERY SELECT
            v_row.id, v_row.tenant_id, v_row.bill_number, v_row.vendor_name,
            v_row.description, v_row.amount, v_row.amount_paid, v_row.balance,
            v_row.due_date, v_row.status, v_row.store_id, NULL::UUID,
            NULL::UUID, false, v_error;
        RETURN;
    END IF;

    PERFORM pg_advisory_xact_lock(
        hashtext(p_tenant_id::TEXT || '|' || p_idempotency_key || '|' || COALESCE(p_store_id::TEXT, ''))
    );

    SELECT * INTO v_existing
    FROM ap_payments p
    WHERE p.tenant_id = p_tenant_id
      AND p.idempotency_key = p_idempotency_key
      AND p.store_id IS NOT DISTINCT FROM p_store_id
    LIMIT 1;

    IF FOUND THEN
        IF v_existing.ap_id <> p_ap_id
           OR v_existing.request_fingerprint IS DISTINCT FROM p_request_fingerprint THEN
            v_error := 'Idempotency-Key has already been used with a different request';
            RETURN QUERY SELECT
                v_row.id, v_row.tenant_id, v_row.bill_number, v_row.vendor_name,
                v_row.description, v_row.amount, v_row.amount_paid, v_row.balance,
                v_row.due_date, v_row.status, v_existing.store_id,
                v_existing.id, v_existing.journal_id, false, v_error;
            RETURN;
        END IF;

        RETURN QUERY SELECT
            v_row.id, v_row.tenant_id, v_row.bill_number, v_row.vendor_name,
            v_row.description, v_row.amount, v_row.amount_paid, v_row.balance,
            v_row.due_date, v_row.status, v_existing.store_id,
            v_existing.id, v_existing.journal_id, true, NULL::TEXT;
        RETURN;
    END IF;

    IF p_store_id IS DISTINCT FROM v_row.store_id THEN
        RETURN QUERY SELECT
            v_row.id, v_row.tenant_id, v_row.bill_number, v_row.vendor_name,
            v_row.description, v_row.amount, v_row.amount_paid, v_row.balance,
            v_row.due_date, v_row.status, v_row.store_id, NULL::UUID,
            NULL::UUID, false, 'Payable store changed while recording payment'::TEXT;
        RETURN;
    END IF;

    IF p_amount IS NULL OR p_amount <= 0 THEN
        v_error := 'Payment amount must be greater than 0';
    ELSIF p_amount > v_row.balance THEN
        v_error := 'Payment amount exceeds the remaining balance of ' || v_row.balance::TEXT;
    END IF;

    IF v_error IS NOT NULL THEN
        RETURN QUERY SELECT
            v_row.id, v_row.tenant_id, v_row.bill_number, v_row.vendor_name,
            v_row.description, v_row.amount, v_row.amount_paid, v_row.balance,
            v_row.due_date, v_row.status, v_row.store_id, NULL::UUID,
            NULL::UUID, false, v_error;
        RETURN;
    END IF;

    v_date := p_payment_date::DATE;
    SELECT id INTO v_cash_account_id
    FROM chart_of_accounts
    WHERE tenant_id = p_tenant_id AND code = '1000' AND status = 'active'
    LIMIT 1;
    SELECT id INTO v_ap_account_id
    FROM chart_of_accounts
    WHERE tenant_id = p_tenant_id AND code = '2000' AND status = 'active'
    LIMIT 1;
    IF v_cash_account_id IS NULL OR v_ap_account_id IS NULL THEN
        RAISE EXCEPTION 'Cash or accounts payable control account is missing for tenant %',
            p_tenant_id;
    END IF;

    v_journal_id := fn_post_journal(
        p_tenant_id := p_tenant_id,
        p_uid := p_recorded_by,
        p_desc := 'AP payment: ' || v_row.bill_number,
        p_entries := jsonb_build_array(
            jsonb_build_object(
                'account_id', v_ap_account_id::TEXT,
                'debit', p_amount,
                'credit', 0,
                'description', 'AP payment: ' || v_row.bill_number
            ),
            jsonb_build_object(
                'account_id', v_cash_account_id::TEXT,
                'debit', 0,
                'credit', p_amount,
                'description', 'AP payment: ' || v_row.bill_number
            )
        ),
        p_ref_id := v_payment_id,
        p_ref_type := 'ap_payment',
        p_store_id := v_row.store_id,
        p_accounting_date := v_date
    );

    v_new_paid := v_row.amount_paid + p_amount;
    v_new_balance := v_row.balance - p_amount;
    v_new_status := CASE WHEN v_new_balance <= 0 THEN 'paid' ELSE 'partial' END;

    INSERT INTO ap_payments (
        id, tenant_id, ap_id, amount, payment_date, notes, recorded_by,
        idempotency_key, request_fingerprint, store_id, journal_id
    ) VALUES (
        v_payment_id, p_tenant_id, p_ap_id, p_amount,
        v_date::TIMESTAMP AT TIME ZONE 'UTC', p_notes, p_recorded_by,
        p_idempotency_key, p_request_fingerprint, v_row.store_id, v_journal_id
    );

    UPDATE accounts_payable
    SET amount_paid = v_new_paid,
        balance = v_new_balance,
        status = v_new_status
    WHERE id = p_ap_id AND tenant_id = p_tenant_id;

    RETURN QUERY SELECT
        v_row.id, v_row.tenant_id, v_row.bill_number, v_row.vendor_name,
        v_row.description, v_row.amount, v_new_paid, v_new_balance,
        v_row.due_date, v_new_status, v_row.store_id, v_payment_id,
        v_journal_id, false, NULL::TEXT;
END;
$$ LANGUAGE plpgsql;
"""


def upgrade() -> None:
    tenant_tables = (
        "accounts_payable",
        "accounts_receivable",
        "ap_payments",
        "ar_payments",
        "journals",
        "stores",
    )
    for table in tenant_tables:
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")

    op.execute(_PREFLIGHT_SQL)
    for table in ("ar_payments", "ap_payments"):
        op.execute(
            f"""
            UPDATE {table}
            SET idempotency_key = 'legacy:' || id::TEXT,
                request_fingerprint = repeat(md5('legacy-payment:' || id::TEXT), 2)
            WHERE idempotency_key IS NULL AND request_fingerprint IS NULL
            """
        )
        op.alter_column(table, "idempotency_key", existing_type=sa.String(255), nullable=False)
        op.alter_column(table, "request_fingerprint", existing_type=sa.String(64), nullable=False)
        op.alter_column(table, "journal_id", existing_type=sa.UUID(), nullable=False)
        op.create_check_constraint(
            f"ck_{table}_idempotency_key_valid",
            table,
            "length(btrim(idempotency_key)) > 0 AND length(idempotency_key) <= 255",
        )
        op.create_check_constraint(
            f"ck_{table}_request_fingerprint_valid",
            table,
            "request_fingerprint ~ '^[0-9a-f]{64}$'",
        )

    for table, constraint in (
        ("accounts_receivable", "uq_accounts_receivable_id_tenant"),
        ("accounts_payable", "uq_accounts_payable_id_tenant"),
        ("ar_payments", "uq_ar_payments_id_tenant"),
        ("ap_payments", "uq_ap_payments_id_tenant"),
    ):
        op.create_unique_constraint(constraint, table, ["id", "tenant_id"])

    for payment_table, parent_table, parent_id, prefix in (
        ("ar_payments", "accounts_receivable", "ar_id", "ar"),
        ("ap_payments", "accounts_payable", "ap_id", "ap"),
    ):
        op.create_foreign_key(
            f"fk_{payment_table}_{prefix}_tenant",
            payment_table,
            parent_table,
            [parent_id, "tenant_id"],
            ["id", "tenant_id"],
        )
        op.create_foreign_key(
            f"fk_{payment_table}_journal_tenant",
            payment_table,
            "journals",
            ["journal_id", "tenant_id"],
            ["id", "tenant_id"],
        )
        op.create_foreign_key(
            f"fk_{payment_table}_store_tenant",
            payment_table,
            "stores",
            ["store_id", "tenant_id"],
            ["id", "tenant_id"],
        )

    op.execute(_PAYMENT_GUARD_SQL)
    op.execute(
        """
        CREATE TRIGGER trg_ar_payment_journal_link
        BEFORE INSERT OR UPDATE OR DELETE ON ar_payments
        FOR EACH ROW EXECUTE FUNCTION fn_guard_payment_journal_link()
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_ap_payment_journal_link
        BEFORE INSERT OR UPDATE OR DELETE ON ap_payments
        FOR EACH ROW EXECUTE FUNCTION fn_guard_payment_journal_link()
        """
    )
    op.execute(_AR_PAYMENT_FUNCTION_SQL)
    op.execute(_AP_PAYMENT_FUNCTION_SQL)

    for table in tenant_tables:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_ap_payment_journal_link ON ap_payments")
    op.execute("DROP TRIGGER IF EXISTS trg_ar_payment_journal_link ON ar_payments")
    op.execute("DROP FUNCTION IF EXISTS fn_guard_payment_journal_link()")
    for payment_table in ("ar_payments", "ap_payments"):
        prefix = "ar" if payment_table == "ar_payments" else "ap"
        op.drop_constraint(f"fk_{payment_table}_store_tenant", payment_table, type_="foreignkey")
        op.drop_constraint(f"fk_{payment_table}_journal_tenant", payment_table, type_="foreignkey")
        op.drop_constraint(f"fk_{payment_table}_{prefix}_tenant", payment_table, type_="foreignkey")
        op.drop_constraint(
            f"ck_{payment_table}_request_fingerprint_valid", payment_table, type_="check"
        )
        op.drop_constraint(
            f"ck_{payment_table}_idempotency_key_valid", payment_table, type_="check"
        )
        op.alter_column(payment_table, "journal_id", existing_type=sa.UUID(), nullable=True)
        op.alter_column(
            payment_table, "request_fingerprint", existing_type=sa.String(64), nullable=True
        )
        op.alter_column(
            payment_table, "idempotency_key", existing_type=sa.String(255), nullable=True
        )
        op.drop_constraint(
            f"uq_{payment_table}_id_tenant", payment_table, type_="unique"
        )
    op.drop_constraint("uq_accounts_payable_id_tenant", "accounts_payable", type_="unique")
    op.drop_constraint("uq_accounts_receivable_id_tenant", "accounts_receivable", type_="unique")