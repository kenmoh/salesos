---
sessionId: session-261213-094957-ueik
---

# Requirements

### Goal
Move tenant billing checkout from Flutterwave to Paystack for plan upgrades, accrued billing debt settlement, and wallet funding.

### Scope
- Use `BILLING_PAYMENT_PROVIDER` to select `paystack` or `flutterwave` for new plan-upgrade, accrued billing debt settlement, and wallet-funding links; default to `paystack`.
- Leave wallet-based recurring billing, POS checkout, and subaccount management on their current implementations.
- Use all payment channels enabled in the Paystack account when Paystack is selected.
- Do not preserve Flutterwave billing links created before this migration; the service is not in production. After migration, pending intents continue to settle through the provider recorded on them, even if the setting changes.
- Add `BILLING_PAYMENT_PROVIDER` and the Paystack API and webhook signing settings used by the application to `.env.example`. Keep Flutterwave settings because other flows and the optional billing provider still depend on them.
- Keep the dashboard webhook endpoint separate from the browser callback page; reuse the existing payment status page for checkout redirects.
- Show pending tenant billing intents in the mobile billing screen, allow checkout links to be reopened, and refresh payment data when returning from checkout.
- Allow tenants to apply their existing wallet balance toward accrued transaction debt without using an external checkout.

### Acceptance Criteria
- Each in-scope billing flow creates a checkout link through the configured provider and stores its reference, URL, and provider marker against its existing payment intent.
- A payment is settled only after the selected provider's signature and verified transaction status, reference, amount, and currency match the pending intent. Verify Paystack's timestamped `Paystack-Signature` with `PAYSTACK_WEBHOOK_SIGNING_SECRET` and retain the deprecated signature check with `PAYSTACK_SECRET_KEY` during migration.
- Paystack redirects using its `reference` query parameter to the existing payment callback page, which presents the payment status.
- Changing the configured provider affects new links only; pending intents settle through their recorded provider.
- Successful events settle the matching plan upgrade, debt, or wallet intent once; repeated events do not repeat the effect.
- Failed, invalid, mismatched, or duplicate events do not apply a billing change.
- Existing wallet renewal behavior and out-of-scope Flutterwave flows continue to work.
- Mobile users can view pending plan-upgrade, debt-settlement, and wallet-funding intents and reopen their checkout links.
- Wallet-funded debt settlement updates the wallet and outstanding transaction debt together, and never applies more than the available wallet balance or debt owed.
- Tenants can trigger wallet debt settlement from both web and mobile billing screens and see the updated debt and wallet balance.

# Technical Design

### Current Implementation
`app/billing/routes.py` creates plan-upgrade intents and calls `app/common/flutterwave_service.py`. `app/billing/invoices.py` creates accrued-debt settlement and wallet-funding intents, also using Flutterwave. The typed intent settlement functions in `app/common/bridge.py` handle plan upgrades, billing settlements, and wallet funding. `app/payments/routes.py` owns the Flutterwave webhook, while `app/core/config.py` and `.env.example` define the current provider configuration. Existing tests include webhook routing in `tests/test_api_routes.py` and debt settlement behavior in `tests/test_billing_settlement.py`.

`PaymentIntent` already stores the reference, checkout URL, amount, currency, status, and metadata. `WebhookLog` provides the existing event deduplication pattern, so no database schema change is expected.

### Key Decisions
- Add a dedicated Paystack service alongside the existing Flutterwave service; do not introduce a provider abstraction for this scoped migration.
- Use a provider selector for one-time tenant billing checkout, with Paystack as the default and Flutterwave available as an alternative. Recurring billing remains wallet-based, and POS and subaccount flows remain on Flutterwave.
- Leave checkout channels unrestricted in the initialization request so Paystack uses the channels enabled on the account.
- Add `PAYSTACK_SECRET_KEY`, `PAYSTACK_BASE_URL`, `PAYSTACK_WEBHOOK_SIGNING_SECRET`, and `BILLING_PAYMENT_PROVIDER` to configuration and `.env.example`. Use the API secret for Paystack requests and the webhook signing secret for current timestamped signatures; retain the API secret for deprecated signature verification.
- Retire pending Flutterwave billing intents created before this migration; provider-tagged intents created after cutover remain verifiable through their recorded provider.

### Proposed Changes
Add the Paystack service using the asynchronous HTTP client pattern in `app/common/flutterwave_service.py`. It will initialize hosted transactions, verify transaction references, and validate Paystack webhook signatures. Convert NGN amounts to Paystack's minor currency unit for requests, then compare verified amount and currency against the intent before settlement.

Route only plan-upgrade, debt-settlement, and wallet-funding link creation through the selected provider. Add a Paystack webhook endpoint alongside the existing Flutterwave route; after signature and transaction verification, reuse the typed settlement functions in `app/common/bridge.py`. Preserve event deduplication and avoid marking an intent complete when transaction verification fails. Record the provider on each intent so a later setting change does not change how an existing link is verified. Keep the dashboard webhook URL distinct from the existing browser callback page, which must recognize Paystack's `reference` redirect parameter.

Expose an authenticated tenant action to apply the existing wallet balance to accrued transaction debt immediately. Lock the tenant's wallet and subscription while applying the payment, reuse the existing wallet debt payment ledger operation, and return the amount applied with the remaining debt and wallet balance. Add the action to the web and mobile billing screens and refresh their billing queries after success.

### Data Models / Contracts
- Reuse `PaymentIntent.gateway_reference`, `authorization_url`, `amount`, `currency`, `status`, and `intent_metadata`; include a Paystack provider marker in metadata for billing intents.
- Use the provider marker to route pending billing intents through the provider that created their checkout link.
- Reuse webhook event logging for Paystack event IDs and event types. No new table or migration is planned.
- Expose the Paystack webhook at `/api/v1/webhook/paystack`, following the current `webhook_router` mounting convention.
- Use `/api/v1/payment/callback` for the browser redirect and retain the existing HTML payment status page.

### Architecture Diagram
```mermaid
graph LR
 A[Billing routes] --> S[Provider setting]
 S --> B[Paystack or Flutterwave service]
 B --> C[Selected hosted checkout]
 C --> D[Provider webhook]
 C --> P[Browser callback page]
 D --> E[Signature and transaction verification]
 E --> F[Existing intent settlement]
 F --> G[Plan, debt, wallet]
 H[POS and subaccounts] --> I[Flutterwave service]
```

### File Structure
- Add `app/common/paystack_service.py` for Paystack transaction initialization, verification, and signature validation.
- Modify `app/core/config.py` and `.env.example` for Paystack settings, webhook signing, the billing provider selector, and production configuration validation.
- Modify `app/billing/routes.py` and `app/billing/invoices.py` to create Paystack links for the in-scope intents.
- Modify `app/payments/routes.py` to register and process the Paystack webhook while retaining the Flutterwave webhook.
- Extend `tests/test_api_routes.py`, `tests/test_billing.py`, `tests/test_billing_settlement.py`, and `tests/test_config_production_validation.py` for the provider and migration behavior.
- Modify `sell_moh_app/src/api/billing.ts` and `sell_moh_app/src/app/(tabs)/(more)/billing.tsx` to fetch and display pending billing intents in the established mobile billing style.
- Modify `app/billing/routes.py`, `app/billing/schemas.py`, and `app/billing/invoices.py` to support immediate tenant wallet debt settlement.
- Modify the tenant billing API, query hooks, and page in `sellmoh-admin` and the billing API and screen in `sell_moh_app` to expose wallet debt settlement.

# Testing

### Validation Approach
Use the existing pytest and async route-test patterns. Mock Paystack HTTP responses and webhook payloads so checks do not require live credentials or provider calls.

### Key Scenarios
- Paystack initialization uses the expected reference, NGN currency conversion, metadata, callback, and unrestricted account-enabled channels.
- Plan-upgrade, debt-settlement, and wallet-funding routes store the returned link and reference on the existing intent.
- A valid signed event with a successfully verified transaction and matching intent settles the correct billing flow once.
- A repeated event is acknowledged without repeating the plan change, debt reduction, or wallet credit.
- Production configuration requires the Paystack secret while retaining Flutterwave validation for the still-active POS and subaccount paths.

### Edge Cases
- Reject invalid signatures, non-successful transaction status, reference mismatch, amount mismatch, and currency mismatch without settling the intent.
- Confirm failed events do not credit wallets, clear debt, or activate plans.
- Confirm current wallet-based renewal and Flutterwave webhook tests remain valid.
- Confirm the mobile screen loads pending intents, opens a selected checkout link, and refreshes billing data after returning to the app.
- Confirm wallet debt settlement applies only available funds, records the wallet transaction and debt ledger entry, and refreshes both billing screens.

# Delivery Steps

### ✓ Step 1: Add Paystack client and configuration
The application can initialize and verify Paystack transactions using documented configuration values.
- Add `app/common/paystack_service.py` following the asynchronous provider client pattern in `app/common/flutterwave_service.py`.
- Implement hosted transaction initialization, transaction verification, and webhook signature validation, including NGN minor-unit conversion.
- Add `PAYSTACK_SECRET_KEY` and `PAYSTACK_BASE_URL` to `app/core/config.py` and `.env.example`.
- Extend production settings validation and `tests/test_config_production_validation.py`; keep Flutterwave requirements for existing POS and subaccount flows.

### ✓ Step 2: Switch tenant billing link creation
Plan upgrades, debt settlement, and wallet funding create Paystack hosted checkout links while unrelated payment paths remain unchanged.
- Replace Flutterwave link calls in `app/billing/routes.py` and `app/billing/invoices.py` for the three in-scope billing flows.
- Reuse `PaymentIntent` fields for the Paystack reference, authorization URL, and provider metadata; do not add a schema migration.
- Leave recurring wallet billing, POS checkout, and subaccount management on their current paths.
- Add or update billing tests to verify request fields, link persistence, and amount conversion; treat existing nonproduction Flutterwave billing intents as replaceable.

### ✓ Step 3: Verify and settle Paystack billing events
A valid Paystack event settles its matching Paystack billing intent once, and invalid or mismatched transactions have no billing effect.
- Add `/api/v1/webhook/paystack` handling in `app/payments/routes.py` while retaining the existing Flutterwave webhook.
- Validate the signature and fetch the transaction from Paystack before invoking the typed settlement functions in `app/common/bridge.py`.
- Check successful status, reference, NGN currency, and amount against the pending intent before completing settlement.
- Reuse webhook deduplication and extend `tests/test_api_routes.py`, `tests/test_billing_settlement.py`, and `tests/test_billing.py` for valid, failed, mismatched, and repeated events.

### ✓ Step 4: Add selectable billing provider
New billing links use the configured provider, while pending intents continue through the provider that created them.
- Add `BILLING_PAYMENT_PROVIDER` to `app/core/config.py` and `.env.example`, accepting `paystack` or `flutterwave` and defaulting to `paystack`.
- Add `PAYSTACK_WEBHOOK_SIGNING_SECRET` to configuration and production validation; verify timestamped `Paystack-Signature` headers and keep the deprecated `X-Paystack-Signature` fallback.
- Route new plan-upgrade, debt-settlement, and wallet-funding link creation through the selected provider; retain unrestricted Paystack channels.
- Keep provider metadata on each intent and dispatch settlement only through its recorded provider, including plan-upgrade reconciliation.
- Extend billing, webhook, and production configuration tests for provider selection, changing the setting with pending intents, and both provider paths.

### ✓ Step 5: Use the payment status callback
Paystack uses the configured callback URL to return customers to the existing payment status page, while its dashboard webhook remains a separate server endpoint.
- Keep `/api/v1/webhook/paystack` as the dashboard webhook URL and return an acknowledgement response from it.
- Expose `APP_CALLBACK_URL` in configuration and `.env.example`, pointing to the browser callback route.
- Update the existing `/api/v1/payment/callback` route to accept Paystack's `reference` redirect parameter and find the matching intent.
- Render the existing HTML payment status page using the provider and intent status without treating the browser redirect as payment confirmation.
- Add tests for Paystack redirects, status rendering, and missing or unknown references.

### ✓ Step 6: Show pending billing payments in mobile
Mobile users can see outstanding billing checkout intents and reopen a link, with payment data refreshed when they return from the provider.
- Add typed mobile API access to `/billing/pending-payments`.
- Display pending plan-upgrade, debt-settlement, and wallet-funding intents using the existing mobile billing screen styles.
- Provide a continue action for available checkout URLs and loading, error, and empty states.
- Refresh pending payments and relevant billing data when the app returns from external checkout.
- Validate with the mobile app's typecheck or lint command and focused interaction checks.

### * Step 7: Settle transaction debt from wallet balance
Tenants can use their existing wallet funds to reduce accrued transaction debt on demand from web or mobile without starting an external payment.
- Add a tenant scoped endpoint that applies available wallet funds to outstanding transaction debt using the existing billing and wallet records.
- Add an action to the web and mobile billing screens, and refresh the displayed debt and wallet balance after settlement.
- Keep wallet debit and debt reduction atomic, prevent balances below zero, and retain the existing external debt settlement flow.
- Cover full settlement, partial settlement, insufficient wallet balance, no outstanding debt, and repeated requests with focused tests.