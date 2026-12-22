"""Phase 5-B multi-timeframe patterns (SYNTHETIC TEST DATA only)."""

import math
from dataclasses import replace
from datetime import timedelta

import pytest

from pqp.core.enums import Interval
from pqp.intelligence.mtf import MTF_V1, MTFParams, analyse, analyse_period
from pqp.intelligence.types import Direction
from tests.unit.phase5.series_helpers import (
    AS_OF,
    daily,
    intraday,
    trend,
    weekly,
    with_future,
    zigzag,
)

FLAT = [100 + (0.5 if i % 2 else -0.5) for i in range(300)]


def test_periods_never_mix() -> None:
    with pytest.raises(ValueError, match="periods never mix"):
        analyse_period(daily(zigzag(300, 100, 0.002)), Interval.H1, AS_OF)


def test_missing_and_short_history_are_reported_not_filled() -> None:
    assert analyse_period(None, Interval.D1, AS_OF).status == "MISSING"
    short = analyse_period(daily(zigzag(MTF_V1.min_bars - 1, 100, 0.002)), Interval.D1, AS_OF)
    assert short.status == "INSUFFICIENT_HISTORY" and short.trend is Direction.UNKNOWN


def test_trend_direction_up_and_down() -> None:
    up = analyse_period(daily(zigzag(300, 100, 0.002)), Interval.D1, AS_OF)
    down = analyse_period(daily(zigzag(300, 100, -0.002)), Interval.D1, AS_OF)
    assert up.trend is Direction.UP and up.trend_strength is not None and up.trend_strength > 0
    assert down.trend is Direction.DOWN and down.trend_strength is not None
    assert down.trend_strength < 0


def test_breakout_with_volume_confirmation() -> None:
    p = analyse_period(daily([*FLAT, 103.5], [1e6] * 300 + [3e6]), Interval.D1, AS_OF)
    assert p.breakout == "BREAKOUT" and p.volume_state == "VOLUME_CONFIRMED_UP"
    assert p.breakout_level is not None and p.breakout_level < 103.5


def test_false_breakout_and_breakdown() -> None:
    fb = analyse_period(daily([*FLAT, 103.5, 103.6, 99.8]), Interval.D1, AS_OF)
    assert fb.breakout == "FALSE_BREAKOUT"
    bd = analyse_period(daily([*FLAT, 96.0], [1e6] * 300 + [3e6]), Interval.D1, AS_OF)
    assert bd.breakout == "BREAKDOWN" and bd.volume_state == "HIGH_VOLUME_DOWN"


def test_volatility_squeeze() -> None:
    closes = [100 + 3 * math.sin(i / 3) for i in range(250)]
    closes += [100 + 0.05 * math.sin(i) for i in range(30)]
    assert analyse_period(daily(closes), Interval.D1, AS_OF).squeeze is True
    noisy = [100 + 0.05 * math.sin(i) for i in range(250)] + [100 + 3 * math.sin(i / 3)
                                                              for i in range(30)]  # fmt: skip
    assert analyse_period(daily(noisy), Interval.D1, AS_OF).squeeze is False


def test_rsi_bearish_divergence() -> None:
    closes = trend(200, 100, 0.0) + trend(15, 100, 0.02)[1:]
    closes += [134.5 - i * 0.8 for i in range(8)] + [128.6 + i * 0.9 for i in range(8)]
    assert "RSI_BEARISH_DIVERGENCE" in analyse_period(daily(closes), Interval.D1, AS_OF).reversal


def test_missing_volume_is_flagged() -> None:
    p = analyse_period(daily(zigzag(300, 100, 0.002), [None] * 300), Interval.D1, AS_OF)
    assert p.volume_state == "NO_VOLUME" and "VOLUME_UNAVAILABLE" in p.flags


def test_abnormal_bars_are_excluded() -> None:
    s = daily(zigzag(300, 100, 0.002))
    bad = replace(s.bars[-5], close=-1.0)
    poisoned = replace(s, bars=(*s.bars[:-5], bad, *s.bars[-4:]))
    p = analyse_period(poisoned, Interval.D1, AS_OF)
    assert p.status == "OK" and p.bars_used == 299


def test_point_in_time_future_bars_ignored() -> None:
    s = daily(zigzag(300, 100, 0.002))
    as_of = s.bars[-30].ts + timedelta(hours=8)
    base = analyse_period(s, Interval.D1, as_of)
    assert base == analyse_period(with_future(s, as_of, 3.0), Interval.D1, as_of)
    assert base.last_bar_ts == s.bars[-30].ts


def test_resonance_and_divergence() -> None:
    d = daily(zigzag(700, 100, 0.002))
    w = weekly(d)
    h = intraday(Interval.H1, zigzag(160, 300, 0.001))
    up = analyse({Interval.D1: d, Interval.W1: w, Interval.H1: h}, AS_OF)
    assert up.resonance is Direction.UP and up.alignment == 1.0 and up.divergences == ()
    h_down = intraday(Interval.H1, zigzag(160, 300, -0.002))
    mixed = analyse({Interval.D1: d, Interval.W1: w, Interval.H1: h_down}, AS_OF)
    assert mixed.resonance is Direction.UNKNOWN
    assert (Interval.H1, Interval.D1) in mixed.divergences
    assert mixed.alignment is not None and mixed.alignment < 1.0


def test_fewer_than_two_periods_flagged() -> None:
    r = analyse({Interval.D1: daily(zigzag(300, 100, 0.002))}, AS_OF)
    assert r.resonance is Direction.UNKNOWN and "FEWER_THAN_TWO_USABLE_PERIODS" in r.flags
    assert r.periods[Interval.M5].status == "MISSING"


def test_deterministic_and_unvalidated() -> None:
    s = {Interval.D1: daily(zigzag(300, 100, 0.002))}
    assert analyse(s, AS_OF) == analyse(s, AS_OF)
    assert analyse(s, AS_OF).calibration == "UNVALIDATED"


@pytest.mark.parametrize("fast,slow", [(18, 45), (20, 50), (22, 55)])
def test_trend_robust_to_parameter_perturbation(fast: int, slow: int) -> None:
    p = MTFParams(ema_fast=fast, ema_slow=slow)
    assert analyse_period(daily(zigzag(300, 100, 0.002)), Interval.D1, AS_OF, p).trend is (
        Direction.UP)  # fmt: skip
    assert analyse_period(daily(zigzag(300, 100, -0.002)), Interval.D1, AS_OF, p).trend is (
        Direction.DOWN)  # fmt: skip


def test_extreme_volatility_does_not_crash() -> None:
    closes = [100 * (1.15 if i % 2 else 0.87) ** (i % 3) for i in range(300)]
    p = analyse_period(daily(closes), Interval.D1, AS_OF)
    assert p.status == "OK" and p.atr is not None and p.atr > 0
