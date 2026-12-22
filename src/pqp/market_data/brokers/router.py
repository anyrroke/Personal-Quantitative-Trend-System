"""Routing over several broker sources with failure isolation and health monitoring.

The caller supplies the source ORDER (from pqp.market_data.priority / configuration) - no
vendor is hard-coded here. A failing source never stops the others: its error is recorded
and the next source is tried (`first_quote`), or every source is asked independently
(`all_quotes` / `all_bars`, used by cross-validation). A source whose circuit is open (too
many consecutive failures) is skipped until it succeeds again.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from pqp.core.errors import PQPError
from pqp.market_data.providers.base import (
    BarSeries,
    BarsRequest,
    MarketDataSource,
    ProviderHealth,
    QuoteBatch,
    SymbolRef,
)


@dataclass(frozen=True, slots=True)
class SourceFailure:
    source: str
    error_type: str
    error: str
    skipped: bool = False  # circuit open: not even called


@dataclass(frozen=True, slots=True)
class Routed:
    """Result of a routed call: per-source successes and failures, never merged."""

    quotes: Mapping[str, QuoteBatch] = field(default_factory=dict)
    bars: Mapping[str, BarSeries] = field(default_factory=dict)
    failures: tuple[SourceFailure, ...] = ()


class MarketDataRouter:
    def __init__(self, sources: Mapping[str, MarketDataSource], order: Sequence[str]) -> None:
        unknown = [c for c in order if c not in sources]
        if unknown:
            raise ValueError(f"order names unknown sources {unknown}")
        self.sources = dict(sources)
        self.order = list(order)

    def _open(self, code: str) -> bool:
        return bool(self.sources[code].get_provider_health().details.get("circuit_open"))

    async def _try(self, code: str, call: object) -> object:
        try:
            return await call  # type: ignore[misc]
        except (PQPError, ValueError) as exc:
            return SourceFailure(code, type(exc).__name__, str(exc)[:300])

    async def first_quote(self, symbols_by_source: Mapping[str, tuple[SymbolRef, ...]]) -> Routed:
        """Sources in order; the first one returning observations wins (failover)."""
        failures: list[SourceFailure] = []
        for code in self.order:
            if code not in symbols_by_source:
                continue
            if self._open(code):
                failures.append(SourceFailure(code, "CircuitOpen", "skipped", skipped=True))
                continue
            got = await self._try(code, self.sources[code].get_quotes(symbols_by_source[code]))
            if isinstance(got, SourceFailure):
                failures.append(got)
                continue
            assert isinstance(got, QuoteBatch)
            if got.observations:
                return Routed(quotes={code: got}, failures=tuple(failures))
            failures.append(SourceFailure(code, "Empty", "; ".join(got.unavailable)[:300]))
        return Routed(failures=tuple(failures))

    async def all_quotes(self, symbols_by_source: Mapping[str, tuple[SymbolRef, ...]]) -> Routed:
        """Every source independently and concurrently (failure isolation)."""
        codes = [c for c in self.order if c in symbols_by_source]
        live = [c for c in codes if not self._open(c)]
        results = await asyncio.gather(*(self._try(c, self.sources[c].get_quotes(
            symbols_by_source[c])) for c in live))  # fmt: skip
        quotes = {c: r for c, r in zip(live, results, strict=True) if isinstance(r, QuoteBatch)}
        failures = [r for r in results if isinstance(r, SourceFailure)]
        failures += [SourceFailure(c, "CircuitOpen", "skipped", skipped=True)
                     for c in codes if c not in live]  # fmt: skip
        return Routed(quotes=quotes, failures=tuple(failures))

    async def all_bars(self, requests_by_source: Mapping[str, BarsRequest]) -> Routed:
        codes = [c for c in self.order if c in requests_by_source]
        live = [c for c in codes if not self._open(c)]
        results = await asyncio.gather(*(self._try(c, self.sources[c].get_historical_bars(
            requests_by_source[c])) for c in live))  # fmt: skip
        bars = {c: r for c, r in zip(live, results, strict=True) if isinstance(r, BarSeries)}
        failures = [r for r in results if isinstance(r, SourceFailure)]
        failures += [SourceFailure(c, "CircuitOpen", "skipped", skipped=True)
                     for c in codes if c not in live]  # fmt: skip
        return Routed(bars=bars, failures=tuple(failures))

    def health(self) -> dict[str, ProviderHealth]:
        """Health of every source from tracked outcomes - no network calls."""
        return {c: s.get_provider_health() for c, s in self.sources.items()}
