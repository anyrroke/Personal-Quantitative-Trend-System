"""Market sentiment service: VIX and the self-built fear & greed index (`fear-greed-v1`,
docs/project/market-sentiment-design.md).

Data comes through an injected `SentimentSources` (runtime: Yahoo bars and quotes, Cboe index
CSVs, the Cboe put/call daily archive topped up live, FRED). Each input is cached on its own
TTL; one that fails is named in `unavailable` and left out - nothing is filled in or estimated.
Research only: always UNVERIFIED, never an order."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import partial
from typing import Any, Protocol

from pqp.sentiment import indicators
from pqp.services.result import ContractStatus, ServiceResult, Trust, not_configured, unique
from pqp.services.shapes import JSON

log = logging.getLogger(__name__)

Clock = Callable[[], datetime]
Points = list[tuple[date, float]]
NOT_CONFIGURED = "MARKET_SENTIMENT_DATA_NOT_CONFIGURED"

QUOTE_TTL = timedelta(seconds=60)
DAILY_TTL = timedelta(hours=6)

# input name -> Yahoo symbol (adjusted daily close)
YAHOO_CLOSES = {"gspc": "^GSPC", "spy": "SPY", "ief": "IEF", "rsp": "RSP"}
# input name -> FRED series id
FRED_SERIES = {"hy_oas": "BAMLH0A0HYM2", "ig_oas": "BAMLC0A0CM"}


class SentimentSources(Protocol):
    async def closes(self, symbol: str) -> tuple[Mapping[date, float], str]: ...
    async def vix_quote(self) -> dict[str, Any] | None: ...
    async def cboe_indices(self) -> tuple[dict[str, Points], str]: ...
    async def put_call(self) -> tuple[Points, str]: ...
    async def fred(self, series_id: str) -> tuple[Points, str]: ...


@dataclass
class _Entry:
    value: Any
    source: str
    at: datetime


class MarketSentimentService:
    def __init__(self, clock: Clock | None = None, sources: SentimentSources | None = None) -> None:
        self._clock = clock or (lambda: datetime.now().astimezone())
        self._sources = sources
        self._cache: dict[str, _Entry] = {}
        self._lock = asyncio.Lock()

    async def _get(self, key: str, ttl: timedelta, fetch: Callable[[], Any],
                   unavailable: list[str]) -> _Entry | None:  # fmt: skip
        now = self._clock()
        hit = self._cache.get(key)
        if hit is not None and now - hit.at < ttl:
            return hit
        try:
            value, source = await fetch()
        except Exception as exc:  # vendor errors carry no secrets
            log.warning("market sentiment: %s unavailable (%s)", key, type(exc).__name__)
            unavailable.append(key)
            return hit  # an older copy, if any, is still real data (its date is shown)
        if not value:
            unavailable.append(key)
            return hit
        entry = _Entry(value, source, now)
        self._cache[key] = entry
        return entry

    async def _load(self) -> tuple[dict[str, Any], list[str], list[str]]:
        src = self._sources
        assert src is not None
        unavailable: list[str] = []
        got: dict[str, _Entry | None] = {}

        async def quote() -> tuple[Any, str]:
            q = await src.vix_quote()
            return q, (q or {}).get("source", "")

        jobs: dict[str, tuple[timedelta, Callable[[], Any]]] = {
            "vix_quote": (QUOTE_TTL, quote),
            "cboe_indices": (DAILY_TTL, src.cboe_indices),
            "equity_pc": (DAILY_TTL, src.put_call),
        }
        for name, sym in YAHOO_CLOSES.items():
            jobs[name] = (DAILY_TTL, partial(src.closes, sym))
        for name, sid in FRED_SERIES.items():
            jobs[name] = (DAILY_TTL, partial(src.fred, sid))

        async def one(name: str) -> None:
            ttl, fetch = jobs[name]
            got[name] = await self._get(name, ttl, fetch, unavailable)

        async with self._lock:
            await asyncio.gather(*(one(n) for n in jobs))
        values = {k: e.value for k, e in got.items() if e is not None}
        sources = [e.source for e in got.values() if e is not None and e.source]
        return values, sorted(unavailable), sources

    async def sentiment(self) -> ServiceResult[JSON]:
        t = self._clock()
        if self._sources is None:
            return not_configured(t, NOT_CONFIGURED, trust=Trust.UNVERIFIED)
        values, unavailable, sources = await self._load()
        indices: dict[str, Points] = values.get("cboe_indices") or {}
        inputs: dict[str, Sequence[tuple[date, float]]] = {
            k: sorted(v.items()) if isinstance(v, Mapping) else v
            for k, v in values.items()
            if k in (*YAHOO_CLOSES, *FRED_SERIES, "equity_pc")
        }
        if "VIX" in indices:
            inputs["vix"] = indices["VIX"]
        vix = indicators.vix_snapshot(indices, values.get("vix_quote"))
        fg = indicators.fear_greed(inputs)
        flags = [*vix.get("flags", []), "UNOFFICIAL_MARKET_DATA", "DELAYED_QUOTES",
                 "PARAMETERS_UNVALIDATED", "BREADTH_IS_PROXY"]  # fmt: skip
        if unavailable:
            flags.append("SOME_INPUTS_UNAVAILABLE")
        both_missing = vix["status"] == "NO_DATA" and fg["status"] == "INSUFFICIENT_DATA"
        status = ContractStatus.INSUFFICIENT_DATA if both_missing else ContractStatus.PARTIAL
        value: JSON = {"vix": vix, "fear_greed": fg, "unavailable": unavailable,
                       "generated_at": t.isoformat()}  # fmt: skip
        return ServiceResult(status, value, Trust.UNVERIFIED, t, None, unique(sources),
                             tuple(dict.fromkeys(flags)))  # fmt: skip


__all__ = ["FRED_SERIES", "YAHOO_CLOSES", "MarketSentimentService", "SentimentSources"]
