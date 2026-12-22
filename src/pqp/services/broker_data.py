"""On-demand market data for ANY US stock / ETF / index the user opens (broker-data-v1).

The search finds a symbol; this service fetches, at request time, its quote, daily (1 year) and
hourly (10 days) bars and its listed option expiries, trying the configured sources in order
(Longbridge -> IBKR -> Yahoo by default). Every section names the source that answered, its
feed (REALTIME / DELAYED / UNKNOWN - never assumed real time) and what each skipped source said,
so an empty section always carries a reason. Read-only: no order, account or trading API.

The service never imports a vendor adapter (layering rule): a runtime `BrokerBackend` is
injected; without one every call answers INSUFFICIENT_DATA + NO_DATA_SOURCE_CONFIGURED."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from pqp.services.errors import InvalidRequestError
from pqp.services.result import ContractStatus, ServiceResult, Trust, not_configured

RULE_VERSION = "broker-data-v1"
SYMBOL_RE = re.compile(r"^\^?[A-Z][A-Z0-9.\-]{0,9}$")
SOURCE_TIMEOUT = 3.5  # per source attempt
TOTAL_TIMEOUT = 8.0  # the API request limit is 10 s
TTL = {"quote": timedelta(seconds=30), "bars_1d": timedelta(minutes=30),
       "bars_1h": timedelta(minutes=5), "options": timedelta(hours=1),
       "series_5m": timedelta(minutes=1), "series_15m": timedelta(minutes=2),
       "series_1h": timedelta(minutes=5)}  # fmt: skip
# the research hint's momentum (hint-live-bars-v1): interval -> calendar days requested
HINT_INTERVALS = {"5m": 3, "15m": 5, "1h": 30}
NOT_CONFIGURED = "BROKER_DATA_NOT_CONFIGURED"
FLAGS = ("UNVERIFIED_SIGNAL", "NO_ADVICE", "READ_ONLY_MARKET_DATA")
JSON = dict[str, Any]


class BrokerBackend(Protocol):
    """What the runtime gives the service (see pqp.runtime.broker_data)."""

    def sources(self, section: str, kind: str) -> tuple[str, ...]: ...

    async def quote(self, source: str, symbol: str, kind: str) -> JSON | None: ...

    async def bars(self, source: str, symbol: str, kind: str, interval: str,
                   days: int) -> list[JSON]: ...  # fmt: skip

    async def option_expiries(self, source: str, symbol: str) -> list[str]: ...

    # optional: bars with the vendor's price basis ({"rows": [...], "basis": "SPLIT_ONLY"})
    # async def bar_series(self, source, symbol, kind, interval, days) -> JSON


def normalise(symbol: str) -> tuple[str, str]:
    """('NVDA', 'STOCK') / ('^SPX', 'INDEX'); BRK-B and BRK.B are the same share class."""
    s = symbol.strip().upper().replace("-", ".")
    if not SYMBOL_RE.match(s):
        raise InvalidRequestError("symbol must be a US ticker such as NVDA, BRK.B or ^SPX")
    return s, "INDEX" if s.startswith("^") else "STOCK"


@dataclass
class _Cache:
    rows: dict[tuple[str, str], tuple[datetime, JSON]] = field(default_factory=dict)

    def get(self, key: tuple[str, str], now: datetime) -> JSON | None:
        hit = self.rows.get(key)
        return hit[1] if hit is not None and now - hit[0] < TTL[key[0]] else None

    def put(self, key: tuple[str, str], now: datetime, value: JSON) -> None:
        if len(self.rows) > 2000:
            self.rows.clear()
        self.rows[key] = (now, value)


async def _first(names: tuple[str, ...], fetch: Callable[[str], Awaitable[Any]],
                 useful: Callable[[Any], bool]) -> JSON:  # fmt: skip
    """Try each source in order; the first useful answer wins. Every attempt is reported."""
    attempts: list[JSON] = []
    for name in names:
        try:
            got = await asyncio.wait_for(fetch(name), SOURCE_TIMEOUT)
        except TimeoutError:
            attempts.append({"source": name, "status": "TIMEOUT",
                             "detail": f"no answer within {SOURCE_TIMEOUT:g} s"})  # fmt: skip
            continue
        except Exception as exc:  # vendor errors carry no secrets
            attempts.append({"source": name, "status": "ERROR",
                             "detail": f"{type(exc).__name__}: {str(exc)[:200]}"})  # fmt: skip
            continue
        if useful(got):
            attempts.append({"source": name, "status": "OK", "detail": None})
            return {"source": name, "data": got, "attempts": attempts}
        attempts.append({"source": name, "status": "NO_DATA", "detail": "empty answer"})
    return {"source": None, "data": None, "attempts": attempts}


class BrokerDataService:
    def __init__(self, clock: Callable[[], datetime] | None = None,
                 backend: BrokerBackend | None = None) -> None:  # fmt: skip
        self._clock = clock or (lambda: datetime.now(UTC))
        self._backend = backend
        self._cache = _Cache()

    async def _section(self, section: str, symbol: str, kind: str,
                       fetch: Callable[[str], Awaitable[Any]],
                       useful: Callable[[Any], bool]) -> JSON:  # fmt: skip
        assert self._backend is not None
        now = self._clock()
        key = (section, symbol)
        hit = self._cache.get(key, now)
        if hit is not None:
            return hit
        names = self._backend.sources(section, kind)
        if not names:
            return {"source": None, "data": None, "attempts": [],
                    "reason": "NO_SOURCE_FOR_THIS_KIND"}  # fmt: skip
        out = await _first(names, fetch, useful)
        if out["source"] is not None:  # failures are retried on the next request
            self._cache.put(key, now, out)
        return out

    async def hint_series(self, symbol: str, budget: float = TOTAL_TIMEOUT) -> JSON:
        """Intraday bars for the research hint through the same source chain (Longbridge ->
        IBKR -> Yahoo): {"5m": {"source", "data": {"rows", "basis"}, "attempts"}, ...,
        "feed": the quote's feed (REALTIME / DELAYED / ...) or None}. Never raises; a section
        nobody answered has source None. Empty when no backend or no bar_series."""
        b = self._backend
        fetch = getattr(b, "bar_series", None)
        if b is None or fetch is None:
            return {}
        try:
            sym, kind = normalise(symbol)
        except InvalidRequestError:
            return {}

        def has_rows(x: Any) -> bool:
            return bool(x) and bool(x.get("rows"))

        def priced(x: Any) -> bool:
            return bool(x) and any(x.get(k) is not None for k in ("last", "bid", "ask", "close"))

        def job(iv: str, days: int) -> Awaitable[JSON]:
            return self._section(f"series_{iv}", sym, kind,
                                 lambda s: fetch(s, sym, kind, iv, days), has_rows)  # fmt: skip

        jobs = {iv: job(iv, d) for iv, d in HINT_INTERVALS.items()}
        jobs["quote"] = self._section("quote", sym, kind, lambda s: b.quote(s, sym, kind), priced)
        tasks = {k: asyncio.ensure_future(v) for k, v in jobs.items()}
        done, pending = await asyncio.wait(tasks.values(), timeout=budget)
        for p in pending:
            p.cancel()
        out: JSON = {}
        for k, task in tasks.items():
            ok = task in done and task.exception() is None
            out[k] = task.result() if ok else {"source": None, "data": None, "attempts": []}
        q = out.pop("quote").get("data") or {}
        out["feed"] = q.get("feed")
        return out

    async def overview(self, symbol: str) -> ServiceResult[JSON]:
        t = self._clock()
        sym, kind = normalise(symbol)
        if self._backend is None:
            return not_configured(t, NOT_CONFIGURED, trust=Trust.UNVERIFIED)
        b = self._backend

        def has_rows(x: Any) -> bool:
            return bool(x)

        def priced(x: Any) -> bool:
            return bool(x) and any(x.get(k) is not None for k in ("last", "bid", "ask", "close"))

        jobs = {
            "quote": self._section("quote", sym, kind, lambda s: b.quote(s, sym, kind), priced),
            "bars_1d": self._section("bars_1d", sym, kind,
                                     lambda s: b.bars(s, sym, kind, "1d", 370), has_rows),
            "bars_1h": self._section("bars_1h", sym, kind,
                                     lambda s: b.bars(s, sym, kind, "1h", 10), has_rows),
            "options": self._section("options", sym, kind,
                                     lambda s: b.option_expiries(s, sym), has_rows),
        }  # fmt: skip
        tasks = {k: asyncio.ensure_future(v) for k, v in jobs.items()}
        done, pending = await asyncio.wait(tasks.values(), timeout=TOTAL_TIMEOUT)
        for p in pending:
            p.cancel()
        sections: JSON = {}
        for k, task in tasks.items():
            if task in done and task.exception() is None:
                sections[k] = task.result()
            else:
                why = "TIMEOUT" if task not in done else type(task.exception()).__name__
                sections[k] = {"source": None, "data": None, "attempts": [], "reason": why}
        flags = list(FLAGS)
        q = sections["quote"].get("data") or {}
        feed = q.get("feed")
        if feed in ("DELAYED", "DELAYED_FROZEN"):
            flags.append("DELAYED_QUOTES")
        elif feed not in ("REALTIME", None):
            flags.append("FEED_TYPE_UNKNOWN")
        missing = [k for k, v in sections.items() if v.get("source") is None]
        if missing:
            flags.append("SOME_SECTIONS_UNAVAILABLE")
        sources = tuple(dict.fromkeys(v["source"] for v in sections.values() if v.get("source")))
        status = (ContractStatus.INSUFFICIENT_DATA if len(missing) == len(sections)
                  else ContractStatus.PARTIAL)  # fmt: skip
        value = {"rule_version": RULE_VERSION, "symbol": sym, "kind": kind,
                 "as_of": t.isoformat(), **sections, "unavailable": missing}  # fmt: skip
        errors = tuple(f"{k}: {a['source']} {a['status']}" for k, v in sections.items()
                       for a in v.get("attempts", []) if a["status"] != "OK")  # fmt: skip
        return ServiceResult(status, value, Trust.UNVERIFIED, t, None, sources,
                             tuple(flags), errors)  # fmt: skip


__all__ = ["HINT_INTERVALS", "BrokerBackend", "BrokerDataService", "normalise"]
