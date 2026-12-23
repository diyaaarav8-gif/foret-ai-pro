# OTC broker integration assessment — AvaTrade / AvaOptions

Last reviewed: 2026-12-23

## Product fit
AvaTrade's Nigeria-facing website describes FX Options, and its published FX-options conditions describe European-style vanilla options, expiry conventions and option spreads. AvaTrade's help centre says its options are OTC and not exchange-traded. This makes AvaOptions a strong candidate for manual trading by an eligible Nigerian customer.

Official references:
- https://www.avatrade.ng/trading-info/financial-instruments-index/fxoptions
- https://www.avatrade.ng/forex/what-are-vanilla-options
- https://support.avatrade.com/hc/en-us/articles/360001760112-What-are-the-differences-between-your-tradable-instruments-and-exchange-traded-options
- https://support.avatrade.com/hc/en-us/articles/360017588538-Does-AvaTrade-accept-traders-worldwide

## Important integration restriction
AvaTrade's published terms state that connecting platforms via a gateway or API requires written approval from AvaTrade. The project must not reverse-engineer private endpoints, scrape authenticated pages, automate browser clicks, or connect an account until written permission and technical documentation are obtained.

Official reference:
- https://academy.avatrade.com/terms

## Current implementation decision
- Treat AvaOptions as a candidate manual execution platform for eligible Nigerian customers.
- Do not claim a public AvaOptions trading API exists.
- Keep the broker adapter absent and automatic execution disabled.
- Request written confirmation from AvaTrade about:
  1. Nigerian resident eligibility for an AvaOptions account specifically (not merely a general AvaTrade account).
  2. Which contracting legal entity will hold the account.
  3. Whether FX options are enabled for that entity and customer classification.
  4. Whether an official API, FIX, or other approved integration exists for AvaOptions.
  5. Whether contract-level streaming bid/ask, implied volatility, Greeks, expiry and account/order endpoints are available.
  6. API permissions, rate limits, test environment, fees and market-data redistribution rights.

## Data and execution boundary
AvaTrade's FX-options spread table and contract conditions are useful product documentation but are not a substitute for an authorised live API feed. The application must not infer an option premium from spot FX prices or label a theoretical price as a live broker quote.

If API approval is not granted, FOREX OPTIONS AI PRO will remain a separate signal and paper-trading application; users will open AvaOptions independently to place their own trades.
