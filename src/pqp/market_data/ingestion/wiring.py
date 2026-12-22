"""Composition root for PIT ingestion: builds SEC / FRED sources through ProviderRegistry.

The registry's status checks (disabled, no adapter, missing credentials) run before any
adapter is constructed, so a disabled provider can never send a request. The provider's
config supplies the retry policy and timeout; the RateLimiterRegistry supplies the ONE
limiter shared by every adapter instance and task of that provider.
"""

from __future__ import annotations

from typing import Any

from pqp.market_data.providers.base import MacroVintageSource, XbrlFactsSource
from pqp.market_data.providers.registry import ProviderRegistry
from pqp.market_data.resilience import RateLimiterRegistry

SEC_CODE = "sec_edgar"
FRED_CODE = "fred"


def adapter_options(
    registry: ProviderRegistry, code: str, limiters: RateLimiterRegistry, **extra: Any
) -> dict[str, Any]:
    cfg = registry.config.get(code)
    return {
        "rate_limiter": limiters.get(code, cfg.rate_limits),
        "retry": cfg.retry,
        "timeout_s": cfg.timeouts.read_s,
        **extra,
    }


def create_sec_source(
    registry: ProviderRegistry, limiters: RateLimiterRegistry, **extra: Any
) -> XbrlFactsSource:
    provider = registry.create(SEC_CODE, **adapter_options(registry, SEC_CODE, limiters, **extra))
    if not isinstance(provider, XbrlFactsSource):
        raise TypeError(f"{SEC_CODE} adapter does not implement XbrlFactsSource")
    return provider


def create_fred_source(
    registry: ProviderRegistry, limiters: RateLimiterRegistry, **extra: Any
) -> MacroVintageSource:
    provider = registry.create(FRED_CODE, **adapter_options(registry, FRED_CODE, limiters, **extra))
    if not isinstance(provider, MacroVintageSource):
        raise TypeError(f"{FRED_CODE} adapter does not implement MacroVintageSource")
    return provider
