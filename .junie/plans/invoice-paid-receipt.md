---
sessionId: session-261215-103436-1wjr
---

# Requirements

### Overview and goals
Correct VAT liability classification so VAT is posted and reported under VAT Payable (`2300`) and other taxes remain under Other Taxes Payable (`2400`). The taxes owed API must expose separate rows so the accounting UI can show both groups. Correct identifiable historical VAT through balanced adjustment journals without rewriting posted ledger entries.

### Scope
**In scope**
* Resolve recognized VAT names to `2300` across tax seeding, tax creation and updates, product tax resolution, sale calculation, and tax owed reporting.
* Correct saved VAT tax mappings that currently point to `2400`; preserve `2400` as the default for non VAT taxes.
* Add a tenant scoped repair command that previews historical candidates and posts source supported correction journals only after explicit apply.
* Use a correction date for adjustment journals and retain a link to the source sale.
* Verify the existing accounting UI displays both account rows returned by `GET /accounting/taxes-owed`.

**Out of scope**
* Rewriting or deleting posted journals.
* Guessing VAT or remittance allocations when source records are incomplete or mixed.
* Changing tax rates, tax arithmetic, payment workflows, or introducing a new accounting account.
* Redesigning the accounting UI if it already renders all API rows.

### Acceptance criteria
* **AC-1:** Recognized VAT tax names resolve to `2300` even if their saved account code is null or currently `2400`; a new tenant's seeded VAT is saved as `2300`.
* **AC-2:** Non VAT taxes with no explicit account continue to resolve to `2400`; their tax amounts are not moved to the VAT account.
* **AC-3:** Sales post VAT credits to `2300` and non VAT credits to `2400`. `GET /accounting/taxes-owed` returns separate VAT Payable and Other Taxes Payable rows when active taxes use both groups, and the UI displays both.
* **AC-4:** A schema/data migration corrects recognized VAT tax configuration to `2300` without editing historical journal entries.
* **AC-5:** The historical repair command defaults to dry run, scopes work to a tenant, and reports source sales, proposed amounts, existing remittances, and ambiguous records before any writes.
* **AC-6:** With explicit apply, the command posts balanced, correction dated journals without changing original posted journals. It moves verified VAT collection from `2400` to `2300` (debit `2400`, credit `2300`) and moves a prior remittance only when its VAT allocation is independently proven (debit `2300`, credit `2400`).
* **AC-7:** Repeated command runs do not duplicate corrections. Missing or ambiguous tax snapshots and remittance allocations are reported for manual follow up and are not posted automatically; the taxes owed response continues to report meaningful collected, remitted, and still owed values after adjustments.

# Technical Design

### Current implementation
`app/taxes/seed.py` creates the default VAT tax without `account_code`. `app/taxes/resolve.py` converts a stored tax to the calculation input and hardcodes missing codes to `2400`; `app/taxes/calc.py` also falls back to `2400`. `app/taxes/service.py` uses `default_account_for()` when creating a tax, but an explicitly supplied code can override the VAT default, and `app/taxes/routes.py` permits account code updates.

`app/accounting/repository.py:get_taxes_owed()` groups active tax names by `Tax.account_code or 2400` and reads balances from the chart account with that code. It currently treats all account credits as collected, `tax_remittance` debits as remitted, and all debits in the natural balance calculation. `app/accounting/routes.py` exposes this through `GET /accounting/taxes-owed`. Therefore a seeded VAT with no code is placed in the Other Taxes Payable group before the UI receives the response. The migration `alembic/versions/c4d5e6f70819_product_tax_ids_and_tax_account.py` initially backfilled VAT names to `2300`, but does not correct taxes seeded later.

Sales persist tax snapshots in `SaleItem.tax_breakdown`, and sale journals link to their source through `Journal.reference_type='sale'` and `Journal.reference_id`. `docs/specs/0001-accounting-integrity/0001-ledger-controls.md` requires posted journals to remain immutable. Existing scripts such as `scripts/backfill_pending_sales.py` use a tenant scoped dry run and explicit `--apply` pattern for accounting repairs.

### Key decisions
* Use the existing VAT name normalization in `app/taxes/calc.py` as the recognized VAT set. Those VAT names always map to `2300`, including currently explicit `2400` mappings; non VAT defaults remain `2400`.
* Store the corrected account code on each tax configuration and use the same classification in every posting and reporting path, rather than adding a display only UI grouping.
* Correct history with a standalone tenant scoped repair command. Use distinct collection and remittance reclassification journal references so `get_taxes_owed()` can preserve the meaning of collected, remitted, and still owed totals.
* Date each correction journal when it is posted, link it to the source sale or remittance journal, keep its store attribution, and skip records whose VAT amount or remittance allocation cannot be proven.
* Keep the existing UI contract. Correct API grouping should produce separate rows; change UI behavior only if it suppresses a valid returned row.

### Data models and contracts
| Record | Contract |
| --- | --- |
| `Tax` | Reuse `account_code`; recognized VAT records are normalized to `2300`, and new seeded VAT stores `2300`. No new tax columns are needed. |
| `SaleItem.tax_breakdown` | Reuse the saved tax name, amount, and account code snapshots as historical evidence. Do not change snapshots on original sales. |
| Collection correction `Journal` | Reuse existing journal fields with `reference_type='vat_collection_reclassification'`, `reference_id` set to the source sale, `accounting_date` set to the correction date, and the source sale store. Use the reference to detect an existing correction. |
| Remittance correction `Journal` | Reuse existing journal fields with `reference_type='vat_remittance_reclassification'`, `reference_id` set to the source tax remittance journal, the correction date, and its store. Create only when its VAT allocation is proven. |
| Correction `JournalEntry` rows | For collected VAT, debit `2400` and credit `2300`. For a proven VAT remittance, debit `2300` and credit `2400`. Both are balanced; original posted journals remain unchanged. |
| Taxes owed response | Continue returning account code, account name, collected, remitted, still owed, and tax names grouped by liability account. Update aggregation to classify collection and remittance correction references so adjustments do not appear as new collections or hide remittances. |

### Proposed changes
Use the existing tax name classifier consistently in the seed, resolver, calculator, tax create/update path, and `get_taxes_owed()`. Add a migration that sets recognized VAT tax configurations to `2300`, including rows currently null or `2400`, while assigning the default `2400` only to other null tax configurations. Add tests proving VAT and non VAT amounts post and report in separate groups.

Add a repair script under `scripts/` following the existing dry run and explicit apply convention. It will inspect posted sale journals and source tax snapshots, summarize provable VAT and potentially relevant remittances, and post correction journals with the current correction date through the validated accounting writer. Use separate correction references for VAT collection and remittance moves. Update `get_taxes_owed()` to classify those references so corrections do not inflate collected totals or misstate remitted totals. The command will be idempotent by checking for existing correction references. It will report missing snapshots, mixed tax evidence, or ambiguous remittance allocation without writing a correction for those records.

### Architecture diagram
```mermaid
graph LR
 T[Tax configuration] --> R[VAT account resolver]
 R --> S[Sale tax snapshot]
 S --> J[Sale journal]
 J --> A[Taxes owed API]
 A --> U[Accounting UI]
 S --> C[Dry run repair command]
 C -->|verified VAT| X[Correction journal]
 C -->|ambiguous| M[Manual follow up]
 X --> A
```

### File structure
* Update `app/taxes/seed.py`, `app/taxes/resolve.py`, `app/taxes/calc.py`, `app/taxes/service.py`, `app/taxes/routes.py`, and `app/taxes/repository.py` for consistent VAT mapping and configuration.
* Update `app/accounting/repository.py` so tax owed rows use the same corrected account classification.
* Add an Alembic migration under `alembic/versions/` to normalize saved VAT tax account codes.
* Add `scripts/reclassify_vat_payable.py` using existing accounting repair script conventions.
* Extend `tests/test_taxes.py`, `tests/test_tax_remittance.py`, and `tests/test_accounting_migrations.py`; add focused repair command coverage under `tests/`.
* Check the accounting UI consuming `GET /accounting/taxes-owed`; change its row rendering only if it filters or combines the corrected API rows.

### Risks
* A remittance posted to `2400` may cover both VAT and other taxes, and its source may not identify the split. Such allocations must be reported, not inferred.
* Some older sale records may lack tax snapshots. The command must leave them unchanged and list them for manual review.
* Changing a saved VAT mapping corrects future posting, but historical balances remain misclassified until the repair command is explicitly applied.
* The current VAT name matcher recognizes a defined set of normalized names. Keep this matching consistent and test names such as `VAT` and `Value Added Tax` without broad fuzzy matching.

# Testing

### Validation approach
Use the existing tax calculation, tax remittance, migration, and accounting posting tests. Verify the full path from saved tax configuration through sale journal entries, the taxes owed API, UI rows, and historical correction journals.

### Key scenarios
* A newly seeded VAT tax stores `2300`; a legacy null VAT or VAT configured as `2400` is normalized to `2300`.
* A new or updated VAT tax cannot cause future VAT postings to return to `2400`; a non VAT tax with no account remains on `2400`.
* A sale with VAT and another tax produces separate credits to `2300` and `2400`; the taxes owed response contains both account rows and the UI shows both.
* A dry run identifies verified historical VAT and prints proposed correction amounts without writing journal rows.
* Applying a verified correction creates a balanced debit to `2400` and credit to `2300` dated on the correction date, linked to the source sale and store.
* Repeating the command does not create a second correction for the same source sale.
* Missing snapshots, mixed tax evidence, or ambiguous remittances are reported and not automatically reclassified.
* Original posted sale and remittance journals are unchanged, and tenant scoping prevents another tenant's rows from being read or altered.

### Test changes
Extend `tests/test_taxes.py` for VAT classification across resolver and calculation paths. Extend `tests/test_tax_remittance.py` to verify separate VAT and other tax rows and ensure remittance balances remain account scoped. Extend migration tests for existing null and `2400` VAT mappings. Add database backed tests for repair dry run, balanced correction posting, ambiguity handling, tenant isolation, and repeat-run idempotency.

# Delivery Steps

### ✓ Step 1: Normalize VAT mapping across tax setup and reporting
New and existing VAT tax configurations use `2300`, while non VAT defaults remain under `2400` and the taxes owed API exposes both groups.

- Update `app/taxes/seed.py`, `app/taxes/resolve.py`, and `app/taxes/calc.py` to apply the shared VAT classification consistently.
- Update `app/taxes/service.py` and `app/taxes/routes.py` so create and update operations keep recognized VAT on `2300`.
- Update `app/accounting/repository.py:get_taxes_owed()` to group using the corrected account code.
- Add an Alembic migration that normalizes recognized VAT records, including rows currently null or set to `2400`, without changing posted journals.
- Add tests for default seeding, account mapping, separate `2300` and `2400` journal credits, migration behavior, and both taxes owed rows.

### ✓ Step 2: Add a source verified historical VAT repair command
A tenant scoped dry run reports historical VAT corrections, and explicit apply posts only balanced, source verified adjustment journals.

- Add `scripts/reclassify_vat_payable.py` following the dry run and `--apply` pattern in `scripts/backfill_pending_sales.py`.
- Read posted sale journals and `SaleItem.tax_breakdown` to calculate the VAT portion currently credited to `2400`.
- Report remittance allocation ambiguity and missing or mixed tax snapshots; do not guess or post those cases.
- On apply, post a dated collection correction through the validated accounting writer, debit `2400`, credit `2300`, preserve tenant and store attribution, and reference the source sale.
- Reclass a prior remittance with a separate balanced journal (debit `2300`, credit `2400`) only when its VAT allocation is proven; otherwise report it and leave related balances unchanged.
- Update `app/accounting/repository.py:get_taxes_owed()` to account for the two correction reference types so collected, remitted, and still owed remain correctly categorized.
- Detect existing correction references so repeat runs do not duplicate adjustments; test preview, apply, balance, tenant isolation, ambiguity, reporting totals, and idempotency.

### ✓ Step 3: Verify the accounting UI and tax remittance flow
The accounting UI displays VAT Payable and Other Taxes Payable separately, and remittances continue to reduce only their selected account balance.

- Verify `GET /accounting/taxes-owed` returns distinct `2300` and `2400` rows with correct names, collected totals, remitted totals, and balances when both tax groups are active.
- Confirm the existing accounting UI renders every returned row; update its rendering only if it filters or combines these rows.
- Exercise remittance selection and balances for both accounts, including historical correction references, using `tests/test_tax_remittance.py` and focused UI validation where the UI repository is available.