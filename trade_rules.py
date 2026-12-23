"""Hard limits for option trade holding time.

The five-minute rule is a maximum holding period, not a claim that a broker
offers five-minute-expiry contracts. A real execution adapter must schedule
and confirm a close before this deadline; this module alone does not submit
or close broker orders.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

MAX_TRADE_DURATION_SECONDS = 5 * 60


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("Trade timestamps must be timezone-aware")
    return value.astimezone(timezone.utc)


def trade_exit_deadline(opened_at: datetime, contract_expiry: datetime) -> datetime:
    """Return the earlier of five minutes after entry or contract expiry."""
    opened = _utc(opened_at)
    expiry = _utc(contract_expiry)
    if expiry <= opened:
        raise ValueError("Cannot open a trade for an expired contract")
    return min(opened + timedelta(seconds=MAX_TRADE_DURATION_SECONDS), expiry)


def validate_trade_duration(duration_seconds: int) -> int:
    """Validate a requested holding duration; never allow more than 300 sec."""
    if isinstance(duration_seconds, bool) or not isinstance(duration_seconds, int):
        raise ValueError("Trade duration must be an integer number of seconds")
    if duration_seconds < 1 or duration_seconds > MAX_TRADE_DURATION_SECONDS:
        raise ValueError("Trade duration must be between 1 and 300 seconds")
    return duration_seconds


def seconds_until_exit(opened_at: datetime, contract_expiry: datetime,
                       now: datetime | None = None) -> int:
    deadline = trade_exit_deadline(opened_at, contract_expiry)
    current = _utc(now or datetime.now(timezone.utc))
    return max(0, int((deadline - current).total_seconds()))
