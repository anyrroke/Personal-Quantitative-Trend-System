"""Research hint service (hint-v1, design section A; search: section B). Collects, for one
instrument, the outputs the platform already computes - valuation report, momentum / entry
safety, stock risk, market risk, news clusters, options sentiment - and hands them to
pqp.intelligence.hint.compute_hint. Nothing is fabricated: a missing input stays missing and
lowers the coverage.

Instruments:
* a seed instrument is addressed by its id ("7");
* any other US stock by `adhoc:<TICKER>` (SymbolSearchService). Its daily bars are fetched on
  demand through an injected loader (cached 6 hours, memory only). Options, news and valuation
  are not collected for ad-hoc stocks yet, so their hint usually reports INSUFFICIENT_DATA with
  the missing components named.

Valuation (component V): Phase 6 has not passed its independent review, so CLAUDE.md allows it
only as UNVERIFIED and DISABLED by default. V is therefore used only when the SERVER opts in
(PQP_HINT_USE_VALUATION=1 -> `use_valuation=True`; never an API parameter). Off: V missing,
flag VALUATION_IN_DECISIONS_DISABLED. On: V enters with flag HINT_VALUATION_UNVERIFIED_OPT_IN
(user decision 2026-12-20)."""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from pqp.calendar import get_calendar
from pqp.core.enums import AssetType, Interval, PriceAdjustment
from pqp.core.sectors import SECTOR_MAP_VERSION, sector_etf
from pqp.intelligence.hint import (
    WEIGHTS,
    HintInputs,
    NewsEvent,
    Scored,
    calendar_day_counter,
    compute_hint,
    news_score,
)
from pqp.intelligence.news import EventBook
from pqp.services.analysis import InstrumentAnalysis
from pqp.services.bars import MarketDataAccess
from pqp.services.broker_data import BrokerDataService
from pqp.services.errors import NotFoundError
from pqp.services.repositories import (
    BarSeries,
    InstrumentRecord,
    NewsRepository,
    PriceBarRepository,
    StoredBar,
)
from pqp.services.research import InstrumentService, MarketOverviewService
from pqp.services.result import ContractStatus, ServiceResult, Trust, not_configured
from pqp.services.shapes import JSON, level_name
from pqp.services.symbol_search import SymbolSearchService
from pqp.services.timepoint import resolve_as_of
from pqp.services.valuation import ValuationService

log = logging.getLogger(__name__)

Clock = Callable[[], datetime]
# ticker -> daily bars (oldest first) and a source label; raises on vendor failure
BarsLoader = Callable[[str], Awaitable[tuple[Sequence[StoredBar], str]]]
OptionsLookup = Callable[[str], dict[str, Any] | None]

ADHOC_ID_BASE = 10_000_000  # internal ids for ad-hoc instruments, never seed ids
ADHOC_BARS_TTL = timedelta(hours=6)
OPTION_KEYS = ("directional_optimism", "downside_protection_demand", "call_crowding")
SEARCH_UNAVAILABLE = "SYMBOL_SEARCH_NOT_CONFIGURED"
VALUATION_DISABLED = "VALUATION_IN_DECISIONS_DISABLED"
VALUATION_OPT_IN = "HINT_VALUATION_UNVERIFIED_OPT_IN"


def short_source(sources: Sequence[str]) -> str:
    """Analysis sources repeat one provider with long notes per interval ("yahoo_market
    (unofficial, delayed / end-of-day; HISTORICAL); 1w aggregated from 1d"): keep the provider
    names once, in order."""
    names: dict[str, None] = {}
    for s in sources:
        for part in re.sub(r"\([^)]*\)", "", s).split(","):
            name = part.split(";")[0].strip()
            if name:
                names[name] = None
    return ",".join(names)


def _ts(v: Any) -> datetime | None:
    if isinstance(v, datetime):
        return v
    if isinstance(v, str):
        try:
            return datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def options_inputs(report: dict[str, Any] | None) -> dict[str, Scored]:
    """UnderlyingReport.as_dict() -> the three hint components (score in [-1, 1])."""
    if not report:
        return {}
    comps = report.get("components") or {}
    source = str(report.get("provider") or "options-intel")
    as_of = _ts(report.get("as_of"))
    out: dict[str, Scored] = {}
    for key in OPTION_KEYS:
        c = comps.get(key)
        if not isinstance(c, dict) or c.get("score") is None:
            continue
        out[key] = Scored(float(c["score"]), float(c.get("confidence") or 0.0), source, as_of)
    return out


def news_events(analysis: InstrumentAnalysis) -> list[NewsEvent]:
    """Event clusters of the news the analysis already classified (point-in-time filtered)."""
    if not analysis.news:
        return []
    book = EventBook()
    book.add_all(analysis.news)
    return [NewsEvent(c.direction, c.magnitude, c.evidence_type, c.first_published,
                      ",".join(c.sources) or "news")
            for c in book.clusters.values()]  # fmt: skip


@dataclass
class _AdhocEntry:
    record: InstrumentRecord
    bars: tuple[StoredBar, ...]
    source: str
    fetched_at: datetime


class _AdhocRepos:
    """Instrument + price repositories over the ad-hoc cache (one MarketDataAccess)."""

    def __init__(self) -> None:
        self.entries: dict[int, _AdhocEntry] = {}

    def is_configured(self) -> bool:
        return bool(self.entries)

    def get(self, instrument_id: int) -> InstrumentRecord | None:
        e = self.entries.get(instrument_id)
        return e.record if e else None

    def get_series(self, instrument_id: int, interval: Interval) -> BarSeries | None:
        e = self.entries.get(instrument_id)
        if e is None or interval is not Interval.D1 or not e.bars:
            return None
        return BarSeries(instrument_id, interval, e.bars, e.source, trust="UNVERIFIED")


LIVE_BARS_VERSION = "hint-live-bars-v1"
LIVE_INTERVALS = {"5m": Interval.M5, "15m": Interval.M15, "1h": Interval.H1}
LIVE_BUDGET = 6.0  # seconds for the broker chain; the API request limit is 10 s


def _row_bar(r: dict[str, Any]) -> StoredBar | None:
    ts = _ts(r.get("t"))
    o, h, lo, c = r.get("o"), r.get("h"), r.get("l"), r.get("c")
    if ts is None or None in (o, h, lo, c):
        return None  # a bar with a missing price is left out, never filled in
    return StoredBar(ts, float(o), float(h), float(lo), float(c),  # type: ignore[arg-type]
                     None if r.get("v") is None else float(r["v"]))  # fmt: skip


def live_series(iid: int, got: dict[str, Any]) -> tuple[dict[Interval, BarSeries], list[str]]:
    """BrokerDataService.hint_series -> BarSeries per interval, plus flags naming the source
    and the feed (REALTIME / DELAYED / unknown: never assumed real time)."""
    out: dict[Interval, BarSeries] = {}
    used: list[str] = []
    feed = got.get("feed")
    feed_txt = feed if feed in ("REALTIME", "DELAYED", "DELAYED_FROZEN") else "FEED_UNKNOWN"
    for key, iv in LIVE_INTERVALS.items():
        sec = got.get(key) or {}
        data = sec.get("data") or {}
        bars = tuple(b for b in map(_row_bar, data.get("rows") or ()) if b is not None)
        if sec.get("source") is None or len(bars) < 2:
            continue
        try:
            basis = PriceAdjustment(str(data.get("basis")))
        except ValueError:
            basis = PriceAdjustment.NONE
        src = f"{sec['source']} ({feed_txt.lower()}; broker chain)"
        out[iv] = BarSeries(iid, iv, tuple(sorted(bars, key=lambda b: b.ts)), src, basis,
                            trust="UNVERIFIED")  # fmt: skip
        used.append(f"{key}={sec['source']}")
    flags: list[str] = []
    if used:
        flags.append(f"MOMENTUM_LIVE_BARS:{','.join(used)}")
        if feed in ("DELAYED", "DELAYED_FROZEN"):
            flags.append("DELAYED_QUOTES")
        elif feed != "REALTIME":
            flags.append("FEED_TYPE_UNKNOWN")
    return out, flags


class _LiveOverlay:
    """The stored prices, with this instrument's intraday intervals replaced by broker bars."""

    def __init__(self, base: PriceBarRepository, iid: int,
                 series: dict[Interval, BarSeries]) -> None:  # fmt: skip
        self._base, self._iid, self._series = base, iid, series

    def is_configured(self) -> bool:
        return True

    def get_series(self, instrument_id: int, interval: Interval) -> BarSeries | None:
        if instrument_id == self._iid and interval in self._series:
            return self._series[interval]
        return self._base.get_series(instrument_id, interval)


class HintService:
    def __init__(
        self,
        data: MarketDataAccess,
        instruments: InstrumentService,
        market: MarketOverviewService,
        news: NewsRepository,
        clock: Clock,
        valuation: ValuationService | None = None,
        *,
        search: SymbolSearchService | None = None,
        options: OptionsLookup | None = None,
        adhoc_bars: BarsLoader | None = None,
        use_valuation: bool = False,
        broker: BrokerDataService | None = None,
    ) -> None:
        self._broker = broker
        self._data, self._instruments, self._market = data, instruments, market
        self._news, self._clock = news, clock
        self._valuation = valuation if use_valuation else None
        self._filings = valuation  # SEC filings (SIC -> sector benchmark), opt-in or not
        self._search, self._options, self._adhoc_bars = search, options, adhoc_bars
        self._adhoc = _AdhocRepos()
        self._adhoc_data = MarketDataAccess(self._adhoc, self._adhoc, clock)
        self._adhoc_ids: dict[str, int] = {}

    # ---- search ----------------------------------------------------------------------------

    async def search(self, q: str, limit: int = 20) -> ServiceResult[JSON]:
        t = self._clock()
        if self._search is None:
            return ServiceResult(ContractStatus.INSUFFICIENT_DATA,
                                 {"query": q, "results": [], "flags": [SEARCH_UNAVAILABLE]},
                                 Trust.UNVERIFIED, t, flags=(SEARCH_UNAVAILABLE,))  # fmt: skip
        out = await self._search.search(q, limit)
        status = ContractStatus.PARTIAL if out["flags"] else ContractStatus.OK
        return ServiceResult(status, out, Trust.UNVERIFIED, t, sources=("sec_edgar", "seed"),
                             flags=tuple(out["flags"]))  # fmt: skip

    # ---- instruments -----------------------------------------------------------------------

    async def _adhoc_instrument(self, ref: str) -> InstrumentRecord:
        if self._search is None:
            raise NotFoundError("instrument", ref)
        inst = await self._search.resolve(ref)
        if inst is None:
            raise NotFoundError("instrument", ref)
        iid = self._adhoc_ids.setdefault(inst.ticker, ADHOC_ID_BASE + len(self._adhoc_ids) + 1)
        now = self._clock()
        cached = self._adhoc.entries.get(iid)
        if cached is None or now - cached.fetched_at >= ADHOC_BARS_TTL:
            record = InstrumentRecord(iid, inst.ticker, inst.name, AssetType.STOCK, "USD", "NYSE")
            bars: tuple[StoredBar, ...] = ()
            source = "none"
            if self._adhoc_bars is not None:
                try:
                    got, source = await self._adhoc_bars(inst.ticker)
                    bars = tuple(got)
                except Exception as exc:  # vendor errors carry no secrets
                    log.warning("ad-hoc bars for %s unavailable: %s", inst.ticker,
                                type(exc).__name__)  # fmt: skip
            self._adhoc.entries[iid] = _AdhocEntry(record, bars, source, now)
        return self._adhoc.entries[iid].record

    # ---- hint ------------------------------------------------------------------------------

    async def hint(self, ref: str, as_of: datetime | None = None) -> ServiceResult[JSON]:
        t = resolve_as_of(as_of, self._clock)
        if ref.startswith("adhoc:") and self._search is not None:
            seeded = self._search.seed_id(ref)  # a watch-list ticker typed or linked by name
            if seeded is not None:
                ref = str(seeded)
        adhoc = ref.startswith("adhoc:")
        if adhoc:
            inst = await self._adhoc_instrument(ref)
            data = self._adhoc_data
        else:
            if not ref.isdigit():
                raise NotFoundError("instrument", ref)
            if not self._data.is_configured():
                return not_configured(t)
            found = self._data.instrument(int(ref))
            if found is None:
                raise NotFoundError("instrument", ref)
            inst, data = found, self._data
        if self._filings is not None and self._filings.live:
            await self._filings.prepare(inst.symbol, 5.0)  # SEC inputs; the fetch goes on after
            if as_of is None:  # "now" after the fetch, so just-received inputs are known
                t = resolve_as_of(None, self._clock)
        ctx = self._market.context(t)
        sector, sector_flag = self._sector(inst.symbol, ctx, t)
        from pqp.services.analysis import analyse_instrument  # same entry the research uses

        live_flags: list[str] = []
        if self._broker is not None and as_of is None:  # live bars only for "now"
            got = await self._broker.hint_series(inst.symbol, LIVE_BUDGET)
            series, live_flags = live_series(inst.instrument_id, got)
            if series:
                data = MarketDataAccess(data.instruments,
                                        _LiveOverlay(data.prices, inst.instrument_id, series),
                                        self._clock)  # fmt: skip
        news_items = None if adhoc else self._news.get(inst.instrument_id)
        a = analyse_instrument(inst, data, t, ctx, news_items, True, sector)
        inputs, missing = self._inputs(inst, a, ctx, t, adhoc)
        result = compute_hint(inputs)
        value = result.as_dict() | {
            "instrument": {"ref": ref, "symbol": inst.symbol, "name": inst.name,
                           "adhoc": adhoc},
            "missing_components": missing,
        }  # fmt: skip
        status = (ContractStatus.INSUFFICIENT_DATA if result.hint.value == "INSUFFICIENT_DATA"
                  else ContractStatus.PARTIAL)  # fmt: skip
        sources = tuple(sorted({c.source for c in result.components}))
        return ServiceResult(status, value, Trust.UNVERIFIED, t,
                             a.last.known_at if a.last else None, sources,
                             tuple(dict.fromkeys([*result.flags, self._valuation_flag(),
                                                  *self._valuation_state(inst.symbol),
                                                  *sector_flag, *live_flags,
                                                  *a.flags])))  # fmt: skip

    def _sector(self, symbol: str, ctx: Any, t: datetime) -> tuple[Any, tuple[str, ...]]:
        """The sector ETF's daily series via the SEC SIC code (sector-map-v1), and its flag."""
        sic = self._filings.sic(symbol) if self._filings is not None else None
        etf = sector_etf(sic)
        if etf is None:
            return None, ((f"SECTOR_UNMAPPED:SIC {sic}",) if sic else ())
        iid = ctx.setup.sectors.get(etf) if ctx is not None else None
        series = self._data.series(iid, Interval.D1, t) if iid is not None else None
        if series is None:
            return None, (f"SECTOR_BENCHMARK_NOT_COLLECTED:{etf}",)
        return series, (f"SECTOR_BENCHMARK:{etf} ({SECTOR_MAP_VERSION}, SIC {sic})",)

    def _valuation_state(self, symbol: str) -> tuple[str, ...]:
        """VALUATION_COLLECTING while the SEC inputs are still being fetched (V then waits)."""
        v = self._valuation
        return ("VALUATION_COLLECTING",) if v is not None and v.collecting(symbol) else ()

    def _valuation_flag(self) -> str:
        return VALUATION_DISABLED if self._valuation is None else VALUATION_OPT_IN

    def _valuation_input(self, inst: InstrumentRecord, t: datetime
                         ) -> tuple[Scored | None, str | None]:  # fmt: skip
        if self._valuation is None:
            return None, None
        if self._valuation.live:  # street-v1 median (user decision 2026-12-22)
            st = self._valuation.street_for_symbol(inst.symbol, t)
            if st is None or st.score is None:
                return None, None
            return (Scored(st.score, st.confidence, "valuation-street-v1 median (UNVERIFIED)", t),
                    st.verdict)  # fmt: skip
        report = self._valuation.report(inst.instrument_id, t)
        if report is None or report.valuation_score is None:
            return None, None
        score = Scored(float(report.valuation_score), float(report.valuation_confidence),
                       "valuation-dcf (UNVERIFIED)", t)  # fmt: skip
        return score, report.valuation_status.value

    def _inputs(self, inst: InstrumentRecord, a: InstrumentAnalysis, ctx: Any, t: datetime,
                adhoc: bool) -> tuple[HintInputs, list[str]]:  # fmt: skip
        live = self._valuation is not None and self._valuation.live
        valuation, status = (None, None) if adhoc and not live else self._valuation_input(inst, t)
        momentum = entry = None
        if a.dual is not None:
            m = a.dual.momentum
            if m.score is not None:
                momentum = Scored(float(m.score), float(m.confidence),
                                  short_source(a.sources) or "bars", a.as_of)  # fmt: skip
            st = a.dual.entry_safety.state
            entry = st.value if st is not None else None
        risk = level_name(a.stock_risk.level) if a.stock_risk is not None else None
        coverage = float(a.stock_risk.coverage) if a.stock_risk is not None else 0.0
        market = level_name(ctx.risk.level) if ctx is not None else None
        cal = get_calendar(inst.calendar_code)
        news = news_score(news_events(a), t, calendar_day_counter(cal), cal.local_date)
        opts = {} if adhoc or self._options is None else options_inputs(
            self._options(inst.symbol))  # fmt: skip
        inputs = HintInputs(valuation=valuation, valuation_status=status, momentum=momentum,
                            options=opts, news=news, risk_level=risk, risk_coverage=coverage,
                            risk_source="stock-risk", entry_state=entry,
                            market_risk_level=market)  # fmt: skip
        present = {"V": valuation, "M": momentum, "O": opts or None, "N": news, "R": risk}
        missing = [k for k in WEIGHTS if present[k] is None]
        return inputs, missing


__all__ = ["ADHOC_ID_BASE", "HintService", "news_events", "options_inputs"]
