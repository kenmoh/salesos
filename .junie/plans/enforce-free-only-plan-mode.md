---
sessionId: session-261217-141447-17w6
---

# Requirements

### Overview & Goals
Complete the existing free-only switch so platform super admins can control whether tenants may select paid plans. When enabled, paid options stay visible but are grayed out and unavailable; the free plan remains selectable.

### Scope
- Reuse the existing `free_only_mode` switch on the platform billing page.
- Keep new tenants on the free plan. `app/billing/subscriptions.py` already assigns that plan when creating a subscription.
- Block paid plan changes, upgrade quotes, and new checkout requests while the switch is enabled, including direct API calls.
- Keep existing subscriptions and already-issued valid checkout flows under their current terms. Do not change payment providers, settlement behavior, or subscription lifecycle rules.
- When the switch is disabled, restore paid plan selection and checkout behavior.

### Acceptance Criteria
- Paid plans remain listed but appear disabled in tenant billing when free-only mode is on; free remains available.
- The backend rejects requests targeting a paid plan while the mode is on, regardless of UI state.
- New tenants continue to receive the free plan.
- Existing paid subscriptions and already-issued valid checkout confirmations are not altered.
- Turning the switch off re-enables paid plan requests.

# Technical Design

### Current Implementation
- `sellmoh-admin/src/routes/_authenticated/admin.billing.tsx` already renders the super-admin-only switch and writes the audited `free_only_mode` platform setting.
- `PlatformSetting` in `app/platform/models.py` is a generic key/value store, so the switch needs no schema migration.
- `app/billing/routes.py` serves all active plans at `/pricing/plans` and currently returns only the annual discount from `/pricing/settings`. Tenant plan changes, quotes, and payments are handled by `tenant_change_plan`, `tenant_upgrade_quote`, and `tenant_upgrade_pay` in the same module.
- `app/billing/subscriptions.py:ensure_subscription` already creates new subscriptions on the `free` plan.
- `sellmoh-admin/src/hooks/use-billing.ts` already exposes `usePublicPricingSettings`; `sellmoh-admin/src/routes/_authenticated/billing.tsx` renders plan choices in the tenant billing page.

### Key Decision
Use `free_only_mode` as the single source of truth. The UI reflects it for clarity, while the billing API enforces it so bypassing or having stale UI state cannot initiate a paid plan change or checkout. Preserve existing behavior for active subscriptions and previously issued checkout confirmations, consistent with the current admin control's description and the request not to change payment flows.

### Proposed Changes
- In `app/billing/routes.py`, share a small setting reader between the public pricing settings endpoint and tenant billing endpoints. Treat a missing or invalid value as disabled, matching the existing admin UI default.
- Add `free_only_mode` to the public `/pricing/settings` response without filtering paid plans from `/pricing/plans`.
- Reject requests targeting non-free plans in `tenant_change_plan`, `tenant_upgrade_quote`, and `tenant_upgrade_pay` while the switch is on. Keep free-plan requests and all existing payment confirmation behavior unchanged.
- In `sellmoh-admin/src/routes/_authenticated/billing.tsx`, read the existing pricing settings hook and render paid plan choices as visibly disabled. Also prevent a previously selected paid target from enabling quote or pay actions while the mode is on.
- Update the response typing or API contract in `sellmoh-admin/src/hooks/use-billing.ts` as needed for the added setting field. Leave the existing admin switch and its super-admin access control in place.

### File Structure
- Modify `app/billing/routes.py` for public setting exposure and server-side request guards.
- Modify `tests/test_billing_routes.py` and, as needed, `tests/test_billing.py` for setting and route coverage and existing checkout regression coverage.
- Modify `sellmoh-admin/src/hooks/use-billing.ts` if response typing needs updating.
- Modify `sellmoh-admin/src/routes/_authenticated/billing.tsx` for disabled paid choices and guarded UI actions.
- Do not modify `app/billing/subscriptions.py` or add an Alembic migration; free-plan assignment and generic platform settings already support the requirement.

### Risks
The browser may have stale pricing settings, so disabled UI state is not a security boundary; all paid-target routes must check the setting server-side. The guard must target only paid plans and leave free-plan selection and already-issued checkout confirmation paths unchanged.

# Testing

### Validation Approach
- Add or update backend route tests for the setting being absent, enabled, and disabled.
- Verify enabled mode rejects paid plan change, quote, and pay requests, while a free plan remains allowed.
- Verify disabled mode preserves paid route behavior, including the existing configured-provider checkout test in `tests/test_billing.py`.
- Verify the public settings response includes `free_only_mode` and retains `annual_discount_pct`.
- Run the existing frontend lint and build scripts to validate the tenant billing page and its setting response type.
- Confirm `ensure_subscription` continues creating free subscriptions and no callback or settlement behavior changes.

# Delivery Steps

### ✓ Step 1: Expose free-only mode and enforce it in billing routes
The public pricing API exposes the switch and tenant billing endpoints reject paid plan requests when it is enabled.
- Add a shared `free_only_mode` reader in `app/billing/routes.py`, using the generic `PlatformSetting` value and treating a missing setting as disabled.
- Extend `/pricing/settings` with the boolean while continuing to return all active plans from `/pricing/plans`.
- Guard paid targets in `tenant_change_plan`, `tenant_upgrade_quote`, and `tenant_upgrade_pay`; allow the free plan and preserve existing checkout confirmation flows.
- Add route tests for enabled, disabled, missing-setting, and free-plan cases.

### ✓ Step 2: Show paid plans as disabled in tenant billing
The tenant billing page displays paid choices in a grayed-out, non-selectable state while free-only mode is on.
- Connect `sellmoh-admin/src/routes/_authenticated/billing.tsx` to the existing `usePublicPricingSettings` hook.
- Disable paid plan options without removing them from the displayed catalog, and prevent stale selected paid targets from enabling quote or pay actions.
- Update `sellmoh-admin/src/hooks/use-billing.ts` response typing if needed.
- Run the admin frontend lint and build scripts.

### ✓ Step 3: Verify existing free-plan and checkout behavior
Regression coverage confirms the switch does not alter free signup assignment, active subscriptions, or valid payment flows.
- Keep `app/billing/subscriptions.py:ensure_subscription` unchanged and verify newly created subscriptions still use the free plan.
- Retain and run the existing configured-provider checkout coverage in `tests/test_billing.py` with free-only mode disabled.
- Confirm no migration, payment callback, or settlement changes are introduced.