"""Composition root for the Phase 3C broker sources.

Longbridge and IBKR are created through ProviderRegistry (disabled / missing-credential /
SDK checks first; the config's retry policy and the shared, per-event-loop limiter passed
in). RockFlow is deliberately NOT creatable here: it is not a ref.data_sources row and its OAuth
token also authorizes trading, so the core runtime has no factory for it at all. It is
constructed only by tests (fake MCP server) and, after separate approval, by an isolated
process that owns the token (see docs/audits/phase-3c/README.md).
"""

from __future__ import annotations

from typing import Any

from pqp.market_data.providers.base import MarketDataSource
from pqp.market_data.providers.registry import ProviderRegistry
from pqp.market_data.resilience import RateLimiterRegistry

BROKER_CODES = ("longbridge", "ibkr")


def create_broker_source(registry: ProviderRegistry, code: str, limiters: RateLimiterRegistry,
                         **extra: Any) -> MarketDataSource:  # fmt: skip
    if code not in BROKER_CODES:
        raise ValueError(f"{code!r} is not a registry-managed broker source {BROKER_CODES}")
    cfg = registry.config.get(code)
    provider = registry.create(code, rate_limiter=limiters.get(code, cfg.rate_limits),
                               retry=cfg.retry, timeout_s=cfg.timeouts.read_s, **extra)  # fmt: skip
    if not isinstance(provider, MarketDataSource):
        raise TypeError(f"{code} adapter does not implement MarketDataSource")
    return provider
