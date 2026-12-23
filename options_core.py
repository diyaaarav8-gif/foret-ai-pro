"""OTC FX vanilla-options domain primitives.

This module deliberately does not invent option quotes or connect to a broker.
A provider adapter must supply timestamped contract-level bid/ask quotes before
an option can be considered tradable by the application.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from math import erf, exp, log, pi, sqrt
from typing import Protocol, Optional


@dataclass(frozen=True)
class FXOptionContract:
    contract_id: str
    provider: str
    underlying: str
    option_type: str  # CALL or PUT
    strike: float
    expiry: datetime
    notional: float
    quote_currency: str = "USD"

    def validate(self) -> None:
        if not self.contract_id.strip() or not self.provider.strip():
            raise ValueError("Contract and provider identifiers are required")
        if len(self.underlying.replace("/", "")) != 6:
            raise ValueError("Underlying must be a six-letter FX pair, e.g. EUR/USD")
        if self.option_type.upper() not in {"CALL", "PUT"}:
            raise ValueError("option_type must be CALL or PUT")
        if self.strike <= 0 or self.notional <= 0:
            raise ValueError("Strike and notional must be positive")
        if self.expiry.tzinfo is None:
            raise ValueError("Expiry must include a timezone")


@dataclass(frozen=True)
class FXOptionQuote:
    contract_id: str
    bid: float
    ask: float
    observed_at: datetime
    source: str

    def validate(self, max_age_seconds: int = 30,
                 now: Optional[datetime] = None) -> None:
        if self.bid < 0 or self.ask <= 0 or self.ask < self.bid:
            raise ValueError("Invalid option bid/ask quote")
        if self.observed_at.tzinfo is None:
            raise ValueError("Quote timestamp must include a timezone")
        if not self.source.strip():
            raise ValueError("Quote source is required")
        current = now or datetime.now(timezone.utc)
        age = (current - self.observed_at.astimezone(timezone.utc)).total_seconds()
        if age < -5:
            raise ValueError("Quote timestamp is in the future")
        if age > max_age_seconds:
            raise ValueError("Option quote is stale")


class OTCOptionsProvider(Protocol):
    """Contract-level provider interface; implementations require credentials."""

    @property
    def provider_name(self) -> str: ...

    def list_contracts(self, underlying: Optional[str] = None) -> list[FXOptionContract]: ...

    def get_quote(self, contract_id: str) -> FXOptionQuote: ...


def _normal_cdf(x: float) -> float:
    return 0.5 * (1.0 + erf(x / sqrt(2.0)))


def _normal_pdf(x: float) -> float:
    return exp(-0.5 * x * x) / sqrt(2.0 * pi)


def garman_kohlhagen(spot: float, strike: float, time_years: float,
                     domestic_rate: float, foreign_rate: float,
                     volatility: float, option_type: str) -> dict:
    """Return theoretical FX-option value and Greeks.

    Rates are annual continuously compounded decimals; volatility is annual
    decimal volatility. This is a model estimate, not an executable quote.
    Vega is reported for a 1.00 volatility change; theta is per calendar day.
    """
    if min(spot, strike, time_years, volatility) <= 0:
        raise ValueError("Spot, strike, time and volatility must be positive")
    kind = option_type.upper()
    if kind not in {"CALL", "PUT"}:
        raise ValueError("option_type must be CALL or PUT")

    root_t = sqrt(time_years)
    d1 = (log(spot / strike) +
          (domestic_rate - foreign_rate + 0.5 * volatility**2) * time_years) / (volatility * root_t)
    d2 = d1 - volatility * root_t
    df_d = exp(-domestic_rate * time_years)
    df_f = exp(-foreign_rate * time_years)
    pdf = _normal_pdf(d1)

    if kind == "CALL":
        price = spot * df_f * _normal_cdf(d1) - strike * df_d * _normal_cdf(d2)
        delta = df_f * _normal_cdf(d1)
        theta = (-(spot * df_f * pdf * volatility) / (2 * root_t)
                 + foreign_rate * spot * df_f * _normal_cdf(d1)
                 - domestic_rate * strike * df_d * _normal_cdf(d2)) / 365.0
    else:
        price = strike * df_d * _normal_cdf(-d2) - spot * df_f * _normal_cdf(-d1)
        delta = df_f * (_normal_cdf(d1) - 1.0)
        theta = (-(spot * df_f * pdf * volatility) / (2 * root_t)
                 - foreign_rate * spot * df_f * _normal_cdf(-d1)
                 + domestic_rate * strike * df_d * _normal_cdf(-d2)) / 365.0

    gamma = df_f * pdf / (spot * volatility * root_t)
    vega = spot * df_f * pdf * root_t
    return {
        "model": "Garman-Kohlhagen",
        "theoretical_value": price,
        "delta": delta,
        "gamma": gamma,
        "theta_per_day": theta,
        "vega_per_1_volatility": vega,
        "warning": "Theoretical estimate only; use provider bid/ask for execution.",
    }


def inspect_contract(contract: FXOptionContract, quote: FXOptionQuote,
                     max_quote_age_seconds: int = 30) -> dict:
    contract.validate()
    if quote.contract_id != contract.contract_id:
        raise ValueError("Quote does not match contract")
    quote.validate(max_age_seconds=max_quote_age_seconds)
    mid = (quote.bid + quote.ask) / 2.0
    spread = quote.ask - quote.bid
    return {
        "contract": asdict(contract),
        "quote": asdict(quote),
        "mid": mid,
        "spread": spread,
        "spread_pct_of_mid": (spread / mid * 100.0) if mid else None,
        "quote_status": "FRESH",
        "signal_status": "NOT_EVALUATED",
        "note": "A fresh quote is not, by itself, a trading signal.",
    }
