# Invoice payment receipts

## Summary

When a sent invoice is marked paid, the existing document worker posts the settlement and creates an issued receipt linked to both the invoice and its AR payment. The invoice remains in the document list and does not become paid until the payment, journal, receipt, and receipt event commit together.

## Requirements

* **AC-1**: A draft invoice cannot be marked paid. A sent invoice accepts the existing `paid` request and returns `payment_pending` while accounting is processed.
* **AC-2**: Before settlement, the worker ensures one AR record and invoice journal exist. An out of order paid event does not become a no op when the AR row is missing.
* **AC-3**: The AR payment, payment journal, issued receipt, receipt outbox event, and final invoice status `paid` commit or roll back together.
* **AC-4**: A receipt has one summary line for the amount applied by its linked payment, customer details, invoice number, and payment date from that payment. It omits payment method and leaves the invoice unchanged.
* **AC-5**: Each automatic receipt links to its source invoice and AR payment. One invoice can have multiple receipts, one per payment; one payment has at most one receipt. The linked invoice, AR, payment, and receipt belong to the same tenant.
* **AC-6**: Document list and detail responses include source invoice ID, invoice number, and linked payment date. The receipt PDF includes its number, invoice reference, date, and amount without inventing a payment method.
* **AC-7**: Only invoice `documents.status_changed` events use five increasing retry delays capped at five minutes. Exhausted events go to the dead letter queue, remain unprocessed in the inbox, and leave the invoice `payment_pending`; replay is idempotent.
* **AC-8**: An invoice cannot be voided while its payment is pending.

## Decision

**Chosen option**: Create the receipt in the existing document worker transaction.

Keep the client request value `paid`. The status route stores and returns `payment_pending`, then the worker changes the invoice to `paid` only after settlement and receipt creation succeed. Require the invoice to be sent before payment, block voiding while pending, and retry invoice status events up to five times before dead lettering them.

Use the existing `Document` and `DocumentItem` models. Create an issued receipt for each AR payment, store links to the source invoice and payment, and use the payment row as the source for its amount and date. Keep the existing payment posting decision unchanged.

## Feature design

**Data model sketch**:

| Entity | Fields and constraints |
| --- | --- |
| `Document` receipt | Add nullable `source_invoice_id` referencing `documents.id` and nullable `source_payment_id` referencing `ar_payments.id`. Both are null for unrelated documents and both are populated for an automatic receipt. Enforce one receipt per payment. |
| `AccountReceivable` | Enforce a unique `(tenant_id, invoice_id)` index when `invoice_id` is not null. |
| `ArPayment` | Reuse `id`, `ar_id`, `amount`, and `payment_date`; do not add payment method data. |
| `DocumentItem` | Use one summary item for the payment amount. |

An automatic receipt is `doc_type='receipt'`, status `issued`, and has a total equal to the linked payment amount. Verify that invoice, AR, payment, and receipt share a tenant, and that the payment's AR record belongs to the source invoice.

**API surface**:

| Endpoint | Method | Key inputs | Key outputs | Auth | Key errors |
| --- | --- | --- | --- | --- | --- |
| `/documents/{doc_id}/status` | PATCH | Existing status request with `status='paid'` | The invoice status `payment_pending` while posting is underway | `documents:update` | 400 for an invalid transition, 404 when missing |
| `/documents` | GET | Existing list filters and pagination | Add source invoice ID, invoice number, and payment date for linked receipts | `documents:read` | Existing errors |
| `/documents/{doc_id}` | GET | Document ID | Add source invoice ID, invoice number, and payment date for linked receipts | `documents:read` | 404 when missing |
| `/documents/{doc_id}/pdf` | GET | Document ID | Receipt PDF with receipt number, invoice reference, payment date, customer details, and applied amount | `documents:read` | 404 when missing |

**Value sourcing**:

| Value produced or displayed | Source |
| --- | --- |
| Applied receipt amount | Linked `ArPayment.amount` |
| Receipt payment date | Linked `ArPayment.payment_date` |
| Invoice number and source ID | Linked source invoice `Document` |
| Receipt customer details | Existing customer fields on the source invoice |
| Receipt number | Existing document number generator for `doc_type='receipt'` |
| Pending and paid status | Status request and successful worker transaction, respectively |

**Key invariants**:

* Payment and receipt creation are idempotent under event replay.
* The database permits at most one receipt per AR payment and one AR row per tenant and invoice.
* A missing AR row is created with its invoice journal before payment posting.
* An invoice stays `payment_pending` until the complete accounting and receipt transaction succeeds.
* The automatic receipt does not change or replace the invoice and does not claim an unrecorded payment method.

**Security model**:

* Document status and reads remain tenant scoped through the authenticated tenant context and existing document permissions.
* The worker rejects cross tenant invoice, AR, payment, or receipt links.

**Critical test scenarios**:

* Reject draft to paid and void while pending; accept sent to pending and mark paid only after posting, verifies **AC-1** and **AC-8**.
* Process paid before the sent event creates AR, then produce exactly one AR, invoice journal, payment, payment journal, and receipt, verifies **AC-2** and **AC-7**.
* Fail receipt creation and confirm payment and journals roll back with invoice status still pending, verifies **AC-3**.
* Use the applied amount and linked payment date, preserve the original invoice, and omit payment method, verifies **AC-4**.
* Reject duplicate and cross tenant source links, verifies **AC-5**.
* Retrieve linked receipt fields from list and detail and render them in the PDF, verifies **AC-6**.
* Retry an invoice event five times, dead letter it without completing the inbox record, then replay without duplicates, verifies **AC-7**.

## Build plan

- [x] Add nullable receipt source links, the per payment uniqueness rule, and tenant scoped AR invoice uniqueness with a duplicate preflight, satisfies **AC-5**.
- [x] Make invoice status transitions explicit and post payment plus receipt in one worker transaction, satisfies **AC-1**, **AC-2**, **AC-3**, **AC-4**, and **AC-8**.
- [x] Add bounded retries and dead lettering for invoice status events, satisfies **AC-7**.
- [x] Expose linked receipt fields through document list, detail, and PDF responses, satisfies **AC-6**.

## Consequences

**Positive**:

* Every automatic receipt has a durable path to the exact invoice and payment.
* An invoice cannot appear paid when accounting posting or receipt creation failed.
* Partial payments have separate receipts for the amounts actually applied.

**Negative / tradeoffs**:

* A migration stops for reconciliation if historical invoices have duplicate AR rows.
* An exhausted event leaves its invoice pending until operations resolve and replay the dead letter.

**Neutral**:

* Manually recorded AR payments continue to use their existing flow and do not create receipts.