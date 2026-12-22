"""R9-4: research repositories backed by REAL collected data (read only, memory only).

Service layer (the only layer allowed to compose the Phase 5-8 engine inputs); the runtime only
passes the live hub in (duck-typed: bars / intraday / actions / macro caches, news store).

Until R9 the runtime handed the research services `empty_repositories()`, so every research page
was empty even with live sources configured. These adapters let the Phase 5-8 services read what
the live hub actually collected - nothing is fabricated, nothing is written to any database:

- instruments / watch list: the seed file `config/watchlist.seed.yaml` (read only; ids = seed
  order, the same ids the hub uses);
- prices: the hub's Yahoo bars (1d, 1h, 15m as collected; 1w aggregated from 1d on the calendar
  week grid). Yahoo is an unofficial, delayed source - the series carry its name and the trust of
  the seed symbol mapping (VERIFIED only when the mapping was verified with a real API);
- market set-up: the seed indices, stocks and sector ETFs plus the hub's FRED series (DGS10,
  DGS2, VIX close, broad-dollar PROXY for DXY, HY OAS);
- news: the hub's news store, per instrument;
- back-test data set: raw (split-REVERSED) daily bars rebuilt from Yahoo's split-adjusted
  closes and Yahoo's split list - only once the split list has been fetched; today's constituents
  -> `point_in_time=False` (survivorship bias is flagged by the engine).

Holdings and valuation assumptions are user-supplied: they stay unconfigured (no defaults)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from pqp.backtest.data import Bar as BtBar
from pqp.backtest.data import (
    Benchmark,
    BenchmarkPoint,
    Dataset,
    Instrument,
    Membership,
    SignalPoint,
    Universe,
    session_close,
)
from pqp.backtest.data import CorporateAction as BtAction
from pqp.backtest.types import Trust
from pqp.calendar import get_calendar
from pqp.core.enums import AssetType, CorporateActionType, Interval, PriceAdjustment
from pqp.instruments.seed import load_seed
from pqp.intelligence.news import NewsItem
from pqp.services.container import Repositories
from pqp.services.repositories import (
    BarSeries,
    InstrumentRecord,
    MarketSetup,
    StoredBar,
    WatchlistRecord,
)

SEED = Path(__file__).resolve().parents[3] / "config" / "watchlist.seed.yaml"
VENDOR = "yfinance"
# regime input key -> FRED series (DXY is ICE's index: FRED has only the broad dollar PROXY)
RATE_SERIES: Mapping[str, str] = {"DGS10": "DGS10", "DGS2": "DGS2", "DXY": "DTWEXBGS",
                                   "HY_OAS": "BAMLH0A0HYM2"}  # fmt: skip
VIX_SERIES = "VIXCLS"
# seed ETFs that are sector funds (the rest track broad indices); R10-3: the SPDR sector ETFs are
# used as soon as the seed contains them (proposal config/proposals/watchlist.seed.r10-regime.yaml)
SECTOR_ETFS = frozenset({"SMH", "XLK", "XLF", "XLE", "XLU", "XLP", "XLY", "XLV", "XLI"})
VIX_SYMBOL = "VIX"
# leaders-v1 (2026-12-22, UNVALIDATED): the watch list's largest US companies, used by the regime
# model's "share of leaders above SMA50" (it needs at least 3 with history). A fixed list.
LEADER_SYMBOLS = ("AAPL", "MSFT", "NVDA", "GOOGL", "AMZN", "META", "TSLA")


@dataclass(frozen=True, slots=True)
class SeedEntry:
    instrument_id: int
    symbol: str
    name: str | None
    asset_type: AssetType
    currency: str
    vendor_symbol: str | None
    mapping_verified: bool


def seed_entries(path: Path = SEED) -> list[SeedEntry]:
    seed = load_seed(path)
    out = []
    for i, inst in enumerate(seed.instruments, start=1):
        m = inst.mappings.get(VENDOR)
        out.append(SeedEntry(i, inst.symbol, inst.name, inst.asset_type,
                             getattr(inst, "currency", None) or "USD",
                             m.symbol if m is not None and m.symbol else None,
                             m is not None
                             and str(m.verification).lower() == "verified"))  # fmt: skip
    return out


def _f(v: Any) -> float | None:
    return None if v is None else float(v)


class SeedInstrumentRepository:
    def __init__(self, entries: Sequence[SeedEntry]) -> None:
        self._by_id = {e.instrument_id: e for e in entries}

    def is_configured(self) -> bool:
        return bool(self._by_id)

    def get(self, instrument_id: int) -> InstrumentRecord | None:
        e = self._by_id.get(instrument_id)
        if e is None:
            return None
        return InstrumentRecord(e.instrument_id, e.symbol, e.name, e.asset_type, e.currency, "NYSE")


class SeedWatchlistRepository:
    def __init__(self, entries: Sequence[SeedEntry], name: str = "core") -> None:
        self._record = WatchlistRecord(name, f"{name} (seed watch list)",
                                       tuple(e.instrument_id for e in entries))  # fmt: skip

    def is_configured(self) -> bool:
        return bool(self._record.instrument_ids)

    def list(self) -> Sequence[WatchlistRecord]:
        return [self._record]

    def get(self, watchlist_id: str) -> WatchlistRecord | None:
        return self._record if watchlist_id == self._record.id else None


def _stored(series: Any) -> tuple[StoredBar, ...]:
    out = []
    for b in series.bars:
        o, h, lo, c = _f(b.open), _f(b.high), _f(b.low), _f(b.close)
        if None in (o, h, lo, c):
            continue  # incomplete vendor row: skipped, never filled
        out.append(StoredBar(b.bar_start_ts, o, h, lo, c, _f(b.volume)))  # type: ignore[arg-type]
    # R9 audit: a vendor may repeat a bar start; keep ONE row per start (the last delivered)
    by_ts = {x.ts: x for x in out}
    return tuple(sorted(by_ts.values(), key=lambda x: x.ts))


def weekly(bars: Sequence[StoredBar], calendar_code: str = "NYSE") -> tuple[StoredBar, ...]:
    """1w bars from 1d bars: one bar per ISO week, start = the week's first session open (the
    pqp.calendar convention), OHLC aggregated, volume summed (None if any day lacks it)."""
    cal = get_calendar(calendar_code)
    groups: dict[tuple[int, int], list[StoredBar]] = {}
    for b in bars:
        iso = cal.local_date(b.ts).isocalendar()
        groups.setdefault((iso[0], iso[1]), []).append(b)
    out = []
    for _, g in sorted(groups.items()):
        g.sort(key=lambda x: x.ts)
        vols = [x.volume for x in g]
        out.append(StoredBar(g[0].ts, g[0].open, max(x.high for x in g), min(x.low for x in g),
                             g[-1].close,
                             None if any(v is None for v in vols) else sum(vols)))  # type: ignore[arg-type]  # fmt: skip
    return tuple(out)


class HubPriceRepository:
    """Bars the live hub collected (memory only). 5m is not collected -> None (no data)."""

    def __init__(self, hub: Any, entries: Sequence[SeedEntry]) -> None:
        self._hub = hub
        self._by_id = {e.instrument_id: e for e in entries if e.vendor_symbol}

    def is_configured(self) -> bool:
        return bool(self._hub.bars_cache)

    def _source(self, series: Any) -> str:
        return f"{series.source} (unofficial, delayed / end-of-day; {series.feed.value})"

    def get_series(self, instrument_id: int, interval: Interval) -> BarSeries | None:
        e = self._by_id.get(instrument_id)
        if e is None or e.vendor_symbol is None:
            return None
        trust = "VERIFIED" if e.mapping_verified else "UNVERIFIED"
        if interval in (Interval.D1, Interval.W1):
            s = self._hub.bars_cache.get(e.vendor_symbol)
            if s is None:
                return None
            bars = _stored(s)
            if interval is Interval.W1:
                bars = weekly(bars)
            src = self._source(s) + ("; 1w aggregated from 1d" if interval is Interval.W1 else "")
            return BarSeries(instrument_id, interval, bars, src, s.adjustment, trust,
                             self._splits(e))  # fmt: skip
        s = self._hub.intraday_cache.get((e.vendor_symbol, interval.value))
        if s is None:
            return None
        return BarSeries(instrument_id, interval, _stored(s), self._source(s), s.adjustment, trust,
                         self._splits(e))  # fmt: skip

    def _splits(self, e: SeedEntry) -> tuple[date, ...]:
        """Split ex-dates the hub fetched for this symbol (empty until the actions job ran)."""
        acts = self._hub.actions_cache.get(e.vendor_symbol) or ()
        return tuple(sorted({a.ex_date for a in acts
                             if a.action_type is CorporateActionType.SPLIT}))  # fmt: skip


def _points(obs: Sequence[Mapping[str, Any]]) -> tuple[tuple[date, float], ...]:
    return tuple((date.fromisoformat(o["date"]), float(o["value"]))
                 for o in obs if o.get("value") is not None)  # fmt: skip


class HubMarketSetupRepository:
    def __init__(self, hub: Any, entries: Sequence[SeedEntry]) -> None:
        self._hub = hub
        self._entries = list(entries)

    def is_configured(self) -> bool:
        return bool(self._hub.bars_cache)

    def get(self) -> MarketSetup | None:
        if not self.is_configured():
            return None
        es = self._entries
        indices = {e.symbol: e.instrument_id for e in es
                   if e.asset_type is AssetType.INDEX and e.symbol != VIX_SYMBOL}  # fmt: skip
        vix = next((e.instrument_id for e in es if e.symbol == VIX_SYMBOL), None)
        rates = {}
        for key, sid in RATE_SERIES.items():
            cached = self._hub.macro_cache.get(sid)
            if cached and (pts := _points(cached["observations"])):
                rates[key] = pts
        source = (f"{self._hub.macro_source.code} (FRED; DXY = DTWEXBGS broad-dollar proxy)"
                  if rates and self._hub.macro_source is not None else "UNKNOWN")  # fmt: skip
        return MarketSetup(
            indices=indices, benchmark="SPX" if "SPX" in indices else next(iter(indices), "SPX"),
            vix=vix, rates=rates, rates_source=source,
            members=tuple(e.instrument_id for e in es if e.asset_type is AssetType.STOCK),
            sectors={e.symbol: e.instrument_id for e in es if e.symbol in SECTOR_ETFS},
            leaders=tuple(e.instrument_id for e in es if e.symbol in LEADER_SYMBOLS),
            calendar_code="NYSE")  # fmt: skip


class HubNewsRepository:
    """Stories from the hub's news store mentioning the instrument (as collected)."""

    def __init__(self, hub: Any, entries: Sequence[SeedEntry]) -> None:
        self._hub = hub
        self._by_id = {e.instrument_id: e for e in entries}

    def is_configured(self) -> bool:
        return self._hub.news is not None

    def get(self, instrument_id: int) -> Sequence[NewsItem] | None:
        e = self._by_id.get(instrument_id)
        if e is None or not self.is_configured():
            return None
        items = []
        seen = set()
        for sym in {e.symbol, e.vendor_symbol} - {None}:
            for a in self._hub.news_store.latest(symbol=sym, limit=200):
                if a.published_at is None or a.article_url in seen:
                    continue  # no publication time -> unusable for point-in-time analysis
                seen.add(a.article_url)
                items.append(NewsItem(a.source_name or a.provider, a.article_url, a.headline,
                                      a.summary or "", a.published_at, a.fetched_at))  # fmt: skip
        return items


def raw_from_split_adjusted(
    closes: Sequence[tuple[date, float]], splits: Sequence[tuple[date, float]]
) -> list[float]:
    """Undo split adjustment: a price dated before a split's ex-date is multiplied by that split's
    ratio (new shares per old share)."""
    out = []
    for d, px in closes:
        factor = 1.0
        for ex, ratio in splits:
            if d < ex:
                factor *= ratio
        out.append(px * factor)
    return out


def _ex_open(ex_date: date) -> datetime | None:
    """Yahoo gives no declaration time. An action is necessarily public by its ex-date's regular
    open (the exchange applies it there), so that open is a valid UPPER bound of its knowledge
    time - later than the real announcement, never earlier (no look-ahead)."""
    s = get_calendar("NYSE").session(ex_date)
    return s.regular_open if s is not None else None


MOMENTUM_WINDOW = 63  # sessions (~3 months); display / research choice, UNVALIDATED
VOL_WINDOW = 63


def price_signals(instrument_id: int, closes: Sequence[tuple[date, float]], source: str,
                  verified: bool) -> list[SignalPoint]:  # fmt: skip
    """Signals derived from split-ADJUSTED daily closes (returns are split-invariant), each known
    at its own session's regular close - never earlier (point in time):
    momentum = close_t / close_{t-63} - 1; volatility = annualised stdev of 63 daily returns."""
    out = []
    trust = Trust.VERIFIED if verified else Trust.UNVERIFIED
    src = f"derived from {source} daily closes (R9)"
    for i in range(MOMENTUM_WINDOW, len(closes)):
        d, c = closes[i]
        known = session_close("NYSE", d)
        base = closes[i - MOMENTUM_WINDOW][1]
        if base > 0:
            out.append(SignalPoint(instrument_id, "momentum", c / base - 1, d, known,
                                   source=src, trust=trust))  # fmt: skip
        rets = [closes[j][1] / closes[j - 1][1] - 1 for j in range(i - VOL_WINDOW + 1, i + 1)
                if closes[j - 1][1] > 0]  # fmt: skip
        if len(rets) >= 2:
            m = sum(rets) / len(rets)
            sd = (sum((r - m) ** 2 for r in rets) / (len(rets) - 1)) ** 0.5
            out.append(SignalPoint(instrument_id, "volatility", sd * 252**0.5, d, known,
                                   source=src, trust=trust))  # fmt: skip
    return out


class HubBacktestDatasetRepository:
    """Daily RAW bars for the back-test engine, rebuilt from Yahoo (see module doc)."""

    def __init__(self, hub: Any, entries: Sequence[SeedEntry]) -> None:
        self._hub = hub
        self._entries = [e for e in entries if e.vendor_symbol]

    def is_configured(self) -> bool:
        return bool(self._hub.bars_cache) and self._hub.actions_checked_at is not None

    def get(self) -> Dataset | None:
        if not self.is_configured():
            return None
        cal = get_calendar("NYSE")
        now = self._hub.clock()
        bars: list[BtBar] = []
        instruments: list[Instrument] = []
        members: list[Membership] = []
        actions: list[BtAction] = []
        signals: list[SignalPoint] = []
        bench: tuple[BenchmarkPoint, ...] = ()
        for e in self._entries:
            s = self._hub.bars_cache.get(e.vendor_symbol)
            if s is None:
                continue
            # R9 audit: only FINAL sessions (regular close <= now): today's forming bar would
            # otherwise enter the back-test with a provisional close labelled as the close
            rows = [(cal.local_date(b.ts), b) for b in _stored(s)
                    if session_close("NYSE", cal.local_date(b.ts)) <= now]  # fmt: skip
            if not rows:
                continue
            if e.asset_type is AssetType.INDEX:
                if e.symbol == "SPX":
                    # a closing level is public at its session's regular close
                    bench = tuple(BenchmarkPoint(d, b.close, session_close("NYSE", d))
                                  for d, b in rows)  # fmt: skip
                continue
            if s.adjustment is not PriceAdjustment.SPLIT:
                continue  # only split-adjusted (reversible) or raw series are used
            acts = self._hub.actions_cache.get(e.vendor_symbol)
            if acts is None:
                continue  # split list not fetched for this symbol: cannot rebuild raw prices
            splits = sorted(
                (a.ex_date, float(a.split_ratio))
                for a in acts
                if a.action_type is CorporateActionType.SPLIT and a.split_ratio
            )
            factors = raw_from_split_adjusted([(d, 1.0) for d, _ in rows], splits)
            for (d, b), k in zip(rows, factors, strict=True):
                src = f"{s.source} (split-reversed)"
                bars.append(BtBar(e.instrument_id, d, b.open * k, b.high * k, b.low * k,
                                  b.close * k, b.volume, source=src))  # fmt: skip
            for a in acts:
                known = _ex_open(a.ex_date)
                if a.action_type is CorporateActionType.SPLIT and a.split_ratio:
                    actions.append(
                        BtAction(
                            e.instrument_id,
                            a.ex_date,
                            "SPLIT",
                            float(a.split_ratio),
                            known,
                            "EX_DATE_OPEN_UPPER_BOUND",
                        )
                    )
                elif a.action_type is CorporateActionType.CASH_DIVIDEND and a.cash_amount:
                    later = [r for ex, r in splits if a.ex_date < ex]
                    f = 1.0
                    for r in later:
                        f *= r
                    actions.append(BtAction(e.instrument_id, a.ex_date, "DIVIDEND",
                                            float(a.cash_amount) * f, known,
                                            "EX_DATE_OPEN_UPPER_BOUND"))  # fmt: skip
            signals += price_signals(e.instrument_id, [(d, b.close) for d, b in rows],
                                     s.source, e.mapping_verified)  # fmt: skip
            first = rows[0][0]
            instruments.append(Instrument(e.instrument_id, ((e.symbol, first, None),), first))
            members.append(Membership(e.instrument_id, first))
        if not bars:
            return None
        return Dataset("NYSE", bars, instruments,
                       Universe("seed watch list (today's constituents)", tuple(members),
                                point_in_time=False, source="config/watchlist.seed.yaml"),
                       signals=signals, actions=actions,
                       benchmark=(Benchmark("SPX", "yahoo (unofficial)", bench)
                                  if bench else None))  # fmt: skip


def live_research_repositories(hub: Any, base: Repositories | None = None,
                               seed: Path = SEED) -> Repositories:  # fmt: skip
    """Research repositories over the hub's collected data (holdings / valuation unchanged)."""
    entries = seed_entries(seed)
    return replace(
        base or Repositories(),
        instruments=SeedInstrumentRepository(entries),
        watchlists=SeedWatchlistRepository(entries),
        prices=HubPriceRepository(hub, entries),
        market=HubMarketSetupRepository(hub, entries),
        news=HubNewsRepository(hub, entries),
        backtest_data=HubBacktestDatasetRepository(hub, entries),
    )


def research_data_status(hub: Any) -> dict[str, Any]:
    """What the research repositories can serve right now (counts only)."""
    return {
        "daily_series": len(hub.bars_cache),
        "intraday_series": sorted({iv for _, iv in hub.intraday_cache}),
        "intraday_count": len(hub.intraday_cache),
        "macro_series": sorted(hub.macro_cache),
        "actions_checked_at": hub.actions_checked_at.isoformat()
        if hub.actions_checked_at
        else None,
        "as_of": datetime.now(UTC).isoformat(),
    }
