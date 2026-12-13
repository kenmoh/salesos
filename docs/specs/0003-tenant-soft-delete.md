# 0003. Tenant soft delete for employees and products

**Date**: 2026-12-13
**Status**: In Progress

## Summary

A tenant can now remove an employee or a store product without losing the record. Deleting marks the row as deleted and hides it from live screens, and a restore brings it back exactly as it was. Nothing is erased, so past sales, receipts and audit trails stay intact. The employee address can be reused after a delete, and the deleted rows sit in their own tab on the web console and the mobile app.

## Context

Today the employee delete is a hard delete. `app/common/auth_service.py` calls `session.delete(user)` and the database cascades away the role assignments with it. The row that sales, audit logs and receipts point at is gone, so history loses the person behind it. There is no way back and no record that the account ever existed. The global unique index on `users.email` also means the address is freed only because the whole row disappeared.

The product delete is hard in a different way. `app/common/bridge.py` removes the stock balance row and the store link row, so the quantity the merchant counted is destroyed and the product cannot be brought back. The catalog product itself survives, which means a product can already sit in one store and be missing from another without the tenant ever asking for that.

Tenants also lose money on the current behaviour in one quiet place. `count_tenant_users` in `app/billing/limits.py` counts every user row for the tenant, so a hard deleted employee still occupies a seat on the plan until the row is really gone.

The tenant already has a soft delete pattern for stores. `delete_store` sets `status` to `deleted` and clears the warehouse flag, and the row stays. Products and employees need the same treatment, plus the restore path that stores do not have.

The product delete width was put to the engineer and store scoped was chosen. A product deleted from one store stays live in the other stores of the same tenant, and the catalog row is untouched. The web dialog already promised exactly this with the words "This will remove it from all stores", and that wording becomes correct under the store scoped rule only, so the copy needs to change with the behaviour.

The engineer also chose to keep the stock quantity on a deleted product, hidden rather than cleared, so a restore returns the product with the same count. Deleted rows live in their own tab rather than mixed into the main list.

## Requirements

**User stories**:
- As a tenant owner, I want to remove an employee who has left so that they lose access immediately while our sales history still names them.
- As a tenant owner, I want to bring a removed employee back so that a mistake or a return to work is one click away from fixed.
- As a tenant owner, I want to reuse an email address after the employee is removed so that the same person can be added again later.
- As a store manager, I want to remove a product we no longer sell from one store so that it leaves our shelf and our stock list without touching our other stores.
- As a store manager, I want to bring a removed product back with the quantity it had so that a mistaken removal costs nothing.

**Acceptance criteria** (the contract, each criterion is IDed and independently checkable):
- **AC-1**: Deleting a tenant employee keeps the user row, marks it with status `deleted` and a deletion timestamp, and removes it from the live employee list.
- **AC-2**: A deleted employee cannot sign in, and every session they held is revoked at the moment of deletion.
- **AC-3**: A deleted employee no longer counts against the tenant user quota.
- **AC-4**: The email address of a deleted employee can be used by a new employee in the same tenant. A live employee address is still refused.
- **AC-5**: The live employee list never shows deleted employees. The deleted tab shows them with the time of deletion, the name, the email and the roles they held.
- **AC-6**: A deleted employee can be restored. Restore puts the account back as active with its roles and its store assignment. If the email address was taken in the meantime, the restore fails with a clear conflict and changes nothing.
- **AC-7**: Deleting your own account is refused. Deleting the last owner of the tenant is refused.
- **AC-8**: Every employee delete and every employee restore writes an entry to the auth audit log with the actor and the employee.
- **AC-9**: Deleting a product from a store keeps the catalog product and every other store of the tenant untouched. The product leaves that store's product list, its stock list and its stock reports.
- **AC-10**: A deleted store product keeps its quantity but that quantity is hidden everywhere a live quantity is shown. Restoring the product returns it with the same quantity.
- **AC-11**: A product with reserved stock cannot be deleted. The request is refused with a conflict and nothing changes.
- **AC-12**: The deleted tab of a store's product list shows the soft deleted products of that store with the time of deletion, and each one can be restored from there.
- **AC-13**: Adding a product to a store that already holds a soft deleted copy of it restores that copy instead of failing.
- **AC-14**: A deleted store product cannot be added to a cart. The request is refused with a clear error.
- **AC-15**: Every product delete and every product restore writes an audit log entry and ages the cached product list for that store so the next read is fresh.
- **AC-16**: Historical records are untouched. Past sales, receipts, stock movements and audit entries keep the employee names and the product names they recorded, and the deleted employee and the deleted product still show up there.
- **AC-17**: Platform admin behaviour does not change. Platform admins do not edit tenant employees, and their tenant user views and counts keep working.

## Options considered

### Option 1: Keep the hard delete

Delete the rows for good, exactly as the code does now.

**Pros**:
- No new columns, no new indexes, no migration.
- No filters to add, so no risk of a read path forgetting the new rule.

**Cons**:
- History loses the person and the product. Sales and receipts point at ids that resolve to nothing.
- There is no way back. A mistaken delete is permanent.
- The stock quantity is destroyed.
- The email address can only be reused because the row vanished, which is the same accident that loses the history.

### Option 2: Soft delete in place with a status marker and a timestamp, plus a restore path

Keep the row, mark it deleted, hide it from live reads, and offer a restore that puts it back.

**Pros**:
- History and references stay whole.
- Restore is cheap, because nothing was copied anywhere.
- It matches the pattern the tenant already uses for stores (`status` set to `deleted`).
- The quantity survives on the product, so restore returns the same stock.

**Cons**:
- Every read path that should hide a deleted row needs a filter. A missed filter leaks a deleted row to a screen.
- A status column stops being a single purpose field, so the "is this live" question has to be asked consistently.
- A unique email index has to become partial, so the database rule no longer matches the old one.

### Option 3: Archive tables

Copy the row into a dedicated archive table on delete and remove it from the live table.

**Pros**:
- Live tables stay clean, so live reads need no new filters.
- The archive is a complete frozen snapshot, including fields that later change.

**Cons**:
- Two copies of the data, so two places to keep in step and two places to protect under row level security.
- Restoring means copying back, and the copy can drift from what the user expects.
- Every table that references a user or a product still needs its foreign key to survive, so the live row cannot actually disappear in many cases anyway.

### Option 4: Tenant wide product delete

Deleting a product removes it from every store of the tenant by marking the catalog product deleted.

**Pros**:
- One marker, one filter in the catalog reads.
- Matches the wording the web dialog already used.

**Cons**:
- The merchant cannot remove one shelf item without wiping it from every branch. A regional pricing difference or a seasonal line makes this wrong often.
- The engineer chose store scoped instead, so this option is not taken.

## Decision

**Chosen option**: Option 2: Soft delete in place with a status marker and a timestamp, plus a restore path.

A tenant employee and a store product are both marked deleted in place, hidden from every live read, and can be restored with one call. Employee deletes are tenant wide because an employee belongs to the tenant. Product deletes are store scoped because a product belongs to a store within the tenant.

**Implementation skills**: `sqlalchemy-alembic-expert-best-practices-code-review` (`local`, `~/.agents/skills/sqlalchemy-alembic-expert-best-practices-code-review/`)

## Rationale

The forces in the Context point at one answer. The tenant already soft deletes stores, so the same shape on users and store products keeps one pattern across the codebase instead of three. The soft delete also keeps the references that the hard delete breaks, and the sales, receipt and audit history of a tenant is exactly the kind of record that a growing business is asked to produce later.

Option 3 was rejected because the live rows cannot really disappear. Sales rows, receipts and audit entries point at users and products, and the foreign keys on those tables mean the live row has to stay for the history to resolve. Copying to an archive would add a second copy of personal data to protect for no gain.

On the product side, the store scoped rule follows from the way products are actually used. The catalog product is shared across stores while price, quantity and availability are per store, so removal is a store decision. The tenant wide rule was available and was turned down.

On the email address, the global unique index on `users.email` is replaced by a partial unique index that only covers live rows. That is the standard way to free an identifier in PostgreSQL, and it keeps the rule in the database rather than in application code that two different call sites would have to remember.

The one real risk of the chosen option is a read path that forgets the filter and shows a deleted row. The build plan therefore puts a single helper next to each model and names every read path that has to change, and the test suite covers the list, cart, scan and report paths rather than only the delete call.

## Feature design

**Data model sketch**:

| Table | Field | Type | Null | Notes |
|---|---|---|---|---|
| `users` | `status` | `varchar(30)` | no | existing. New value `deleted` joins `pending`, `active`, `inactive`, `suspended`. |
| `users` | `deleted_at` | `timestamptz` | yes | new. Set on delete, cleared on restore. |
| `store_products` | `status` | `varchar(30)` | no | existing. New value `deleted` joins `active`, `inactive`, `discontinued`. |
| `store_products` | `deleted_at` | `timestamptz` | yes | new. Set on delete, cleared on restore. |
| `stock_balances` | `deleted_at` | `timestamptz` | yes | new. Set on delete, cleared on restore. The quantity column is left as it was. |

Relationships and constraints:

- `users.tenant_id` is the tenant scope. The unique index `ix_users_email` (globally unique) is dropped and replaced by `uq_users_email_live` on `users (email)` with the predicate `status <> 'deleted'`. The plain index `ix_users_email` stays for the lookup by email.
- `store_products` keeps `uq_store_product (store_id, product_id)`. A soft deleted row still holds that slot, so the same product cannot be added to the same store twice. Adding it again restores it.
- `stock_balances` keeps `uq_stock_balance_tenant_store_product (tenant_id, store_id, product_id)`. The soft deleted row still holds that slot too, so the quantity is never duplicated on restore.
- `catalog.products` is not changed. A store scoped delete never touches the catalog row.
- No foreign key points at `users` or `products` with a cascade that could fire on a soft delete, because a soft delete does not remove rows.

**State transitions**:

Employee:
- `active` or `pending` or `inactive` or `suspended` becomes `deleted` on delete. Every source state is allowed.
- `deleted` becomes `active` on restore. The previous status is not remembered, because restore is an explicit decision to bring the person back to work.
- `deleted` is terminal for every other action. Editing, assigning roles and changing status are refused while the row is deleted.

Store product:
- `active` becomes `deleted` on delete. The quantity on the matching stock row is preserved.
- `deleted` becomes `active` on restore. The stock row comes back with the quantity it had.
- A catalog product can sit in several stores at once, so each store carries its own state. Deleting from one store does not touch another.

**API surface**:

| Endpoint | Method | Key inputs | Key outputs | Auth | Key errors |
|---|---|---|---|---|---|
| `/auth/employees` | GET | `include_deleted: bool = false` | list of employees with `deleted` and `deleted_at` | bearer, `employees:read` | none |
| `/auth/employees/{user_id}` | DELETE | path id | `deleted: true`, `deleted_at` | bearer, `employees:delete` | 400 self delete, 400 last owner delete, 404 not in tenant |
| `/auth/employees/{user_id}/restore` | POST | path id | `id`, `status`, `deleted_at` | bearer, `employees:delete` | 404 not in tenant, 409 email now taken |
| `/inventory/{store_id}/products` | GET | `include_deleted: bool = false` | list of store products with `deleted` and `deleted_at` | bearer, `inventory:read` | 400 invalid store id |
| `/inventory/{store_id}/products/{product_id}` | DELETE | path ids | `success: true`, `deleted: true` | bearer, `inventory:write` | 404 not in this store, 409 reserved stock |
| `/inventory/{store_id}/products/{product_id}/restore` | POST | path ids | `success: true`, `restored: true` | bearer, `inventory:write` | 404 not in this store |

The existing `PATCH /auth/employees/{user_id}` and `PATCH /auth/employees/{user_id}/status` routes are refused for a deleted employee with a 400 that says the employee is deleted.

**Value sourcing**:

| Action | Value produced / displayed | Source |
|---|---|---|
| Delete employee | `deleted_at` | server clock at the moment of the delete, written to `users.deleted_at` |
| Delete employee | `deleted` flag on a list item | derived from `users.status = 'deleted'` |
| Delete employee | actor for the audit entry | `ctx.user.user_id` from the bearer token |
| Delete employee | employee for the audit entry | the path `user_id`, resolved inside the tenant |
| Delete employee | refusal for self delete | `ctx.user.user_id` compared with the path `user_id` |
| Delete employee | refusal for last owner | the count of live users holding the `owner` role in the tenant |
| Delete product | `deleted_at` | server clock at the moment of the delete, written to `store_products.deleted_at` and `stock_balances.deleted_at` |
| Delete product | preserved quantity | the existing `stock_balances.qty` column, left untouched |
| Delete product | refusal for reserved stock | the existing `stock_balances.reserved_qty` column |
| Delete product | tenant and store scope | `ctx.user.business_id` and the path `store_id` |
| Restore employee | restored status | fixed value `active`, decided in this spec |
| Restore employee | email conflict | the `uq_users_email_live` index and the live user rows in the tenant |
| Restore product | restored quantity | the existing `stock_balances.qty` column, unchanged since the delete |
| List employees | `include_deleted` | query parameter on `GET /auth/employees` |
| List products | `include_deleted` | query parameter on `GET /inventory/{store_id}/products` |
| List deleted rows | the time of deletion | `users.deleted_at` and `store_products.deleted_at` |
| Plan quota | live employee count | `count_tenant_users` filtered on `users.status <> 'deleted'` |

**Key invariants**:

- A deleted user row is never removed from the database.
- A live user email is unique across every tenant. A deleted user email is free.
- A deleted employee holds no session and cannot obtain one.
- A deleted employee never counts against the tenant user quota.
- A soft deleted store product and its stock row are always in the same state. Delete writes both, restore clears both.
- A store product that is soft deleted in one store says nothing about that product in another store.
- The catalog product row is never changed by a store scoped delete.
- The quantity on a soft deleted stock row is never changed by the delete.
- Every read that shows a live employee list or a live store product list excludes deleted rows.
- Every delete and every restore writes exactly one audit entry.

**Security model**:

- Employee delete and restore need the tenant permission `employees:delete`. Employee reads need `employees:read`.
- Product delete and restore need the tenant permission `inventory:write`. Product reads need `inventory:read`.
- Every route is tenant scoped. The tenant comes from the bearer token, never from a request body, so one tenant can never delete or restore another tenant's employee or product.
- A deleted employee cannot act, because the login path refuses the account and the session check refuses a deleted user on every request.
- Platform admins keep exactly the platform powers they had. They do not gain any tenant employee delete or restore, and the tenant routes refuse a platform token.
- The auth audit log is the security trail for employee changes. Product deletes are recorded in the same log with the actor and the store.

**Critical test scenarios** (each maps to an acceptance criterion in ## Requirements):
- Happy path: a tenant owner deletes an employee, the employee disappears from the live list, the sign in fails, the email is free, the owner restores the employee and the employee signs in again with the same roles. Verifies **AC-1**, **AC-2**, **AC-4**, **AC-5**, **AC-6**.
- Happy path: a store manager deletes a product from one store, the product leaves that store's list and the other store keeps it, then the manager restores it and the original quantity is back. Verifies **AC-9**, **AC-10**, **AC-12**.
- Failure case: the manager deletes a product that has reserved stock, the request is refused with a conflict and the product stays live with its quantity. Verifies **AC-11**.
- Failure case: the employee address is taken by a new employee while the old one is deleted, so the restore is refused with a conflict and the deleted row is still deleted. Verifies **AC-6**.
- Failure case: the owner tries to delete their own account, and tries to delete the only other owner. Both are refused with a clear message and nothing changes. Verifies **AC-7**.
- Auth/permission: a tenant member without `employees:delete` receives a forbidden response from the delete and restore routes. A platform admin token receives a forbidden response from the tenant routes. Verifies **AC-17**.
- Edge case: adding a product to a store that still holds the soft deleted copy restores it and does not create a second row or a second quantity. Verifies **AC-13**.
- Edge case: a deleted store product is scanned and then added to a cart. The scan finds nothing and the cart refuses the line. Verifies **AC-14**.

## Build plan

The project default build approach is Tracer Bullet, meaning a thin path that runs through the database, the API and the screen is proven first and then widened. This feature has two subjects (an employee and a store product) and each one is a thin path on its own, so the plan proves the employee path end to end first, then the product path end to end, then widens both with the filters on the remaining read paths and the two clients. The migration lands in the first slice because both subjects need it.

1. Migration for the confirmed data model. Add `users.deleted_at`, `store_products.deleted_at` and `stock_balances.deleted_at`. Drop the global unique index `ix_users_email` and create the partial unique index `uq_users_email_live` on `email` where `status <> 'deleted'`, keeping a plain index on `email` for the lookup. The index swap runs inside the migration transaction, so the database never has a moment without an email index. Satisfies **AC-1**, **AC-4**.
2. Model changes for the three new columns and the new `deleted` status value on `users` and `store_products`, with the plain index on `users.email` declared and the partial unique index declared on the model so autogenerate stays in step. Satisfies **AC-1**, **AC-4**, **AC-10**.
3. Employee delete in the backend. `delete_employee` in `app/common/auth_service.py` stops deleting the row. It sets `status` to `deleted` and `deleted_at` to the server clock, revokes every session for that user, and writes an audit entry with the actor. The route keeps its permission and returns the deletion timestamp. Satisfies **AC-1**, **AC-2**, **AC-8**.
4. Employee restore in the backend. A new `restore_employee` in `app/common/auth_service.py` and a new route set the status back to `active` and clear `deleted_at`. The restore refuses when a live user already holds the email, and the refusal leaves the row deleted. Satisfies **AC-6**.
5. The guard rails around employee delete and restore. The delete refuses the caller's own account and refuses the last live owner of the tenant. Every other employee action (edit, role assignment, status change) is refused for a deleted employee. Satisfies **AC-7**.
6. The login and session paths refuse a deleted employee. The login service refuses the account before a token is minted, and every authenticated request checks that the user is not deleted, so a token that was already issued stops working. The per request check follows the pattern the tenant suspension guard already uses, with the user status cached in Redis under `sf:user:status:{user_id}` and busted on delete and on restore. Satisfies **AC-2**.
7. The live employee list excludes deleted employees, the quota count excludes them, the email uniqueness checks in the create and update paths only look at live users, and the list carries the `deleted` and `deleted_at` fields. Satisfies **AC-3**, **AC-4**, **AC-5**.
8. Employee delete and restore on the web console. The employees page gains a Deleted tab, the delete action asks for confirmation and names the employee, the deleted rows show the time of deletion, and each row offers a Restore action. The existing delete button on the live rows calls the new soft delete. Satisfies **AC-1**, **AC-5**, **AC-6**, **AC-8**.
9. Employee delete and restore on the mobile app. The employee sheet gains a delete action with a confirmation, and the staff screen gains a deleted section that lists the deleted employees with a Restore action. Satisfies **AC-1**, **AC-5**, **AC-6**.
10. Store product delete in the backend. `delete_store_product` in `app/common/bridge.py` stops deleting rows. It marks the store product deleted, marks the matching stock row deleted without touching the quantity, refuses a product that has reserved stock, writes an audit entry with the actor and the store, and ages the cached product list for that store. Satisfies **AC-9**, **AC-10**, **AC-11**, **AC-15**.
11. Store product restore in the backend. A new bridge function and a new route clear both deleted markers and age the cached product list for that store. Adding a product to a store that still holds the soft deleted copy restores it instead of failing. Satisfies **AC-10**, **AC-12**, **AC-13**.
12. The live store product list hides deleted rows and carries the `deleted` and `deleted_at` fields. The list of store products in the stores repository, the per store product count used for the plan cap, and the store lookup for a single product all exclude the deleted rows. Satisfies **AC-9**, **AC-12**.
13. The other reads that must hide a deleted store product. The stock list, the stock reports, the scan lookup, the cart add path and the checkout product lookup all exclude a deleted store product or a deleted stock row. Satisfies **AC-9**, **AC-14**.
14. Store product delete and restore on the web console. The store products table gains a Deleted tab, the delete dialog stops saying the product is removed from all stores and says it is removed from this store, the deleted rows show the time of deletion, and each row offers a Restore action. Satisfies **AC-9**, **AC-12**, **AC-16**.
15. Store product delete and restore on the mobile app. The product detail screen gains a delete action with a confirmation, and the inventory list gains a deleted section that lists the deleted products with a Restore action. The mobile helper that called a route which does not exist is pointed at the real route. Satisfies **AC-9**, **AC-12**.
16. Regression coverage for both subjects. Tests cover the delete, the restore, the refusals, the login refusal, the quota count, the email reuse, the list filters, the cart refusal, the audit entries and the history that stays intact. Satisfies **AC-1**, **AC-2**, **AC-3**, **AC-4**, **AC-5**, **AC-6**, **AC-7**, **AC-8**, **AC-9**, **AC-10**, **AC-11**, **AC-12**, **AC-13**, **AC-14**, **AC-15**, **AC-16**, **AC-17**.

## Consequences

**Positive**:
- An employee or a product can be removed and brought back, so a mistake is no longer permanent.
- History stays whole. Sales, receipts and audit entries keep the names they recorded.
- The quantity of a deleted product survives, so restoring it costs nothing.
- A removed employee stops costing a seat on the tenant plan.
- The email address of a removed employee is free, so the same person can be added again.
- The tenant does not have to think about hard delete at all. One pattern now covers stores, employees and products.

**Negative / tradeoffs**:
- Every live read has to remember the new rule. A read path that misses it shows a deleted row. This is the main ongoing cost of the chosen option, and the reason the build plan names each read path.
- The `users.email` uniqueness rule is now a partial index rather than a plain unique index. Application code that checks for a duplicate email has to filter on the status too, and a direct database insert that ignores the rule can create two live users with one address if it names the wrong index.
- The `status` column on `users` and `store_products` now carries a value that means "removed" rather than "not in use". Code that switches on the status has to know that.
- Deleted rows accumulate. There is no purge job, so a tenant that deletes many employees keeps those rows and their audit history.
- The delete is not a transaction across the identity database and the inventory database, because this project runs several service databases against one Postgres instance. Each step commits on its own, so a failure between the store product write and the stock row write leaves the two out of step. The restore path repairs that, and the invariant check in the build makes the delete write the stock row first so that a partial failure leaves the product hidden rather than visible without a quantity.

**Neutral**:
- The migration adds three nullable timestamp columns and one index change. No data is rewritten.
- Platform admin screens see a new `deleted` status on a tenant user. They are not changed, but the value is now possible.
- The web copy for the product delete changes from "This will remove it from all stores" to the store scoped truth.

## Follow-up

- [ ] Consider a purge job that removes deleted employees and deleted store products after a long retention window. It is deliberately out of scope here because the retention period is a business decision with a compliance flavour.
- [x] The tenant scope file `docs/scope/scope.md` has no row for this feature. Enrol one so the lifecycle of the work is tracked alongside the other features.
