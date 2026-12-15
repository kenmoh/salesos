# Scope: StoreFlow

StoreFlow supports business sales and operations. This scope tracks an improvement to its accounting records and reports.

**Build approach:** Tracer Bullet (prove a complete working path through the database, API, and reports before expanding).
**Workflow:** Prototype (develop self check only). This is the project default. `/architect` is recommended when a feature still needs a decision.

These are recommendations to keep your build orderly. Skip anything that does not fit. A feature can use a stronger workflow when its risk calls for it.

## At a glance

| # | Feature | Phase | Status |
|---|---------|-------|--------|
| 1 | Accounting integrity improvements | Accounting | in-progress |
| 2 | Platform admin management depth | Platform | done |
| 3 | Bulk product import | Inventory | in-progress |
| 4 | Tenant soft delete for employees and products | Tenancy | in-progress |

## Accounting

### 1. Accounting integrity improvements · in-progress · GA

Improve journal validation, transaction dates, store attribution, payment retries, and financial reports so you can rely on the accounting records.
**Done when:** every posted journal and payment has a valid, tenant matched ledger trail, and dated, store filtered reports show correct net balances and classified cash flows.
- [x] Design it (spec): `/architect accounting integrity improvements`
- [x] Build it: `/develop accounting integrity improvements`
  - [x] Ledger schema, controls, and migration checks (AC-1, AC-2, AC-7)
  - [x] Transaction dates and store attribution (AC-3, AC-5)
  - [x] Atomic, idempotent AR and AP payments (AC-1, AC-2, AC-5, AC-6)
  - [x] Classified reports, audit events, and regression coverage (AC-3, AC-4, AC-8)
  - [x] Pending invoice settlement, linked receipts, and bounded event recovery (invoice receipt AC-1–AC-8)
- [x] Verify it: `/check verify accounting integrity improvements`
- [x] Test it: `/test accounting integrity improvements`
- [ ] Review it (fresh model): `/check review accounting integrity improvements`
- [ ] Document it: `/document accounting integrity improvements`
Spec [0001](../specs/0001-accounting-integrity/index.md) · [invoice payment receipts](../specs/0001-accounting-integrity/0002-invoice-paid-receipt.md) · code in `app/accounting/`, `app/documents/`, `app/common/messagebus/`, `app/common/pdf_service.py`, `app/worker/handlers/documents.py`, `alembic/versions/`, and `tests/`

## Platform

### 2. Platform admin management depth · done · GA

Deepen the platform admin surface so the ops team can run the business without guessing: full tenant profiles, store→product drill-down, analytics, impersonation, bulk actions, and CSV exports.
**Done when:** an admin can open a tenant and see settlement, owner activity, subscription, wallet, invoices, fee debt, and entity counts; browse every store's products with live stock; run cohort retention and health scores; impersonate read-only with audit; tag/note/suspend in bulk; export tenants/users/invoices to CSV.
- [x] Design it (spec): approved in chat
- [x] Build it: implemented across `app/platform/` + migration `c9f1a2b3d4e5`
  - [x] Tenant detail enrichment (settlement, subscription, wallet, invoices, fees, counts)
  - [x] Admin CRUD + role/status/name updates, detail view, session revoke, password reset
  - [x] Audit log filters (date/action/search), admin names, CSV export
  - [x] Fee ledger pagination/filters/summary/CSV, fixed sale_id/document_id
  - [x] Analytics: cohort retention, tenant health (0-100), plan distribution, module adoption, device distribution, finance reconciliation
  - [x] Store → products drill-down with stock, pricing, filters
  - [x] Impersonation (audited, read-only tokens, extra JWT claims)
  - [x] Notes, tags, status history, data requests (export/deletion) with CRUD
  - [x] Bulk actions (suspend, reinstate, add/remove tag)
  - [x] CSV exports (tenants, users, invoices)
  - [x] Role guards (reads open, writes require admin/super_admin)
- [x] Verify it: platform tests pass (54/54)
- [x] Test it: existing platform tests cover core flows
Spec: migration `alembic/versions/c9f1a2b3d4e5_platform_management_depth.py` · code in `app/platform/routes.py`, `app/platform/management.py`, `app/platform/analytics_extra.py`, `app/platform/health.py`, `app/platform/access.py`, `app/platform/exporting.py` · new models in `app/platform/models.py`

## Inventory

### 3. Bulk product import · in-progress · Prototype

Let store staff create products from CSV or Excel, review and correct rows, and see which products were created or skipped.
**Done when:** staff can download a documented template, preview and edit up to 500 rows, and import valid new products into the selected store with correct opening stock and live progress.
- [x] Design it (spec): `/architect bulk product import`
- [ ] Build it: `/develop bulk product import`
  - [ ] Template model, release upload, and URL endpoint (AC-1, AC-10)
  - [ ] Safe file preview and editable row validation (AC-2, AC-3)
  - [ ] Atomic product creation, duplicate skips, capacity checks, and SKU generation (AC-4, AC-5, AC-6, AC-7, AC-8)
  - [ ] Web progress flow and regression coverage (AC-3, AC-9, AC-10)
Spec [0002](../specs/0002-bulk-product-import.md) · code in `app/inventory/`, `app/catalog/`, `app/stores/`, `alembic/versions/`, and `tests/`; web changes in the separate `sellmoh-admin` repository at `src/routes/_authenticated/stores.$id.tsx`

## Tenancy

### 4. Tenant soft delete for employees and products · in-progress · Prototype

Let a tenant remove an employee or a store product without losing the record, and bring it back when the removal was a mistake.
**Done when:** a deleted employee cannot sign in, disappears from the live list, frees their email address and can be restored with their roles, and a deleted store product leaves one store only, keeps its quantity hidden, and can be restored with that quantity.
- [x] Design it (spec): `/architect tenant soft delete`
- [x] Build it: `/develop tenant soft delete`
  - [x] Schema, models, and the email uniqueness rule (AC-1, AC-4)
  - [x] Employee delete, restore, guards, login refusal, and quota (AC-1, AC-2, AC-3, AC-6, AC-7)
  - [x] Employee delete and restore on web and mobile (AC-5, AC-8)
  - [x] Store product delete, restore, and the read filters (AC-9, AC-10, AC-11, AC-12, AC-13, AC-14)
  - [x] Store product delete and restore on web and mobile, plus regression coverage (AC-15, AC-16, AC-17)
Spec [0003](../specs/0003-tenant-soft-delete.md) · code in `app/identity/`, `app/stores/`, `app/inventory/`, `app/common/bridge.py`, `alembic/versions/`, and `tests/`; web changes in the separate `sellmoh-admin` repository at `src/routes/_authenticated/employees.tsx` and `src/routes/_authenticated/stores.$id.tsx`; mobile changes in the separate `sell_moh_app` repository at `src/api/` and `src/components/`
