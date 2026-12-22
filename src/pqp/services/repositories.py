"""Repository interfaces of the service layer + in-memory implementations.

Market / research repositories are EMPTY at runtime (CLAUDE.md hard rule 1: no fabricated
market data outside tests/). `is_configured()` is False until a real, authorised source is
wired in; services then answer INSUFFICIENT_DATA + NO_DATA_SOURCE_CONFIGURED. Synthetic data
may only be loaded into these classes from tests/ (labelled as synthetic test data).

The report / job / back-test-run stores are application state (not market data): their
in-memory implementations are usable at runtime but are IN_MEMORY_NON_PERSISTENT.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from types import MappingProxyType
from typing import Protocol

from pqp.backtest.data import Dataset
from pqp.core.enums import AssetType, Interval, PriceAdjustment
from pqp.intelligence.news import NewsItem
from pqp.valuation.contract import ValuationInput
from pqp.valuation.relative import Peer
from pqp.valuation.scenarios import Scenario

IN_MEMORY_NON_PERSISTENT = "IN_MEMORY_NON_PERSISTENT"

# ---- records ----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class InstrumentRecord:
    instrument_id: int
    symbol: str
    name: str | None = None
    asset_type: AssetType = AssetType.STOCK
    currency: str = "USD"
    calendar_code: str = "NYSE"


@dataclass(frozen=True, slots=True)
class StoredBar:
    """A stored bar. `ts` = bar start (pqp.calendar convention, timezone-aware UTC). Finality is
    NOT stored: the service derives it from the trading calendar at the request's as_of."""

    ts: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float | None = None
    known_at: datetime | None = None  # when this version was first available (None: at close)


@dataclass(frozen=True, slots=True)
class BarSeries:
    instrument_id: int
    interval: Interval
    bars: tuple[StoredBar, ...]
    source: str
    basis: PriceAdjustment = PriceAdjustment.SPLIT_DIVIDEND
    trust: str = "VERIFIED"
    split_dates: tuple[date, ...] = ()  # R9 audit: known split ex-dates (intraday basis check)


@dataclass(frozen=True, slots=True)
class MarketSetup:
    """Which instruments / macro series form the market view (configuration data)."""

    indices: Mapping[str, int]  # index code (e.g. SPX) -> instrument_id
    benchmark: str = "SPX"
    vix: int | None = None
    rates: Mapping[str, tuple[tuple[date, float], ...]] = field(default_factory=dict)
    rates_source: str = "UNKNOWN"
    members: tuple[int, ...] = ()  # breadth universe
    sectors: Mapping[str, int] = field(default_factory=dict)  # sector ETF symbol -> id
    leaders: tuple[int, ...] = ()
    calendar_code: str = "NYSE"


@dataclass(frozen=True, slots=True)
class WatchlistRecord:
    id: str
    name: str
    instrument_ids: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class HoldingRecord:
    instrument_id: int
    symbol: str
    quantity: float
    cost_basis: float | None = None
    sector: str | None = None


@dataclass(frozen=True, slots=True)
class HoldingsRecord:
    """User-supplied holdings (no broker account is read)."""

    base_currency: str
    cash: float
    holdings: tuple[HoldingRecord, ...]
    source: str = "USER_SUPPLIED"


@dataclass(frozen=True, slots=True)
class ValuationCase:
    """Phase 6 valuation input for one instrument: PIT financial data plus the user's explicit
    Bear / Base / Bull assumptions. The sensitivity steps only define the displayed grid around
    the Base WACC / terminal growth (UNVALIDATED display choice, not an estimate)."""

    input: ValuationInput
    bear: Scenario
    base: Scenario
    bull: Scenario
    peers: tuple[Peer, ...] = ()
    sensitivity_wacc_steps: tuple[float, ...] = (-0.01, 0.0, 0.01)
    sensitivity_growth_steps: tuple[float, ...] = (-0.005, 0.0, 0.005)


@dataclass(frozen=True, slots=True)
class BacktestRun:
    """A finished back-test as stored: the shaped result view plus its status / trust / sources /
    flags (fixed at submit time), so reading it back never needs live engine objects (WP10-3)."""

    run_id: str
    owner_id: str
    created_at: datetime
    status: str
    trust: str
    sources: tuple[str, ...]
    flags: tuple[str, ...]
    view: Mapping[str, object]
    record: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class ReportRecord:
    id: str
    kind: str
    subject: str
    created_at: datetime
    status: str
    fingerprint: str
    content: Mapping[str, object]
    trust: str = "UNVERIFIED"  # worst trust of the sections (fail closed if not given)
    flags: tuple[str, ...] = ()
    owner_id: str = ""  # P9R-14: the creating user; "" matches nobody (fail closed)


@dataclass(frozen=True, slots=True)
class JobRecord:
    id: str
    kind: str
    params: Mapping[str, str]
    state: str  # QUEUED / RUNNING / SUCCEEDED / FAILED
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error: str | None = None
    report_id: str | None = None
    result_status: str | None = None  # status / trust of the produced report (never improved)
    result_trust: str | None = None
    owner_id: str = ""  # P9R-14: the submitting user; "" matches nobody (fail closed)
    idempotency_key: str | None = None  # WP10-4: one active job per key (no duplicate runs)


@dataclass(frozen=True, slots=True)
class RetentionPolicy:
    """WP10-3 / P9R-14: per-owner retention of reports, jobs and back-test runs (UNVALIDATED
    defaults). Purging only ever removes the given owner's oldest items."""

    max_age_days: int = 180
    max_items_per_owner: int = 500

    def __post_init__(self) -> None:
        if self.max_age_days < 1 or self.max_items_per_owner < 1:
            raise ValueError("retention limits must be >= 1")


# ---- interfaces -------------------------------------------------------------------------------


class InstrumentRepository(Protocol):
    def is_configured(self) -> bool: ...
    def get(self, instrument_id: int) -> InstrumentRecord | None: ...


class PriceBarRepository(Protocol):
    def is_configured(self) -> bool: ...
    def get_series(self, instrument_id: int, interval: Interval) -> BarSeries | None: ...


class MarketSetupRepository(Protocol):
    def is_configured(self) -> bool: ...
    def get(self) -> MarketSetup | None: ...


class WatchlistRepository(Protocol):
    def is_configured(self) -> bool: ...
    def list(self) -> Sequence[WatchlistRecord]: ...
    def get(self, watchlist_id: str) -> WatchlistRecord | None: ...


class HoldingsRepository(Protocol):
    def is_configured(self) -> bool: ...
    def get(self) -> HoldingsRecord | None: ...


class ValuationInputRepository(Protocol):
    def is_configured(self) -> bool: ...
    def get(self, instrument_id: int) -> ValuationCase | None: ...


class NewsRepository(Protocol):
    """None from `get` = no news feed for this instrument (event risk unknown, RR-08)."""

    def is_configured(self) -> bool: ...
    def get(self, instrument_id: int) -> Sequence[NewsItem] | None: ...


class BacktestDatasetRepository(Protocol):
    def is_configured(self) -> bool: ...
    def get(self) -> Dataset | None: ...


class BacktestRunRepository(Protocol):
    """Owner-scoped (P9R-14): another owner's run is invisible (None / not listed)."""

    kind: str

    def add(self, run: BacktestRun) -> None: ...
    def get(self, run_id: str, owner_id: str) -> BacktestRun | None: ...
    def purge(self, owner_id: str, older_than: datetime, keep_latest: int) -> int: ...
    def owners(self) -> Sequence[str]: ...


class ReportRepository(Protocol):
    """Owner-scoped and append-only: a report is never changed; only retention removes it."""

    kind: str

    def add(self, report: ReportRecord) -> None: ...
    def get(self, report_id: str, owner_id: str) -> ReportRecord | None: ...
    def list(self, owner_id: str) -> Sequence[ReportRecord]: ...
    def purge(self, owner_id: str, older_than: datetime, keep_latest: int) -> int: ...
    def owners(self) -> Sequence[str]: ...


class JobRepository(Protocol):
    """Owner-scoped. `find_active` returns a QUEUED / RUNNING job with the same idempotency key;
    `fail_stale` marks unfinished jobs left by a previous process as FAILED (never re-runs)."""

    kind: str

    def put(self, job: JobRecord) -> None: ...
    def get(self, job_id: str, owner_id: str) -> JobRecord | None: ...
    def list(self, owner_id: str) -> Sequence[JobRecord]: ...
    def find_active(self, owner_id: str, idempotency_key: str) -> JobRecord | None: ...
    def claim(self, job_id: str, started_at: datetime) -> bool:
        """Atomically move a QUEUED job to RUNNING; False if someone else already did."""
        ...

    def fail_stale(self, older_than: datetime, now: datetime, reason: str) -> int: ...
    def purge(self, owner_id: str, older_than: datetime, keep_latest: int) -> int: ...
    def owners(self) -> Sequence[str]: ...


# ---- in-memory implementations ------------------------------------------------------------------


class InMemoryInstrumentRepository:
    def __init__(self, records: Iterable[InstrumentRecord] | None = None) -> None:
        self._configured = records is not None
        self._by_id = {r.instrument_id: r for r in records or ()}

    def is_configured(self) -> bool:
        return self._configured

    def get(self, instrument_id: int) -> InstrumentRecord | None:
        return self._by_id.get(instrument_id)


class InMemoryPriceBarRepository:
    def __init__(self, series: Iterable[BarSeries] | None = None) -> None:
        self._configured = series is not None
        self._by_key = {(s.instrument_id, Interval(s.interval)): s for s in series or ()}

    def is_configured(self) -> bool:
        return self._configured

    def get_series(self, instrument_id: int, interval: Interval) -> BarSeries | None:
        return self._by_key.get((instrument_id, Interval(interval)))


class InMemoryMarketSetupRepository:
    def __init__(self, setup: MarketSetup | None = None) -> None:
        self._setup = setup

    def is_configured(self) -> bool:
        return self._setup is not None

    def get(self) -> MarketSetup | None:
        return self._setup


class InMemoryWatchlistRepository:
    def __init__(self, records: Iterable[WatchlistRecord] | None = None) -> None:
        self._configured = records is not None
        self._items = tuple(records or ())

    def is_configured(self) -> bool:
        return self._configured

    def list(self) -> Sequence[WatchlistRecord]:
        return self._items

    def get(self, watchlist_id: str) -> WatchlistRecord | None:
        return next((w for w in self._items if w.id == watchlist_id), None)


class InMemoryHoldingsRepository:
    def __init__(self, record: HoldingsRecord | None = None) -> None:
        self._record = record

    def is_configured(self) -> bool:
        return self._record is not None

    def get(self) -> HoldingsRecord | None:
        return self._record


class InMemoryValuationInputRepository:
    def __init__(self, inputs: Mapping[int, ValuationCase] | None = None) -> None:
        self._configured = inputs is not None
        self._inputs = MappingProxyType(dict(inputs or {}))

    def is_configured(self) -> bool:
        return self._configured

    def get(self, instrument_id: int) -> ValuationCase | None:
        return self._inputs.get(instrument_id)


class InMemoryNewsRepository:
    def __init__(self, items: Mapping[int, Sequence[NewsItem]] | None = None) -> None:
        self._configured = items is not None
        self._items = {k: tuple(v) for k, v in (items or {}).items()}

    def is_configured(self) -> bool:
        return self._configured

    def get(self, instrument_id: int) -> Sequence[NewsItem] | None:
        return self._items.get(instrument_id) if self._configured else None


class InMemoryBacktestDatasetRepository:
    def __init__(self, dataset: Dataset | None = None) -> None:
        self._dataset = dataset

    def is_configured(self) -> bool:
        return self._dataset is not None

    def get(self) -> Dataset | None:
        return self._dataset


ACTIVE_JOB_STATES = ("QUEUED", "RUNNING")


def _purge_ids(items: Sequence[tuple[str, datetime]], older_than: datetime, keep: int) -> set[str]:
    """Ids to remove for ONE owner: anything older than `older_than`, and anything beyond the
    newest `keep` items."""
    ordered = sorted(items, key=lambda t: (t[1], t[0]), reverse=True)
    return {i for n, (i, ts) in enumerate(ordered) if n >= keep or ts < older_than}


class InMemoryBacktestRunRepository:
    kind = IN_MEMORY_NON_PERSISTENT

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._runs: dict[str, BacktestRun] = {}

    def add(self, run: BacktestRun) -> None:
        with self._lock:
            if run.run_id in self._runs:
                raise ValueError(f"run {run.run_id} already exists")
            self._runs[run.run_id] = run

    def get(self, run_id: str, owner_id: str) -> BacktestRun | None:
        with self._lock:
            r = self._runs.get(run_id)
            return r if r is not None and owner_id and r.owner_id == owner_id else None

    def purge(self, owner_id: str, older_than: datetime, keep_latest: int) -> int:
        with self._lock:
            mine = [(r.run_id, r.created_at) for r in self._runs.values() if r.owner_id == owner_id]
            gone = _purge_ids(mine, older_than, keep_latest)
            for i in gone:
                del self._runs[i]
            return len(gone)

    def owners(self) -> Sequence[str]:
        with self._lock:
            return sorted({r.owner_id for r in self._runs.values()})


class InMemoryReportRepository:
    """Append-only: a stored report is never changed; only retention removes it."""

    kind = IN_MEMORY_NON_PERSISTENT

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: dict[str, ReportRecord] = {}

    def add(self, report: ReportRecord) -> None:
        with self._lock:
            if report.id in self._items:
                raise ValueError(f"report {report.id} already exists (append-only)")
            self._items[report.id] = report

    def get(self, report_id: str, owner_id: str) -> ReportRecord | None:
        with self._lock:
            r = self._items.get(report_id)
            return r if r is not None and owner_id and r.owner_id == owner_id else None

    def list(self, owner_id: str) -> Sequence[ReportRecord]:
        with self._lock:
            mine = [r for r in self._items.values() if owner_id and r.owner_id == owner_id]
            return sorted(mine, key=lambda r: (r.created_at, r.id), reverse=True)

    def purge(self, owner_id: str, older_than: datetime, keep_latest: int) -> int:
        with self._lock:
            mine = [(r.id, r.created_at) for r in self._items.values() if r.owner_id == owner_id]
            gone = _purge_ids(mine, older_than, keep_latest)
            for i in gone:
                del self._items[i]
            return len(gone)

    def owners(self) -> Sequence[str]:
        with self._lock:
            return sorted({r.owner_id for r in self._items.values()})


class InMemoryJobRepository:
    kind = IN_MEMORY_NON_PERSISTENT

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: dict[str, JobRecord] = {}

    def put(self, job: JobRecord) -> None:
        with self._lock:
            self._items[job.id] = job

    def get(self, job_id: str, owner_id: str) -> JobRecord | None:
        with self._lock:
            j = self._items.get(job_id)
            return j if j is not None and owner_id and j.owner_id == owner_id else None

    def list(self, owner_id: str) -> Sequence[JobRecord]:
        with self._lock:
            mine = [j for j in self._items.values() if owner_id and j.owner_id == owner_id]
            return sorted(mine, key=lambda j: (j.created_at, j.id), reverse=True)

    def find_active(self, owner_id: str, idempotency_key: str) -> JobRecord | None:
        with self._lock:
            return next(
                (j for j in self._items.values() if j.owner_id == owner_id
                 and j.idempotency_key == idempotency_key and j.state in ACTIVE_JOB_STATES),
                None,
            )  # fmt: skip

    def claim(self, job_id: str, started_at: datetime) -> bool:
        with self._lock:
            j = self._items.get(job_id)
            if j is None or j.state != "QUEUED":
                return False
            self._items[job_id] = replace(j, state="RUNNING", started_at=started_at)
            return True

    def fail_stale(self, older_than: datetime, now: datetime, reason: str) -> int:
        with self._lock:
            stale = [j for j in self._items.values() if j.state in ACTIVE_JOB_STATES
                     and (j.started_at or j.created_at) < older_than]  # fmt: skip
            for j in stale:
                self._items[j.id] = replace(j, state="FAILED", finished_at=now, error=reason)
            return len(stale)

    def purge(self, owner_id: str, older_than: datetime, keep_latest: int) -> int:
        with self._lock:
            mine = [(j.id, j.created_at) for j in self._items.values()
                    if j.owner_id == owner_id and j.state not in ACTIVE_JOB_STATES]  # fmt: skip
            gone = _purge_ids(mine, older_than, keep_latest)
            for i in gone:
                del self._items[i]
            return len(gone)

    def owners(self) -> Sequence[str]:
        with self._lock:
            return sorted({j.owner_id for j in self._items.values()})


# ---- retention with referential integrity (P10-FIX-04) ------------------------------------


class RetentionStore(Protocol):
    """Per-owner retention of reports, jobs and back-test runs as ONE atomic operation that
    never leaves a dangling reference: a report still referenced by a kept job (report_id), and a
    run still referenced by a kept back-test report (subject), are kept; active jobs are never
    removed; nothing of another owner is touched."""

    def purge_owner(
        self, owner_id: str, older_than: datetime, keep_latest: int
    ) -> tuple[int, int, int]:
        """Returns (reports, jobs, runs) removed."""
        ...

    def owners(self) -> Sequence[str]: ...


def retention_victims(
    reports: Sequence[tuple[str, datetime, str, str]],  # id, created_at, kind, subject
    jobs: Sequence[tuple[str, datetime, str, str | None]],  # id, created_at, state, report_id
    runs: Sequence[tuple[str, datetime]],  # run_id, created_at
    older_than: datetime,
    keep_latest: int,
) -> tuple[set[str], set[str], set[str]]:
    """Pure rule shared by the in-memory and PostgreSQL stores (ONE owner's records)."""
    finished = [(i, t) for i, t, state, _ in jobs if state not in ACTIVE_JOB_STATES]
    job_v = _purge_ids(finished, older_than, keep_latest)
    protected_reports = {rid for i, _, _, rid in jobs if i not in job_v and rid}
    rep_v = _purge_ids([(i, t) for i, t, _, _ in reports], older_than, keep_latest)
    rep_v -= protected_reports
    protected_runs = {subj for i, _, kind, subj in reports if i not in rep_v and kind == "backtest"}
    run_v = _purge_ids(list(runs), older_than, keep_latest) - protected_runs
    return rep_v, job_v, run_v


class InMemoryRetentionStore:
    kind = IN_MEMORY_NON_PERSISTENT

    def __init__(
        self,
        reports: InMemoryReportRepository,
        jobs: InMemoryJobRepository,
        runs: InMemoryBacktestRunRepository,
    ) -> None:
        self._reports, self._jobs, self._runs = reports, jobs, runs

    def purge_owner(
        self, owner_id: str, older_than: datetime, keep_latest: int
    ) -> tuple[int, int, int]:
        # fixed lock order -> one consistent snapshot, no deadlock
        with self._reports._lock, self._jobs._lock, self._runs._lock:
            reps = [(r.id, r.created_at, r.kind, r.subject) for r in self._reports._items.values()
                    if r.owner_id == owner_id]  # fmt: skip
            jbs = [(j.id, j.created_at, j.state, j.report_id) for j in self._jobs._items.values()
                   if j.owner_id == owner_id]  # fmt: skip
            rns = [(r.run_id, r.created_at) for r in self._runs._runs.values()
                   if r.owner_id == owner_id]  # fmt: skip
            rep_v, job_v, run_v = retention_victims(reps, jbs, rns, older_than, keep_latest)
            for i in rep_v:
                del self._reports._items[i]
            for i in job_v:
                del self._jobs._items[i]
            for i in run_v:
                del self._runs._runs[i]
        return len(rep_v), len(job_v), len(run_v)

    def owners(self) -> Sequence[str]:
        return sorted({*self._reports.owners(), *self._jobs.owners(), *self._runs.owners()})
