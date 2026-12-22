"""One-page stock view service (design: docs/project/options-edge-and-one-page-research-design.md):
options edge (rich IV, sell-put win rate, deep OTM calls - pqp.options_edge, rule edge-v1),
FINRA short data and first-hand news (SEC filings + PR Newswire) for any US ticker.

The live collection (pqp.market_data.edge_live) is imported lazily inside the default loader,
so importing the API never loads a provider module (Phase 9 layering rule). Each section is
collected on its own: a failing section is reported with its error, the others still show.

Results are cached in memory per ticker for CACHE_TTL (Yahoo chains are ~15 min delayed, so a
fresher fetch adds nothing) and concurrent requests for the same ticker share one fetch. At
most MAX_CACHED tickers are kept (least recently used dropped). Research only: every result
carries UNVERIFIED_SIGNAL and NO_ADVICE."""

from __future__ import annotations

import asyncio
import csv
import logging
import os
import re
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pqp.services.errors import InvalidRequestError
from pqp.services.result import ContractStatus, ServiceResult, Trust

log = logging.getLogger(__name__)

CACHE_TTL = timedelta(minutes=10)
MAX_CACHED = 50
TICKER_RE = re.compile(r"^\^?[A-Z][A-Z0-9.\-]{0,9}$")  # ^SPX: index options
DEFAULT_IV_ARCHIVE = (
    Path.home() / "Library" / "Application Support" / "pqp-cboe-archive" / "data" / "iv"
)
SECTIONS = ("options_edge", "short", "news")
INDEX_SKIPS: dict[str, dict[str, Any]] = {
    "short": {"flags": ["NOT_APPLICABLE_INDEX"], "errors": {}},
    "news": {"flags": ["NOT_APPLICABLE_INDEX"], "errors": {}, "sec": [], "prnewswire": []},
}
# the API's request timeout is 10 s; a first fetch can take longer, so the request waits at most
# this long and otherwise answers COLLECTING (the fetch keeps running; the page polls again)
WAIT_SECONDS = 7.0
COLLECTING = "STOCK_PAGE_COLLECTING"
Loader = Callable[[str, list[float]], Awaitable[Any]]


async def _options_edge(symbol: str, iv_history: list[float]) -> Any:
    from pqp.market_data import edge_live

    return await edge_live.options_edge(symbol, iv30_history=iv_history)


async def _short(symbol: str, _: list[float]) -> Any:
    from pqp.market_data import edge_live

    return await edge_live.short_data(symbol)


async def _news(symbol: str, _: list[float]) -> Any:
    from pqp.market_data import edge_live

    return await edge_live.first_news(symbol)


DEFAULT_LOADERS: Mapping[str, Loader] = {
    "options_edge": _options_edge,
    "short": _short,
    "news": _news,
}


def iv_archive_dir() -> Path | None:
    """PQP_IV_ARCHIVE, else the launchd archive copy when it exists."""
    env = os.environ.get("PQP_IV_ARCHIVE")
    if env:
        return Path(env)
    return DEFAULT_IV_ARCHIVE if DEFAULT_IV_ARCHIVE.exists() else None


def read_iv_history(archive: Path | None, symbol: str) -> list[float]:
    f = archive / "iv_daily.csv" if archive else None
    if f is None or not f.exists():
        return []
    try:
        with f.open() as fh:
            return [float(r["iv30"]) for r in csv.DictReader(fh)
                    if r.get("symbol") == symbol and r.get("iv30")]  # fmt: skip
    except (OSError, ValueError, KeyError) as exc:
        log.warning("iv archive unreadable: %s", exc)
        return []


class EdgeService:
    def __init__(
        self,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        loaders: Mapping[str, Loader] | None = None,
        archive: Path | None = None,
        find_archive: bool = True,
        wait_seconds: float = WAIT_SECONDS,
    ) -> None:
        self._clock = clock
        self._wait = wait_seconds
        self._loaders = dict(loaders or DEFAULT_LOADERS)
        self._archive = archive if archive is not None or not find_archive else iv_archive_dir()
        self._cache: OrderedDict[str, tuple[datetime, dict[str, Any]]] = OrderedDict()
        self._inflight: dict[str, asyncio.Task[dict[str, Any]]] = {}

    @staticmethod
    def normalize(symbol: str) -> str:
        s = symbol.strip().upper()
        if s.startswith("ADHOC:"):
            s = s[6:]
        if not TICKER_RE.match(s):
            raise InvalidRequestError(f"not a ticker: {symbol!r}")
        return s

    async def page(self, symbol: str, refresh: bool = False) -> ServiceResult[dict[str, Any]]:
        sym = self.normalize(symbol)
        now = self._clock()
        hit = self._cache.get(sym)
        # a running fetch (e.g. a refresh) wins over the older cached page
        if hit and not refresh and sym not in self._inflight and now - hit[0] < CACHE_TTL:
            self._cache.move_to_end(sym)
            value = {**hit[1], "cached": True, "age_seconds": (now - hit[0]).total_seconds()}
            return self._result(value, hit[0])
        task = self._inflight.get(sym)
        if task is None:
            task = asyncio.ensure_future(self._collect(sym))
            self._inflight[sym] = task

            def done(_t: asyncio.Task[dict[str, Any]], s: str = sym) -> None:
                self._inflight.pop(s, None)

            task.add_done_callback(done)
        finished, _ = await asyncio.wait({task}, timeout=self._wait)
        if not finished:
            value = {"symbol": sym, "collecting": True, "note": "first fetch still running"}
            flags = (COLLECTING, "UNVERIFIED_SIGNAL", "NO_ADVICE")
            status = ContractStatus.INSUFFICIENT_DATA
            return ServiceResult(status, value, Trust.UNVERIFIED, now, None, (), flags)
        result = task.result()
        return self._result({**result, "cached": False, "age_seconds": 0.0},
                            datetime.fromisoformat(result["generated_at"]))  # fmt: skip

    @staticmethod
    def _result(value: dict[str, Any], as_of: datetime) -> ServiceResult[dict[str, Any]]:
        failed = [n for n in SECTIONS if isinstance(value.get(n), dict) and "error" in value[n]]
        errors = tuple(f"{n}: {value[n]['error']}" for n in failed)
        status = (
            ContractStatus.INSUFFICIENT_DATA if len(failed) == len(SECTIONS)
            else ContractStatus.PARTIAL
        )  # fmt: skip
        flags = ("UNVERIFIED_SIGNAL", "NO_ADVICE", *(f"SECTION_FAILED_{n.upper()}" for n in failed))
        sources = ("yahoo_market (options, ~15 min delayed)", "finra", "sec_edgar", "prnewswire")
        return ServiceResult(status, value, Trust.UNVERIFIED, as_of, None, sources, flags, errors)

    async def _collect(self, sym: str) -> dict[str, Any]:
        started = self._clock()
        history = read_iv_history(self._archive, sym)

        async def one(name: str) -> Any:
            if sym.startswith("^") and name in INDEX_SKIPS:
                return INDEX_SKIPS[name]  # an index has no short volume and files nothing
            try:
                return await self._loaders[name](sym, history)
            except Exception as exc:  # one section failing never hides the others
                log.warning("stock page %s/%s failed: %s", sym, name, exc)
                return {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}

        values = await asyncio.gather(*(one(n) for n in SECTIONS if n in self._loaders))
        out: dict[str, Any] = dict(zip([n for n in SECTIONS if n in self._loaders], values,
                                       strict=True))  # fmt: skip
        out.update(
            symbol=sym,
            generated_at=started.isoformat(),
            iv_archive=str(self._archive) if self._archive else None,
            iv_history_sessions=len(history),
            flags=["UNVERIFIED_SIGNAL", "NO_ADVICE"],
            note="Research only, not investment advice; option chains ~15 min delayed "
            "(Yahoo, unofficial).",
        )
        self._cache[sym] = (started, out)
        self._cache.move_to_end(sym)
        while len(self._cache) > MAX_CACHED:
            self._cache.popitem(last=False)
        return out
