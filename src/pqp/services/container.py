"""Service wiring. `empty_repositories()` is the RUNTIME set: every market / research repository
is empty (no data source configured), so research endpoints answer INSUFFICIENT_DATA +
NO_DATA_SOURCE_CONFIGURED until a real, authorised source is wired in."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from pqp import __version__
from pqp.portfolio_risk.book import Position
from pqp.portfolio_risk.engine import OptionQuote
from pqp.services.backtests import BacktestService
from pqp.services.bars import MarketDataAccess
from pqp.services.broker_data import BrokerBackend, BrokerDataService
from pqp.services.coordination import CoordinationService
from pqp.services.cta import CtaService
from pqp.services.edge import EdgeService
from pqp.services.events import EventPublisher, InProcessEventPublisher
from pqp.services.factor_risk import ClosesLoader, FactorRiskService, FFLoader
from pqp.services.hints import BarsLoader, HintService, OptionsLookup
from pqp.services.instrument_codes import InstrumentCodeService
from pqp.services.live import LiveDataService, LiveDataSource
from pqp.services.live_valuation import LiveValuations
from pqp.services.live_valuation import Loader as FinancialsLoader
from pqp.services.maintenance import MaintenanceService
from pqp.services.market_sentiment import MarketSentimentService, SentimentSources
from pqp.services.monitoring import IngestionMonitoringService, IngestionStatusSource
from pqp.services.otm import OtmScanService
from pqp.services.portfolio import PortfolioService
from pqp.services.portfolio_risk import PortfolioRiskService, otm_quote
from pqp.services.reports import ReportService
from pqp.services.repositories import (
    BacktestDatasetRepository,
    BacktestRunRepository,
    HoldingsRepository,
    InMemoryBacktestDatasetRepository,
    InMemoryBacktestRunRepository,
    InMemoryHoldingsRepository,
    InMemoryInstrumentRepository,
    InMemoryJobRepository,
    InMemoryMarketSetupRepository,
    InMemoryNewsRepository,
    InMemoryPriceBarRepository,
    InMemoryReportRepository,
    InMemoryRetentionStore,
    InMemoryValuationInputRepository,
    InMemoryWatchlistRepository,
    InstrumentRepository,
    JobRepository,
    MarketSetupRepository,
    NewsRepository,
    PriceBarRepository,
    ReportRepository,
    RetentionPolicy,
    RetentionStore,
    ValuationInputRepository,
    WatchlistRepository,
)
from pqp.services.research import (
    InstrumentService,
    IntelligenceFeedService,
    MarketOverviewService,
    WatchlistService,
)
from pqp.services.result import ContractStatus, ServiceResult
from pqp.services.scheduler import (
    WATCHLIST_ANALYSIS,
    JobService,
    LocalScheduler,
    watchlist_analysis_handler,
)
from pqp.services.shapes import JSON
from pqp.services.symbol_search import SymbolSearchService
from pqp.services.valuation import ValuationService

Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Repositories:
    instruments: InstrumentRepository = field(default_factory=InMemoryInstrumentRepository)
    prices: PriceBarRepository = field(default_factory=InMemoryPriceBarRepository)
    market: MarketSetupRepository = field(default_factory=InMemoryMarketSetupRepository)
    watchlists: WatchlistRepository = field(default_factory=InMemoryWatchlistRepository)
    holdings: HoldingsRepository = field(default_factory=InMemoryHoldingsRepository)
    valuations: ValuationInputRepository = field(default_factory=InMemoryValuationInputRepository)
    news: NewsRepository = field(default_factory=InMemoryNewsRepository)
    backtest_data: BacktestDatasetRepository = field(
        default_factory=InMemoryBacktestDatasetRepository
    )
    backtest_runs: BacktestRunRepository = field(default_factory=InMemoryBacktestRunRepository)
    reports: ReportRepository = field(default_factory=InMemoryReportRepository)
    jobs: JobRepository = field(default_factory=InMemoryJobRepository)
    # P10-FIX-04: atomic, reference-preserving retention; None = derived from the in-memory repos
    retention_store: RetentionStore | None = None


def empty_repositories() -> Repositories:
    """Runtime repositories: no data source configured, no fabricated data."""
    return Repositories()


Probe = Callable[[], tuple[bool, str]]  # (ok, short non-secret detail)
IN_MEMORY_NON_PRODUCTION = "IN_MEMORY_NON_PRODUCTION"  # same label as pqp.auth.store


class HealthService:
    """Liveness (the process answers), readiness (its dependencies answer) and business status
    (what the research functions can actually deliver). A missing data source is reported as
    INSUFFICIENT_DATA, a failing dependency as not ready - never as normal (WP10-4)."""

    def __init__(
        self,
        auth_store: str,
        event_bus: str,
        clock: Clock,
        probes: Mapping[str, Probe] | None = None,
        repos: Repositories | None = None,
    ) -> None:
        self._auth_store, self._event_bus, self._clock = auth_store, event_bus, clock
        self._probes = dict(probes or {})
        self._repos = repos
        self._started = clock()

    def health(self) -> ServiceResult[JSON]:
        value: JSON = {
            "service": "pqp-api",
            "version": __version__,
            "auth_store": self._auth_store,
            "event_bus": self._event_bus,
        }
        return ServiceResult(ContractStatus.OK, value, as_of=self._clock())

    def liveness(self) -> ServiceResult[JSON]:
        now = self._clock()
        return ServiceResult(
            ContractStatus.OK,
            {"alive": True, "uptime_seconds": round((now - self._started).total_seconds(), 3)},
            as_of=now,
        )

    def _run_probes(self) -> dict[str, JSON]:
        out: dict[str, JSON] = {}
        for name, probe in sorted(self._probes.items()):
            try:
                ok, detail = probe()
            except Exception as exc:  # a probe that raises is a failed dependency
                ok, detail = False, f"probe error ({type(exc).__name__})"
            out[name] = {"ok": bool(ok), "detail": detail[:200]}
        return out

    def readiness(self, draining: bool = False) -> ServiceResult[JSON]:
        checks = self._run_probes()
        ready = not draining and all(c["ok"] for c in checks.values())
        flags = ["DRAINING"] if draining else []
        flags += [f"DEPENDENCY_DOWN:{k}" for k, c in checks.items() if not c["ok"]]
        if self._auth_store == IN_MEMORY_NON_PRODUCTION:
            flags.append("AUTH_STORE_IN_MEMORY_NON_PRODUCTION")
        return ServiceResult(
            ContractStatus.OK if ready else ContractStatus.INSUFFICIENT_DATA,
            {"ready": ready, "checks": checks},
            as_of=self._clock(),
            flags=tuple(flags),
        )

    def system_status(self, websocket_connections: int, owner_id: str) -> ServiceResult[JSON]:
        """Authenticated, per component. Values are non-secret (no URLs, keys or tokens)."""
        repos = self._repos
        data_configured = bool(repos and repos.instruments.is_configured())
        jobs = list(repos.jobs.list(owner_id)) if repos else []
        by_state: dict[str, int] = {}
        for j in jobs:
            by_state[j.state] = by_state.get(j.state, 0) + 1
        checks = self._run_probes()
        components: JSON = {
            "dependencies": checks,
            "auth_store": self._auth_store,
            "event_bus": {"kind": self._event_bus, "persistent": False},
            "websocket": {"connections": websocket_connections},
            "jobs": {"scheduler": "LOCAL_MANUAL_TRIGGER", "own_jobs_by_state": by_state},
            "data_source": {"configured": data_configured,
                            "status": "OK" if data_configured else "INSUFFICIENT_DATA"},
            "providers": {"enabled": [], "note": "no provider is enabled in this deployment"},
        }  # fmt: skip
        flags: list[str] = []
        status = ContractStatus.OK
        if not data_configured:
            flags.append("NO_DATA_SOURCE_CONFIGURED")
            status = ContractStatus.INSUFFICIENT_DATA
        if not all(c["ok"] for c in checks.values()):
            flags.append("DEPENDENCY_DOWN")
            status = ContractStatus.INSUFFICIENT_DATA
        if by_state.get("FAILED"):
            flags.append("JOBS_FAILED")
        return ServiceResult(status, components, as_of=self._clock(), flags=tuple(flags))


@dataclass(frozen=True)
class ServiceContainer:
    market: MarketOverviewService
    watchlists: WatchlistService
    instruments: InstrumentService
    valuation: ValuationService
    backtests: BacktestService
    portfolio: PortfolioService
    feed: IntelligenceFeedService
    reports: ReportService
    jobs: JobService
    health: HealthService
    events: EventPublisher
    repositories: Repositories
    maintenance: MaintenanceService
    monitoring: IngestionMonitoringService
    live: LiveDataService
    hints: HintService  # research hint + symbol search (hint-v1)
    factor_risk: FactorRiskService  # ETF factor risk model (factor-risk-etf-v1)
    edge: EdgeService = field(default_factory=EdgeService)  # one-page stock view (edge-v1)
    sentiment: MarketSentimentService = field(default_factory=MarketSentimentService)  # VIX, F&G
    codes: InstrumentCodeService = field(default_factory=InstrumentCodeService)  # search by code
    broker_data: BrokerDataService = field(default_factory=BrokerDataService)  # any US symbol
    otm: OtmScanService = field(default_factory=OtmScanService)  # Deep OTM scanner (otm-scan-v1)
    cta: CtaService = field(default_factory=CtaService)  # CTA-1 trend following (cta-v1)
    # Phase 11 portfolio risk (portfolio-risk-v1) and strategy coordination (coordination-v1)
    portfolio_risk: PortfolioRiskService | None = None
    coordination: CoordinationService | None = None


def _retention_store(repos: Repositories) -> RetentionStore:
    if repos.retention_store is not None:
        return repos.retention_store
    if not (
        isinstance(repos.reports, InMemoryReportRepository)
        and isinstance(repos.jobs, InMemoryJobRepository)
        and isinstance(repos.backtest_runs, InMemoryBacktestRunRepository)
    ):
        raise ValueError("persistent repositories need an explicit (atomic) retention_store")
    return InMemoryRetentionStore(repos.reports, repos.jobs, repos.backtest_runs)


def build_services(
    repos: Repositories,
    *,
    auth_store: str,
    clock: Clock = utc_now,
    events: EventPublisher | None = None,
    retention: RetentionPolicy | None = None,
    probes: Mapping[str, Probe] | None = None,
    stale_job_after: timedelta = timedelta(minutes=30),
    ingestion: IngestionStatusSource | None = None,
    live: LiveDataSource | None = None,
    search: SymbolSearchService | None = None,
    adhoc_bars: BarsLoader | None = None,
    hint_use_valuation: bool = False,
    risk_closes: ClosesLoader | None = None,
    risk_symbols: Sequence[str] = (),
    sentiment_sources: SentimentSources | None = None,
    ff_factors: FFLoader | None = None,
    broker_backend: BrokerBackend | None = None,
    financials: FinancialsLoader | None = None,
) -> ServiceContainer:
    data = MarketDataAccess(repos.instruments, repos.prices, clock)
    market = MarketOverviewService(data, repos.market, clock)
    instruments = InstrumentService(data, market, repos.news, clock)
    watchlists = WatchlistService(repos.watchlists, data, instruments, market, clock)
    live_valuations = LiveValuations(financials, clock) if financials is not None else None
    valuation = ValuationService(data, repos.valuations, clock, live_valuations)
    backtests = BacktestService(repos.backtest_data, repos.backtest_runs, clock)
    portfolio = PortfolioService(data, repos.holdings, clock)
    feed = IntelligenceFeedService(repos.watchlists, data, instruments, market, clock)
    reports = ReportService(
        repos.reports, instruments, watchlists, valuation, portfolio, backtests, clock
    )
    scheduler = LocalScheduler(
        repos.jobs,
        {WATCHLIST_ANALYSIS: watchlist_analysis_handler(reports)},
        clock,
        stale_job_after,
    )
    publisher = events if events is not None else InProcessEventPublisher()
    options: OptionsLookup | None = live.options_intel if live is not None else None
    broker = BrokerDataService(clock, broker_backend)  # shared: stock page + hint momentum
    hints = HintService(data, instruments, market, repos.news, clock, valuation, search=search,
                        options=options, adhoc_bars=adhoc_bars,
                        use_valuation=hint_use_valuation, broker=broker)  # fmt: skip
    edge = EdgeService(clock)
    otm = OtmScanService(clock)
    cta = CtaService(clock)
    live_service = LiveDataService(live, clock)

    async def option_quote(p: Position) -> OptionQuote | None:
        return await otm_quote(otm, p)

    portfolio_risk = PortfolioRiskService(clock, quote_fn=option_quote)
    return ServiceContainer(
        market,
        watchlists,
        instruments,
        valuation,
        backtests,
        portfolio,
        feed,
        reports,
        JobService(scheduler, clock),
        HealthService(auth_store, publisher.kind, clock, probes, repos),
        publisher,
        repos,
        MaintenanceService(
            _retention_store(repos),
            scheduler,
            retention or RetentionPolicy(),
            clock,
        ),
        IngestionMonitoringService(ingestion, clock),
        live_service,
        hints,
        FactorRiskService(clock, risk_closes, risk_symbols, ff_factors),
        edge,
        MarketSentimentService(clock, sentiment_sources),
        InstrumentCodeService(clock, broker_search=getattr(broker_backend, "search", None)),
        broker,
        otm,
        cta,
        portfolio_risk,
        CoordinationService(clock, portfolio_risk, cta, edge, valuation, live_service),
    )
