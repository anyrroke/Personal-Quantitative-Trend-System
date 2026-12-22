"""Point-in-time historical data contract (Phase 7).

Prices are RAW (unadjusted) session bars; splits and cash dividends are separate corporate
actions applied on their ex-date, so no back-adjusted history (which embeds later corporate
actions) can leak future information. A bar marked as adjusted is refused.

Signals (factor scores, regime readings, valuation outputs...) are `SignalPoint`s carrying
observation_date, published_at, known_at, vintage and source. At a decision time t:

* a point is visible only if known_at <= t (Phase 7 default: PIT COMPLETE required);
* published_at <= t without known_at is PIT INCOMPLETE - usable only when the strategy
  explicitly allows it, and always counted / flagged;
* no timestamp at all, observation_date after t, or known_at / published_at after t -> never;
* revisions: for one observation, the latest vintage known by t wins - a later revision can
  never replace what was known at t;
* UNVERIFIED points (e.g. Phase 6 valuation pending review) are ignored unless the strategy
  explicitly allows unverified inputs (results are then flagged).

Corporate actions and benchmark points follow the same PIT rules (remediation P1-A / P1-B):

* `CorporateAction.known_at` is the time the action was historically PUBLIC (declaration /
  announcement time), never a later download or ingestion time. It must be timezone-aware. An
  action is applied on its ex-date only if it was known by that session's open; for one
  (instrument, ex-date, kind) the latest version known by then wins (a later correction never
  changes an earlier back-test). Without known_at it is PIT INCOMPLETE: refused by default, used
  only when the run explicitly allows it, and always counted / flagged.
* `BenchmarkPoint.known_at` (timezone-aware) must be <= the session close + BENCHMARK_GRACE (an
  index close is published shortly after the close); the latest version known by then wins.
  Without known_at the point is PIT INCOMPLETE: by default the benchmark is then unavailable
  (None, flagged), never silently used.
* `Dataset.until(end)` applies the same boundary: nothing known after the close of `end`
  (benchmark: close + BENCHMARK_GRACE) stays in the view, whatever its ex-date / session.

Instruments keep their whole life: listing, symbol changes (identity = instrument_id) and
delisting with reason and final price, so delisted names stay in the sample. The universe is a
membership history; a universe built from today's constituents is flagged as survivorship-biased.
"""

from __future__ import annotations

import hashlib
from bisect import bisect_right
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from types import MappingProxyType

from pqp.backtest.types import (
    MARKET,
    PHASE6_SIGNAL_PREFIX,
    PHASE6_SOURCE_PREFIX,
    Trust,
    check_finite,
    finite,
)
from pqp.calendar import get_calendar

DELIST_REASONS = frozenset({"MERGER", "BANKRUPTCY", "DELISTED", "OTHER"})
BENCHMARK_GRACE = timedelta(hours=6)  # an index close is published shortly after the close


def _check_aware(name: str, ts: datetime | None) -> None:
    if ts is not None and ts.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")


@dataclass(frozen=True, slots=True)
class Bar:
    instrument_id: int
    session: date  # exchange-local session date
    open: float
    high: float
    low: float
    close: float
    volume: float | None = None
    halted: bool = False  # trading suspended this session (no fills possible)
    adjustment: str = "NONE"  # must be NONE (raw); adjusted history would leak later actions
    source: str = "UNKNOWN"

    def __post_init__(self) -> None:
        for k in ("open", "high", "low", "close"):
            check_finite(f"Bar.{k}", getattr(self, k))
        if self.volume is not None:
            check_finite("Bar.volume", self.volume)
        if self.adjustment != "NONE":
            raise ValueError("bars must be raw (adjustment NONE); splits / dividends are "
                             "corporate actions applied on their ex-date")  # fmt: skip

    def problem(self) -> str | None:
        """Why the bar cannot be used for fills / marks (kept, never silently repaired)."""
        prices = (self.open, self.high, self.low, self.close)
        if min(prices) <= 0:
            return "NON_POSITIVE_PRICE"
        if self.high < self.low or self.high < max(self.open, self.close) or (
                self.low > min(self.open, self.close)):  # fmt: skip
            return "INCONSISTENT_OHLC"
        if self.volume is not None and self.volume < 0:
            return "NEGATIVE_VOLUME"
        return None


@dataclass(frozen=True, slots=True)
class CorporateAction:
    instrument_id: int
    ex_date: date
    kind: str  # SPLIT (value = new shares per old share) / DIVIDEND (value = cash per share)
    value: float
    known_at: datetime | None = None  # historically public (declaration), NOT ingestion time
    # R9 audit: how known_at was obtained. DECLARED = from the announcement itself;
    # EX_DATE_OPEN_UPPER_BOUND = source gives no announcement time, so the ex-date open (by which
    # the action is necessarily public) is used - later than reality, never earlier.
    known_at_basis: str = "DECLARED"
    announced_at: datetime | None = None  # None: the source does not give it

    def __post_init__(self) -> None:
        check_finite("CorporateAction.value", self.value)
        _check_aware("CorporateAction.announced_at", self.announced_at)
        if self.known_at_basis not in ("DECLARED", "EX_DATE_OPEN_UPPER_BOUND"):
            raise ValueError(f"unknown known_at basis {self.known_at_basis!r}")
        _check_aware("CorporateAction.known_at", self.known_at)
        if self.kind not in ("SPLIT", "DIVIDEND"):
            raise ValueError(f"unknown corporate action {self.kind!r}")
        if self.kind == "SPLIT" and self.value <= 0:
            raise ValueError("split ratio must be positive")
        if self.kind == "DIVIDEND" and self.value < 0:
            raise ValueError("dividend must be >= 0")


@dataclass(frozen=True, slots=True)
class Instrument:
    instrument_id: int
    symbols: tuple[tuple[str, date, date | None], ...]  # (symbol, valid_from, valid_to excl.)
    listed_on: date
    delisted_on: date | None = None  # last day the position can exist; closed at this session
    delist_reason: str | None = None
    delisting_price: float | None = None  # final price per share (None: not known)

    def __post_init__(self) -> None:
        if self.delist_reason is not None and self.delist_reason not in DELIST_REASONS:
            raise ValueError(f"unknown delisting reason {self.delist_reason!r}")
        if self.delisting_price is not None:
            check_finite("Instrument.delisting_price", self.delisting_price)

    def symbol_on(self, d: date) -> str | None:
        for sym, start, end in self.symbols:
            if start <= d and (end is None or d < end):
                return sym
        return None

    def listed(self, d: date) -> bool:
        return self.listed_on <= d and (self.delisted_on is None or d < self.delisted_on)


@dataclass(frozen=True, slots=True)
class Membership:
    instrument_id: int
    start: date
    end: date | None = None  # exclusive


@dataclass(frozen=True, slots=True)
class Universe:
    name: str
    members: tuple[Membership, ...]
    point_in_time: bool  # False: built from today's constituents -> survivorship bias
    source: str = "UNKNOWN"

    def active(self, d: date) -> set[int]:
        return {m.instrument_id for m in self.members
                if m.start <= d and (m.end is None or d < m.end)}  # fmt: skip


@dataclass(frozen=True, slots=True)
class SignalPoint:
    instrument_id: int  # MARKET (0) = market-level signal for every instrument
    name: str
    value: float
    observation_date: date
    known_at: datetime | None
    published_at: datetime | None = None
    vintage: str = "v1"
    source: str = "UNKNOWN"
    trust: Trust = Trust.VERIFIED

    def __post_init__(self) -> None:
        check_finite("SignalPoint.value", self.value)
        # a plain string ("VERIFIED", "UNVERIFIED", from JSON...) would defeat the identity checks
        # of the trust gate: only Trust values are accepted (T-18)
        object.__setattr__(self, "trust", Trust(self.trust))
        for ts in (self.known_at, self.published_at):
            if ts is not None and ts.utcoffset() is None:
                raise ValueError("signal timestamps must be timezone-aware")
        phase6 = self.source.casefold().startswith(
            PHASE6_SOURCE_PREFIX
        ) or self.name.casefold().startswith(
            PHASE6_SIGNAL_PREFIX
        )  # a relabelled source cannot launder a valuation (T-18)
        if phase6 and self.trust is Trust.VERIFIED:
            raise ValueError("Phase 6 valuation outputs are not independently reviewed: "
                             "they can only enter Phase 7 as UNVERIFIED")  # fmt: skip


@dataclass(frozen=True, slots=True)
class BenchmarkPoint:
    session: date
    level: float
    known_at: datetime | None = None  # when this level (or this revision of it) was public

    def __post_init__(self) -> None:
        check_finite("BenchmarkPoint.level", self.level)
        if self.level <= 0:
            raise ValueError("BenchmarkPoint.level must be > 0")
        _check_aware("BenchmarkPoint.known_at", self.known_at)


@dataclass(frozen=True, slots=True)
class Benchmark:
    name: str  # configurable - nothing in the engine assumes a particular index
    source: str
    points: tuple[BenchmarkPoint, ...]


@dataclass(frozen=True, slots=True)
class Visible:
    point: SignalPoint
    proof: str  # KNOWN / PUBLISHED


@dataclass(frozen=True, slots=True)
class SignalQuery:
    values: Mapping[str, Visible]
    future_rejected: int  # points that exist but were not yet known / observed
    incomplete_rejected: int  # published-only points refused (strategy requires known_at)
    unverified_ignored: int
    ambiguous_rejected: int = 0  # RR-07: conflicting values known at the same time


def _proof(p: SignalPoint, t: datetime, allow_incomplete: bool, allow_unverified: bool) -> str:
    """KNOWN / PUBLISHED (usable) or the rejection reason FUTURE / INCOMPLETE / UNVERIFIED."""
    if p.trust is Trust.UNVERIFIED and not allow_unverified:
        return "UNVERIFIED"
    known, pub = p.known_at, p.published_at
    if p.observation_date > t.date() or (known is not None and known > t) or (
            pub is not None and pub > t):  # fmt: skip
        return "FUTURE"
    if known is not None:
        return "KNOWN"
    if pub is not None and allow_incomplete:
        return "PUBLISHED"
    return "INCOMPLETE"  # published-only (not allowed) or no timestamp at all


def _rank(p: SignalPoint) -> tuple[date, datetime, str, float]:
    """Latest observation first; for one observation, the latest vintage known by t; equal times
    are broken by vintage then value, so the choice never depends on input order (R7-04)."""
    ts = p.known_at or p.published_at
    assert ts is not None
    return (p.observation_date, ts, p.vintage, p.value)


@dataclass(frozen=True, slots=True)
class ActionSelection:
    applied: tuple[tuple[CorporateAction, str], ...]  # (action, proof KNOWN / INCOMPLETE)
    refused_future: tuple[CorporateAction, ...]  # every version known only after t
    refused_incomplete: tuple[CorporateAction, ...]  # no known_at (required) / several undated
    superseded: int  # older versions replaced by a later version known by t
    refused_ambiguous: tuple[CorporateAction, ...] = ()  # RR-07: conflicting, same known_at


def select_actions(actions: Iterable[CorporateAction], t: datetime,
                   allow_incomplete: bool = False) -> ActionSelection:  # fmt: skip
    """Corporate actions usable at time t (the ex-date session's open).

    For one (instrument, ex_date, kind) - several records are versions of ONE action - the
    latest version with known_at <= t wins; a version without known_at is used only when
    `allow_incomplete` and no version with known_at <= t exists. Versions known after t are never
    used, so correcting a future-known record cannot change an earlier back-test."""
    groups: dict[tuple[int, date, str], list[CorporateAction]] = defaultdict(list)
    for a in actions:
        groups[(a.instrument_id, a.ex_date, a.kind)].append(a)
    applied: list[tuple[CorporateAction, str]] = []
    future: list[CorporateAction] = []
    incomplete: list[CorporateAction] = []
    ambiguous: list[CorporateAction] = []
    superseded = 0
    for key in sorted(groups):
        versions = groups[key]
        known = [a for a in versions if a.known_at is not None and a.known_at <= t]
        unknown = [a for a in versions if a.known_at is None]
        if known:
            latest = max(a.known_at for a in known)  # type: ignore[type-var]
            top = {a.value for a in known if a.known_at == latest}
            if len(top) > 1:  # R7-04: conflicting versions known at the same time -> ambiguous
                ambiguous.append(known[0])  # RR-07: its own category, not "known_at missing"
                continue
            best = next(a for a in known if a.known_at == latest)
            applied.append((best, "KNOWN"))
            superseded += len(known) - 1
        elif unknown and allow_incomplete and len(unknown) == 1:
            applied.append((unknown[0], "INCOMPLETE"))
        elif unknown:
            incomplete.append(unknown[0])  # refused (or ambiguous: several undated versions)
        else:
            future.append(versions[0])
    return ActionSelection(tuple(applied), tuple(future), tuple(incomplete), superseded,
                           tuple(ambiguous))  # fmt: skip


@dataclass(frozen=True, slots=True)
class BenchmarkSeries:
    levels: tuple[float, ...] | None  # None: not reliably computable (see status / flags)
    status: str  # PIT_COMPLETE / PIT_INCOMPLETE / NOT_SUPPLIED / UNAVAILABLE:<reason>
    flags: Mapping[str, int]


def benchmark_levels(benchmark: Benchmark | None, closes: Sequence[tuple[date, datetime]],
                     allow_incomplete: bool = False) -> BenchmarkSeries:  # fmt: skip
    """Benchmark levels aligned to sessions [(session date, regular close)], PIT.

    Per session the latest version with known_at <= close + BENCHMARK_GRACE is used; versions
    known later (e.g. a later revision) are ignored. A session with no point, or whose points are
    all known too late, makes the whole series unavailable (None). A point without known_at is
    PIT INCOMPLETE: series unavailable unless `allow_incomplete` (then counted / flagged).
    Every consumer (relative return, regime breakdown, robustness) uses this one rule."""
    flags: Counter[str] = Counter()
    if benchmark is None:
        return BenchmarkSeries(None, "NOT_SUPPLIED", MappingProxyType({"NO_BENCHMARK": 1}))
    by_session: dict[date, list[BenchmarkPoint]] = defaultdict(list)
    for p in benchmark.points:
        by_session[p.session].append(p)
    out: list[float] = []
    incomplete = False
    for d, close in closes:
        versions = by_session.get(d, [])
        deadline = close + BENCHMARK_GRACE
        known = [p for p in versions if p.known_at is not None and p.known_at <= deadline]
        late = [p for p in versions if p.known_at is not None and p.known_at > deadline]
        unknown = [p for p in versions if p.known_at is None]
        if known:
            flags["BENCHMARK_REVISION_KNOWN_LATER_IGNORED"] += len(late)
            latest = max(p.known_at for p in known)  # type: ignore[type-var]
            levels = {p.level for p in known if p.known_at == latest}
            if len(levels) > 1:  # R7-04: conflicting values known at the same time
                flags["BENCHMARK_AMBIGUOUS_SAME_KNOWN_AT"] += 1
                return BenchmarkSeries(None, "UNAVAILABLE:AMBIGUOUS_SAME_KNOWN_AT",
                                       MappingProxyType(dict(flags)))  # fmt: skip
            out.append(levels.pop())
            continue
        if not versions:
            flags["BENCHMARK_GAP"] += 1
            return BenchmarkSeries(None, "UNAVAILABLE:GAP", MappingProxyType(dict(flags)))
        if not unknown:
            flags["BENCHMARK_KNOWN_LATE"] += 1
            return BenchmarkSeries(None, "UNAVAILABLE:KNOWN_LATE", MappingProxyType(dict(flags)))
        flags["BENCHMARK_KNOWN_AT_MISSING"] += 1
        if not allow_incomplete or len(unknown) > 1:
            why = "KNOWN_AT_MISSING" if len(unknown) == 1 else "AMBIGUOUS_UNDATED_VERSIONS"
            return BenchmarkSeries(None, f"UNAVAILABLE:{why}", MappingProxyType(dict(flags)))
        incomplete = True
        out.append(unknown[0].level)
    status = "PIT_INCOMPLETE" if incomplete else "PIT_COMPLETE"
    return BenchmarkSeries(tuple(out), status, MappingProxyType(dict(flags)))


def session_close(calendar_code: str, d: date) -> datetime:
    """Regular close of the last session on or before d (the PIT cutoff of `Dataset.until`)."""
    sessions = get_calendar(calendar_code).sessions(d - timedelta(days=14), d)
    if not sessions:
        raise ValueError(f"no {calendar_code} session on or before {d}")
    return sessions[-1].regular_close


@dataclass
class Dataset:
    calendar_code: str
    bars: Sequence[Bar]
    instruments: Sequence[Instrument]
    universe: Universe
    signals: Sequence[SignalPoint] = ()
    actions: Sequence[CorporateAction] = ()
    benchmark: Benchmark | None = None
    _bars: dict[tuple[int, date], Bar] = field(default_factory=dict, init=False, repr=False)
    _signals: dict[tuple[int, str], list[SignalPoint]] = field(
        default_factory=dict, init=False, repr=False)  # fmt: skip
    _instruments: dict[int, Instrument] = field(default_factory=dict, init=False, repr=False)
    _obs_dates: dict[tuple[int, str], list[date]] = field(default_factory=dict, init=False,
                                                          repr=False)  # fmt: skip

    def __post_init__(self) -> None:
        for b in self.bars:
            if (b.instrument_id, b.session) in self._bars:
                raise ValueError(f"duplicate bar {b.instrument_id} {b.session}")
            self._bars[(b.instrument_id, b.session)] = b
        grouped: dict[tuple[int, str], list[SignalPoint]] = defaultdict(list)
        for s in self.signals:
            grouped[(s.instrument_id, s.name)].append(s)
        # sorted by observation date so a query only scans points observed by t
        self._signals = {k: sorted(v, key=lambda p: p.observation_date) for k, v in grouped.items()}
        self._obs_dates = {k: [p.observation_date for p in v] for k, v in self._signals.items()}
        self._instruments = {i.instrument_id: i for i in self.instruments}
        missing = {m.instrument_id for m in self.universe.members} - set(self._instruments)
        if missing:
            raise ValueError(f"universe members without instrument records: {sorted(missing)}")

    def bar(self, instrument_id: int, d: date) -> Bar | None:
        return self._bars.get((instrument_id, d))

    def instrument(self, instrument_id: int) -> Instrument:
        return self._instruments[instrument_id]

    def signal_names(self) -> set[str]:
        return {n for _, n in self._signals}

    def query(self, instrument_id: int, names: Iterable[str], t: datetime, *,
              allow_incomplete: bool = False,
              allow_unverified: bool = False) -> SignalQuery:  # fmt: skip
        """Signals visible at decision time t (instrument-level first, then market-level)."""
        out: dict[str, Visible] = {}
        counts = {"FUTURE": 0, "INCOMPLETE": 0, "UNVERIFIED": 0, "AMBIGUOUS": 0}
        for name in names:
            for owner in (instrument_id, MARKET):
                pts = self._signals.get((owner, name), [])
                idx = bisect_right(self._obs_dates.get((owner, name), []), t.date())
                counts["FUTURE"] += len(pts) - idx  # observed after t: never visible
                best: Visible | None = None
                rivals: list[SignalPoint] = []  # usable points of the chosen observation
                for p in reversed(pts[:idx]):
                    if best is not None and p.observation_date < best.point.observation_date:
                        break  # an observation is chosen; older ones cannot win
                    proof = _proof(p, t, allow_incomplete, allow_unverified)
                    if proof in counts:
                        counts[proof] += 1
                        continue
                    rivals.append(p)
                    if best is None or _rank(p) > _rank(best.point):
                        best = Visible(p, proof)
                if best is not None:
                    # RR-07: another value with the same observation, time and vintage -> the
                    # choice would be arbitrary; the signal is not visible (no fallback either)
                    top = _rank(best.point)[:3]
                    if any(_rank(r)[:3] == top and r.value != best.point.value for r in rivals):
                        counts["AMBIGUOUS"] += 1
                        break
                    out[name] = best
                    break
        return SignalQuery(MappingProxyType(out), counts["FUTURE"], counts["INCOMPLETE"],
                           counts["UNVERIFIED"], counts["AMBIGUOUS"])  # fmt: skip

    def until(self, end: date) -> Dataset:
        """The dataset as it could exist at the close of `end` (walk-forward isolation): no bar,
        action, benchmark point or signal observed after `end`, and nothing KNOWN (or published)
        after that close - benchmark points: after close + BENCHMARK_GRACE. Records without
        known_at stay (they are PIT INCOMPLETE and handled by the same rules as in a full run)."""
        cut = session_close(self.calendar_code, end)
        bench_cut = cut + BENCHMARK_GRACE

        def known_by(ts: datetime | None, limit: datetime) -> bool:
            return ts is None or ts <= limit

        return Dataset(
            self.calendar_code,
            [b for b in self.bars if b.session <= end],
            self.instruments,
            self.universe,
            [s for s in self.signals if s.observation_date <= end and known_by(s.known_at, cut)
             and known_by(s.published_at, cut)],
            [a for a in self.actions if a.ex_date <= end and known_by(a.known_at, cut)],
            None if self.benchmark is None else replace(
                self.benchmark,
                points=tuple(p for p in self.benchmark.points
                             if p.session <= end and known_by(p.known_at, bench_cut))),
        )  # fmt: skip

    def restrict(self, instrument_ids: set[int]) -> Dataset:
        """Same data on a sub-universe (robustness: different stock samples)."""
        members = tuple(m for m in self.universe.members if m.instrument_id in instrument_ids)
        uni = replace(self.universe, members=members)
        return Dataset(self.calendar_code, self.bars, self.instruments, uni, self.signals,
                       self.actions, self.benchmark)  # fmt: skip

    def fingerprint(self) -> str:
        h = hashlib.sha256()
        for part in (sorted(map(repr, self.bars)), sorted(map(repr, self.instruments)),
                     repr(self.universe), sorted(map(repr, self.signals)),
                     sorted(map(repr, self.actions)), repr(self.benchmark),
                     self.calendar_code):  # fmt: skip
            h.update(repr(part).encode())
        return h.hexdigest()


def survivorship_assessment(data: Dataset, start: date, end: date) -> dict[str, object]:
    ids = {m.instrument_id for m in data.universe.members
           if m.start <= end and (m.end is None or m.end > start)}  # fmt: skip
    delisted = [i for i in ids if (inst := data.instrument(i)).delisted_on is not None
                and start <= inst.delisted_on <= end]  # fmt: skip
    renamed = [i for i in ids if len(data.instrument(i).symbols) > 1]
    flags: list[str] = []
    if not data.universe.point_in_time:
        flags.append("SURVIVORSHIP_RISK: universe built from current constituents")
    if not delisted:
        flags.append("NO_DELISTINGS_IN_SAMPLE: survivorship coverage cannot be verified")
    missing_price = [i for i in delisted if data.instrument(i).delisting_price is None]
    if missing_price:
        flags.append(f"DELISTING_PRICE_MISSING for {len(missing_price)} instrument(s)")
    return {
        "universe": data.universe.name, "universe_point_in_time": data.universe.point_in_time,
        "universe_source": data.universe.source, "instruments_in_sample": len(ids),
        "delisted_in_period": len(delisted), "symbol_changes": len(renamed), "flags": tuple(flags),
        "claim": "survivorship bias is reduced only as far as the supplied membership and "
                 "delisting data are complete - it is not claimed to be eliminated",
    }  # fmt: skip


def finite_or_none(x: float | None) -> float | None:
    return x if x is not None and finite(x) else None
