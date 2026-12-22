"""R1-3 .. R1-6: batch evaluation, independent rankings, quadrants and the scan result.

Each instrument is evaluated on its own with the accepted P1 `evaluate` (no score logic here).
A failure of one instrument is recorded and the scan goes on. Momentum and Entry Safety are
ranked separately; nothing combines or averages them, and no trading instruction is produced.
Sequential and deterministic by design (v1).
"""

from __future__ import annotations

import platform
import uuid
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from functools import cache
from importlib.metadata import PackageNotFoundError, version
from typing import Any

from pqp.calendar import get_calendar
from pqp.core.enums import Interval
from pqp.factors import (
    ENTRY_SAFETY_V1,
    MOMENTUM_V1,
    DualScore,
    FactorInput,
    MomentumSpec,
    PriceSeries,
    Quadrant,
    SafetySpec,
    evaluate,
)
from pqp.factors.params import QUADRANT_HIGH, QUADRANT_LOW
from pqp.scanner.sources import DEFAULT_INTERVALS, BarSource
from pqp.scanner.universe import Universe, UniverseEntry

NO_ADVICE = "扫描结果和四象限只是分类,不构成买卖建议"
DEFAULT_CALENDARS: Mapping[str, str] = {"US": "NYSE"}


class StockStatus(StrEnum):
    SUCCESS = "SUCCESS"  # both scores present
    REJECTED = "REJECTED"  # evaluated, at least one score refused (reasons kept)
    ERROR = "ERROR"  # loading or evaluation raised; recorded, scan continued
    UNSUPPORTED_CALENDAR = "UNSUPPORTED_CALENDAR"  # no usable trading calendar: not evaluated


@dataclass(frozen=True, slots=True)
class StockResult:
    symbol: str
    market: str
    sector: str | None
    benchmark_symbol: str | None
    sector_benchmark_symbol: str | None
    calendar_code: str | None  # the trading calendar actually used (None if unsupported)
    status: StockStatus
    momentum_score: float | None
    momentum_confidence: float | None
    momentum_level: str | None
    momentum_grade: str | None
    safety_score: float | None
    safety_confidence: float | None
    safety_level: str | None
    safety_grade: str | None
    safety_state: str | None
    quadrant: Quadrant | None
    rejection_reasons: tuple[str, ...]
    error: str | None
    notes: tuple[str, ...]
    data_quality: Mapping[str, Any]
    loaded_intervals: tuple[Interval, ...]
    dual: DualScore | None


@dataclass(frozen=True, slots=True)
class RankEntry:
    rank: int
    symbol: str
    market: str
    score: float
    confidence: float
    level: str


@dataclass(frozen=True, slots=True)
class ScanResult:
    scan_id: str
    evaluation_time: datetime
    created_at: datetime
    universe_size: int
    disabled_count: int
    processed_count: int
    success_count: int
    rejected_count: int
    error_count: int
    unsupported_count: int
    momentum_ranking: tuple[RankEntry, ...]
    safety_ranking: tuple[RankEntry, ...]
    lists: Mapping[str, tuple[str, ...]]
    quadrant_distribution: Mapping[str, int]
    stocks: tuple[StockResult, ...]
    data_quality_summary: Mapping[str, Any]
    parameters: Mapping[str, Any]
    versions: Mapping[str, Any]
    calendar_groups: Mapping[str, tuple[str, ...]]  # calendar code -> instruments evaluated on it
    notes: tuple[str, ...] = field(default=(NO_ADVICE,))


# ---- helpers -------------------------------------------------------------------------------------


@cache
def _package_version(name: str) -> str:
    try:
        return version(name)
    except PackageNotFoundError:
        return "unknown"


def _label(market: str, symbol: str) -> str:
    return f"{market}:{symbol}"


def _quality(dual: DualScore) -> dict[str, Any]:
    periods = {
        i.value: {
            "status": p.quality.status.value,
            "bars_used": p.quality.bars_used,
            "last_bar_ts": p.quality.last_bar_ts,
            "gap_ratio": p.quality.gap_ratio,
            "lag": p.quality.lag,
            "quality_factor": p.quality.q,
            "flags": list(p.quality.flags),
        }
        for i, p in dual.momentum.periods.items()
    }
    return {
        "periods": periods,
        "momentum_flags": list(dual.momentum.flags),
        "safety_flags": list(dual.entry_safety.flags),
        "manifest_ids": list(dual.manifest_ids),
        "calendar_sessions_sha256": dual.calendar.sessions_sha256,
        "input_digest": dual.input_digest,
    }


def _rank(
    stocks: Iterable[StockResult], score: str, confidence: str, level: str
) -> tuple[RankEntry, ...]:
    """Valid scores only, descending; ties broken by symbol then market (deterministic)."""
    valid = [
        s
        for s in stocks
        if s.status in (StockStatus.SUCCESS, StockStatus.REJECTED) and getattr(s, score) is not None
    ]
    valid.sort(key=lambda s: (-getattr(s, score), s.symbol, s.market))
    return tuple(
        RankEntry(
            i + 1, s.symbol, s.market, getattr(s, score), getattr(s, confidence), getattr(s, level)
        )
        for i, s in enumerate(valid)
    )


# ---- scanner -------------------------------------------------------------------------------------


class Scanner:
    def __init__(
        self,
        source: BarSource,
        intervals: tuple[Interval, ...] = DEFAULT_INTERVALS,
        calendars: Mapping[str, str] | None = None,
        momentum_spec: MomentumSpec = MOMENTUM_V1,
        safety_spec: SafetySpec = ENTRY_SAFETY_V1,
    ) -> None:
        """`calendars` maps an exchange MIC or a market code to a trading-calendar code
        (configuration, not code). Lookup order: the entry's exchange, then its market. Default:
        only US -> NYSE. Anything unmapped is UNSUPPORTED_CALENDAR - never silently NYSE."""
        self.source = source
        self.intervals = intervals
        self.calendars = dict(calendars) if calendars is not None else dict(DEFAULT_CALENDARS)
        self._calendar_checks: dict[str, str | None] = {}
        self.momentum_spec = momentum_spec
        self.safety_spec = safety_spec

    def _calendar_problem(self, code: str) -> str | None:
        if code not in self._calendar_checks:
            try:
                cal = get_calendar(code)
            except ValueError:
                self._calendar_checks[code] = f"unknown trading calendar {code!r}"
            else:
                self._calendar_checks[code] = (
                    f"calendar {code} has intraday breaks, which pqp.calendar does not model"
                    if cal.has_breaks
                    else None
                )
        return self._calendar_checks[code]

    def resolve_calendar(self, entry: UniverseEntry) -> tuple[str | None, str | None]:
        """(calendar code, None) or (None, reason it is unsupported)."""
        code = None
        if entry.exchange is not None:
            code = self.calendars.get(entry.exchange)
        if code is None:
            code = self.calendars.get(entry.market)
        if code is None:
            where = f"exchange {entry.exchange} / " if entry.exchange else ""
            return None, f"no trading calendar configured for {where}market {entry.market}"
        problem = self._calendar_problem(code)
        return (None, problem) if problem else (code, None)

    def _load_all(self, symbol: str, market: str, as_of: datetime) -> dict[Interval, PriceSeries]:
        out: dict[Interval, PriceSeries] = {}
        for interval in self.intervals:
            series = self.source.load(symbol, market, interval, as_of)
            if series is not None:
                out[interval] = series
        return out

    def _benchmark(
        self,
        symbol: str | None,
        market: str,
        as_of: datetime,
        cache_: dict[tuple[str, str], dict[Interval, PriceSeries] | str],
    ) -> tuple[dict[Interval, PriceSeries] | None, str | None]:
        if symbol is None:
            return None, None
        key = (market, symbol)
        if key not in cache_:
            try:
                cache_[key] = self._load_all(symbol, market, as_of)
            except Exception as exc:  # recorded per stock; the scan continues
                cache_[key] = f"{type(exc).__name__}: {exc}"
        value = cache_[key]
        if isinstance(value, str):
            return None, f"benchmark {symbol} unavailable ({value})"
        if not value:
            return None, f"benchmark {symbol} has no admitted bars"
        return value, None

    def _one(
        self,
        entry: UniverseEntry,
        as_of: datetime,
        bench_cache: dict[tuple[str, str], dict[Interval, PriceSeries] | str],
    ) -> StockResult:
        notes: list[str] = []

        calendar_code, unsupported = self.resolve_calendar(entry)

        def result(**kw: Any) -> StockResult:
            return StockResult(
                symbol=entry.symbol,
                market=entry.market,
                sector=entry.sector,
                benchmark_symbol=entry.benchmark_symbol,
                sector_benchmark_symbol=entry.sector_benchmark_symbol,
                calendar_code=calendar_code,
                **kw,
            )

        if unsupported is not None:  # refused before any data is read or scored
            return result(
                status=StockStatus.UNSUPPORTED_CALENDAR, momentum_score=None,
                momentum_confidence=None, momentum_level=None, momentum_grade=None,
                safety_score=None, safety_confidence=None, safety_level=None,
                safety_grade=None, safety_state=None, quadrant=None, rejection_reasons=(),
                error=unsupported, notes=(), data_quality={}, loaded_intervals=(), dual=None,
            )  # fmt: skip
        assert calendar_code is not None

        try:
            series = self._load_all(entry.symbol, entry.market, as_of)
            market, note_m = self._benchmark(
                entry.benchmark_symbol, entry.market, as_of, bench_cache
            )
            sector, note_s = self._benchmark(
                entry.sector_benchmark_symbol, entry.market, as_of, bench_cache
            )
            notes.extend(n for n in (note_m, note_s) if n)
            if entry.benchmark_symbol is None:
                notes.append("no market benchmark configured")
            if entry.sector_benchmark_symbol is None:
                notes.append("no sector benchmark configured")
            inp = FactorInput(
                as_of=as_of, series=series, market_benchmark=market, sector_benchmark=sector,
                calendar_code=calendar_code,
            )  # fmt: skip
            dual = evaluate(inp, self.momentum_spec, self.safety_spec)
        except Exception as exc:  # one instrument must not stop the scan
            return result( status=StockStatus.ERROR, momentum_score=None, momentum_confidence=None,
                momentum_level=None, momentum_grade=None, safety_score=None,
                safety_confidence=None, safety_level=None, safety_grade=None, safety_state=None,
                quadrant=None, rejection_reasons=(), error=f"{type(exc).__name__}: {exc}",
                notes=tuple(notes), data_quality={}, loaded_intervals=(), dual=None,
            )  # fmt: skip
        m, s = dual.momentum, dual.entry_safety
        both = m.score is not None and s.score is not None
        reasons = tuple(f"momentum: {r}" for r in m.refusal_reasons) + tuple(
            f"entry_safety: {r}" for r in s.refusal_reasons
        )
        return result(
            status=StockStatus.SUCCESS if both else StockStatus.REJECTED,
            momentum_score=m.score,
            momentum_confidence=m.confidence,
            momentum_level=m.confidence_level.value,
            momentum_grade=m.grade,
            safety_score=s.score,
            safety_confidence=s.confidence,
            safety_level=s.confidence_level.value,
            safety_grade=s.grade,
            safety_state=None if s.state is None else s.state.value,
            quadrant=dual.quadrant,
            rejection_reasons=reasons,
            error=None,
            notes=tuple(notes),
            data_quality=_quality(dual),
            loaded_intervals=tuple(i for i in self.intervals if i in series),
            dual=dual,
        )

    def scan(
        self,
        universe: Universe | Iterable[UniverseEntry | Mapping[str, Any] | str],
        as_of: datetime,
        *,
        scan_id: str | None = None,
        created_at: datetime | None = None,
    ) -> ScanResult:
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ValueError("as_of must be timezone-aware")
        if not isinstance(universe, Universe):
            universe = Universe(universe)
        enabled = universe.enabled()
        bench_cache: dict[tuple[str, str], dict[Interval, PriceSeries] | str] = {}
        stocks = tuple(self._one(e, as_of, bench_cache) for e in enabled)

        counts = Counter(s.status for s in stocks)
        momentum = _rank(stocks, "momentum_score", "momentum_confidence", "momentum_level")
        safety = _rank(stocks, "safety_score", "safety_confidence", "safety_level")
        by_quadrant: dict[Quadrant, list[StockResult]] = {q: [] for q in Quadrant}
        for st in stocks:
            if st.quadrant is not None:
                by_quadrant[st.quadrant].append(st)
        order = {(r.market, r.symbol): r.rank for r in momentum}

        def listed(items: Iterable[StockResult]) -> tuple[str, ...]:
            ranked = sorted(items, key=lambda x: (order.get((x.market, x.symbol), 10**9), x.symbol))
            return tuple(_label(x.market, x.symbol) for x in ranked)

        lists = {
            "high_momentum": tuple(
                _label(r.market, r.symbol) for r in momentum if r.score >= QUADRANT_HIGH
            ),
            "high_safety": tuple(
                _label(r.market, r.symbol) for r in safety if r.score >= QUADRANT_HIGH
            ),
            "double_high": listed(by_quadrant[Quadrant.HIGH_MOMENTUM_HIGH_SAFETY]),
            "high_momentum_low_safety": listed(by_quadrant[Quadrant.HIGH_MOMENTUM_LOW_SAFETY]),
            "low_momentum_high_safety": listed(by_quadrant[Quadrant.LOW_MOMENTUM_HIGH_SAFETY]),
            "double_low": listed(by_quadrant[Quadrant.LOW_MOMENTUM_LOW_SAFETY]),
            "insufficient_data": listed(by_quadrant[Quadrant.INSUFFICIENT_DATA]),
            "errors": tuple(
                _label(s.market, s.symbol) for s in stocks if s.status is StockStatus.ERROR
            ),
            "unsupported_calendar": tuple(
                _label(s.market, s.symbol)
                for s in stocks
                if s.status is StockStatus.UNSUPPORTED_CALENDAR
            ),
        }
        distribution = {q.value: len(v) for q, v in by_quadrant.items()}
        distribution["ERROR"] = counts[StockStatus.ERROR]
        distribution["UNSUPPORTED_CALENDAR"] = counts[StockStatus.UNSUPPORTED_CALENDAR]
        groups: dict[str, list[str]] = {}
        for st in stocks:
            if st.calendar_code is not None:
                groups.setdefault(st.calendar_code, []).append(_label(st.market, st.symbol))

        period_status: dict[str, Counter[str]] = {}
        for st in stocks:
            for name, info in st.data_quality.get("periods", {}).items():
                period_status.setdefault(name, Counter())[info["status"]] += 1
        calendars = {
            (st.dual.calendar.package, st.dual.calendar.version, st.dual.calendar.engine,
             st.dual.calendar.engine_version)
            for st in stocks if st.dual is not None
        }  # fmt: skip
        return ScanResult(
            scan_id=scan_id or str(uuid.uuid4()),
            evaluation_time=as_of,
            created_at=created_at or datetime.now(UTC),
            universe_size=len(universe),
            disabled_count=len(universe) - len(enabled),
            processed_count=len(stocks),
            success_count=counts[StockStatus.SUCCESS],
            rejected_count=counts[StockStatus.REJECTED],
            error_count=counts[StockStatus.ERROR],
            unsupported_count=counts[StockStatus.UNSUPPORTED_CALENDAR],
            momentum_ranking=momentum,
            safety_ranking=safety,
            lists=lists,
            quadrant_distribution=distribution,
            stocks=stocks,
            data_quality_summary={
                "period_status": {
                    k: dict(sorted(v.items())) for k, v in sorted(period_status.items())
                },
                "rejected": {
                    _label(s.market, s.symbol): list(s.rejection_reasons)
                    for s in stocks
                    if s.status is StockStatus.REJECTED
                },
                "errors": {
                    _label(s.market, s.symbol): s.error
                    for s in stocks
                    if s.status is StockStatus.ERROR
                },
            },
            parameters={
                "intervals": [i.value for i in self.intervals],
                "calendars": dict(sorted(self.calendars.items())),
                "markets": {
                    "supported": sorted({s.market for s in stocks if s.calendar_code is not None}),
                    "unsupported": sorted(
                        {s.market for s in stocks if s.status is StockStatus.UNSUPPORTED_CALENDAR}
                    ),
                },
                "source": dict(self.source.describe()),
                "benchmark_mapping": universe.benchmark_mapping(),
                "quadrant_thresholds": {"high": QUADRANT_HIGH, "low": QUADRANT_LOW},
                "execution": "sequential",
            },
            versions={
                "momentum_spec": self.momentum_spec.version,
                "safety_spec": self.safety_spec.version,
                "calibration": self.momentum_spec.calibration,
                "calendar": [
                    {"package": p, "version": v, "engine": e, "engine_version": ev}
                    for p, v, e, ev in sorted(calendars)
                ],
                "pqp": _package_version("pqp"),
                "python": platform.python_version(),
            },
            calendar_groups={k: tuple(v) for k, v in sorted(groups.items())},
        )
