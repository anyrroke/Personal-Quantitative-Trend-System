"""Market & Stock Risk Early Warning (Phase 5 addendum, `risk-v1`, thresholds UNVALIDATED).

Separate, never-merged scores (each 0..100, higher = more risk):
* Market  Risk: Anticipation (leading signs) and Confirmation (risk already visible);
* Stock   Risk: Anticipation and Confirmation for one company, computed INDEPENDENTLY of the
  market - the market context is reported next to it, never folded into it;
* Portfolio Risk: DEFERRED until a portfolio module exists (`portfolio_risk` says so).
Missing inputs are reported as MISSING and lower coverage; with too little coverage the
result is INSUFFICIENT_DATA and NO risk level - never "R0 / normal".

Levels R0..R4 and review statuses (research prompts for a human, never orders):
WATCH, CAUTION, REDUCE_RISK_REVIEW, EXIT_THESIS_INVALIDATED.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import IntEnum, StrEnum
from math import isfinite

from pqp.core.enums import Interval
from pqp.factors.indicators import ramp
from pqp.factors.types import DualScore, PriceSeries
from pqp.intelligence.mtf import MTFReport
from pqp.intelligence.regime import RegimeReport, closes_until, is_stale
from pqp.intelligence.types import NO_EXECUTION, Direction

VERSION = "risk-v1"
MIN_COVERAGE = 0.5
DRAWDOWN_WINDOW = 252  # stock drawdown-from-1y-high needs a full year of daily bars
SINGLE_EXTREME = 0.8  # one component at/above this lifts R0 to R1 (single-signal floor)
VIX_WATCH_LEVEL = 30.0  # VIX at/above this alone lifts market R0 to R1 (UNVALIDATED prior)


class RiskLevel(IntEnum):
    R0 = 0  # normal
    R1 = 1  # risk starting to accumulate
    R2 = 2  # risk clearly elevated
    R3 = 3  # high risk, downtrend supported by several dimensions
    R4 = 4  # extreme / systemic


class RiskAction(StrEnum):
    NONE = "NONE"
    WATCH = "WATCH"
    CAUTION = "CAUTION"
    REDUCE_RISK_REVIEW = "REDUCE_RISK_REVIEW"  # ask the user to re-assess exposure
    EXIT_THESIS_INVALIDATED = "EXIT_THESIS_INVALIDATED"  # the original thesis has failed


@dataclass(frozen=True, slots=True)
class RiskComponent:
    name: str
    kind: str  # ANTICIPATION / CONFIRMATION
    risk: float | None  # 0..1, None when the input is missing
    weight: float
    evidence: str


@dataclass(frozen=True, slots=True)
class RiskScore:
    scope: str  # MARKET / STOCK / PORTFOLIO
    subject: str
    as_of: datetime
    anticipation: float | None
    confirmation: float | None
    coverage: float  # weight share of components with data
    level: RiskLevel | None  # None = INSUFFICIENT_DATA (never assumed normal)
    status: str  # OK / INSUFFICIENT_DATA / DEFERRED
    components: tuple[RiskComponent, ...]
    risk_evidence: tuple[str, ...]  # components adding risk
    counter_evidence: tuple[str, ...]  # components arguing against risk (mitigating)
    escalation_conditions: tuple[str, ...]
    resolution_conditions: tuple[str, ...]
    version: str = VERSION
    calibration: str = "UNVALIDATED"
    note: str = NO_EXECUTION
    floor_reasons: tuple[str, ...] = ()  # why R0 was lifted to R1 (single-signal floors)


def _score(components: Sequence[RiskComponent], kind: str) -> tuple[float | None, float]:
    own = [c for c in components if c.kind == kind]
    total = sum(c.weight for c in own)
    have = [c for c in own if c.risk is not None]
    covered = sum(c.weight for c in have)
    if not have:
        return None, 0.0
    return 100 * sum(c.weight * (c.risk or 0.0) for c in have) / covered, covered / total


def _level(ant: float, conf: float, extreme: bool) -> RiskLevel:
    if conf >= 75 and extreme:
        return RiskLevel.R4
    if conf >= 60:
        return RiskLevel.R3
    if conf >= 40 or ant >= 60:
        return RiskLevel.R2
    if ant >= 35 or conf >= 25:
        return RiskLevel.R1
    return RiskLevel.R0


def _build(
    scope: str,
    subject: str,
    as_of: datetime,
    comps: list[RiskComponent],
    extreme: bool,
    escalate: Sequence[str],
    resolve: Sequence[str],
    watch_floors: Sequence[str] = (),
) -> RiskScore:
    ant, cov_a = _score(comps, "ANTICIPATION")
    conf, cov_c = _score(comps, "CONFIRMATION")
    total = sum(c.weight for c in comps)
    coverage = sum(c.weight for c in comps if c.risk is not None) / total if total else 0.0
    insufficient = min(cov_a, cov_c) < MIN_COVERAGE or ant is None or conf is None
    level = None if insufficient else _level(ant or 0.0, conf or 0.0, extreme)
    floors = [f"{c.name} risk {c.risk:.2f} >= {SINGLE_EXTREME}" for c in comps
              if c.risk is not None and c.risk >= SINGLE_EXTREME]  # fmt: skip
    floors += list(watch_floors)
    applied: tuple[str, ...] = ()
    if level is RiskLevel.R0 and floors:
        # one extreme indicator is not averaged away: it raises WATCH (R1), never more alone
        level, applied = RiskLevel.R1, tuple(floors)
    risky = tuple(f"{c.name}: {c.evidence}" for c in comps if c.risk is not None and c.risk >= 0.5)
    # R5-05: a calm component is reported as ABSENT - its text describes the risk it looks for
    calm = tuple(f"{c.name}: not present (checked: {c.evidence})" for c in comps
                 if c.risk is not None and c.risk <= 0.1)  # fmt: skip
    return RiskScore(scope, subject, as_of, ant, conf, coverage, level,
                     "INSUFFICIENT_DATA" if insufficient else "OK", tuple(comps), risky, calm,
                     tuple(escalate), tuple(resolve), floor_reasons=applied)  # fmt: skip


def _c(name: str, kind: str, value: float | None, weight: float, evidence: str) -> RiskComponent:
    # R5-02: a NaN / inf input is MISSING (excluded, coverage drops), never a clamped NaN that
    # makes every level threshold False
    if value is not None and not isfinite(value):
        value = None
    return RiskComponent(name, kind, None if value is None else min(max(value, 0.0), 1.0),
                         weight, evidence if value is not None else "MISSING")  # fmt: skip


# ---- market --------------------------------------------------------------------------------


def market_risk(regime: RegimeReport) -> RiskScore:
    v = regime.value
    b = regime.benchmark

    def opt(f: object, *names: str) -> float | None:
        vals = [v(n) for n in names]
        return None if any(x is None for x in vals) else f(*vals)  # type: ignore[operator]

    near_high = v(f"{b}.drawdown_252")
    comps = [
        # anticipation: leading signs that often build before a decline
        _c("vix_rising", "ANTICIPATION", opt(lambda x: ramp(x, 0.1, 0.5), "VIX.change_20"), 1.5,
           f"VIX 20d change {v('VIX.change_20')}"),
        _c("vix_percentile", "ANTICIPATION",
           opt(lambda x: ramp(x, 0.6, 0.95), "VIX.percentile_252"), 1.0, "VIX 1y percentile"),
        _c("breadth_divergence", "ANTICIPATION",
           opt(lambda br, dd: ramp(0.6 - br, 0.0, 0.3) * (1.0 if dd > -0.05 else 0.5),
               "BREADTH.above_sma50", f"{b}.drawdown_252"), 1.5,
           "few stocks above SMA50 while the index is near its high"),
        _c("leadership_narrowing", "ANTICIPATION",
           opt(lambda x: ramp(0.6 - x, 0.0, 0.4), "LEADERS.above_sma50"), 1.0,
           "share of leaders above SMA50"),
        _c("defensive_rotation", "ANTICIPATION",
           opt(lambda x: ramp(x, 0.0, 0.05), "SECTORS.defensive_minus_cyclical"), 1.0,
           "defensive sectors outperforming cyclicals"),
        _c("credit_widening", "ANTICIPATION",
           opt(lambda x: ramp(x, 0.1, 0.75), "HY_OAS.change_20"), 1.5, "HY spread 20d change"),
        _c("curve_inversion", "ANTICIPATION",
           opt(lambda x: ramp(-x, 0.0, 0.5), "CURVE_10Y_2Y"), 0.5, "10y-2y curve"),
        _c("dollar_surge", "ANTICIPATION",
           opt(lambda x: ramp(x, 0.01, 0.05), "DXY.change_20"), 0.5, "dollar 20d change"),
        _c("rate_spike", "ANTICIPATION", opt(lambda x: ramp(x, 0.15, 0.6), "DGS10.change_20"),
           0.75, "10y yield 20d change (pct pts)"),
        _c("small_caps_lagging", "ANTICIPATION",
           opt(lambda x: ramp(-x, 0.01, 0.05), f"RUT.rs_vs_{b}"), 0.5, "Russell vs S&P 20d"),
        _c("distribution_days", "ANTICIPATION",
           opt(lambda x: ramp(x, 3, 7), f"{b}.distribution_25"), 1.0,
           "down days on rising volume (25d)"),
        # confirmation: risk already visible in prices / volatility
        _c("below_sma200", "CONFIRMATION",
           opt(lambda s, n: 1 - (s + n) / 2, f"{b}.above_sma200", "NDX.above_sma200"), 1.5,
           "S&P / Nasdaq below SMA200"),
        _c("trend_structure", "CONFIRMATION",
           opt(lambda s, n: 1 - (s + n) / 2, f"{b}.structure", "NDX.structure"), 1.5,
           "moving-average structure"),
        _c("drawdown", "CONFIRMATION", opt(lambda x: ramp(-x, 0.05, 0.20), f"{b}.drawdown_252"),
           1.5, f"drawdown from 1y high {near_high}"),
        _c("vix_level", "CONFIRMATION", opt(lambda x: ramp(x, 20, 40), "VIX.level"), 1.0,
           f"VIX {v('VIX.level')}"),
        _c("breadth_weak", "CONFIRMATION",
           opt(lambda x: ramp(0.5 - x, 0.0, 0.3), "BREADTH.above_sma50"), 1.0, "breadth"),
        _c("realized_vol", "CONFIRMATION", opt(lambda x: ramp(x, 0.15, 0.40), f"{b}.rvol_20"),
           0.75, "20d realized volatility"),
        _c("falling", "CONFIRMATION", opt(lambda x: ramp(-x, 0.02, 0.10), f"{b}.ret_20"), 0.75,
           "20d return"),
    ]  # fmt: skip
    vix, dd = v("VIX.level"), v(f"{b}.drawdown_252")
    extreme = (vix is not None and vix >= 40) or (dd is not None and dd <= -0.20)
    vix_floor = ([f"VIX.level {vix:.1f} >= {VIX_WATCH_LEVEL} (UNVALIDATED watch threshold)"]
                 if vix is not None and vix >= VIX_WATCH_LEVEL else [])  # fmt: skip
    return _build("MARKET", "US_EQUITY", regime.as_of, comps, extreme,
                  ["S&P and Nasdaq close below SMA200", "VIX above 30 / spiking > 50% in 20d",
                   "breadth above SMA50 below 30%", "credit spread widening > 0.5 pct pts"],
                  ["index back above SMA50 with breadth > 60%", "VIX back below 20",
                   "credit spread stable or narrowing"], vix_floor)  # fmt: skip


# ---- stock -------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class InvalidationRule:
    kind: str  # CLOSE_BELOW / TREND_DOWN / MOMENTUM_BELOW / BEARISH_FACT
    threshold: float | None = None
    note: str = ""


@dataclass(frozen=True, slots=True)
class Thesis:
    symbol: str
    created_at: datetime
    rationale: str
    invalidation: tuple[InvalidationRule, ...]


@dataclass(frozen=True, slots=True)
class StockEvent:
    """A classified event touching the stock (from news.py clusters)."""

    direction: str  # BULLISH / BEARISH / MIXED / UNCLEAR
    magnitude: float  # 0..1
    evidence_type: str  # CONFIRMED_FACT / MEDIA_REPORT / ANALYST_OPINION / MODEL_INFERENCE
    summary: str


EVIDENCE_WEIGHT: Mapping[str, float] = {"CONFIRMED_FACT": 1.0, "MEDIA_REPORT": 0.6,
                                        "ANALYST_OPINION": 0.5, "MODEL_INFERENCE": 0.3}  # fmt: skip


def check_thesis(
    thesis: Thesis | None,
    last_close: float | None,
    mtf: MTFReport,
    momentum: float | None,
    events: Sequence[StockEvent],
) -> tuple[bool, tuple[str, ...]]:
    if thesis is None:
        return False, ()
    hit: list[str] = []
    d1 = mtf.periods.get(Interval.D1)
    for rule in thesis.invalidation:
        if rule.kind == "CLOSE_BELOW" and last_close is not None and rule.threshold is not None \
                and last_close < rule.threshold:  # fmt: skip
            hit.append(f"close {last_close:.2f} < {rule.threshold:.2f}")
        elif rule.kind == "TREND_DOWN" and d1 is not None and d1.trend is Direction.DOWN:
            hit.append("daily trend turned DOWN")
        elif rule.kind == "MOMENTUM_BELOW" and momentum is not None and rule.threshold is not None \
                and momentum < rule.threshold:  # fmt: skip
            hit.append(f"momentum {momentum:.1f} < {rule.threshold:.1f}")
        elif rule.kind == "BEARISH_FACT" and any(
                e.direction == "BEARISH" and e.evidence_type == "CONFIRMED_FACT"
                and e.magnitude >= (rule.threshold or 0.5) for e in events):  # fmt: skip
            hit.append("confirmed bearish fact")
    return bool(hit), tuple(hit)


def stock_risk(
    symbol: str,
    as_of: datetime,
    mtf: MTFReport,
    daily: PriceSeries | None,
    index_daily: PriceSeries | None = None,
    dual: DualScore | None = None,
    events: Sequence[StockEvent] | None = None,
    thesis: Thesis | None = None,
    cal_code: str = "NYSE",
) -> tuple[RiskScore, RiskAction, tuple[str, ...]]:
    """Stock risk from the stock's own data only (market risk is reported separately).

    `events=None` means the news feed is not available: the two event components are MISSING
    (excluded, coverage drops - R5-04). An empty sequence means the feed was read and had no
    bearish item (risk 0)."""
    d1, w1 = mtf.periods.get(Interval.D1), mtf.periods.get(Interval.W1)
    d1ok = d1 is not None and d1.status == "OK"
    bars = closes_until(daily, as_of, cal_code) if daily is not None else []
    if daily is not None and is_stale(daily, bars, as_of, cal_code):  # R5-03: no stale drawdown
        bars = []
    closes = [b.close for b in bars]
    # 1-year (252-bar) drawdown only with a full year of history (never from fewer bars)
    dd = closes[-1] / max(closes[-252:]) - 1 if len(closes) >= DRAWDOWN_WINDOW else None
    rs = None
    if index_daily is not None and len(closes) >= 21:
        ib = closes_until(index_daily, as_of, cal_code)
        ic = [] if is_stale(index_daily, ib, as_of, cal_code) else [b.close for b in ib]
        if len(ic) >= 21:
            rs = (closes[-1] / closes[-21] - 1) - (ic[-1] / ic[-21] - 1)
    bear = [e for e in (events or ()) if e.direction == "BEARISH"]
    unconfirmed: float | None = None
    confirmed: float | None = None
    if events is not None:
        unconfirmed = max((e.magnitude * EVIDENCE_WEIGHT.get(e.evidence_type, 0.3) for e in bear
                           if e.evidence_type != "CONFIRMED_FACT"), default=0.0)  # fmt: skip
        confirmed = max((e.magnitude for e in bear if e.evidence_type == "CONFIRMED_FACT"),
                        default=0.0)  # fmt: skip
    state = dual.entry_safety.state.value if dual and dual.entry_safety.state else None

    def flag(cond: bool, value: float) -> float | None:
        return (value if cond else 0.0) if d1ok else None

    comps = [
        _c("momentum_decaying", "ANTICIPATION",
           flag(bool(d1ok and d1.momentum_change == "DECAYING" and (d1.roc_now or 0) > 0), 0.6),  # type: ignore[union-attr]
           1.0, "daily momentum decaying"),
        _c("bearish_divergence", "ANTICIPATION",
           flag(bool(d1ok and "RSI_BEARISH_DIVERGENCE" in d1.reversal), 0.8), 1.0,  # type: ignore[union-attr]
           "new high without RSI confirmation"),
        _c("false_breakout", "ANTICIPATION",
           flag(bool(d1ok and d1.breakout == "FALSE_BREAKOUT"), 0.8), 1.0,  # type: ignore[union-attr]
           "breakout failed back into range"),
        _c("high_volume_down", "ANTICIPATION",
           flag(bool(d1ok and d1.volume_state == "HIGH_VOLUME_DOWN"), 0.7), 1.0,  # type: ignore[union-attr]
           "down day on heavy volume"),
        _c("relative_strength_falling", "ANTICIPATION",
           None if rs is None else ramp(-rs, 0.02, 0.08), 1.0, f"20d return vs index {rs}"),
        _c("overextended_chase", "ANTICIPATION",
           None if state is None else (0.6 if state == "CHASE" else 0.0), 0.75,  # R5-04
           f"entry safety state {state}"),
        _c("unconfirmed_bearish_events", "ANTICIPATION", unconfirmed, 0.75,
           f"{len(bear)} bearish items (reports / opinions weighted down)"),
        _c("short_long_divergence", "ANTICIPATION",
           flag(bool(mtf.divergences), 0.5), 0.5, "short and long periods point opposite"),
        _c("daily_downtrend", "CONFIRMATION", flag(bool(d1ok and d1.trend is Direction.DOWN), 1.0),  # type: ignore[union-attr]
           1.5, "daily EMA structure down"),
        _c("weekly_downtrend", "CONFIRMATION",
           None if w1 is None or w1.status != "OK"
           else (1.0 if w1.trend is Direction.DOWN else 0.0),
           1.0, "weekly EMA structure down"),
        _c("breakdown", "CONFIRMATION", flag(bool(d1ok and d1.breakout == "BREAKDOWN"), 1.0), 1.0,  # type: ignore[union-attr]
           "broke below its range"),
        _c("drawdown", "CONFIRMATION", None if dd is None else ramp(-dd, 0.10, 0.35), 1.5,
           f"drawdown from 1y high {dd}"),
        _c("confirmed_bearish_fact", "CONFIRMATION", confirmed, 1.0, "confirmed negative fact"),
    ]  # fmt: skip
    momentum = dual.momentum.score if dual else None
    invalid, reasons = check_thesis(thesis, closes[-1] if closes else None, mtf, momentum,
                                    events or ())  # fmt: skip
    extreme = (dd is not None and dd <= -0.35) or invalid
    # RR-08: with no news feed the event risk is unknown, so an all-clear R0 is lifted to R1
    no_feed = ["news feed unavailable: event risk unknown"] if events is None else []
    score = _build("STOCK", symbol, as_of, comps, extreme,
                   ["daily close below the breakdown level", "weekly trend turns down",
                    "confirmed negative fundamental news"],
                   ["reclaims daily EMA and range high on volume", "relative strength recovers",
                    "negative news refuted or absorbed"], no_feed)  # fmt: skip
    action = default_action(score.level, RiskAction.EXIT_THESIS_INVALIDATED if invalid else None)
    return score, action, reasons


# ---- level -> review status ----------------------------------------------------------------------

LEVEL_ACTION: Mapping[RiskLevel, RiskAction] = {
    RiskLevel.R0: RiskAction.NONE, RiskLevel.R1: RiskAction.WATCH,
    RiskLevel.R2: RiskAction.CAUTION, RiskLevel.R3: RiskAction.REDUCE_RISK_REVIEW,
    RiskLevel.R4: RiskAction.REDUCE_RISK_REVIEW,
}  # fmt: skip
INSUFFICIENT_ACTION = RiskAction.WATCH  # data insufficient: watch, never "all clear"
ACTION_SEVERITY: Mapping[RiskAction, int] = {
    RiskAction.NONE: 0, RiskAction.WATCH: 1, RiskAction.CAUTION: 2,
    RiskAction.REDUCE_RISK_REVIEW: 3, RiskAction.EXIT_THESIS_INVALIDATED: 4,
}  # fmt: skip


def default_action(level: RiskLevel | None, explicit: RiskAction | None = None) -> RiskAction:
    """Review status for a level. An explicit status can raise it (EXIT_THESIS_INVALIDATED
    always wins) but never lower it below the level's default (R3/R4 never show NONE)."""
    base = INSUFFICIENT_ACTION if level is None else LEVEL_ACTION[level]
    if explicit is None:
        return base
    return max(base, explicit, key=lambda a: ACTION_SEVERITY[a])


def portfolio_risk(as_of: datetime) -> RiskScore:
    """Portfolio risk needs holdings, costs and correlations - DEFERRED until the portfolio
    module exists (and the user provides holdings). Never accesses a broker account."""
    return RiskScore("PORTFOLIO", "PORTFOLIO", as_of, None, None, 0.0, None, "DEFERRED", (), (),
                     (), (), ("portfolio module not available (Phase 8)",))  # fmt: skip


# ---- escalation tracking and alerts -------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RiskAlert:
    alert_id: str
    scope: str
    subject: str
    first_detected_at: datetime
    risk_time: datetime  # as-of of the data that first showed the risk
    updated_at: datetime
    revision: int
    level: RiskLevel | None
    previous_level: RiskLevel | None
    change: str  # NEW / ESCALATED / DEESCALATED / UPDATED / RESOLVED
    action: RiskAction
    anticipation: float | None
    confirmation: float | None
    market_level: RiskLevel | None
    stock_level: RiskLevel | None
    evidence: tuple[str, ...]
    counter_evidence: tuple[str, ...]
    news_sources: tuple[str, ...]
    impact_paths: tuple[str, ...]
    price_reaction: str | None
    escalation_conditions: tuple[str, ...]
    resolution_conditions: tuple[str, ...]
    review_items: tuple[str, ...]
    confidence: float
    history: tuple[tuple[str, str, str], ...] = ()  # (time, change, level)
    note: str = NO_EXECUTION


def _level_name(level: RiskLevel | None) -> str:
    return level.name if level is not None else "INSUFFICIENT"


@dataclass
class RiskAlertBook:
    """One open alert per (scope, subject): new evidence UPDATES it (revision++), it does not
    create another alert. RESOLVED after `resolve_after` consecutive R0 updates.

    Review status: without an explicit `action` it follows the level (`default_action`; data
    insufficient -> WATCH). An explicit status can only raise it. EXIT_THESIS_INVALIDATED is
    sticky: later updates without an explicit status keep it, and the alert is not resolved
    while it holds; only an explicit status clears it."""

    resolve_after: int = 2
    alerts: dict[tuple[str, str], RiskAlert] = field(default_factory=dict)
    _calm: dict[tuple[str, str], int] = field(default_factory=dict)

    def update(self, score: RiskScore, now: datetime, *, action: RiskAction | None = None,
               market_level: RiskLevel | None = None, news_sources: Sequence[str] = (),
               impact_paths: Sequence[str] = (), price_reaction: str | None = None,
               review_items: Sequence[str] = ()) -> RiskAlert | None:  # fmt: skip
        key = (score.scope, score.subject)
        current = self.alerts.get(key)
        level = score.level
        exit_ = RiskAction.EXIT_THESIS_INVALIDATED
        if current is None:
            if (level is None or level is RiskLevel.R0) and action is not exit_:
                return None  # nothing to alert (insufficient data is shown in the score itself)
            alert = RiskAlert(
                hashlib.sha256(f"{key}|{now.isoformat()}".encode()).hexdigest()[:16], score.scope,
                score.subject, now, score.as_of, now, 1, level, None, "NEW",
                default_action(level, action),
                score.anticipation, score.confirmation, market_level,
                level if score.scope == "STOCK" else None, score.risk_evidence,
                score.counter_evidence, tuple(news_sources), tuple(impact_paths), price_reaction,
                score.escalation_conditions, score.resolution_conditions, tuple(review_items),
                score.coverage, ((now.isoformat(), "NEW", _level_name(level)),))  # fmt: skip
            self.alerts[key] = alert
            self._calm[key] = 0
            return alert
        if current.change == "RESOLVED":
            del self.alerts[key]
            return self.update(
                score, now, action=action, market_level=market_level,
                news_sources=news_sources, impact_paths=impact_paths,
                price_reaction=price_reaction, review_items=review_items,
            )  # fmt: skip
        sticky_exit = action is None and current.action is exit_
        new_action = exit_ if sticky_exit else default_action(level, action)
        calm = self._calm.get(key, 0) + 1 if level is RiskLevel.R0 else 0
        self._calm[key] = calm
        if calm >= self.resolve_after and new_action is not exit_:
            change = "RESOLVED"
        elif level is None or current.level is None or level == current.level:
            change = "UPDATED"
        else:
            change = "ESCALATED" if level > current.level else "DEESCALATED"
        level_name = _level_name(level)
        alert = replace(
            current, updated_at=now, revision=current.revision + 1, level=level,
            previous_level=current.level, change=change, action=new_action,
            anticipation=score.anticipation, confirmation=score.confirmation,
            market_level=market_level, stock_level=level if score.scope == "STOCK" else None,
            evidence=score.risk_evidence, counter_evidence=score.counter_evidence,
            news_sources=tuple(sorted(set(current.news_sources) | set(news_sources))),
            impact_paths=tuple(sorted(set(current.impact_paths) | set(impact_paths))),
            price_reaction=price_reaction or current.price_reaction,
            review_items=tuple(review_items) or current.review_items, confidence=score.coverage,
            history=(*current.history, (now.isoformat(), change, level_name)),
        )  # fmt: skip
        self.alerts[key] = alert
        return alert
