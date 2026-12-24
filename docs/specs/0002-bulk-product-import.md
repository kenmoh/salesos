# 0002. Bulk Product Import

**Date**: 2026-12-11
**Status**: Accepted

## Summary

This feature lets store staff prepare a product sheet, review and edit its rows, then create many products in one workflow. The backend validates every row and streams live progress, while Cloudinary serves the shared templates directly to the web app. Existing products are skipped, and each new product and its opening stock are saved together.

## Context

> ⚠️ Premise note: A live stream without saved import history cannot resume after a browser disconnect. Completed products remain saved, so the UI must show the last known counts and tell the user to check the catalog before retrying.

The current web store page creates one product at a time through the FastAPI inventory routes. Product, store association, and stock records already exist, and initial stock is recorded in stock history. The current SKU generators differ between flows, and the single product form shows an SKU field that the create route does not use.

Merchants need a clear file shape and a way to catch mistakes before creation. Their product data includes fields that refer to existing store categories and tenant taxes, plus stock and expiry values. The workbook is untrusted input, so it must be bounded and parsed without evaluating formulas or macros.

The requested batch is limited to 500 rows and 5 MB. Products are created for one selected store. The import itself will not be recorded as a durable job, but a small global model will keep the current Cloudinary URL for each template format.

## Requirements

**User stories**:

* As a store operator, I want to download a clear product template so I can prepare a valid sheet without guessing field names or formats.
* As a store operator, I want to preview and edit product rows before import so I can correct mistakes before they create records.
* As a store operator, I want to see each product being created and the total progress so I know what succeeded, was skipped, or failed.

**Acceptance criteria**:

* **AC-1**: The store product screen offers CSV and `.xlsx` templates. The generated templates and the web column guide describe the same canonical fields, required status, types, defaults, and accepted values, and prices use the active tenant currency. The workbook has a `Products` sheet and an `Instructions` sheet. The sheet has no SKU input column.
* **AC-2**: The API accepts only comma delimited CSV and modern `.xlsx` files, up to 5 MB, 25 MB expanded workbook size, and 500 data rows. Headers use the canonical names in any order. The workbook must contain a `Products` sheet. Bad headers, unsupported formats, oversized files, malformed workbooks, and formula cells produce clear validation results without writing products.
* **AC-3**: The preview shows source row numbers, parsed values, validation issues, and duplicate or skip status. Users can edit product fields except the generated SKU, then request server validation again. Validation does not write product or stock records. Import is unavailable until the latest edits have been validated.
* **AC-4**: A confirmed import creates valid new products for the selected store only. Invalid rows are reported without preventing other valid rows. Existing products with the same trimmed, case insensitive name and unit in the selected store are skipped without being updated. For repeated name and unit pairs in one file, the first valid row wins and later rows are skipped.
* **AC-5**: Category names resolve only to existing categories in the selected store, and tax names resolve only to active taxes in the tenant. Matching trims surrounding whitespace and ignores case. Unknown or ambiguous names fail that row. No categories or taxes are created by import.
* **AC-6**: If the number of valid new products exceeds the store's remaining product plan capacity, the entire import is blocked before any product is written. Existing products, repeated rows, and invalid rows do not consume capacity. Capacity is checked again immediately before creation.
* **AC-7**: Each product row is atomic. If creating its product, store link, stock balance, or opening stock movement fails, that row leaves no partial product or stock records. Other rows may still succeed. Opening quantity is a nonnegative decimal with at most two decimal places; blank means zero.
* **AC-8**: Every automatically generated product SKU uses a normalized product name prefix, a hyphen, and eight random uppercase alphanumeric characters, with a 20 character total limit. Runs of spaces and punctuation become hyphens, and the prefix is truncated as needed. This format applies to new SKUs across product creation, store linking, and copy flows. The single product form and bulk template do not accept SKU input.
* **AC-9**: During creation, the UI shows the active product name, processed rows out of total rows, and created, skipped, and failed counts. The API streams `creating`, row result, and final summary events as NDJSON. If the connection is lost, processing stops before the next row, completed rows remain, and the UI instructs the user to review the catalog before retrying. No import job or uploaded file is retained.
* **AC-10**: All preview, validation, and import operations require `inventory:write`. The backend derives the tenant from the authenticated user and verifies the selected store belongs to it. Uploaded files are limited by size and row count, parsed with XML protections, and never stored as import history.

## Options considered

### Option 1: Parse files in the browser

The web app would parse CSV and workbooks locally, preview rows, and send product requests to the API. This gives immediate local feedback and avoids a backend parser, but adds a large spreadsheet dependency, duplicates validation rules, and makes trustworthy server side preflight more difficult.

**Pros**:

* The browser can render a preview as soon as parsing finishes.
* A simpler backend could accept normalized product requests.

**Cons**:

* The API must still repeat all validation, so errors can differ between preview and creation.
* Per product requests add network overhead and complicate capacity checks.

### Option 2: Server validation with an editable preview and streamed creation

The API parses the file, returns normalized rows, and validates edited JSON rows before creation. A single import request streams per row outcomes. Templates are generated from the same schema, uploaded to Cloudinary once per release, and their current URLs are stored by format.

**Pros**:

* The server owns parsing, tenant checks, duplicate detection, and the final validation rules.
* NDJSON progress supports the requested live status without a persistent import job.
* The web client downloads small public template assets directly from Cloudinary.

**Cons**:

* The UI must correctly consume and recover from a streamed response.
* Release tooling must upload both assets and update their database URLs when the template changes.
* A disconnected import cannot be resumed or fully reconciled from an import history record.

### Option 3: Persisted background import jobs

The API would create a job and row records, then a worker would process the batch while the UI polls for progress. This would support resume and recovery, but adds durable import state, worker coordination, and cleanup rules that were explicitly declined for this feature.

**Pros**:

* Users can reconnect and see durable outcomes after a browser or network failure.
* Long batches do not hold an HTTP response open.

**Cons**:

* Requires job and row persistence, a worker workflow, and a retention policy.
* Adds more infrastructure and state than a bounded 500 row import needs.

## Decision

**Chosen option**: Option 2: Server validation with an editable preview and streamed creation.

Use the existing FastAPI and SQLAlchemy stack, Python's CSV parser, `openpyxl` with `defusedxml`, the current Cloudinary account, and the existing store product UI. Store one current template URL per format in a global database model. Do not persist product import jobs or source files.

**Implementation skills**: `fastapi` (`fastapi/fastapi`, `.agents/skills/fastapi/`) · `microsoft-excel` (`skillsaas/microsoft-excel`, `.junie/skills/microsoft-excel/`)

## Rationale

The backend already owns tenant scoping, product creation, stock history, and Cloudinary credentials. Keeping file parsing and revalidation there avoids duplicating those rules in the browser. `openpyxl` reads and writes the required `.xlsx` format, while `defusedxml` protects XML parsing; formulas are data, not instructions or computed values.

The requested live progress is met with one NDJSON response instead of a job table and polling worker. The 500 row limit bounds the synchronous operation, and each row commits independently. The tradeoff is that a disconnect leaves completed products in place without a saved import report.

Templates have no tenant data, so public Cloudinary URLs are appropriate. The release uploader stores the returned secure URL only after successful upload; the UI then downloads directly from Cloudinary. Raw Cloudinary assets use public IDs with their file extensions, and the database stores the current URL returned by Cloudinary.

## Feature design

**Data model sketch**:

| Entity | Fields and rules | Relationships |
| --- | --- | --- |
| `ProductImportTemplate` | New global model with UUID `id`, unique `format` restricted to `csv` or `xlsx`, nonnull `url`, and `updated_at`. One current URL row per format. | No tenant or product relationship. |
| `Product` | Existing tenant product. Required name and selling price. SKU is generated server side and remains unique within tenant. Other fields use the existing product columns. | A product may have store product rows, one optional category, and zero or more tax IDs. |
| `StoreProduct` | Existing product association for one store, with store selling price, cost, status, and unit settings. | Each imported product gets one association to the selected store. |
| `StockBalance` | Existing tenant, store, and product balance with unique `(tenant_id, store_id, product_id)`. | Each imported product gets one balance for the selected store; `reserved_qty` starts at zero. |
| `StockAdjustment` and stock movement | Existing opening stock records, created only when the initial quantity is above zero. | Each opening movement references its adjustment and the imported product, store, and actor. |
| `Category` and `Tax` | Existing records only. Category lookup is store scoped; tax lookup is tenant scoped and active. | Product has at most one category and may carry several taxes. |

No import job or import history table is created. The template URL model is the only new data entity and requires one migration. Product values are not stored in the template model.

The canonical columns are:

| Header | Required | Type and validation | Blank value |
| --- | --- | --- | --- |
| `name` | Yes | Text, 1 to 200 characters after trimming | Invalid |
| `selling_price` | Yes | Nonnegative decimal, period decimal separator, at most two decimal places; values use the active tenant currency | Invalid |
| `cost_price` | No | Nonnegative decimal, at most two decimal places, in the active tenant currency | `0` |
| `unit` | No | Text, at most 20 characters | `unit` |
| `description` | No | Text, at most 1000 characters | Empty |
| `category` | No | Existing selected store category name, at most 80 characters | No category |
| `tax_names` | No | Existing active tenant tax names of at most 50 characters each, separated with `|`; multiple names are allowed | No taxes |
| `initial_quantity` | No | Nonnegative decimal, at most two decimal places | `0` |
| `reorder_point` | No | Nonnegative integer | `0` |
| `expiry_date` | No | Date in `YYYY-MM-DD` format | No expiry date |
| `expiry_warning_days` | No | Integer from 0 to 3650; requires `expiry_date` | No warning |
| `block_sale_after_expiry` | No | Case insensitive `TRUE` or `FALSE`; requires `expiry_date` when true | `FALSE` |
| `auto_calc_tax` | No | Case insensitive `TRUE` or `FALSE` | `FALSE` |

SKU is not a column. The server replaces runs of spaces and punctuation in the name with hyphens, uppercases the prefix, truncates it to eleven characters, and appends a hyphen plus eight cryptographically random uppercase letters or digits. If no alphanumeric name remains, the prefix is `SKU`. The generated value is checked against tenant product and store product SKUs and retried on collision.

The CSV uses a comma delimiter and UTF 8 with an optional byte order mark. The Excel template contains `Products` and `Instructions` sheets. The first row contains the exact canonical headers, in any order. Unknown or repeated headers are file errors. Blank rows are ignored. Formula cells are rejected and may be corrected in the editable preview. Prices and quantities use period decimals without currency symbols or thousands separators. Prices use the active tenant currency, resolved from `Tenant.settings` by `app.tenancy.settings.currency_code` with the existing `DEFAULT_CURRENCY` fallback. The generic workbook instructions say to use the tenant currency; the authenticated web guide also displays its current code or symbol. Product rows do not carry a currency field.

**State transitions**:

The import has no persisted state. The UI moves through `selected`, `previewed`, `edited`, `validated`, `importing`, and `complete`, `partial`, or `interrupted`. Any edit after validation marks the preview as needing validation again. A row is `ready`, `invalid`, `skipped`, `creating`, `created`, or `failed` only for the current browser session.

**API surface**:

| Endpoint | Method | Key inputs | Key outputs | Auth | Key errors |
| --- | --- | --- | --- | --- | --- |
| `/inventory/product-import/templates` | GET | None | CSV URL, XLSX URL, canonical column guide | `inventory:write` | 403, 503 if template URLs are not configured |
| `/inventory/{store_id}/products/import/preview` | POST | `file` multipart upload | Parsed rows, source row numbers, validation issues, skip status, capacity summary | `inventory:write` | 400 invalid workbook or headers, 413 over 5 MB or 500 rows, 415 unsupported file |
| `/inventory/{store_id}/products/import/validate` | POST | JSON `rows` with source row number and editable product fields | Revalidated rows, issues, skipped rows, `can_import`, capacity summary | `inventory:write` | 403, 404 store, 422 malformed request |
| `/inventory/{store_id}/products/import` | POST | Edited JSON `rows` | `application/x-ndjson` events: `started`, `creating`, `created`, `skipped`, `failed`, `complete` | `inventory:write` | 403, 404 store, 402 capacity changed before start; row errors are stream events |

The validation endpoint writes nothing. The import endpoint recomputes validation, duplicate matches, and capacity before its first write. The UI must not send preview statuses or error messages as trusted input. The server validates the row values again.

**Value sourcing**:

| Action | Value produced or displayed | Source |
| --- | --- | --- |
| Render the column guide | Header, type, required status, default, accepted values, and current currency | Canonical backend field definition and authenticated tenant currency from `Tenant.settings` |
| Offer template downloads | CSV and XLSX URLs | Current `ProductImportTemplate` rows keyed by format; each URL comes from Cloudinary `secure_url` |
| Parse a file | Product values and source row number | CSV line or `Products` worksheet row; blank values use the defaults in this spec |
| Resolve a product category | Category ID | Existing `Category` name matched within the selected store and authenticated tenant |
| Resolve product taxes | Tax IDs | Existing active tenant `Tax` names matched from the `tax_names` cell; `Tax.name` is at most 50 characters |
| Generate a SKU | SKU text | Normalized product name plus the specified random suffix |
| Detect an existing product | Existing product and store link | Selected store product name and associated product unit, normalized by trimming and case folding |
| Create opening stock | Balance, adjustment, and movement quantities | `initial_quantity`, with blank defaulting to zero; actor and tenant come from the authenticated request |
| Check plan capacity | Remaining store product slots | Existing product limit service and current selected store product count |
| Display progress | Current name, row number, total, created, skipped, failed, final counts | Current request rows and server generated NDJSON results |
| Display price currency | Currency code or symbol | `app.tenancy.settings.currency_code(Tenant.settings)` with the existing default currency fallback; web display uses the tenant profile currency |
| Report a row issue | Row number, field, reason | Server validation or row transaction result; no raw stack trace |

**Key invariants**:

* A template URL is global and has exactly one current row per format. The release uploader updates the URL only after Cloudinary returns a successful secure URL.
* The template records contain no tenant ID. A template URL is public and contains no tenant data.
* No file or import outcome is retained after the request and browser session end.
* Only a valid new product counts against store capacity. If capacity is insufficient at preflight, the batch writes nothing.
* A matching product is never updated by import. Existing matches and later in file duplicates are skipped and reported.
* A product row commits its catalog, store, stock, and opening movement writes together. QR upload remains a best effort post commit action and cannot turn a committed product into a failed row.
* Product and tax values are always scoped to the authenticated tenant; category values are scoped to that tenant and selected store.

**Security model**:

* Template URL retrieval, preview, validation, and import require an authenticated user with `inventory:write`.
* The backend derives `tenant_id` from the authenticated user and verifies `store_id` belongs to that tenant. Client supplied tenant IDs, database IDs, statuses, and validation results are ignored.
* Category lookup is limited to the selected store and tenant. Tax lookup is limited to active taxes for the tenant.
* Uploads are limited to 5 MB, 500 data rows, and 25 MB expanded workbook size. Only CSV and `.xlsx` are accepted. Parsing uses `defusedxml`, workbook loading is read only, and formulas are not evaluated.
* Uploaded file contents are never logged or retained. Spreadsheet cell content is treated as data and rendered as text.
* Cloudinary template assets are public because they contain only generic template instructions. The API only returns the stored URLs to inventory writers.

**Configuration required**:

* No new secrets or environment variables. The release uploader uses the existing `CLOUDINARY_CLOUD_NAME`, `CLOUDINARY_API_KEY`, and `CLOUDINARY_SECRET` settings.

**Critical test scenarios**:

* A valid CSV preview can be edited, revalidated, imported, and streamed to completion with correct product, stock, and SKU values, verifies **AC-1**, **AC-3**, **AC-7**, and **AC-9**.
* A valid `.xlsx` with a formula cell, wrong sheet, wrong header, oversized archive, or too many rows is rejected without writes, verifies **AC-1**, **AC-2**, and **AC-10**.
* Existing products and repeated name and unit pairs are skipped while other valid rows are created, verifies **AC-4** and **AC-5**.
* A failure during a row transaction leaves no partial records, while other rows continue; an insufficient product limit blocks all writes, verifies **AC-6** and **AC-7**.
* A user without `inventory:write`, or a user addressing another tenant's store, cannot preview, validate, or import, verifies **AC-10**.

## Build plan

The repository default is Tracer Bullet: prove a complete path through persistence, API, and UI before expanding the field set and file formats. There is no matching scope row yet, so this spec is the build source of truth until the feature is enrolled.

1. Add the global `ProductImportTemplate` model, its migration, canonical field definition, and direct `openpyxl` and `defusedxml` dependencies. Add a release uploader that generates CSV and XLSX files, uploads raw Cloudinary assets, then upserts the returned URLs. Add an authenticated endpoint that returns both URLs and the field guide, satisfies **AC-1** and **AC-10**.
2. Build a safe CSV vertical slice through file preview, edited row validation, atomic product creation, NDJSON progress, and the store page. Start with required name and selling price, then expand the same end to end path, satisfies **AC-2**, **AC-3**, **AC-7**, and **AC-9**.
3. Add all optional columns, category and tax resolution, existing product and in file skip rules, capacity preflight, per row errors, and name based SKU generation across all generated SKU flows. Remove SKU input from the single product form and add regression tests, satisfies **AC-4**, **AC-5**, **AC-6**, **AC-7**, and **AC-8**.
4. Add `.xlsx` parsing and generation with `Products` and `Instructions` sheets, formula and archive safety checks, inline field editors, accessible progress states, and full API and UI regression coverage, satisfies **AC-1**, **AC-2**, **AC-3**, **AC-9**, and **AC-10**.

The current Alembic graph has one head, `a2c3d4e5f6a7`. Create the template model migration from that revision and verify its offline SQL before applying it.

## Consequences

**Positive**:

* Merchants can fill one documented sheet, edit parsed data, and see exactly which products were created or skipped.
* A failed row cannot leave a product without its store link or opening stock.
* The same field definition drives templates, the web guide, parsing, and server validation.
* The UI downloads lightweight public assets directly from Cloudinary.

**Negative / tradeoffs**:

* A live import can leave committed products after a connection loss, and no durable report is available to resume it.
* The backend must keep the release uploader and template URL table in sync with field schema changes.
* Public template links can be shared outside the authenticated app.
* Adding workbook parsing, secure XML handling, a migration, and a streamed response increases test and operational surface.

**Neutral**:

* Existing product, store association, and stock tables are reused; the only new table stores template links.
* Template files are uploaded once per release, not on each user request.

## Follow-up

* [ ] Add this feature to `docs/scope/scope.md` after the spec is ratified; no matching product import feature is currently tracked.
* [ ] Record the installed FastAPI and Excel skills in project agent guidance when a shared root `AGENTS.md` is established; the backend currently has no root `AGENTS.md`.
* [ ] The Cloudinary Asset Management MCP was skipped. The existing SDK is sufficient for the release upload.