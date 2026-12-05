---
sessionId: session-261203-180001-17h6
---

# Requirements

### Overview & Goals
Complete the five accounting improvements from the review, following the existing in-progress spec in `docs/specs/0001-accounting-integrity/`. Keep the current FastAPI, SQLAlchemy, PostgreSQL, Alembic, and report APIs while making posted journals, subledgers, and financial reports agree.

### Scope
- **In scope:** one validated journal-writing path; tenant-matched ledger controls; accurate accounting dates and historical AR/AP cutoffs; complete, classified cash-flow reporting; safe payment links/idempotency constraints; database-backed regression coverage.
- **Out of scope:** replacing the accounting module, statutory or external financial reporting, and unrelated application changes.

### Acceptance Criteria
- Every API, bridge, and worker journal writer uses the shared PostgreSQL posting boundary; invalid, cross-tenant, or unbalanced journals cannot post.
- Manual journals accept an optional accounting date; automatic journals use their source transaction date. Balance-sheet AR/AP values exclude source records opened after `as_at` and subtract only payments through that date.
- Cash flow includes all configured cash equivalents, separates operating/investing/financing/excluded activity, ignores internal cash-equivalent transfers for category totals, and reports unclassified counterpart accounts clearly. Existing flat response fields remain available.
- Cash-flow classification is configurable through authorized account APIs, visible in responses, and audited; payment rows have safe, unique links to their journals after historical preflight.
- Historical migration work stops with useful identifiers when matches are ambiguous; PostgreSQL-backed tests cover writer paths, reports, and payment retries.

# Technical Design

### Current Implementation
- `app/accounting/routes.py` sends the manual journal path through `app/accounting/rpc.py`, which calls PostgreSQL `fn_post_journal` from `alembic/versions/53be011fb0e9_accounting_transaction_dates_and_posting.py`.
- `app/common/bridge.py` still creates and posts journal rows through repository ORM helpers; `app/worker/handlers/accounting.py` and `app/worker/handlers/documents.py` also contain direct journal inserts. These paths bypass the RPC function's validation.
- `ChartOfAccount` already has cash-flow metadata in `app/accounting/models.py`, but `app/accounting/seed.py`, account schemas/routes, and the repository update path do not consistently initialize, expose, or preserve it. `CashFlowResponse` in `app/accounting/schemas.py` only returns flat inflow/outflow/net fields.
- `app/accounting/repository.py` calculates reports and AR/AP reconciliations; existing `tests/test_accounting_invariants.py` provides rolled-back PostgreSQL tests, while `tests/test_api_routes.py` includes route-level tests.

### Key Decisions
- **Posting boundary:** use the selected database-function approach. Route all production writers through `rpc.post_journal` and `fn_post_journal`; keep the database function authoritative for tenant/account validation, balanced lines, authoritative account metadata, and atomic journal insertion.
- **Migration safety:** preflight the Alembic graph and historical matches, then expand/backfill/validate before enforcing non-null and relational constraints. Do not guess missing dates or resolve ambiguous journal/payment history automatically.
- **Compatibility:** retain existing cash-flow response fields and add category totals; default omitted manual journal dates to the current UTC date. Preserve the accounting module's internal-management-reporting scope.

### Proposed Architecture
```mermaid
graph LR
  API[Accounting API] --> RPC[Accounting RPC]
  BR[Bridge workflows] --> RPC
  WK[Worker handlers] --> RPC
  RPC --> PG[fn_post_journal]
  PG --> DB[Journal and entry tables]
  DB --> REP[Accounting reports]
```

### File Structure
- Update `app/accounting/rpc.py`, `app/accounting/routes.py`, `app/accounting/repository.py`, `app/accounting/models.py`, `app/accounting/schemas.py`, and `app/accounting/seed.py`.
- Replace direct journal writes in `app/common/bridge.py`, `app/worker/handlers/accounting.py`, and `app/worker/handlers/documents.py` with the shared RPC path, preserving each caller's transaction and tenant context.
- Add the required Alembic migration after verifying the current migration graph and existing-data preflight; extend `tests/test_accounting_invariants.py` and `tests/test_api_routes.py`.

### Risks
- Existing journal/payment history may not provide a unique source or accounting date; the migration must stop for reconciliation rather than silently backfill.
- The accounting integrity spec records a pre-existing Alembic graph concern; verify the graph before adding or applying migrations and resolve only the prerequisite blocker if it remains.
- New cash-relevant accounts need an explicit classification, and changing net report semantics may affect existing consumers; preserve the flat fields and document their retained meaning.

# Testing

### Validation Approach
Extend the existing real-PostgreSQL, rolled-back test style in `tests/test_accounting_invariants.py`; retain `tests/test_api_routes.py` for request validation and response compatibility. Run database integration cases with `DATABASE_URL` configured so tests are not silently skipped.

### Key Scenarios
- Valid journals from API, bridge, and worker writers post through the shared function with account code/type derived from the tenant's chart; invalid account ownership, negative/two-sided lines, too few lines, and unbalanced totals roll back.
- Backdated manual and automatic journals use `accounting_date`; historical AR/AP excludes future source journals and subtracts only payments on or before `as_at`.
- Cash and bank accounts are seeded as cash equivalents; reports classify multiple counterpart lines without duplication, exclude internal cash transfers from category totals, preserve top-level fields, and return a clear error for unclassified movements.
- Authorized cash-flow metadata changes are audited; unauthorized changes fail.
- Identical concurrent payment retries create one payment and one journal; changed requests conflict without changing balances; a journal failure rolls back the payment and parent-balance update.
- Migration preflight identifies ambiguous history and aborts before changing ledger data.

# Delivery Steps

### ✓ Step 1: Centralize journal posting and enforce ledger guardrails
All production journal writers post through the shared PostgreSQL function, with database integrity checks and migration preflight in place.
- Verify the Alembic graph and preflight existing journal/account history before adding constraints; report ambiguous record IDs and stop rather than guessing.
- Strengthen `fn_post_journal` and associated constraints for tenant-matched accounts/journals, line validity, authoritative account metadata, minimum line count, balanced totals, and posted-journal immutability.
- Refactor direct ORM journal inserts in `app/common/bridge.py`, `app/worker/handlers/accounting.py`, and `app/worker/handlers/documents.py` to call `app/accounting/rpc.py`, preserving source references, tenant context, and transaction boundaries.
- Add PostgreSQL tests proving valid and invalid posts through each writer path commit or roll back correctly.

### ✓ Step 2: Align accounting dates and historical AR/AP reports
Manual and automatic journals use explicit transaction dates, and historical balance sheets calculate AR/AP as of the selected date.
- Add optional `accounting_date` to `CreateJournalRequest` in `app/accounting/schemas.py` and pass it through `app/accounting/routes.py` and `app/accounting/rpc.py` to `fn_post_journal`; default to the current UTC date.
- Ensure automatic posting paths pass their source sale, expense, invoice, or payment date into the journal header.
- Update AR/AP reconciliation in `app/accounting/repository.py` to use each source journal's accounting date and payments dated through `as_at`, with tenant and store filtering consistent with the ledger.
- Add regression tests for backdated postings, future-dated source records, and payments on either side of the report cutoff.

### ✓ Step 3: Complete cash-flow classification and reporting
Account classification is configured safely, and the cash-flow endpoint returns complete, correctly classified totals.
- Seed accounts `1000` and `1010` as cash equivalents in `app/accounting/seed.py`; expose `cash_flow_class` and `is_cash_equivalent` through account schemas, routes, repository updates, and responses without resetting values on unrelated edits.
- Use the existing `accounting:write` permission and `_log_account_action` audit pattern in `app/accounting/routes.py` to record old and new classification values.
- Correct cash-flow calculation in `app/accounting/repository.py` so each noncash counterpart contributes its own movement, internal transfers between cash equivalents do not affect category totals, and unclassified movements identify the account and journal.
- Extend `CashFlowResponse` in `app/accounting/schemas.py` and the route in `app/accounting/routes.py` with operating, investing, financing, and excluded sections while preserving the existing flat fields; test classifications, multi-line journals, transfers, and response compatibility.

### ✓ Step 4: Harden payment links and end-to-end integrity tests
AR/AP payment links and retry guarantees are required by the database after safe historical validation, with transaction-level tests covering the complete workflow.
- Preflight historical payment-to-journal matches before enforcing required idempotency key/fingerprint fields and unique, tenant-matched journal links; stop on zero or multiple matches with diagnostic identifiers.
- Keep payment creation, parent-balance updates, and journal posting in one transaction through the shared posting boundary; preserve identical-request replay and changed-request conflict behavior.
- Add database-backed tests for concurrent identical retries, changed-key payload conflicts, store-scoped idempotency, exact payment-to-journal references, and rollback when journal posting fails.
- Run the accounting invariant and route suites with PostgreSQL configured, covering the completed posting, cutoff, cash-flow, and payment scenarios.