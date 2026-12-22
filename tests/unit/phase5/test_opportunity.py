"""Phase 5-F opportunity detection and signal tracking (SYNTHETIC TEST DATA only).

Detected opportunities are research prompts: no order, no execution.
"""

from dataclasses import fields, replace
from datetime import timedelta
from functools import cache

import pytest

from pqp.core.enums import AssetType, Interval
from pqp.factors.dual import evaluate
from pqp.factors.types import DualScore, SafetyState
from pqp.intelligence.mtf import MTFReport, PeriodPattern
from pqp.intelligence.mtf import analyse as mtf_analyse
from pqp.intelligence.opportunity import (
    Opportunity,
    OpportunityType,
    detect,
    track,
)
from pqp.intelligence.regime import analyse
from pqp.intelligence.risk import RiskAction, market_risk, portfolio_risk
from pqp.intelligence.types import NO_EXECUTION, DataContext, Direction, SignalStatus
from tests.unit.factors.synthetic import AS_OF, instrument_series, make_input
from tests.unit.phase5.market_synthetic import build

CTX = DataContext("fake-provider", AS_OF - timedelta(hours=1), "HISTORICAL", "VENDOR", True)


@cache
def base_dual() -> DualScore:
    s = instrument_series()
    m = instrument_series(seed=2, asset_type=AssetType.INDEX, symbol="ZZIDX")
    return evaluate(make_input(s, AS_OF, market=m))


def dual(momentum: float | None = 70.0, safety: float | None = 65.0,
         state: SafetyState | None = SafetyState.BASE) -> DualScore:  # fmt: skip
    d = base_dual()
    return replace(d, momentum=replace(d.momentum, score=momentum),
                   entry_safety=replace(d.entry_safety, score=safety, state=state))  # fmt: skip


def pat(interval: Interval = Interval.D1, **kw: object) -> PeriodPattern:
    base: dict[str, object] = {
        "trend": Direction.UP, "trend_strength": 0.6, "momentum_change": "STEADY",
        "roc_now": 0.02, "roc_prev": 0.02, "volume_state": "NEUTRAL", "relative_volume": 1.0,
        "breakout": "NONE", "breakout_level": None, "reversal": (), "rsi": 60.0, "atr": 2.0,
        "squeeze": False, "bandwidth_pct": 0.5, "last_close": 100.0, "ema_fast": 98.0,
    }  # fmt: skip
    base.update(kw)
    return PeriodPattern(interval, "OK", 300, AS_OF - timedelta(hours=2), **base)  # type: ignore[arg-type]


def mtf(d1: PeriodPattern, w1: PeriodPattern | None = None, alignment: float = 1.0,
        resonance: Direction = Direction.UP) -> MTFReport:  # fmt: skip
    periods = {Interval.D1: d1}
    if w1 is not None:
        periods[Interval.W1] = w1
    return MTFReport("mtf-v1", "UNVALIDATED", AS_OF, periods, resonance, alignment, ())


def types(opps: list[Opportunity]) -> set[OpportunityType]:
    return {o.type for o in opps}


def test_trend_breakout() -> None:
    d1 = pat(
        breakout="BREAKOUT",
        breakout_level=99.0,
        volume_state="VOLUME_CONFIRMED_UP",
        relative_volume=2.1,
    )
    opps = detect("ZZSYN", AS_OF, dual(), mtf(d1), CTX)
    o = next(o for o in opps if o.type is OpportunityType.TREND_BREAKOUT)
    assert any("volume confirmed" in e for e in o.bull_evidence)
    assert o.watch_zone == (99.0, 100.0)
    assert {c.kind for c in o.invalidation} == {"CLOSE_BELOW", "MOMENTUM_BELOW"}


def test_breakout_needs_momentum() -> None:
    d1 = pat(breakout="BREAKOUT", breakout_level=99.0)
    assert OpportunityType.TREND_BREAKOUT not in types(
        detect("ZZSYN", AS_OF, dual(momentum=40.0), mtf(d1), CTX)
    )


def test_trend_pullback_from_state_or_ema() -> None:
    by_state = detect("ZZSYN", AS_OF, dual(state=SafetyState.PULLBACK), mtf(pat(rsi=65.0)), CTX)
    assert OpportunityType.TREND_PULLBACK in types(by_state)
    by_ema = detect("ZZSYN", AS_OF, dual(), mtf(pat(rsi=48.0, last_close=99.0)), CTX)
    assert OpportunityType.TREND_PULLBACK in types(by_ema)
    weekly_down = mtf(pat(rsi=48.0), pat(Interval.W1, trend=Direction.DOWN))
    assert OpportunityType.TREND_PULLBACK not in types(
        detect("ZZSYN", AS_OF, dual(), weekly_down, CTX)
    )


def test_momentum_acceleration() -> None:
    d1 = pat(momentum_change="STRENGTHENING", volume_state="VOLUME_CONFIRMED_UP")
    assert OpportunityType.MOMENTUM_ACCELERATION in types(
        detect("ZZSYN", AS_OF, dual(), mtf(d1), CTX)
    )
    low_align = mtf(d1, alignment=0.5, resonance=Direction.UNKNOWN)
    assert OpportunityType.MOMENTUM_ACCELERATION not in types(
        detect("ZZSYN", AS_OF, dual(), low_align, CTX)
    )


def test_oversold_rebound_watch_flags_counter_trend() -> None:
    d1 = pat(trend=Direction.DOWN, rsi=24.0, reversal=("RSI_BULLISH_DIVERGENCE",))
    o = next(o for o in detect("ZZSYN", AS_OF, dual(momentum=30.0), mtf(d1), CTX)
             if o.type is OpportunityType.OVERSOLD_REBOUND_WATCH)  # fmt: skip
    assert any("counter-trend" in r for r in o.risk_evidence)


def test_volatility_squeeze_watch() -> None:
    d1 = pat(squeeze=True, bandwidth_pct=0.1)
    assert OpportunityType.VOLATILITY_SQUEEZE_WATCH in types(
        detect("ZZSYN", AS_OF, dual(), mtf(d1), CTX)
    )


def test_exit_risk_warning_from_stock_risk_or_weak_market() -> None:
    stock = (
        replace(portfolio_risk(AS_OF), risk_evidence=("daily_downtrend",)),
        RiskAction.REDUCE_RISK_REVIEW,
    )
    opps = detect("ZZSYN", AS_OF, dual(), mtf(pat()), CTX, stock=stock)
    assert OpportunityType.EXIT_RISK_WARNING in types(opps)
    bear = analyse(build("BEAR").inp)
    weak = detect("ZZSYN", AS_OF, dual(), mtf(pat(breakout="FALSE_BREAKOUT")), CTX, regime=bear)
    assert OpportunityType.EXIT_RISK_WARNING in types(weak)


def test_every_opportunity_carries_required_fields() -> None:
    d1 = pat(breakout="BREAKOUT", breakout_level=99.0, squeeze=True, bandwidth_pct=0.1)
    regime = analyse(build("BULL").inp)
    opps = detect("ZZSYN", AS_OF, dual(), mtf(d1), CTX, regime=regime,
                  market=market_risk(regime))  # fmt: skip
    assert len(opps) >= 2
    for o in opps:
        assert o.symbol == "ZZSYN" and o.generated_at == AS_OF
        assert o.data_sources == ("fake-provider",) and o.data_timestamps["1d"] is not None
        assert o.momentum_score == 70.0 and o.entry_safety_score == 65.0
        assert o.regime == "RISK_ON" and o.market_risk == "R0"
        assert o.bull_evidence and o.risk_evidence and o.expires_at > AS_OF
        assert 0 < o.data_completeness <= 1
        assert o.confidence.model <= 0.5 and o.status is SignalStatus.UNVERIFIED_SIGNAL
        assert o.note == NO_EXECUTION
    names = {f.name for f in fields(Opportunity)}
    assert not names & {"order", "quantity", "side", "position_size", "stop_loss"}


def test_missing_data_reported_as_risk_evidence() -> None:
    o = detect("ZZSYN", AS_OF, dual(), mtf(pat(squeeze=True)), CTX)[0]
    joined = " | ".join(o.risk_evidence)
    assert "valuation data MISSING" in joined
    assert "options momentum unavailable" in joined
    assert "liquidity unknown" in joined


def test_liquidity_and_valuation_evidence() -> None:
    s = instrument_series()[Interval.D1]
    thin = replace(s, bars=tuple(replace(b, volume=100.0) for b in s.bars))
    o = detect(
        "ZZSYN",
        AS_OF,
        dual(),
        mtf(pat(squeeze=True)),
        CTX,
        daily=thin,
        valuation={"pe": 60.0, "pe_history": [10.0 + i for i in range(40)]},
    )[0]
    joined = " | ".join(o.risk_evidence)
    assert "low liquidity" in joined and "valuation rich" in joined


def test_chase_state_and_market_risk_add_risk_evidence() -> None:
    bear = analyse(build("BEAR").inp)
    o = detect(
        "ZZSYN",
        AS_OF,
        dual(state=SafetyState.CHASE, safety=30.0),
        mtf(pat(squeeze=True)),
        CTX,
        regime=bear,
        market=market_risk(bear),
    )[0]
    joined = " | ".join(o.risk_evidence)
    assert "CHASE" in joined and "entry safety low" in joined
    assert "market regime RISK_OFF" in joined and "market risk R" in joined


def test_stale_or_incomplete_data_changes_status() -> None:
    stale = replace(CTX, data_as_of=AS_OF - timedelta(days=30))
    full = {"daily": instrument_series()[Interval.D1], "regime": analyse(build("BULL").inp)}
    o = detect("ZZSYN", AS_OF, dual(), mtf(pat(squeeze=True)), stale, **full)[0]  # type: ignore[arg-type]
    assert o.status is SignalStatus.STALE_DATA
    # with half the inputs missing, INSUFFICIENT_DATA takes precedence over STALE_DATA
    sparse = detect("ZZSYN", AS_OF, dual(), mtf(pat(squeeze=True)), stale)[0]
    assert sparse.status is SignalStatus.INSUFFICIENT_DATA
    o2 = detect("ZZSYN", AS_OF, dual(momentum=None, safety=None), mtf(pat(squeeze=True)), CTX)[0]
    assert o2.status is SignalStatus.INSUFFICIENT_DATA


def test_no_patterns_no_opportunities() -> None:
    flat = pat(trend=Direction.FLAT, rsi=50.0, last_close=110.0)
    assert detect("ZZSYN", AS_OF, dual(), mtf(flat, resonance=Direction.UNKNOWN,
                                              alignment=0.5), CTX) == []  # fmt: skip


# ---- tracking ----------------------------------------------------------------------------------


def breakout_opp() -> Opportunity:
    d1 = pat(breakout="BREAKOUT", breakout_level=99.0)
    return next(o for o in detect("ZZSYN", AS_OF, dual(), mtf(d1), CTX)
                if o.type is OpportunityType.TREND_BREAKOUT)  # fmt: skip


def test_track_invalidation_by_price_and_momentum() -> None:
    o = breakout_opp()
    later = AS_OF + timedelta(days=1)
    assert track(o, later, 101.0, 60.0, None).status == "ACTIVE"
    assert track(o, later, 97.0, 60.0, None).status == "INVALIDATED"
    assert track(o, later, 101.0, 40.0, None).status == "INVALIDATED"


def test_track_expiry_and_missing_data_caveats() -> None:
    o = breakout_opp()
    assert track(o, o.expires_at, 101.0, 60.0, None).status == "EXPIRED"
    r = track(o, AS_OF + timedelta(days=1), None, None, None)
    assert r.status == "ACTIVE" and len(r.reasons) == 2
    assert all("cannot check" in x for x in r.reasons)


def test_track_trend_down() -> None:
    o = next(o for o in detect("ZZSYN", AS_OF, dual(state=SafetyState.PULLBACK), mtf(pat()), CTX)
             if o.type is OpportunityType.TREND_PULLBACK)  # fmt: skip
    now = mtf(pat(trend=Direction.DOWN))
    assert track(o, AS_OF + timedelta(days=1), 99.0, 60.0, now).status == "INVALIDATED"


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_end_to_end_on_synthetic_instrument(seed: int) -> None:
    s = instrument_series(seed=seed)
    m = instrument_series(seed=seed + 50, asset_type=AssetType.INDEX, symbol="ZZIDX")
    d = evaluate(make_input(s, AS_OF, market=m))
    report = mtf_analyse(s, AS_OF)
    for o in detect("ZZSYN", AS_OF, d, report, CTX, daily=s[Interval.D1]):
        assert o.status in (SignalStatus.UNVERIFIED_SIGNAL, SignalStatus.INSUFFICIENT_DATA)
