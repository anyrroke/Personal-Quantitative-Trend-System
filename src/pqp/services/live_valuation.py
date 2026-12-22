"""On-demand valuation inputs for any US stock (C-3 / dcf-input-v1), cached per symbol.

The runtime hands in an async loader (SEC EDGAR financials + real market inputs, see
runtime/valuation_inputs.py); this layer never imports a provider. A fetch runs in a task of its
own: a caller's deadline only stops waiting, the fetch finishes and fills the cache for the next
call (the page then shows VALUATION_COLLECTING instead of a blank). Successes are kept 24 h,
failures 10 minutes; nothing is ever filled in for a missing value.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from pqp.services.repositories import ValuationCase
from pqp.valuation.crosscheck import CrossCheck, check
from pqp.valuation.dcf_inputs import DcfInputs, FinancialsBundle, build

log = logging.getLogger(__name__)
Loader = Callable[[str], Awaitable[FinancialsBundle]]
Clock = Callable[[], datetime]
TTL = timedelta(hours=24)
FAILURE_TTL = timedelta(minutes=10)
WAIT = 8.0


@dataclass(frozen=True, slots=True)
class LiveEntry:
    bundle: FinancialsBundle
    inputs: DcfInputs | None  # None: no financial statements (ETF, index, non-SEC filer)
    case: ValuationCase | None  # None also when crosscheck-v1 found a disagreement
    at: datetime
    check: CrossCheck | None = None


def entry_for(bundle: FinancialsBundle, at: datetime) -> LiveEntry:
    if not bundle.facts:
        return LiveEntry(bundle, None, None, at)
    d = build(bundle.symbol, bundle.facts, bundle.market, sic=bundle.sic,
              sector=bundle.sic_description)  # fmt: skip
    cc = check(bundle.facts, bundle.market.price, bundle.price_checks, bundle.crosscheck_facts)
    if cc.blocking:  # an input two sources disagree on is not used: no valuation
        return LiveEntry(bundle, d, None, at, cc)
    return LiveEntry(bundle, d, ValuationCase(d.input, d.bear, d.base, d.bull), at, cc)


class LiveValuations:
    def __init__(self, loader: Loader, clock: Clock) -> None:
        self._loader, self._clock = loader, clock
        self._cache: dict[str, LiveEntry] = {}
        self._tasks: dict[str, asyncio.Task[LiveEntry | None]] = {}

    def cached(self, symbol: str) -> LiveEntry | None:
        e = self._cache.get(symbol.upper())
        if e is None:
            return None
        ttl = TTL if e.bundle.facts or e.bundle.market.price else FAILURE_TTL
        return e if self._clock() - e.at <= ttl else None

    def collecting(self, symbol: str) -> bool:
        t = self._tasks.get(symbol.upper())
        return t is not None and not t.done()

    async def _fetch(self, symbol: str) -> LiveEntry | None:
        try:
            bundle = await self._loader(symbol)
        except Exception as exc:
            log.warning("valuation inputs %s: %s", symbol, type(exc).__name__)
            note = f"fetch failed: {type(exc).__name__}: {exc}"[:200]
            bundle = FinancialsBundle(symbol, self._clock(), notes=(note,))
        entry = entry_for(bundle, self._clock())
        self._cache[symbol] = entry
        return entry

    def start(self, symbol: str) -> asyncio.Task[LiveEntry | None] | None:
        """Start (or join) the fetch for `symbol`; None when no event loop is running."""
        key = symbol.upper()
        task = self._tasks.get(key)
        if task is not None and not task.done():
            return task
        try:
            task = asyncio.get_running_loop().create_task(self._fetch(key))
        except RuntimeError:
            return None
        self._tasks[key] = task
        return task

    async def ensure(self, symbol: str, wait: float = WAIT) -> LiveEntry | None:
        if (e := self.cached(symbol)) is not None:
            return e
        task = self.start(symbol)
        if task is None:
            return None
        try:
            return await asyncio.wait_for(asyncio.shield(task), wait)
        except TimeoutError:
            return None


__all__ = ["LiveEntry", "LiveValuations", "Loader", "entry_for"]
