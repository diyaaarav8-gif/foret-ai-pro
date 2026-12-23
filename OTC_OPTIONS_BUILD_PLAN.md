# FOREX OPTIONS AI PRO — OTC conversion

## Milestone 1: Safe options foundation (this branch)
- Add a provider-neutral OTC FX vanilla-options contract and quote model.
- Require contract-level bid/ask quotes with timezone-aware timestamps.
- Reject stale, malformed, mismatched and future-dated quotes.
- Add Garman-Kohlhagen theoretical pricing and Greeks.
- Keep theoretical model values clearly separate from executable provider quotes.
- Add user-visible automatic trading ON/OFF controls and an emergency disconnect; the ON action must remain blocked until a verified, approved broker adapter is installed.
- Enforce a strict maximum holding period of 300 seconds (five minutes), or earlier if the contract expires first. This is a holding-time cap, not a promise that a broker offers five-minute-expiry contracts.
- No broker credentials, live quote feed or order-submission code is included.

## Milestone 2: App integration
- Add database tables for OTC contracts, quote snapshots, option signals and
  paper-trade outcomes without deleting existing user/account data.
- Add authenticated API routes and dashboard pages for contract discovery,
  quote freshness, CALL/PUT analysis and signal history.
- Preserve existing authentication, admin, subscription and notification logic
  only after regression tests.

## Milestone 3: Provider verification
- Confirm an OTC FX-options provider accepts Nigerian residents.
- Confirm actual contract-level quotes, supported pairs, expiries, quote
  conventions, API availability, commercial terms and redistribution rights.
- Do not label sample or simulated quotes as live.
- Broker account connection and order APIs require written provider approval.

## Milestone 4: Broker-connected mode
- Add encrypted credential storage or broker OAuth where supported.
- Implement user-scoped broker sessions and permission checks.
- Require explicit user confirmation per order.
- Check quote freshness, spread, maximum premium, maximum loss, contract expiry, and the five-minute maximum holding deadline,
  duplicate orders and account limits before every order.
- Provide administrator and account-holder emergency disconnect controls.
- Automatic execution defaults OFF after restart, but the user can turn it ON or OFF whenever the approved broker integration is available. It must fail closed on restart,
  feed outage, broker disconnect, process error or failed risk check.

## Safety boundary
This repository milestone is software infrastructure, not a live trading
service. No real-money orders can be submitted until an approved provider
adapter is implemented, independently tested and explicitly enabled.
