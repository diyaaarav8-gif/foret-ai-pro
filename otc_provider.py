"""Provider registry for real OTC FX vanilla-options market data.

No provider is enabled by default. A future adapter must return actual
contract-level quotes, document its quote conventions, and be approved for
use with Nigerian accounts and the app's intended redistribution model.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional

from options_core import FXOptionContract, FXOptionQuote, OTCOptionsProvider


@dataclass(frozen=True)
class ProviderReadiness:
    configured: bool
    connected: bool
    contract_level_quotes: bool
    provider_name: Optional[str]
    mode: str
    reason: str


class ProviderRegistry:
    def __init__(self) -> None:
        self._provider: Optional[OTCOptionsProvider] = None

    def register(self, provider: OTCOptionsProvider) -> None:
        if not provider.provider_name.strip():
            raise ValueError("Provider must have a non-empty name")
        self._provider = provider

    def disconnect(self) -> None:
        self._provider = None

    def readiness(self) -> ProviderReadiness:
        if self._provider is None:
            return ProviderReadiness(
                configured=False,
                connected=False,
                contract_level_quotes=False,
                provider_name=None,
                mode="NO_LIVE_DATA",
                reason=(
                    "No approved OTC provider adapter is installed. "
                    "The app must not display generated or simulated prices as live."
                ),
            )
        return ProviderReadiness(
            configured=True,
            connected=True,
            contract_level_quotes=True,
            provider_name=self._provider.provider_name,
            mode="PROVIDER_ADAPTER_REGISTERED",
            reason="Adapter registered; each quote must still pass freshness and contract checks.",
        )

    def list_contracts(self, underlying: Optional[str] = None) -> list[FXOptionContract]:
        if self._provider is None:
            return []
        return self._provider.list_contracts(underlying)

    def get_quote(self, contract_id: str) -> FXOptionQuote:
        if self._provider is None:
            raise RuntimeError("No OTC provider is connected")
        return self._provider.get_quote(contract_id)


registry = ProviderRegistry()


def provider_readiness() -> dict:
    """Safe status for the dashboard; env secrets are never returned."""
    ready = registry.readiness()
    return {
        "configured": ready.configured,
        "connected": ready.connected,
        "contract_level_quotes": ready.contract_level_quotes,
        "provider_name": ready.provider_name,
        "mode": ready.mode,
        "reason": ready.reason,
        "credentials_present": bool(os.getenv("OTC_PROVIDER_API_KEY", "").strip()),
        "credentials_exposed": False,
    }
