"""Fail-closed broker execution control for FOREX OPTIONS AI PRO.

No broker adapter or order-submission function exists in this foundation build.
The switch is OFF after every process restart. A future broker adapter must
call execution_permitted() immediately before every order and independently
enforce broker permissions, user confirmation and risk limits.
"""
from __future__ import annotations

import os
import threading
from datetime import datetime, timezone

from trade_rules import validate_trade_duration


_lock = threading.RLock()
_enabled = False
_emergency_stopped = True
_last_change = None
_last_actor = "system"


def _record(enabled: bool, emergency: bool, actor: str) -> None:
    global _enabled, _emergency_stopped, _last_change, _last_actor
    _enabled = enabled
    _emergency_stopped = emergency
    _last_change = datetime.now(timezone.utc).isoformat()
    _last_actor = actor


def status() -> dict:
    with _lock:
        return {
            "automatic_execution_enabled": _enabled,
            "emergency_stop_active": _emergency_stopped,
            "broker_adapter_installed": False,
            "order_submission_available": False,
            "last_changed_at": _last_change,
            "last_changed_by": _last_actor,
            "default_after_restart": "OFF",
        }


def enable_automatic_execution(actor: str, confirmed: bool) -> dict:
    """Prepare the control only; cannot enable until a broker adapter exists."""
    if not actor or not confirmed:
        raise PermissionError("Named actor and explicit confirmation are required")
    if os.getenv("BROKER_EXECUTION_APPROVED", "false").lower() != "true":
        raise PermissionError("Broker execution has not been approved by configuration")
    # Intentionally fail closed in this milestone: no verified broker adapter.
    raise RuntimeError("Automatic execution cannot be enabled: no approved broker adapter is installed")


def emergency_disconnect(actor: str) -> dict:
    if not actor:
        raise PermissionError("Actor is required")
    with _lock:
        _record(False, True, actor)
        return status()


def execution_permitted(*, user_confirmed: bool, broker_connected: bool,
                        risk_checks_passed: bool,
                        requested_duration_seconds: int = 300) -> bool:
    try:
        validate_trade_duration(requested_duration_seconds)
    except ValueError:
        return False
    with _lock:
        return bool(
            _enabled and not _emergency_stopped and user_confirmed
            and broker_connected and risk_checks_passed
        )
