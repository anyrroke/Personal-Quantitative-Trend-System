"""Step 2: indicator primitives against hand-computed values (synthetic test data)."""

from math import isfinite, log, sqrt, tanh

import pytest

from pqp.factors import indicators as ind


def approx(a: float | None, b: float, tol: float = 1e-12) -> bool:
    return a is not None and abs(a - b) <= tol


def test_normalize_is_closed_and_finite() -> None:
    assert ind.normalize(1.0, 2.0) == tanh(0.5)
    assert ind.normalize(1e308, 1.0) == 1.0 and ind.normalize(-1e308, 1.0) == -1.0
    assert ind.normalize(19.1, 1.0) == 1.0  # float64 saturation: closed interval
    with pytest.raises(ValueError):
        ind.normalize(float("nan"), 1.0)


def test_ramp_and_sgn() -> None:
    assert ind.ramp(0.67, 0.67, 1.33) == 0.0 and ind.ramp(1.33, 0.67, 1.33) == 1.0
    assert approx(ind.ramp(1.0, 0.67, 1.33), (1.0 - 0.67) / 0.66)
    assert ind.ramp(-5, 0, 1) == 0.0 and ind.ramp(5, 0, 1) == 1.0
    with pytest.raises(ValueError):
        ind.ramp(1, 2, 2)
    assert (ind.sgn(-0.1), ind.sgn(0.0), ind.sgn(3)) == (-1, 0, 1)


def test_sma_and_ema_hand_values() -> None:
    v = [1.0, 2.0, 3.0, 4.0, 5.0]
    assert ind.sma(v, 3) == [None, None, 2.0, 3.0, 4.0]
    e = ind.ema(v, 3)  # alpha 0.5, seed SMA(1,2,3) = 2
    assert e[:2] == [None, None] and e[2] == 2.0 and e[3] == 3.0 and e[4] == 4.0
    assert ind.ema([1.0], 3) == [None]


def test_rsi_hand_values_and_flat_series() -> None:
    closes = [10.0, 11.0, 10.0, 11.0]  # n = 2: deltas +1 -1 +1
    r = ind.rsi_wilder(closes, 2)
    assert r[:2] == [None, None] and r[2] == 50.0  # ag 0.5, al 0.5
    assert approx(r[3], 100 - 100 / (1 + 0.75 / 0.25))  # ag 0.75, al 0.25 -> 75
    assert ind.rsi_wilder([5.0] * 20, 14)[-1] == 50.0  # no moves at all
    assert ind.rsi_wilder([float(i) for i in range(1, 20)], 14)[-1] == 100.0


def test_atr_hand_values_and_session_first() -> None:
    h, lo, c = [11.0, 12.0, 13.0, 15.0], [9.0, 10.0, 11.0, 12.0], [10.0, 11.0, 12.0, 14.0]
    tr = ind.true_ranges(h, lo, c)
    assert tr == [2.0, 2.0, 2.0, 3.0]
    a = ind.atr_wilder(h, lo, c, n=2)
    assert a[:2] == [None, None] and a[2] == 2.0 and a[3] == 2.5
    gap = ind.true_ranges([11.0, 21.0], [9.0, 19.0], [10.0, 20.0], [True, True])
    assert gap == [2.0, 2.0]  # overnight gap ignored at a session's first bar
    flat = ind.atr_wilder([5.0] * 20, [5.0] * 20, [5.0] * 20)
    assert flat[-1] == ind.EPS * 5.0  # floor, never zero


def test_macd_defined_after_warmup() -> None:
    closes = [100.0 + i for i in range(60)]
    h = ind.macd_histogram(closes)
    first = next(i for i, x in enumerate(h) if x is not None)
    assert first == 25 + 8  # EMA26 from index 25, signal EMA9 needs 9 line values
    assert all(isfinite(x) for x in h if x is not None)


def test_robust_sigma_winsorises_outliers() -> None:
    base = [0.01, -0.01] * 20
    s_clean, m = ind.robust_sigma(base)
    s_out, _ = ind.robust_sigma([*base, 5.0])
    assert m == 0.0 and s_out < 3 * s_clean  # the 5.0 outlier is clipped to m + 5 sigma0


def test_floored_sigma_degenerate_low_vol_and_floor() -> None:
    flat = ind.floored_sigma([0.0] * 30, [0.0] * 60, abs_floor=0.0005)
    assert flat.degenerate and flat.low_vol and flat.value == 0.0005
    tiny = ind.floored_sigma([1e-7, -1e-7] * 15, [1e-7, -1e-7] * 30, abs_floor=0.0005)
    assert not tiny.degenerate and tiny.low_vol and tiny.value == 0.0005
    normal = ind.floored_sigma([0.02, -0.02] * 15, [0.02, -0.02] * 30, abs_floor=0.0005)
    assert not normal.low_vol and approx(normal.value, ind.sample_std([0.02, -0.02] * 15))
    long_floor = ind.floored_sigma([0.0] * 30, [0.05, -0.05] * 30, abs_floor=0.0005)
    assert approx(long_floor.value, 0.1 * ind.sample_std([0.05, -0.05] * 30))


def test_volume_direction_c13() -> None:
    assert ind.volume_direction([10, 10, 10], [11, 9, 10], [100, 50, 40]) == (120.0, 70.0, 190.0)
    up, down, total = ind.volume_direction([5.0] * 4, [5.0] * 4, [10.0] * 4)
    assert up == down == 20.0 and total == 40.0  # unchanged closes are not "down"


def test_volume_gain() -> None:
    assert ind.volume_gain(0.0) == 0.0 and ind.volume_gain(1.0) == 0.5
    assert ind.volume_gain(2.0) == 1.0 and ind.volume_gain(0.5) == 0.0


def test_log_return_and_std() -> None:
    assert ind.log_return(100.0, 110.0) == log(1.1)
    assert approx(ind.sample_std([1.0, 3.0]), sqrt(2.0))
