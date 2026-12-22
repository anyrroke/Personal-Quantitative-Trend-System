"""Point-in-time replay validation for risk warnings (Phase 5 addendum, `replay-v1`).

The harness walks evaluation dates in order and, at each date, hands the evaluator a view
truncated to that date (`truncate`): no bar after `as_of`, no rate observation dated after
`as_of`. The evaluator never sees the event labels. Labels (`label_drawdowns`) are produced
separately from the benchmark's full history - they are the ground truth used only for
scoring, after the fact.

Metrics per signal (a predicate over `RiskScore`):
- alert episodes: maximal runs of consecutive dates where the predicate holds;
- an episode is a TRUE POSITIVE when it overlaps an event window (`horizon` days before the
  onset .. trough); otherwise a FALSE POSITIVE. Because a signal that is always on would
  look precise, the share of dates in alert is reported as well;
- precision = TP / episodes; false-positive share = FP / episodes; false positives per year;
- detection / miss rate per event; lead time = onset - first alert start (days; negative =
  the alert came after the onset, i.e. a confirmation lag);
- escalation speed: days from the first R1+ to the first R3+ inside each event window.

Signals compared by default: anticipation-only, confirmation-only, the multi-factor level
and several single indicators. All results describe how the UNVALIDATED rules behave on the
data supplied; they are not a forecast and cannot promise that every crash is anticipated.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta

from pqp.factors.types import PriceSeries
from pqp.intelligence.regime import MarketInput, analyse, closes_until, completed
from pqp.intelligence.risk import RiskLevel, RiskScore, market_risk

VERSION = "replay-v1"
DISCLAIMER = (
    "Replay of UNVALIDATED rules on the supplied data only; not a forecast. "
    "No claim that market crashes can be predicted with certainty."
)

Predicate = Callable[[RiskScore], bool]


def _component(name: str, threshold: float = 0.5) -> Predicate:
    def f(s: RiskScore) -> bool:
        return any(c.name == name and c.risk is not None and c.risk >= threshold
                   for c in s.components)  # fmt: skip

    return f


SIGNALS: Mapping[str, Predicate] = {
    "anticipation": lambda s: s.anticipation is not None and s.anticipation >= 60,
    "confirmation": lambda s: s.confirmation is not None and s.confirmation >= 40,
    "multi_factor_level": lambda s: s.level is not None and s.level >= RiskLevel.R2,
    "single:vix_level": _component("vix_level"),
    "single:below_sma200": _component("below_sma200"),
    "single:breadth_divergence": _component("breadth_divergence"),
    "single:vix_rising": _component("vix_rising"),
}


def _cut(series: PriceSeries, as_of: datetime, cal_code: str = "NYSE") -> PriceSeries:
    """R5-01: only bars whose period has ended by as_of (not merely started)."""
    return replace(series, bars=tuple(completed(series, as_of, cal_code)))


def truncate(inp: MarketInput, as_of: datetime) -> MarketInput:
    """The market as it was known at `as_of` (point in time)."""
    day = as_of.date()
    cc = inp.calendar_code
    return replace(
        inp,
        as_of=as_of,
        indices={k: _cut(v, as_of, cc) for k, v in inp.indices.items()},
        vix=_cut(inp.vix, as_of, cc) if inp.vix is not None else None,
        rates={k: [(d, x) for d, x in v if d <= day] for k, v in inp.rates.items()},
        members=[_cut(m, as_of, cc) for m in inp.members],
        sectors={k: _cut(v, as_of, cc) for k, v in inp.sectors.items()},
        leaders=[_cut(m, as_of, cc) for m in inp.leaders],
    )


def market_evaluator(inp: MarketInput) -> Callable[[datetime], RiskScore]:
    return lambda as_of: market_risk(analyse(truncate(inp, as_of)))


@dataclass(frozen=True, slots=True)
class Event:
    peak: date
    onset: date  # first close at or below the drawdown threshold
    trough: date
    depth: float


def label_drawdowns(series: PriceSeries, threshold: float = -0.10) -> list[Event]:
    """Ground-truth drawdown episodes (uses full history; scoring only, never evaluation)."""
    bars = closes_until(series, datetime.max.replace(tzinfo=series.bars[-1].ts.tzinfo))
    events: list[Event] = []
    peak_i = 0
    i = 0
    while i < len(bars):
        if bars[i].close >= bars[peak_i].close:
            peak_i = i
        elif bars[i].close / bars[peak_i].close - 1 <= threshold:
            onset_i = i
            trough_i = i
            j = i
            while j < len(bars) and bars[j].close < bars[peak_i].close:
                if bars[j].close < bars[trough_i].close:
                    trough_i = j
                j += 1
            depth = bars[trough_i].close / bars[peak_i].close - 1
            events.append(Event(bars[peak_i].ts.date(), bars[onset_i].ts.date(),
                                bars[trough_i].ts.date(), round(depth, 4)))  # fmt: skip
            peak_i = j if j < len(bars) else len(bars) - 1
            i = j
            continue
        i += 1
    return events


@dataclass(frozen=True, slots=True)
class SignalMetrics:
    signal: str
    episodes: int
    true_positives: int
    false_positives: int
    precision: float | None
    false_positive_share: float | None
    false_positives_per_year: float
    events: int
    detected: int
    miss_rate: float | None
    lead_days: tuple[int | None, ...]  # per event; None = missed
    median_lead_days: float | None
    alert_day_share: float  # share of dates in alert (exposes always-on signals)


@dataclass(frozen=True, slots=True)
class ReplayResult:
    version: str
    dates: int
    span_days: int
    events: tuple[Event, ...]
    metrics: Mapping[str, SignalMetrics]
    escalation_days: tuple[int | None, ...]  # per event: first R1+ -> first R3+
    insufficient_dates: int  # dates where the level was None (not assumed normal)
    disclaimer: str = DISCLAIMER


def _episodes(flags: Sequence[bool], days: Sequence[date]) -> list[tuple[date, date]]:
    out: list[tuple[date, date]] = []
    start: date | None = None
    for i, f in enumerate(flags):
        if f and start is None:
            start = days[i]
        if not f and start is not None:
            out.append((start, days[i - 1]))
            start = None
    if start is not None:
        out.append((start, days[-1]))
    return out


def _median(xs: Sequence[int]) -> float | None:
    if not xs:
        return None
    s = sorted(xs)
    n = len(s)
    return float(s[n // 2]) if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


def _metrics(name: str, flags: Sequence[bool], days: Sequence[date], events: Sequence[Event],
             horizon: timedelta, span_days: int) -> SignalMetrics:  # fmt: skip
    eps = _episodes(flags, days)

    def matches(start: date, end: date, e: Event) -> bool:
        return start <= e.trough and end >= e.onset - horizon  # overlaps the event window

    tp = sum(1 for st, en in eps if any(matches(st, en, e) for e in events))
    fp = len(eps) - tp
    leads: list[int | None] = []
    for e in events:
        # an alert already active when the window opens is capped at the full horizon
        starts = [max(st, e.onset - horizon) for st, en in eps if matches(st, en, e)]
        leads.append((e.onset - min(starts)).days if starts else None)
    found = [x for x in leads if x is not None]
    years = max(span_days / 365.25, 1e-9)
    return SignalMetrics(
        name, len(eps), tp, fp, round(tp / len(eps), 4) if eps else None,
        round(fp / len(eps), 4) if eps else None, round(fp / years, 3), len(events),
        len(found), round(1 - len(found) / len(events), 4) if events else None, tuple(leads),
        _median(found), round(sum(flags) / len(flags), 4) if flags else 0.0)  # fmt: skip


def replay(evaluate: Callable[[datetime], RiskScore], dates: Sequence[datetime],
           events: Sequence[Event], signals: Mapping[str, Predicate] = SIGNALS,
           horizon: timedelta = timedelta(days=60)) -> ReplayResult:  # fmt: skip
    if list(dates) != sorted(dates):
        raise ValueError("replay dates must be in chronological order")
    scores = [evaluate(t) for t in dates]
    days = [t.date() for t in dates]
    span = (days[-1] - days[0]).days if days else 0
    metrics = {n: _metrics(n, [p(s) for s in scores], days, events, horizon, span)
               for n, p in signals.items()}  # fmt: skip
    esc: list[int | None] = []
    for e in events:
        window = [(d, s.level) for d, s in zip(days, scores, strict=True)
                  if e.onset - horizon <= d <= e.trough and s.level is not None]  # fmt: skip
        r1 = next((d for d, lv in window if lv >= RiskLevel.R1), None)
        r3 = next((d for d, lv in window if lv >= RiskLevel.R3), None)
        esc.append((r3 - r1).days if r1 is not None and r3 is not None else None)
    return ReplayResult(VERSION, len(dates), span, tuple(events), metrics, tuple(esc),
                        sum(1 for s in scores if s.level is None))  # fmt: skip
