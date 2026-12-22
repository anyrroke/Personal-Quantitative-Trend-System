"""Search any US-listed stock (design: docs/project/buy-sell-hint-and-symbol-search-design.md,
section B; approved by the user 2026-12-19).

* The index is the SEC ticker map (company_tickers.json, CIK = identity) plus the seed watch
  list. The map is loaded through an injected async loader (the runtime wires
  SecEdgarProvider.fetch_ticker_map) and cached for 24 hours; when it cannot be loaded only the
  seed list is searched and the result says SEC_TICKER_MAP_UNAVAILABLE.
* Ranking: exact ticker, ticker prefix, then company-name substring; at most 20 rows.
* A stock outside the seed list gets an ad-hoc reference `adhoc:<TICKER>`: it is never written
  to ref.instruments or the seed file, its vendor mapping is UNVERIFIED, and at most 200 are kept
  in memory (least recently used dropped; a restart forgets them)."""

from __future__ import annotations

import asyncio
import logging
import re
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

log = logging.getLogger(__name__)

MAX_RESULTS = 20
MAP_TTL = timedelta(hours=24)
RETRY_AFTER_FAILURE = timedelta(minutes=10)
MAX_ADHOC = 200
ADHOC_PREFIX = "adhoc:"
TICKER_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")


class TickerRow(Protocol):
    """One SEC ticker-map row (pqp.core.models.pit.CikTicker has these fields)."""

    @property
    def cik(self) -> str: ...

    @property
    def ticker(self) -> str: ...

    @property
    def title(self) -> str | None: ...


@dataclass(frozen=True, slots=True)
class SeedSymbol:
    symbol: str
    name: str
    instrument_id: int
    cik: str | None = None


@dataclass(frozen=True, slots=True)
class SearchHit:
    ticker: str
    name: str | None
    cik: str | None
    in_watchlist: bool
    instrument_ref: str  # seed instrument id as text, or adhoc:<TICKER>
    match: str  # EXACT / PREFIX / NAME

    def as_dict(self) -> dict[str, Any]:
        return {"ticker": self.ticker, "name": self.name, "cik": self.cik,
                "in_watchlist": self.in_watchlist, "instrument_ref": self.instrument_ref,
                "match": self.match}  # fmt: skip


@dataclass(frozen=True, slots=True)
class AdhocInstrument:
    ref: str
    ticker: str
    cik: str | None
    name: str | None
    mapping_verification: str = "UNVERIFIED"


Loader = Callable[[], Awaitable[Sequence[TickerRow]]]
Clock = Callable[[], datetime]


def normalise_query(q: str) -> str:
    return " ".join(q.strip().split())


def adhoc_ref(ticker: str) -> str:
    return f"{ADHOC_PREFIX}{ticker.upper()}"


def parse_adhoc_ref(ref: str) -> str | None:
    """`adhoc:AAPL` -> `AAPL`; anything else (or a malformed ticker) -> None."""
    if not ref.startswith(ADHOC_PREFIX):
        return None
    ticker = ref[len(ADHOC_PREFIX) :].upper()
    return ticker if TICKER_RE.match(ticker) else None


class SymbolSearchService:
    def __init__(self, seed: Iterable[SeedSymbol], loader: Loader | None = None,
                 clock: Clock | None = None) -> None:  # fmt: skip
        self._seed = {s.symbol.upper(): s for s in seed}
        self._loader = loader
        self._clock = clock or (lambda: datetime.now(UTC))
        self._rows: dict[str, tuple[str, str | None]] = {}  # ticker -> (cik, title)
        self._loaded_at: datetime | None = None
        self._failed_at: datetime | None = None
        self._lock = asyncio.Lock()
        self._adhoc: OrderedDict[str, AdhocInstrument] = OrderedDict()

    # ---- ticker map ----------------------------------------------------------------------------

    def _fresh(self, now: datetime) -> bool:
        return self._loaded_at is not None and now - self._loaded_at < MAP_TTL

    async def _ensure_map(self) -> bool:
        """True when a ticker map is available (fresh or the last good one)."""
        if self._loader is None:
            return False
        now = self._clock()
        if self._fresh(now):
            return True
        if self._failed_at is not None and now - self._failed_at < RETRY_AFTER_FAILURE:
            return bool(self._rows)
        async with self._lock:
            now = self._clock()
            if self._fresh(now):
                return True
            try:
                rows = await self._loader()
            except Exception as exc:  # the provider's error never carries a secret
                self._failed_at = now
                log.warning("SEC ticker map unavailable: %s", type(exc).__name__)
                return bool(self._rows)
            self._rows = {r.ticker.upper(): (r.cik, r.title) for r in rows}
            self._loaded_at, self._failed_at = now, None
            return True

    # ---- search ----------------------------------------------------------------------------

    async def search(self, q: str, limit: int = MAX_RESULTS) -> dict[str, Any]:
        query = normalise_query(q)
        limit = max(1, min(limit, MAX_RESULTS))
        have_map = await self._ensure_map()
        flags = [] if have_map else ["SEC_TICKER_MAP_UNAVAILABLE"]
        if not query:
            return {"query": query, "results": [], "flags": flags}
        hits = self._rank(query.upper(), query.lower())[:limit]
        return {
            "query": query,
            "results": [h.as_dict() for h in hits],
            "flags": flags,
            "ticker_map_as_of": self._loaded_at.isoformat() if self._loaded_at else None,
        }

    def _universe(self) -> dict[str, tuple[str | None, str | None]]:
        out: dict[str, tuple[str | None, str | None]] = {
            t: (cik, title) for t, (cik, title) in self._rows.items()
        }
        for sym, s in self._seed.items():
            cik, title = out.get(sym, (None, None))
            out[sym] = (cik or s.cik, title or s.name)
        return out

    def _hit(self, ticker: str, cik: str | None, name: str | None, match: str) -> SearchHit:
        seed = self._seed.get(ticker)
        ref = str(seed.instrument_id) if seed else adhoc_ref(ticker)
        return SearchHit(ticker, name, cik, seed is not None, ref, match)

    def _rank(self, upper: str, lower: str) -> list[SearchHit]:
        exact, prefix, name = [], [], []
        for ticker, (cik, title) in self._universe().items():
            if ticker == upper:
                exact.append(self._hit(ticker, cik, title, "EXACT"))
            elif ticker.startswith(upper):
                prefix.append(self._hit(ticker, cik, title, "PREFIX"))
            elif len(lower) >= 2 and title and lower in title.lower():
                name.append(self._hit(ticker, cik, title, "NAME"))
        prefix.sort(key=lambda h: (len(h.ticker), h.ticker))
        name.sort(key=lambda h: (not h.in_watchlist, h.ticker))
        return exact + prefix + name

    # ---- ad-hoc instruments --------------------------------------------------------------

    async def resolve(self, ref: str) -> AdhocInstrument | None:
        """An `adhoc:<TICKER>` reference -> the ad-hoc instrument (LRU, max 200), or None when
        the ticker is malformed, is a seed instrument, or is not in the SEC ticker map."""
        ticker = parse_adhoc_ref(ref)
        if ticker is None or ticker in self._seed:
            return None
        if ticker in self._adhoc:
            self._adhoc.move_to_end(ticker)
            return self._adhoc[ticker]
        await self._ensure_map()
        row = self._rows.get(ticker)
        if row is None:
            return None
        inst = AdhocInstrument(adhoc_ref(ticker), ticker, row[0], row[1])
        self._adhoc[ticker] = inst
        while len(self._adhoc) > MAX_ADHOC:
            self._adhoc.popitem(last=False)
        return inst

    def seed_id(self, ref: str) -> int | None:
        """The watch-list id when an `adhoc:<TICKER>` reference names a watch-list stock."""
        ticker = parse_adhoc_ref(ref)
        s = self._seed.get(ticker) if ticker is not None else None
        return s.instrument_id if s is not None else None

    def adhoc_count(self) -> int:
        return len(self._adhoc)


__all__ = [
    "ADHOC_PREFIX", "MAX_ADHOC", "MAX_RESULTS", "AdhocInstrument", "SearchHit", "SeedSymbol",
    "SymbolSearchService", "adhoc_ref", "parse_adhoc_ref",
]  # fmt: skip
