"""Opportunity detection and signal tracking (Phase 5-F, `opportunity-v1`, UNVALIDATED).

Rules combine evidence; they do NOT merge everything into one score. Each detected item is a
research prompt for the user (Automated Opportunity Detection, Human Trading Decision, No
Automated Execution), carrying both scores side by side, the regime, bullish and risk
evidence, structured invalidation conditions, an optional entry WATCH zone (an area to
look at, not an order), data time stamps / sources, completeness and confidence.

Types: TREND_BREAKOUT, TREND_PULLBACK, MOMENTUM_ACCELERATION, OVERSOLD_REBOUND_WATCH,
VOLATILITY_SQUEEZE_WATCH, EXIT_RISK_WARNING.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from pqp.core.enums import Interval
from pqp.factors.indicators import mean
from pqp.factors.types import DualScore, PriceSeries, SafetyState
from pqp.intelligence.confidence import SignalConfidence, assess
from pqp.intelligence.mtf import MTFReport, PeriodPattern
from pqp.intelligence.regime import RegimeReport, closes_until, is_stale
from pqp.intelligence.risk import RiskAction, RiskLevel, RiskScore
from pqp.intelligence.types import NO_EXECUTION, DataContext, Direction, SignalStatus

VERSION = "opportunity-v1"
LOW_LIQUIDITY_USD = 5_000_000.0  # 20-day average dollar volume
HORIZON: Mapping[str, timedelta] = {
    "TREND_BREAKOUT": timedelta(days=10), "TREND_PULLBACK": timedelta(days=10),
    "MOMENTUM_ACCELERATION": timedelta(days=5), "OVERSOLD_REBOUND_WATCH": timedelta(days=10),
    "VOLATILITY_SQUEEZE_WATCH": timedelta(days=20), "EXIT_RISK_WARNING": timedelta(days=5),
}  # fmt: skip


class OpportunityType(StrEnum):
    TREND_BREAKOUT = "TREND_BREAKOUT"
    TREND_PULLBACK = "TREND_PULLBACK"
    MOMENTUM_ACCELERATION = "MOMENTUM_ACCELERATION"
    OVERSOLD_REBOUND_WATCH = "OVERSOLD_REBOUND_WATCH"
    VOLATILITY_SQUEEZE_WATCH = "VOLATILITY_SQUEEZE_WATCH"
    EXIT_RISK_WARNING = "EXIT_RISK_WARNING"


@dataclass(frozen=True, slots=True)
class Condition:
    kind: str  # CLOSE_BELOW / CLOSE_ABOVE / MOMENTUM_BELOW / TREND_DOWN / SQUEEZE_RESOLVED
    level: float | None
    description: str


@dataclass(frozen=True, slots=True)
class Opportunity:
    symbol: str
    type: OpportunityType
    generated_at: datetime
    data_sources: tuple[str, ...]
    data_timestamps: Mapping[str, str | None]  # period -> last bar time used
    momentum_score: float | None
    entry_safety_score: float | None
    regime: str
    market_risk: str | None
    bull_evidence: tuple[str, ...]
    risk_evidence: tuple[str, ...]
    invalidation: tuple[Condition, ...]
    watch_zone: tuple[float, float] | None
    data_completeness: float
    confidence: SignalConfidence
    status: SignalStatus
    expires_at: datetime
    version: str = VERSION
    note: str = NO_EXECUTION


def _liquidity(daily: PriceSeries | None, as_of: datetime,
               cal_code: str = "NYSE") -> float | None:  # fmt: skip
    if daily is None:
        return None
    done = closes_until(daily, as_of, cal_code)
    if is_stale(daily, done, as_of, cal_code):  # RR-09: same rule as R5-01 / R5-03
        return None
    bars = done[-20:]
    vals = [b.close * b.volume for b in bars if b.volume is not None]
    return mean(vals) if len(vals) >= 10 else None


def _risk_context(dual: DualScore, daily: PriceSeries | None, as_of: datetime,
                  regime: RegimeReport | None, market: RiskScore | None,
                  valuation: Mapping[str, object] | None,
                  options_available: bool, cal_code: str = "NYSE") -> list[str]:  # fmt: skip
    risks: list[str] = []
    s = dual.entry_safety
    if s.state is not None and s.state in (SafetyState.CHASE, SafetyState.BEAR_RALLY,
                                           SafetyState.VALUE_TRAP):  # fmt: skip
        risks.append(f"entry safety state {s.state.value}")
    if s.score is not None and s.score < 40:
        risks.append(f"entry safety low ({s.score})")
    adv = _liquidity(daily, as_of, cal_code)
    if adv is None:
        risks.append("liquidity unknown (volume missing)")
    elif adv < LOW_LIQUIDITY_USD:
        risks.append(f"low liquidity: 20d avg dollar volume {adv:,.0f}")
    pe = valuation.get("pe") if valuation else None
    hist_raw = valuation.get("pe_history") if valuation else None
    if isinstance(pe, (int, float)) and isinstance(hist_raw, (list, tuple)) and hist_raw:
        hist = [float(x) for x in hist_raw]
        pct = sum(1 for x in hist if x <= float(pe)) / len(hist)
        if pct >= 0.9:
            risks.append(f"valuation rich: P/E at {pct:.0%} of its history")
    else:
        risks.append("valuation data MISSING (fundamentals not connected)")
    if not options_available:
        risks.append("options momentum unavailable (no authorized options data)")
    if regime is not None and regime.primary in ("RISK_OFF", "HIGH_VOLATILITY", "TRENDING_DOWN"):
        risks.append(f"market regime {regime.primary}")
    if market is not None and market.level is not None and market.level >= RiskLevel.R2:
        risks.append(f"market risk {market.level.name}")
    if market is not None and market.level is None:
        risks.append("market risk INSUFFICIENT_DATA (not assumed normal)")
    return risks


def _p(mtf: MTFReport, i: Interval) -> PeriodPattern | None:
    p = mtf.periods.get(i)
    return p if p is not None and p.status == "OK" else None


def detect(symbol: str, as_of: datetime, dual: DualScore, mtf: MTFReport, ctx: DataContext, *,
           daily: PriceSeries | None = None, regime: RegimeReport | None = None,
           market: RiskScore | None = None,
           stock: tuple[RiskScore, RiskAction] | None = None,
           valuation: Mapping[str, object] | None = None,
           options_available: bool = False,
           cal_code: str = "NYSE") -> list[Opportunity]:  # fmt: skip
    d1, w1, h1 = _p(mtf, Interval.D1), _p(mtf, Interval.W1), _p(mtf, Interval.H1)
    m = dual.momentum.score
    regime_label = regime.primary if regime is not None else "UNKNOWN"
    risks = _risk_context(dual, daily, as_of, regime, market, valuation, options_available,
                          cal_code)  # fmt: skip
    found: list[tuple[OpportunityType, list[str], list[Condition], tuple[float, float] | None]] = []
    if d1 is not None and d1.atr is not None and d1.last_close is not None:
        atr, close = d1.atr, d1.last_close
        if d1.breakout == "BREAKOUT" and d1.trend is Direction.UP and m is not None and m >= 55:
            lvl = d1.breakout_level or close
            ev = [f"daily breakout above {lvl:.2f}", f"momentum {m}"]
            if d1.volume_state == "VOLUME_CONFIRMED_UP":
                ev.append(f"volume confirmed (rv {d1.relative_volume:.2f})")
            found.append((OpportunityType.TREND_BREAKOUT, ev, [
                Condition("CLOSE_BELOW", lvl - 0.5 * atr, "close back below the breakout level"),
                Condition("MOMENTUM_BELOW", 45.0, "momentum score falls below 45")],
                (lvl, lvl + 0.5 * atr)))  # fmt: skip
        ema = d1.ema_fast
        near = ema is not None and abs(close - ema) <= atr
        if d1.trend is Direction.UP and (w1 is None or w1.trend is not Direction.DOWN) and (
                dual.entry_safety.state is SafetyState.PULLBACK
                or (near and d1.rsi is not None and 40 <= d1.rsi <= 55)):  # fmt: skip
            assert ema is not None or dual.entry_safety.state is SafetyState.PULLBACK
            base = ema if ema is not None else close
            found.append((OpportunityType.TREND_PULLBACK,
                          [f"uptrend pulling back to EMA20 {base:.2f}", f"RSI {d1.rsi}"],
                          [Condition("CLOSE_BELOW", base - 1.5 * atr, "pullback breaks the trend"),
                           Condition("TREND_DOWN", None, "daily trend turns DOWN")],
                          (base - 0.5 * atr, base + 0.5 * atr)))  # fmt: skip
        vol_up = any(p is not None and p.volume_state == "VOLUME_CONFIRMED_UP" for p in (d1, h1))
        if d1.momentum_change == "STRENGTHENING" and (d1.roc_now or 0) > 0 and vol_up and (
                mtf.resonance is Direction.UP or (mtf.alignment or 0) >= 0.75):  # fmt: skip
            found.append((OpportunityType.MOMENTUM_ACCELERATION,
                          ["daily momentum strengthening", "volume-confirmed advance",
                           f"multi-period alignment {mtf.alignment}"],
                          [Condition("MOMENTUM_BELOW", 50.0, "momentum score below 50"),
                           Condition("CLOSE_BELOW", (ema or close) - 0.5 * atr,
                                     "close below EMA20")], None))  # fmt: skip
        oversold = d1.rsi is not None and d1.rsi < 30
        slowing = d1.momentum_change == "DECAYING" and (d1.roc_now or 0) < 0
        if oversold and ("RSI_BULLISH_DIVERGENCE" in d1.reversal or slowing):
            found.append((OpportunityType.OVERSOLD_REBOUND_WATCH,
                          [f"RSI {d1.rsi:.1f} oversold", "selling pressure slowing"],
                          [Condition("CLOSE_BELOW", close - atr, "new low below the current area")],
                          None))  # fmt: skip
            risks.append("counter-trend: the dominant trend is still down")
        if d1.squeeze:
            found.append((OpportunityType.VOLATILITY_SQUEEZE_WATCH,
                          [f"bandwidth at {d1.bandwidth_pct:.0%} of its range"],
                          [Condition("SQUEEZE_RESOLVED", None, "squeeze ends without breakout")],
                          (close - atr, close + atr)))  # fmt: skip
    if stock is not None and stock[1] in (RiskAction.REDUCE_RISK_REVIEW,
                                          RiskAction.EXIT_THESIS_INVALIDATED):  # fmt: skip
        found.append((OpportunityType.EXIT_RISK_WARNING, list(stock[0].risk_evidence) or
                      [f"stock risk {stock[1].value}"], [], None))  # fmt: skip
    elif d1 is not None and regime_label in ("RISK_OFF", "TRENDING_DOWN") and (
            d1.breakout == "FALSE_BREAKOUT" or "RSI_BEARISH_DIVERGENCE" in d1.reversal
            or d1.volume_state == "HIGH_VOLUME_DOWN"):  # fmt: skip
        found.append((OpportunityType.EXIT_RISK_WARNING,
                      [f"weakness signal in a {regime_label} market"], [], None))  # fmt: skip
    return [_build(symbol, as_of, t, ev, conds, zone, dual, mtf, ctx, regime_label, market,
                   risks, daily, cal_code) for t, ev, conds, zone in found]  # fmt: skip


def _build(symbol: str, as_of: datetime, t: OpportunityType, ev: Sequence[str],
           conds: Sequence[Condition], zone: tuple[float, float] | None, dual: DualScore,
           mtf: MTFReport, ctx: DataContext, regime_label: str, market: RiskScore | None,
           risks: Sequence[str], daily: PriceSeries | None,
           cal_code: str = "NYSE") -> Opportunity:  # fmt: skip
    inputs = {
        "momentum": dual.momentum.score is not None,
        "entry_safety": dual.entry_safety.score is not None,
        "daily_pattern": _p(mtf, Interval.D1) is not None,
        "weekly_pattern": _p(mtf, Interval.W1) is not None,
        "regime": regime_label != "UNKNOWN",
        "volume": _liquidity(daily, as_of, cal_code) is not None,
    }
    bullish = t is not OpportunityType.EXIT_RISK_WARNING
    regime_fit = {"RISK_ON": 1.0, "TRENDING_UP": 0.9, "RANGE_BOUND": 0.6, "TRANSITION": 0.5,
                  "UNKNOWN": 0.5, "HIGH_VOLATILITY": 0.4, "TRENDING_DOWN": 0.3,
                  "RISK_OFF": 0.2}.get(regime_label, 0.5)  # fmt: skip
    if not bullish:
        regime_fit = 1.0 - regime_fit
    consistency = mean([mtf.alignment if mtf.alignment is not None else 0.5,
                        dual.momentum.agreement, regime_fit])  # fmt: skip
    model = min(dual.momentum.confidence, dual.entry_safety.confidence)
    conf = assess(
        as_of,
        ctx,
        required=len(inputs),
        available=sum(inputs.values()),
        horizon=HORIZON[t.value] / 5,
        consistency=consistency,
        model_confidence=model,
    )
    stamps = {p.interval.value: (p.last_bar_ts.isoformat() if p.last_bar_ts else None)
              for p in mtf.periods.values()}  # fmt: skip
    return Opportunity(symbol, t, as_of, (ctx.source,), stamps, dual.momentum.score,
                       dual.entry_safety.score, regime_label,
                       None if market is None else (market.level.name if market.level is not None
                                                    else "INSUFFICIENT_DATA"),
                       tuple(ev), tuple(risks), tuple(conds), zone, conf.completeness, conf,
                       conf.status, as_of + HORIZON[t.value])  # fmt: skip


@dataclass(frozen=True, slots=True)
class TrackResult:
    status: str  # ACTIVE / INVALIDATED / EXPIRED
    reasons: tuple[str, ...]
    checked_at: datetime


def track(opp: Opportunity, now: datetime, last_close: float | None, momentum: float | None,
          mtf_now: MTFReport | None) -> TrackResult:  # fmt: skip
    """Has the signal's premise failed? Missing data never counts as 'still valid' silently:
    it is reported, and the status stays ACTIVE only with that caveat."""
    hit: list[str] = []
    caveats: list[str] = []
    d1 = _p(mtf_now, Interval.D1) if mtf_now is not None else None
    for c in opp.invalidation:
        if c.kind in ("CLOSE_BELOW", "CLOSE_ABOVE"):
            if last_close is None or c.level is None:
                caveats.append(f"cannot check '{c.description}': no price")
            elif (c.kind == "CLOSE_BELOW" and last_close < c.level) or (
                    c.kind == "CLOSE_ABOVE" and last_close > c.level):  # fmt: skip
                hit.append(c.description)
        elif c.kind == "MOMENTUM_BELOW":
            if momentum is None:
                caveats.append(f"cannot check '{c.description}': no momentum score")
            elif c.level is not None and momentum < c.level:
                hit.append(c.description)
        elif (c.kind == "TREND_DOWN" and d1 is not None and d1.trend is Direction.DOWN) or (
            c.kind == "SQUEEZE_RESOLVED"
            and d1 is not None
            and d1.squeeze is False
            and d1.breakout == "NONE"
        ):
            hit.append(c.description)
    if hit:
        return TrackResult("INVALIDATED", tuple(hit), now)
    if now >= opp.expires_at:
        return TrackResult("EXPIRED", ("signal horizon elapsed",), now)
    return TrackResult("ACTIVE", tuple(caveats), now)
