"""Live data hub (Phase 3D-R1 runtime integration + 3E pipeline, in-memory; 2026-12-12).

Owns the running ingestion pieces for the configured, AUTHORISED real providers and exposes
plain read views for the service layer. Every periodic activity is a Job on the engine's
EXISTING JobScheduler (no second scheduler):

  quotes   -> IngestionEngine runner (snapshot polling)       -> health book / watchdog
  bars     -> IngestionOrchestrator tasks (fetch records, retry, de-dup, quality)
  news     -> NewsCollector (cross-provider de-dup, classification, quality)
  options  -> option-chain snapshots (on the configured symbols)
  kalshi   -> prediction-market snapshots (kept apart from equity prices)
  macro    -> FRED observations of the configured series catalog (with vintage dates)
  filings  -> SEC EDGAR filings of the watch list's companies (by CIK)
  financials -> FMP company profile + annual statements of the watch list's companies
  watchdog -> Watchdog.check() driving the RunnerSupervisor (bounded restarts)

Nothing here is persisted (durability IN_MEMORY_NOT_RECOVERABLE) unless a persistent task /
ledger store is injected (Phase 3D-P). No fake provider can be constructed here: adapters are
built only by the composition root (pqp.runtime.data_sources) from a fixed whitelist."""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Protocol

from pqp.core.enums import AssetType, Interval, VerificationStatus
from pqp.market_data.live_store import from_rows, merge, to_rows, window_start
from pqp.market_data.news.collector import NewsCollector
from pqp.market_data.news.store import InMemoryNewsStore, NewsRepository
from pqp.market_data.priority.live_quotes import Candidate, as_json, curate
from pqp.market_data.providers.base import (
    BarSeries,
    FilingsRequest,
    MacroRequest,
    MarketDataSource,
    SymbolRef,
)
from pqp.market_data.realtime.engine import IngestionEngine, ProviderIngestConfig
from pqp.market_data.realtime.health import ProviderHealthBook, Watchdog
from pqp.market_data.realtime.monitor import IngestionMonitor
from pqp.market_data.realtime.restart import InMemoryRestartLedger, RestartLedger, RunnerSupervisor
from pqp.market_data.realtime.scheduler import Job
from pqp.market_data.realtime.task_store import TaskStore, TaskWorker, task_spec
from pqp.market_data.realtime.tasks import DURABILITY, IngestionOrchestrator, IngestionTask

log = logging.getLogger(__name__)


class OptionsSource(Protocol):
    @property
    def code(self) -> str: ...

    async def get_option_chain(self, symbol: str, expiry: str | None = None) -> Any: ...


class PredictionSource(Protocol):
    @property
    def code(self) -> str: ...

    async def markets(self, *, status: str = "open", limit: int = 100) -> Any: ...


class MacroSource(Protocol):
    @property
    def code(self) -> str: ...

    async def fetch_macro(self, request: Any) -> Any: ...


class FilingsSource(Protocol):
    @property
    def code(self) -> str: ...

    async def fetch_filings(self, request: Any) -> Any: ...


class FinancialsSource(Protocol):
    @property
    def code(self) -> str: ...

    async def profile(self, symbol: str) -> Any: ...

    async def statements(self, symbol: str, statement: str, period: str = "annual",
                         limit: int = 5) -> Any: ...  # fmt: skip


@dataclass(frozen=True)
class MacroSeries:
    """One entry of config/macro_series.yaml (documentation-checked ids)."""

    series_id: str
    name: str
    frequency: str
    units: str
    seasonal_adjustment: str
    verification: str


@dataclass(frozen=True)
class Company:
    """A watch-list operating company: CIK from the seed file (as recorded there, usually
    UNVERIFIED) and whether the issuer files company financials."""

    symbol: str
    cik: str | None
    cik_verification: str
    has_financial_statements: bool


@dataclass(frozen=True)
class QuoteFeed:
    """A further real-time quote provider next to the primary snapshot source: its own vendor
    symbols and, when it pushes, its stream (connection events go to the health book)."""

    source: MarketDataSource
    symbols: Sequence[SymbolRef]
    stream: Any = None  # StreamClient
    snapshot_interval_s: float = 60.0


@dataclass
class LateFeed:
    """A quote provider that may become reachable later (e.g. IB Gateway started after PQP).
    `probe()` returns its current status entry and, once it can run, the QuoteFeed; while it
    runs `describe(source)` adds live details (e.g. the IBKR API state)."""

    code: str
    probe: Callable[[], tuple[dict[str, Any], QuoteFeed | None]]
    describe: Callable[[Any], dict[str, Any]] | None = None
    interval_s: float = 60.0


@dataclass
class HubConfig:
    watchlist: Sequence[SymbolRef]
    companies: dict[str, str] = field(default_factory=dict)
    option_symbols: Sequence[str] = ()
    quote_interval_s: float = 60.0
    bars_interval_s: float = 6 * 3600.0
    bars_lookback_days: int = 400
    # R9: intraday research bars (Yahoo 1h / 15m, delayed) and corporate actions (split reversal)
    intraday_interval_s: float = 1800.0
    intraday_lookback_days: tuple[tuple[str, int], ...] = (
        ("1h", 180),
        ("15m", 30),
        ("5m", 30),
    )  # 5m: momentum M5 (Yahoo <= 60 d)
    actions_interval_s: float = 24 * 3600.0
    official_interval_s: float = 3 * 3600.0  # official data sets change daily or slower
    news_interval_s: float = 600.0
    options_interval_s: float = 900.0
    kalshi_interval_s: float = 300.0
    watchdog_interval_s: float = 30.0
    macro_series: Sequence[MacroSeries] = ()
    macro_lookback_days: int = 3 * 365
    macro_interval_s: float = 6 * 3600.0
    research_companies: Sequence[Company] = ()
    filings_forms: Sequence[str] = ("10-K", "10-Q", "8-K", "20-F", "6-K", "DEF 14A", "S-1")
    filings_lookback_days: int = 365
    filings_interval_s: float = 6 * 3600.0
    financials_interval_s: float = 24 * 3600.0
    financials_years: int = 5
    watchlist_basis: str = ""  # where the watch list came from (shown to the user)
    quote_priority: Sequence[Any] = ()  # PriorityRule rows (config/quote_priority.yaml)


@dataclass
class Persistence:
    """Phase 3D-P stores (PostgreSQL, local application database) - all optional parts of ONE
    explicit opt-in (PQP_INGESTION_MODE=persistent)."""

    task_store: TaskStore
    ledger: RestartLedger
    health_log: Any  # HealthEventSink
    snapshots: Any  # PgHealthSnapshots
    alerts: Callable[[Any], None]
    news_store: NewsRepository
    boot_id: str
    recoverability: str = "VERIFIED_ON_ISOLATED_TEST_CLUSTERS_ONLY"


class _PersistingObserver:
    """Health book + durable copy of every connection fact (same seq rules)."""

    def __init__(self, book: ProviderHealthBook, log: Any) -> None:
        self._book, self._log = book, log

    def observe_quote(self, provider: str, obs: Any, now: datetime) -> None:
        self._book.observe_quote(provider, obs, now)

    def observe_failure(self, provider: str, exc: BaseException, now: datetime) -> None:
        self._book.observe_failure(provider, exc, now)

    def publish_health(self, event: Any) -> bool:
        applied = self._book.publish_health(event)
        self._log.publish_health(event)  # raises if the store is down: never silently lost
        return applied


def _f(v: Decimal | None) -> float | None:
    return None if v is None else float(v)


def _iso(v: datetime | None) -> str | None:
    return v.isoformat() if v else None


class LiveDataHub:
    def __init__(self, config: HubConfig, *, quotes: MarketDataSource | None = None,
                 bars: MarketDataSource | None = None, news: NewsCollector | None = None,
                 options: OptionsSource | None = None, kalshi: PredictionSource | None = None,
                 macro: MacroSource | None = None, filings: FilingsSource | None = None,
                 financials: FinancialsSource | None = None,
                 quote_feeds: Sequence[QuoteFeed] = (),
                 late_feeds: Sequence[LateFeed] = (),
                 options_engine: Any = None,
                 source_status: dict[str, dict[str, Any]] | None = None,
                 ledger: RestartLedger | None = None,
                 persistence: Persistence | None = None,
                 clock: Callable[[], datetime] | None = None) -> None:  # fmt: skip
        self.config = config
        self.clock = clock or (lambda: datetime.now(UTC))
        self.persistence = persistence
        self.health = ProviderHealthBook(clock=self.clock)
        self.ledger = persistence.ledger if persistence else (ledger or InMemoryRestartLedger())
        self.watchdog = Watchdog(self.health, clock=self.clock, ledger=self.ledger,
                                 heartbeat_timeout=timedelta(seconds=max(
                                     180.0, 3 * config.quote_interval_s)),
                                 no_data_after=timedelta(seconds=max(
                                     900.0, 5 * config.quote_interval_s)),
                                 restart_on_failures=True)  # fmt: skip
        observer: Any = (_PersistingObserver(self.health, persistence.health_log)
                         if persistence else self.health)  # fmt: skip
        if persistence:
            self.watchdog.listeners.append(persistence.alerts)
        self.engine = IngestionEngine(clock=self.clock, observer=observer,
                                      heartbeat=self.watchdog.heartbeat, tick_s=0.2)  # fmt: skip
        self.supervisor = RunnerSupervisor(self.engine, self.ledger, clock=self.clock)
        self.watchdog.restart_worker = self.supervisor.restart_or_raise
        bar_sources: dict[str, MarketDataSource] = {bars.code: bars} if bars else {}
        self.orchestrator = IngestionOrchestrator(bar_sources, clock=self.clock,
                                                  observers=[self.health.observe])  # fmt: skip
        self.monitor = IngestionMonitor(self.orchestrator, self.health, self.watchdog,
                                        scheduler=self.engine.scheduler, engine=self.engine,
                                        synthetic=False, clock=self.clock)  # fmt: skip
        self.quotes_source, self.bars_source = quotes, bars
        self.news, self.options_source, self.kalshi = news, options, kalshi
        self.macro_source, self.filings_source = macro, filings
        self.financials_source = financials
        self.quote_feeds = tuple(quote_feeds)
        self.late_feeds = tuple(late_feeds)
        self.options_engine = options_engine
        if news is not None and persistence is not None:
            news.store = persistence.news_store
            news.listeners.append(_news_audit(persistence.alerts))
        self.news_store: NewsRepository = news.store if news else InMemoryNewsStore()
        self.source_status = dict(source_status or {})
        self.bars_cache: dict[str, BarSeries] = {}
        self.intraday_cache: dict[tuple[str, str], BarSeries] = {}  # (vendor symbol, interval)
        self.actions_cache: dict[str, tuple[Any, ...]] = {}  # vendor symbol -> CorporateAction
        self.actions_checked_at: datetime | None = None
        self.official: Any = None  # R9 OfficialDataCollector (runtime layer), or None
        self.store: Any = None  # R10-1 LocalBarStore (PQP_MARKET_STORE=sqlite), or None
        self.prenews: Any = None  # MI-5B PreNewsRuntime (runtime layer), or None
        self.store_status: dict[str, Any] = {"mode": "MEMORY_ONLY"}
        self.options_cache: dict[str, Any] = {}
        self.kalshi_cache: list[Any] = []
        self.kalshi_at: datetime | None = None
        self.macro_cache: dict[str, dict[str, Any]] = {}
        self.filings_cache: dict[str, dict[str, Any]] = {}
        self.financials_cache: dict[str, dict[str, Any]] = {}
        self.errors: dict[str, str] = {}
        self.recovered: list[Any] = []
        self.started = False

    @property
    def mode(self) -> str:
        return "PERSISTENT" if self.persistence else DURABILITY

    # ---- lifecycle -----------------------------------------------------------------------------

    @property
    def configured(self) -> bool:
        return any((self.quotes_source, self.bars_source, self.news, self.options_source,
                    self.kalshi, self.macro_source, self.filings_source,
                    self.financials_source, self.options_engine, self.official, self.prenews,
                    *self.quote_feeds))  # fmt: skip
        # a late feed counts once it has joined (it is then one of quote_feeds)

    async def start(self) -> None:
        c = self.config
        if self.store is not None:
            self.restore_from_store()
        if self.persistence is not None:  # recovery of the previous process' leases
            self.recovered = self.persistence.task_store.reclaim_expired(
                self.persistence.boot_id, self.clock()
            )
        if self.quotes_source is not None and c.watchlist:
            self.engine.add_provider(ProviderIngestConfig(
                provider=self.quotes_source.code, source=self.quotes_source,
                symbols=tuple(c.watchlist), snapshot_interval_s=c.quote_interval_s,
                job_timeout_s=60.0, degrade_after=3, fail_after=6,
                probe_interval_s=max(60.0, c.quote_interval_s)))  # fmt: skip
            self.watchdog.register_worker(f"runner:{self.quotes_source.code}")
        for feed in self.quote_feeds:
            if not feed.symbols:
                continue
            self.engine.add_provider(ProviderIngestConfig(
                provider=feed.source.code, source=feed.source, symbols=tuple(feed.symbols),
                snapshot_interval_s=feed.snapshot_interval_s, job_timeout_s=60.0,
                degrade_after=3, fail_after=6, probe_interval_s=max(60.0,
                feed.snapshot_interval_s), stream=feed.stream))  # fmt: skip
            self.watchdog.register_worker(f"runner:{feed.source.code}")
        await self.engine.start()
        sched = self.engine.scheduler
        if self.bars_source is not None and c.watchlist:
            sched.add(Job("hub:bars", self.bars_source.code, self._guard("bars", self.refresh_bars),
                          c.bars_interval_s, 150, 600.0))  # fmt: skip
            sched.add(Job("hub:intraday", self.bars_source.code,
                          self._guard("intraday", self.refresh_intraday),
                          c.intraday_interval_s, 152, 900.0))  # fmt: skip
            if hasattr(self.bars_source, "get_corporate_actions"):
                sched.add(Job("hub:actions", self.bars_source.code,
                              self._guard("actions", self.refresh_actions),
                              c.actions_interval_s, 154, 600.0))  # fmt: skip
        if self.prenews is not None:
            pn_job = Job("hub:prenews", "kalshi", self._guard("prenews", self._prenews_tick),
                         300.0, 158, 600.0)  # fmt: skip
            self._prenews_job = pn_job
            sched.add(pn_job)
        if self.official is not None:
            sched.add(Job("hub:official", "official", self._guard("official",
                                                                    self.official.collect),
                          c.official_interval_s, 156, 600.0))  # fmt: skip
        if self.news is not None:
            sched.add(Job("hub:news", "news", self._guard("news", self.news.collect),
                          c.news_interval_s, 160, 300.0))  # fmt: skip
        if self.options_source is not None and c.option_symbols:
            sched.add(Job("hub:options", self.options_source.code,
                          self._guard("options", self.refresh_options), c.options_interval_s,
                          170, 300.0))  # fmt: skip
        if self.kalshi is not None:
            kalshi_job = self._guard("kalshi", self.refresh_kalshi)
            sched.add(Job("hub:kalshi", self.kalshi.code, kalshi_job, c.kalshi_interval_s, 180,
                          120.0))  # fmt: skip
        if self.macro_source is not None and c.macro_series:
            sched.add(Job("hub:macro", self.macro_source.code,
                          self._guard("macro", self.refresh_macro), c.macro_interval_s, 190,
                          900.0))  # fmt: skip
        if self.filings_source is not None and any(co.cik for co in c.research_companies):
            sched.add(Job("hub:filings", self.filings_source.code,
                          self._guard("filings", self.refresh_filings), c.filings_interval_s,
                          200, 900.0))  # fmt: skip
        if self.financials_source is not None and c.research_companies:
            sched.add(Job("hub:financials", self.financials_source.code,
                          self._guard("financials", self.refresh_financials),
                          c.financials_interval_s, 210, 1800.0))  # fmt: skip
        if self.options_engine is not None:
            eng = self.options_engine
            sched.add(Job("hub:options-reference", "options-intel",
                          self._guard("options-reference", eng.refresh_reference), 24 * 3600.0,
                          185, 900.0))  # fmt: skip
            sched.add(Job("hub:options-calibration", "options-intel",
                          self._guard("options-calibration", eng.refresh_calibration),
                          24 * 3600.0, 186, 900.0))  # fmt: skip
            sched.add(Job("hub:options-intel", "options-intel",
                          self._guard("options-intel", eng.refresh), 600.0, 187,
                          1500.0))  # fmt: skip
        for late in self.late_feeds:
            sched.add(Job(f"hub:late:{late.code}", late.code,
                          self._guard(f"late:{late.code}", self._late_check(late)),
                          late.interval_s, 140, 60.0))  # fmt: skip
        sched.add(Job("hub:watchdog", "watchdog", self._guard("watchdog", self._watch),
                      c.watchdog_interval_s, 50, 120.0), run_now=False)  # fmt: skip
        if self.persistence is not None:
            sched.add(Job("hub:health-snapshots", "health",
                          self._guard("snapshots", self._snapshot_health), 60.0, 60, 60.0),
                      run_now=False)  # fmt: skip
        self.started = True

    async def stop(self) -> None:
        """Graceful: hub jobs cancelled first (no new collection), then the orchestrator's
        unfinished runs, then the engine (runners, streams, scheduler)."""
        if self.started:
            for name in [n for n in self.engine.scheduler.jobs if n.startswith("hub:")]:
                await self.engine.scheduler.cancel(name)
            await self.orchestrator.shutdown()
            await self.engine.stop(drain_timeout_s=2.0)
            self.started = False

    def _guard(self, name: str, fn: Callable[[], Any]) -> Callable[[], Any]:
        async def run() -> None:
            try:
                await fn()
                self.errors.pop(name, None)
            except Exception as exc:  # recorded; the job keeps its schedule
                self.errors[name] = f"{type(exc).__name__}: {str(exc)[:160]}"
                log.warning("live data %s failed: %s", name, self.errors[name])
                raise

        return run

    def _late_check(self, late: LateFeed) -> Callable[[], Any]:
        async def check() -> None:
            entry, feed = late.probe()
            runner = self.engine.runners.get(late.code)
            if runner is None and feed is not None and feed.symbols:
                self.engine.add_provider(ProviderIngestConfig(
                    provider=late.code, source=feed.source, symbols=tuple(feed.symbols),
                    snapshot_interval_s=feed.snapshot_interval_s, job_timeout_s=60.0,
                    degrade_after=3, fail_after=6,
                    probe_interval_s=max(60.0, feed.snapshot_interval_s),
                    stream=feed.stream))  # fmt: skip
                self.watchdog.register_worker(f"runner:{late.code}")
                await self.engine.start(late.code)  # the other providers are not touched
                self.quote_feeds += (feed,)
                runner = self.engine.runners[late.code]
            if runner is not None and late.describe is not None:
                entry = {**entry, **late.describe(runner.config.source)}
            self.source_status[late.code] = entry

        return check

    async def _watch(self) -> None:
        await self.watchdog.check(runs=list(self.orchestrator.runs)[-50:],
                                  providers=list(self.health.stats))  # fmt: skip

    # ---- refresh jobs ----------------------------------------------------------------------------

    async def _snapshot_health(self) -> None:
        assert self.persistence is not None
        now = self.clock()
        for code in list(self.health.stats):
            self.persistence.snapshots.write(self.health.assess(code, now), now,
                                             timedelta(minutes=3))  # fmt: skip

    async def refresh_bars(self) -> None:
        assert self.bars_source is not None
        end = self.clock()
        start = end - timedelta(days=self.config.bars_lookback_days)
        if self.persistence is not None:
            await self._refresh_bars_durably(start, end)
            return
        for ref in self.config.watchlist:
            await self._fetch_store(ref, Interval.D1.value, start, end)

    async def refresh_intraday(self) -> None:
        """R9: 1h / 15m / 5m research bars (memory only, re-fetched; never written to a DB)."""
        assert self.bars_source is not None
        end = self.clock()
        for iv, days in self.config.intraday_lookback_days:
            for ref in self.config.watchlist:
                await self._fetch_store(ref, iv, end - timedelta(days=days), end)

    def _cached(self, ref: SymbolRef, iv: str) -> BarSeries | None:
        if iv == Interval.D1.value:
            return self.bars_cache.get(ref.vendor_symbol)
        return self.intraday_cache.get((ref.vendor_symbol, iv))

    def _set_cached(self, ref: SymbolRef, iv: str, series: BarSeries) -> None:
        if iv == Interval.D1.value:
            self.bars_cache[ref.vendor_symbol] = series
        else:
            self.intraday_cache[(ref.vendor_symbol, iv)] = series

    async def _fetch_store(self, ref: SymbolRef, iv: str, full_start: datetime,
                           end: datetime) -> None:  # fmt: skip
        """Fetch one (symbol, interval) window - incremental when the local store is on - merge
        into the cache (same source + basis only) and persist (R10-1)."""
        assert self.bars_source is not None
        code = self.bars_source.code
        cached = self._cached(ref, iv)
        start = full_start
        run_id = None
        if self.store is not None:
            adj = cached.adjustment.value if cached is not None else None
            last = (self.store.last_bar_start(ref.vendor_symbol, iv, code, adj)
                    if adj else None)  # fmt: skip
            start = window_start(last, iv, full_start)
            run_id = self.store.start_run(code, ref.vendor_symbol, iv, start, end)
        task = IngestionTask(f"bars-{iv}:{ref.vendor_symbol}", code, (ref,), iv, (start, end),
                             asset_type=ref.asset_type)  # fmt: skip
        run = await self.orchestrator.run(task)
        ok = [r.normalized for r in run.records
              if r.error_code is None and isinstance(r.normalized, BarSeries)]  # fmt: skip
        fresh = ok[0] if ok else None
        if fresh is None:
            if run_id is not None:
                err = next((r.error_code for r in run.records if r.error_code), "NO_DATA")
                self.store.finish_run(run_id, None, str(err))
            return
        try:
            merged = merge(cached, fresh)
        except ValueError as exc:  # basis / source changed: keep the fresh series alone
            self.errors[f"store:{ref.vendor_symbol}:{iv}"] = str(exc)[:160]
            merged = fresh
        self._set_cached(ref, iv, merged)
        if run_id is not None:
            trust = "VERIFIED" if ref.verification is VerificationStatus.VERIFIED else "UNVERIFIED"
            self.store.finish_run(run_id, self.store.upsert(to_rows(fresh, trust)))

    def restore_from_store(self) -> None:
        """Load every stored series of the watch list into the caches; abandon runs a previous
        process left RUNNING (their windows are fetched again by the next incremental run)."""
        assert self.store is not None
        stale = self.store.interrupted_runs()
        self.store.mark_abandoned([r[0] for r in stale])
        by_symbol = {r.vendor_symbol: r for r in self.config.watchlist}
        restored = 0
        for sym, iv, source, adj in self.store.series_keys():
            ref = by_symbol.get(sym)
            if ref is None or self.bars_source is None or source != self.bars_source.code:
                continue
            series = from_rows(self.store.rows(sym, iv, source, adj), ref.instrument_id)
            if series is not None:
                self._set_cached(ref, iv, series)
                restored += 1
        log.info("local store: restored %d series, resumed %d interrupted run(s)", restored,
                 len(stale))  # fmt: skip
        self.store_status = {"mode": "LOCAL_STORE", "path": str(self.store.path),
                             "schema_version": self.store.schema_version,
                             "restored_series": restored,
                             "abandoned_runs_resumed": len(stale),
                             **self.store.counts()}  # fmt: skip

    async def refresh_actions(self) -> None:
        """R9: splits / dividends over the bar window (to rebuild raw prices for back-tests)."""
        src: Any = self.bars_source
        end = self.clock()
        start = (end - timedelta(days=self.config.bars_lookback_days)).date()
        for ref in self.config.watchlist:
            if ref.asset_type is AssetType.INDEX:
                continue
            try:
                self.actions_cache[ref.vendor_symbol] = tuple(
                    await src.get_corporate_actions(ref, start, end.date())
                )
            except Exception as exc:  # recorded per symbol; the bars stay usable
                self.errors[f"actions:{ref.vendor_symbol}"] = f"{type(exc).__name__}"
        self.actions_checked_at = end

    async def _refresh_bars_durably(self, start: datetime, end: datetime) -> None:
        """Phase 3D-P: each symbol's backfill is a stored task (idempotent per day), claimed and
        run by a worker - an interrupted refresh is reclaimed after a restart."""
        assert self.persistence is not None and self.bars_source is not None
        store = self.persistence.task_store
        day = end.date().isoformat()
        for ref in self.config.watchlist:
            code = self.bars_source.code
            task = IngestionTask(f"bars-{ref.vendor_symbol}-{day}", code, (ref,), Interval.D1.value,
                                 (start, end), asset_type=ref.asset_type)  # fmt: skip
            key = f"bars|{code}|{ref.vendor_symbol}|{day}"
            store.submit(task_spec(task, key=key), created_by="live-hub", max_attempts=3, now=end)
        worker = TaskWorker(store, self.orchestrator, f"hub-{self.persistence.boot_id[:8]}",
                            self.persistence.boot_id, clock=self.clock)  # fmt: skip
        while await worker.run_once(limit=4):
            pass
        for run in worker.completed:
            for rec in run.records:
                if rec.error_code is None and isinstance(rec.normalized, BarSeries):
                    self.bars_cache[rec.vendor_symbol] = rec.normalized

    async def refresh_options(self) -> None:
        assert self.options_source is not None
        for sym in self.config.option_symbols:
            self.options_cache[sym] = await self.options_source.get_option_chain(sym)

    async def refresh_kalshi(self) -> None:
        assert self.kalshi is not None
        markets, _ = await self.kalshi.markets(limit=200)
        self.kalshi_cache, self.kalshi_at = list(markets), self.clock()

    async def refresh_macro(self) -> None:
        """Latest-vintage observations of every catalog series. One failing series is recorded
        and does not stop the others (a whole-job failure only if every series failed)."""
        assert self.macro_source is not None
        end = self.clock().date()
        start = end - timedelta(days=self.config.macro_lookback_days)
        failures: dict[str, str] = {}
        for series in self.config.macro_series:
            try:
                result = await self.macro_source.fetch_macro(MacroRequest(
                    source_series_id=series.series_id, start=start, end=end))  # fmt: skip
            except Exception as exc:  # recorded per series
                failures[series.series_id] = f"{type(exc).__name__}: {str(exc)[:120]}"
                continue
            rows = sorted((r for b in result.batches for r in b.records),
                          key=lambda r: r.observation_date)  # fmt: skip
            self.macro_cache[series.series_id] = {
                "received_at": _iso(result.batches[0].raw.received_at) if result.batches else None,
                "unavailable": list(result.unavailable),
                "observations": [{"date": r.observation_date.isoformat(),
                                  "value": _f(r.value),
                                  "vintage_date": r.vintage_date.isoformat(),
                                  "published_at": _iso(r.published_at),
                                  "knowledge_time": _iso(r.knowledge_time)}
                                 for r in rows],
            }  # fmt: skip
        self.errors.pop("macro:series", None)
        if failures:
            self.errors["macro:series"] = "; ".join(f"{k}: {v}" for k, v in failures.items())
            if len(failures) == len(self.config.macro_series):
                raise RuntimeError(f"every macro series failed ({len(failures)})")

    async def refresh_filings(self) -> None:
        assert self.filings_source is not None
        since = self.clock().date() - timedelta(days=self.config.filings_lookback_days)
        failures: dict[str, str] = {}
        companies = [co for co in self.config.research_companies if co.cik]
        for co in companies:
            assert co.cik is not None
            ref = SymbolRef(instrument_id=0, vendor_symbol=co.cik, asset_type=AssetType.STOCK,
                            verification=VerificationStatus.UNVERIFIED)  # fmt: skip
            try:
                result = await self.filings_source.fetch_filings(
                    FilingsRequest(
                        symbol=ref, form_types=tuple(self.config.filings_forms), since=since
                    )
                )
            except Exception as exc:  # recorded per company
                failures[co.symbol] = f"{type(exc).__name__}: {str(exc)[:120]}"
                continue
            rows = sorted((r for b in result.batches for r in b.records),
                          key=lambda f: f.published_at, reverse=True)  # fmt: skip
            self.filings_cache[co.symbol] = {
                "cik": co.cik, "cik_verification": co.cik_verification,
                "received_at": _iso(result.batches[0].raw.received_at) if result.batches else None,
                "unavailable": list(result.unavailable),
                "filings": [{"accession_no": f.accession_no, "form": f.form_type,
                             "filed_at": _iso(f.filed_at), "accepted_at": _iso(f.accepted_at),
                             "accepted_at_raw": f.details.get("accepted_at_raw"),
                             "published_at": _iso(f.published_at),
                             "period_of_report": f.period_of_report.isoformat()
                             if f.period_of_report else None,
                             "is_amendment": bool(f.details.get("is_amendment")),
                             "items": f.details.get("items"),
                             "url": _edgar_url(co.cik, f.accession_no,
                                               f.details.get("primary_document"))}
                            for f in rows],
            }  # fmt: skip
        self.errors.pop("filings:companies", None)
        if failures:
            self.errors["filings:companies"] = "; ".join(f"{k}: {v}" for k, v in failures.items())
            if len(failures) == len(companies):
                raise RuntimeError(f"every filings request failed ({len(failures)})")

    async def refresh_financials(self) -> None:
        assert self.financials_source is not None
        failures: dict[str, str] = {}
        companies = [co for co in self.config.research_companies if co.has_financial_statements]
        for co in companies:
            try:
                prof = await self.financials_source.profile(co.symbol)
                statements = {kind: await self.financials_source.statements(
                    co.symbol, kind, "annual", self.config.financials_years)
                    for kind in ("income", "balance", "cashflow")}  # fmt: skip
            except Exception as exc:  # recorded per company
                failures[co.symbol] = f"{type(exc).__name__}: {str(exc)[:120]}"
                continue
            self.financials_cache[co.symbol] = {
                "received_at": _iso(self.clock()),
                "profile": None if prof is None else {
                    "name": prof.name, "exchange": prof.exchange, "currency": prof.currency,
                    "sector": prof.sector, "industry": prof.industry, "country": prof.country,
                    "cik": prof.cik, "is_etf": prof.is_etf},
                "statements": {kind: [{"period_end": r.period_end.isoformat()
                                       if r.period_end else None,
                                       "period": r.period, "fiscal_year": r.fiscal_year,
                                       "currency": r.reported_currency,
                                       "filing_date": r.filing_date.isoformat()
                                       if r.filing_date else None,
                                       "accepted_at_as_delivered": r.accepted_at_naive,
                                       "flags": list(r.flags),
                                       "values": {k: _f(v) for k, v in r.values.items()}}
                                      for r in rows]
                               for kind, rows in statements.items()},
            }  # fmt: skip
        self.errors.pop("financials:companies", None)
        if failures:
            self.errors["financials:companies"] = "; ".join(
                f"{k}: {v}" for k, v in failures.items()
            )
            if len(failures) == len(companies):
                raise RuntimeError(f"every financials request failed ({len(failures)})")

    # ---- read views (plain JSON; no I/O) ------------------------------------------------------

    def sources(self) -> dict[str, Any]:
        out = {k: dict(v) for k, v in self.source_status.items()}
        for row in self.health.report(()).get("providers", []):
            entry = out.setdefault(row["provider"], {"status": "ACTIVE", "detail": "collecting"})
            entry["health"] = row["status"]
        news = None
        if self.news is not None:
            news = self.news.snapshot()
            for code, st in news["providers"].items():
                out.setdefault(code, {})["collection"] = st["status"]
                out[code]["news_role"] = st["role"]
        persist = None
        if self.persistence is not None:
            persist = {"mode": "PERSISTENT", "recoverability": self.persistence.recoverability,
                       "boot_id": self.persistence.boot_id,
                       "recovered_at_start": [r.action for r in self.recovered]}  # fmt: skip
        if self.official is not None:
            for code, st in self.official.statuses().items():
                out.setdefault(code, {}).update({"collection": st["status"], "official": st})
        if self.store is not None:
            self.store_status.update(self.store.counts())
        return {"durability": self.mode, "persistence": persist,
                "market_store": self.store_status, "jobs_errors": dict(self.errors),
                "sources": out, "watchlist_basis": self.config.watchlist_basis,
                "news": news}  # fmt: skip

    def data_health(self, window_days: int = 30) -> dict[str, Any]:
        """R10-4: per series missing-bar ratio against the NYSE calendar (regular session,
        final bars only), last bar / receive time, latency; per provider status / errors /
        documented quota; primary-backup status of the daily-bar sources."""
        from pqp.calendar import get_calendar  # pure calendar, local import keeps start-up light
        from pqp.market_data.priority.bars_failover import Candidate, select

        now = self.clock()
        cal = get_calendar("NYSE")
        start = now - timedelta(days=window_days)
        series_rows = []
        caches: list[tuple[str, str, BarSeries]] = [
            (sym, "1d", s) for sym, s in self.bars_cache.items()] + [
            (sym, iv, s) for (sym, iv), s in self.intraday_cache.items()]  # fmt: skip
        for sym, iv, ser in sorted(caches, key=lambda x: (x[0], x[1])):
            interval = Interval(iv)
            exp = [t.to_pydatetime() for t in cal.expected_bar_starts(interval, start, now)]
            # only bars whose period has ended count as expected (forming bar excluded)
            exp = [t for t in exp if t + interval.duration <= now] if interval.is_intraday else [
                t for t in exp if (s := cal.session(cal.local_date(t))) is not None
                and s.regular_close <= now]  # fmt: skip
            have = {b.bar_start_ts for b in ser.bars}
            missing = [t for t in exp if t not in have]
            last = max((b.bar_start_ts for b in ser.bars), default=None)
            recv = max((b.received_at for b in ser.bars), default=None)
            series_rows.append({
                "symbol": sym, "interval": iv, "source": ser.source,
                "basis": ser.adjustment.value, "bars": len(ser.bars),
                "expected_in_window": len(exp),
                "missing_ratio": (len(missing) / len(exp)) if exp else None,
                "first_missing": missing[0].isoformat() if missing else None,
                "last_bar_start": _iso(last), "last_received_at": _iso(recv),
                "age_s": (now - recv).total_seconds() if recv else None})  # fmt: skip
        src = self.sources()
        providers = []
        for code, st in sorted(src["sources"].items()):
            providers.append({"provider": code, "status": st.get("status"),
                              "health": st.get("health"), "collection": st.get("collection"),
                              "detail": st.get("detail"),
                              "errors": {k: v for k, v in self.errors.items()
                                         if code in k}})  # fmt: skip
        cands = []
        for code, st in src["sources"].items():
            if code in ("yahoo", "tiingo", "massive", "fmp", "longbridge", "ibkr"):
                live = code == "yahoo" and bool(self.bars_cache)
                closes = {}
                if live:
                    any_ser = next(iter(self.bars_cache.values()))
                    closes = {b.bar_start_ts: float(b.close) for b in any_ser.bars
                              if b.close is not None}  # fmt: skip
                cands.append(Candidate(code, "SPLIT", "LIVE" if live else str(
                    st.get("status") or "NOT_CONFIGURED"), closes,
                    {"yahoo": 1, "longbridge": 2, "ibkr": 3, "tiingo": 4, "massive": 5,
                     "fmp": 6}[code]))  # fmt: skip
        sel = select(cands, "SPLIT", now) if cands else None
        return {"as_of": now.isoformat(), "window_days": window_days, "series": series_rows,
                "providers": providers, "market_store": self.store_status,
                "failover": None if sel is None else {
                    "rule_version": sel.rule_version, "basis": sel.basis, "primary": sel.primary,
                    "skipped": [list(x) for x in sel.skipped], "flags": list(sel.flags)},
                "quota_note": "documented limits: config/providers.yaml; FMP free ~250/day, "
                              "BLS v1 25/day, Tiingo free 50/h"}  # fmt: skip

    async def _prenews_tick(self) -> None:
        await self.prenews.tick()
        job = getattr(self, "_prenews_job", None)
        if job is not None:  # adaptive monitoring frequency (MI-5B), provider minimum kept
            job.interval_s = max(60.0, float(self.prenews.next_interval_s))

    def prenews_view(self) -> dict[str, Any] | None:
        return None if self.prenews is None else self.prenews.view()

    def official_data(self) -> dict[str, Any] | None:
        return None if self.official is None else self.official.snapshot()

    @property
    def news_mode(self) -> str:
        return self.news.mode if self.news is not None else "NO_DATA_SOURCE_CONFIGURED"

    def quotes(self) -> list[dict[str, Any]]:
        rows = []
        for runner in self.engine.runners.values():
            for (sym, iid), lq in sorted(runner.latest.items(), key=lambda kv: str(kv[0][0])):
                q, o = lq.observation.quote, lq.observation
                rows.append({"symbol": sym, "instrument_id": iid, "source": q.source,
                             "last": _f(q.last_price), "open": _f(q.open), "high": _f(q.high),
                             "low": _f(q.low), "prev_close": _f(q.prev_close),
                             "volume": _f(q.volume), "currency": o.currency,
                             "event_time": _iso(lq.event_time), "received_at": _iso(q.received_at),
                             "timestamp_basis": o.timestamp_basis.value, "feed": o.feed.value,
                             "quality": lq.quality.value, "flags": list(lq.flags)})  # fmt: skip
        return rows

    def bars(self, symbol: str) -> dict[str, Any] | None:
        s = self.bars_cache.get(symbol)
        if s is None:
            return None
        return {"symbol": symbol, "source": s.source, "interval": s.interval.value,
                "adjustment": s.adjustment.value, "feed": s.feed.value,
                "timestamp_basis": s.timestamp_basis.value, "bar_time_rule": s.bar_time_rule,
                "unavailable": list(s.unavailable),
                "bars": [{"ts": b.bar_start_ts.isoformat(), "open": _f(b.open), "high": _f(b.high),
                          "low": _f(b.low), "close": _f(b.close), "volume": _f(b.volume),
                          "received_at": b.received_at.isoformat()} for b in s.bars]}  # fmt: skip

    def news_items(self, symbol: str | None = None, category: str | None = None,
                   limit: int = 50) -> list[dict[str, Any]]:  # fmt: skip
        now = self.clock()
        out = []
        for a in self.news_store.latest(symbol=symbol, category=category, limit=limit):
            age = a.freshness_seconds(now)
            out.append({
                "id": f"{a.provider}:{a.provider_article_id}", "provider": a.provider,
                "headline": a.headline, "summary": a.summary, "url": a.article_url,
                "source_name": a.source_name, "published_at": _iso(a.published_at),
                "updated_at": _iso(a.updated_at), "fetched_at": _iso(a.fetched_at),
                "first_seen_at": _iso(a.first_seen_at), "time_basis": a.time_basis.value,
                "age_seconds": None if age is None else round(age),
                "symbols": {k: v.value for k, v in a.associations.items()},
                "categories": list(a.categories), "category_basis": "RULE_BASED",
                "sentiment": a.sentiment, "sentiment_label": a.sentiment_label,
                "sentiment_provider": a.sentiment_provider, "quality": a.quality.value,
                "quality_flags": list(a.quality_flags), "cluster_id": a.cluster_id,
                "canonical_news_id": a.cluster_id, "is_primary": a.is_primary,
                "other_sources": [
                    {"provider": o.provider, "source_name": o.source_name, "url": o.article_url,
                     "published_at": _iso(o.published_at)}
                    for o in (self.news_store.cluster(a.cluster_id) if a.cluster_id else [])
                    if o.key != a.key],
            })  # fmt: skip
        return out

    def options(self, symbol: str) -> dict[str, Any] | None:
        ch = self.options_cache.get(symbol)
        if ch is None:
            return None
        return {"underlying": ch.underlying, "expiry": ch.expiry.isoformat(),
                "received_at": ch.received_at.isoformat(), "source": ch.source,
                "expirations_available": list(ch.expirations_available),
                "contracts": [{"contract": c.contract, "right": c.right, "strike": _f(c.strike),
                               "last": _f(c.last), "bid": _f(c.bid), "ask": _f(c.ask),
                               "volume": _f(c.volume), "open_interest": _f(c.open_interest),
                               "implied_volatility": _f(c.implied_volatility),
                               "last_trade_at": _iso(c.last_trade_at), "feed": c.feed.value}
                              for c in ch.contracts]}  # fmt: skip

    def prediction_markets(self, limit: int = 100) -> dict[str, Any]:
        return {"received_at": _iso(self.kalshi_at), "source": "kalshi",
                "note": "contract prices in USD; implied probability is price-implied, "
                        "not a forecast",
                "markets": [{"ticker": m.ticker, "event_ticker": m.event_ticker,
                             "title": m.title, "outcome": m.yes_sub_title, "status": m.status,
                             "yes_bid": _f(m.yes_bid), "yes_ask": _f(m.yes_ask),
                             "last_price": _f(m.last_price),
                             "implied_probability": _f(m.implied_probability),
                             "volume": _f(m.volume), "open_interest": _f(m.open_interest),
                             "close_time": _iso(m.close_time), "updated_time": _iso(m.updated_time),
                             "flags": list(m.flags)}
                            for m in self.kalshi_cache[:limit]]}  # fmt: skip

    def curated_quotes(self) -> dict[str, Any]:
        """One selected quote per instrument across every running quote provider, with the
        reason and every alternative (pqp.market_data.priority.live_quotes)."""
        now = self.clock()
        canonical = {r.instrument_id: str(r.attributes.get("canonical", r.vendor_symbol))
                     for r in self.config.watchlist}  # fmt: skip
        cands = []
        for code, runner in self.engine.runners.items():
            health = self.health.assess(code, now)["status"]
            for (sym, iid), lq in runner.latest.items():
                if iid is None:  # no instrument identity: cannot be matched across sources
                    continue
                cands.append(Candidate(code, iid, sym, lq.observation, lq.quality,
                                       lq.event_time, lq.received_at, health))  # fmt: skip
        curated = curate(cands, now, rules=list(self.config.quote_priority))
        rows = [{"symbol": canonical.get(iid, str(iid)), **as_json(c)}
                for iid, c in curated.items()]  # fmt: skip
        return {
            "quotes": rows,
            "providers": sorted(self.engine.runners),
            "rule_version": rows[0]["rule_version"] if rows else None,
        }

    def spot_for(self, vendor_symbol: str) -> tuple[float | None, str]:
        """Latest stock quote from this hub's own quote runners (never an option vendor's
        reference price)."""
        for code, runner in self.engine.runners.items():
            for (sym, _iid), lq in runner.latest.items():
                last = lq.observation.quote.last_price
                if sym == vendor_symbol and last is not None:
                    o = lq.observation
                    return (float(last), f"{code} quote (feed {o.feed.value}, "
                            f"time basis {o.timestamp_basis.value})")  # fmt: skip
        return None, "no stock quote collected yet"

    def closes_for(self, vendor_symbol: str) -> list[float]:
        s = self.bars_cache.get(vendor_symbol)
        return [float(b.close) for b in s.bars if b.close is not None] if s else []

    def options_intel(self, symbol: str | None = None) -> dict[str, Any] | None:
        eng = self.options_engine
        if eng is None:
            return None
        if symbol is None:
            return dict(eng.overview())
        rep = eng.underlying(symbol)
        return None if rep is None else dict(rep)

    def options_calibration(self) -> dict[str, Any] | None:
        eng = self.options_engine
        if eng is None:
            return None
        return {k: v for k, v in eng.calibration.items() if k != "q8"} | {
            "history": list(eng.history[-200:])
        }

    def has_source(self, kind: str) -> bool:
        """Is a provider for this research data set configured (macro / filings / financials)?"""
        return {"macro": self.macro_source, "filings": self.filings_source,
                "financials": self.financials_source,
                "options_intel": self.options_engine}.get(kind) is not None  # fmt: skip

    def data_quality(self) -> dict[str, Any]:
        """Quality of what this process collected, per data set (counts only; no values)."""

        def counts(values: Any) -> dict[str, int]:
            return dict(sorted(Counter(values).items()))

        quotes = self.quotes()
        latest_bar_runs: dict[str, Any] = {}
        for run in self.orchestrator.runs:
            for rec in run.records:
                latest_bar_runs[rec.vendor_symbol] = rec  # newest record per symbol wins
        bar_rows = [{"symbol": sym, "quality": r.data_quality.value if r.data_quality else None,
                     "error": r.error_code, "event_time": _iso(r.event_time),
                     "received_at": _iso(r.received_at), "feed": r.feed_type,
                     "new": r.new_items, "duplicates": r.duplicate_items,
                     "flags": list(r.flags)}
                    for sym, r in sorted(latest_bar_runs.items())]  # fmt: skip
        news = self.news_store.latest(limit=500)
        health = self.health.report(()).get("providers", [])
        return {
            "quotes": {"total": len(quotes), "by_quality": counts(q["quality"] for q in quotes),
                       "by_feed": counts(q["feed"] for q in quotes),
                       "by_timestamp_basis": counts(q["timestamp_basis"] for q in quotes),
                       "flags": counts(f for q in quotes for f in q["flags"])},
            "bars": {"series": len(bar_rows),
                     "by_quality": counts(r["quality"] or "NO_DATA" for r in bar_rows),
                     "rows": bar_rows},
            "news": {"stories": len(news), "by_quality": counts(a.quality.value for a in news),
                     "by_time_basis": counts(a.time_basis.value for a in news),
                     "flags": counts(f for a in news for f in a.quality_flags)},
            "providers": [{"provider": r["provider"], "status": r["status"],
                           "conditions": r.get("conditions", [])} for r in health],
            "job_errors": dict(self.errors),
            "news_failover_events": (self.news.snapshot()["failover_events"]
                                     if self.news is not None else []),
        }  # fmt: skip

    def macro(self) -> dict[str, Any]:
        series = []
        for m in self.config.macro_series:
            cached = self.macro_cache.get(m.series_id)
            obs = cached["observations"] if cached else []
            last = next((o for o in reversed(obs) if o["value"] is not None), None)
            series.append({"series_id": m.series_id, "name": m.name, "frequency": m.frequency,
                           "units": m.units, "seasonal_adjustment": m.seasonal_adjustment,
                           "id_verification": m.verification,
                           "source": self.macro_source.code if self.macro_source else None,
                           "received_at": cached["received_at"] if cached else None,
                           "latest": last, "observations": obs[-120:],
                           "unavailable": cached["unavailable"] if cached else []})  # fmt: skip
        return {
            "series": series,
            "collected": len(self.macro_cache),
            "note": "latest vintage only; values exactly as FRED reported them",
        }

    def filings(self, symbol: str | None = None) -> dict[str, Any]:
        rows = []
        for sym, entry in self.filings_cache.items():
            if symbol and sym != symbol:
                continue
            for f in entry["filings"]:
                rows.append({"symbol": sym, "cik": entry["cik"],
                             "cik_verification": entry["cik_verification"],
                             "received_at": entry["received_at"], **f})  # fmt: skip
        rows.sort(key=lambda r: r["published_at"] or "", reverse=True)
        return {"filings": rows, "companies": sorted(self.filings_cache),
                "source": self.filings_source.code if self.filings_source else None,
                "time_rule": "published_at = the later of the two readings of EDGAR's "
                             "acceptance time (UTC / US Eastern); never earlier"}  # fmt: skip

    def financials(self, symbol: str) -> dict[str, Any] | None:
        entry = self.financials_cache.get(symbol)
        if entry is None:
            return None
        return {"symbol": symbol,
                "source": self.financials_source.code if self.financials_source else None,
                **entry}  # fmt: skip


@dataclass(frozen=True)
class _AuditKind:
    value: str


@dataclass(frozen=True)
class _NewsAudit:
    """A news failover event in the shape of a watchdog alert (same append-only table)."""

    at: datetime
    kind: _AuditKind
    subject: str
    severity: str
    detail: str


def _news_audit(sink: Callable[[Any], None]) -> Callable[[Any], None]:
    def record(event: Any) -> None:
        subject = f"news:{event.from_provider or '-'}->{event.to_provider or '-'}"[:120]
        severity = "INFO" if event.kind == "FAILBACK" else "WARNING"
        sink(_NewsAudit(event.at, _AuditKind(f"NEWS_{event.kind}"), subject, severity,
                        event.reason))  # fmt: skip

    return record


def _edgar_url(cik: str, accession_no: str, document: Any) -> str | None:
    """Public EDGAR archive link of a filing (no request is made here)."""
    try:
        folder = f"{int(cik)}/{accession_no.replace('-', '')}"
    except ValueError:
        return None
    base = f"https://www.sec.gov/Archives/edgar/data/{folder}"
    return f"{base}/{document}" if document else f"{base}/"


__all__ = ["Company", "HubConfig", "LateFeed", "LiveDataHub", "MacroSeries", "QuoteFeed"]
