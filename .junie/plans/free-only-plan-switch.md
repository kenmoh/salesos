---
sessionId: session-261217-110938-1n9j
---

# Requirements

### Goal
Add a platform level switch to the billing area of the web admin at `/admin/billing`. It must not add controls to tenant screens.

### Behavior
- The switch is off when no setting exists, preserving current behavior until an admin enables it.
- When on, public plan listings show only the canonical `free` plan. Server side plan selection, paid quotes, and new paid checkout creation are blocked, including attempts made outside the UI.
- Existing paid subscriptions remain on their current terms. Do not downgrade them or alter normal renewals.
- Cancel pending changes to paid plans when free only mode is enabled, and prevent a paid pending change from being applied at renewal while the mode is on.
- Allow valid paid checkout intents created before the switch was enabled to finish and activate the purchased plan. Do not create new paid checkout intents while enabled.
- Turning the switch off restores the normal active plan list and paid plan selection without changing plan catalog records.
- Only admins authorized to update platform settings can change the switch. The change remains visible in platform settings history and audit logs.

### Out of Scope
- Tenant side controls or forced downgrades of current paid subscribers.
- Deactivating or rewriting paid plan records.

# Technical Design

### Current Implementation
- `app/billing/routes.py` contains the public plan listing and tenant plan change, quote, and payment routes.
- `app/billing/upgrade.py` provides shared plan resolution, quote construction, and immediate activation through `resolve_plan`, `build_quote`, and `apply_plan_upgrade`.
- `app/billing/subscriptions.py` stages plan changes in `pending_plan_id` and applies them at period rollover.
- The payment callback in `app/common/bridge.py` calls `apply_plan_upgrade`; it marks an intent completed before applying the plan, so already created checkout links need an explicit exception when the switch is enabled.
- `PlatformSetting` and `PlatformSettingHistory` in `app/platform/models.py` already store JSON encoded global values and their history. `GET /platform/settings` and `PATCH /platform/settings` in `app/platform/routes.py` provide access control, super admin writes, and audit logging.
- The requested admin surface is `C:\Users\kenne\Desktop\sellmoh-admin\src\routes\_authenticated\admin.billing.tsx`. It already uses billing permission checks and plan hooks from `src/hooks/use-billing.ts`.

### Key Decisions
- Reuse the existing platform setting with key `free_only_mode` and a JSON boolean value. Treat a missing setting as false; no database migration or plan catalog mutation is needed.
- Add one shared billing policy in `app/billing/policy.py`. Use it for plan visibility, new plan selections and checkout, shared activation paths, and subscription rollover rather than duplicating checks in individual routes.
- Use the existing `PlatformSetting.updated_at` as the enable boundary for honoring preexisting checkout intents, compared with `PaymentIntent.created_at`. Reject new paid attempts after that boundary while allowing valid earlier intents to complete through the webhook.
- Keep current paid subscriptions unchanged. On enable, clear staged changes targeting paid plans and retain a rollover guard so they cannot activate while free only mode is on.

### Data Models / Contracts
- Setting: `PlatformSetting(key="free_only_mode", value="true" | "false")`; the value is stored as JSON text. An absent key means false.
- The free plan is identified by its existing canonical `slug == "free"`; other active plans remain stored and unchanged.
- A checkout intent created before the setting's enable timestamp may complete through the existing callback. An intent created afterward cannot be created through the paid checkout flow.

### Proposed Changes
Add the control to the platform billing admin, backed by the existing settings read and update endpoints. The server policy filters public plan results and blocks paid plan changes, quotes, and checkout before a new payment intent is created. The shared upgrade service and webhook path also enforce the rule, with the preexisting intent exception. Enabling the switch clears staged paid plan changes; existing active subscriptions and normal renewals continue as they are.

### Architecture Diagram
```mermaid
graph LR
 A[Admin billing] --> S[Platform settings]
 P[Public pricing] --> G[Billing policy]
 T[Tenant plan routes] --> G
 W[Payment webhook] --> G
 R[Subscription rollover] --> G
 G --> U[Plan services]
 G --> D[Subscription state]
```

### File Structure
- Add `app/billing/policy.py` for the shared switch read and paid plan availability checks.
- Update `app/billing/routes.py`, `app/billing/upgrade.py`, `app/billing/subscriptions.py`, and `app/common/bridge.py` to enforce the policy and preserve valid pre-switch checkouts.
- Update `C:\Users\kenne\Desktop\sellmoh-admin\src\data\admin.ts` and `src/hooks/use-admin.ts` for platform setting operations, and `src/routes/_authenticated/admin.billing.tsx` for the switch UI. Reuse existing permission checks and mutation patterns.
- Add or extend focused tests in `tests/test_plan_upgrade.py`, `tests/test_billing.py`, and `tests/test_billing_routes.py`; add a focused bridge callback test if needed.

# Testing

### Validation Approach
- Verify the flag defaults to off when the setting is absent, persists through the existing platform settings API, and can be changed only by an authorized platform admin.
- Verify enabled mode lists only the free plan and rejects paid plan changes, quotes, and new checkout intents even when called directly through the backend.
- Verify existing paid subscriptions remain unchanged, staged paid changes are cleared or suppressed at rollover, and turning the switch off restores normal paid plan availability.
- Verify a valid intent created before the enable boundary completes through the webhook, while an intent created after it cannot be initiated.
- Run the relevant Python tests and the admin project's `npm run lint` and `npm run build` checks.

# Delivery Steps

### ✓ Step 1: Add the admin switch using platform settings
The platform billing page can read and change the free only setting, with the existing platform settings audit and authorization behavior.

- Extend `sellmoh-admin/src/data/admin.ts` and `src/hooks/use-admin.ts` with settings read and update operations using the existing `/platform/settings` endpoints.
- Add the switch to `src/routes/_authenticated/admin.billing.tsx` and restrict editing to admins permitted to update platform settings.
- Treat a missing setting as off and show loading, saving, and error states.
- Check the admin project with `npm run lint` and `npm run build`.

### * Step 2: Enforce free only mode across plan discovery and selection
When enabled, the server exposes only the free plan and rejects new paid plan selections and checkout attempts.

- Add `app/billing/policy.py` to read `free_only_mode` with an absent value defaulting to false and to check paid plan availability.
- Filter the public plan listing in `app/billing/routes.py` to the canonical `free` plan while enabled.
- Apply the shared policy to direct plan changes, paid quote and checkout routes, and shared plan activation logic in `app/billing/upgrade.py`.
- Add focused coverage in `tests/test_plan_upgrade.py` and `tests/test_billing_routes.py` for off mode, on mode, and direct backend attempts.

###   Step 3: Preserve subscription and preexisting checkout behavior
Enabling the switch leaves current subscribers intact, cancels pending paid changes, and lets valid earlier checkout payments complete safely.

- Clear staged paid plan changes when enabling free only mode and guard `apply_pending_plan` in `app/billing/subscriptions.py` against paid activation while enabled.
- In `app/common/bridge.py`, pass the payment intent creation time through the activation check so valid intents created before enablement can complete.
- Keep existing subscriptions and normal renewals unchanged, and ensure the switch off path restores paid plan availability without changing plan records.
- Add coverage in `tests/test_billing.py` and a focused payment callback test for pending changes and pre-switch versus post-switch intents.