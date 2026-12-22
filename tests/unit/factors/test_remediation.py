"""P1 remediation v1.1: per-period ATR / volatility floors, C8 confidence rounding, and the
full-flow boundary tests T16, T19 and E-20 (SYNTHETIC TEST DATA throughout)."""

import ast
from dataclasses import fields, replace
from datetime import datetime
from math import isfinite, nextafter, sqrt
from pathlib import Path

import pytest

from pqp.core.enums import AssetType, Interval
from pqp.factors import (
    ConfidenceLevel,
    DualScore,
    FactorInputError,
    FactorStatus,
    Quadrant,
    compute_entry_safety,
    compute_momentum,
    evaluate,
)
from pqp.factors import indicators as ind
from pqp.factors.params import (
    DAILY_VOL_FLOOR,
    ENTRY_SAFETY_V1,
    MOMENTUM_V1,
    ConfidenceParams,
    VolatilityFloor,
)
from pqp.factors.scoring import confidence_level
from pqp.factors.types import BarPoint, FactorInput, PriceSeries
from tests.unit.factors.synthetic import (
    AS_OF,
    AS_OF_DAY,
    daily_series,
    instrument_series,
    intraday_series,
    make_input,
    path_from_returns,
)

FACTORS = Path(__file__).resolve().parents[3] / "src" / "pqp" / "factors"

# ---- 1. ATR / volatility floor per period ------------------------------------------------------


def test_floor_is_configured_per_period() -> None:
    f = VolatilityFloor()
    assert f.for_interval(Interval.D1) == DAILY_VOL_FLOOR == 0.0005
    expected = {Interval.M5: 5, Interval.M15: 15, Interval.H1: 60, Interval.W1: 1950}
    for interval, minutes in expected.items():
        assert f.for_interval(interval) == pytest.approx(0.0005 * sqrt(minutes / 390))
        assert f.for_interval(interval) != 0.0005  # the daily value is not reused as is
    assert f.calibration == "UNVALIDATED" and "sqrt-time" in f.derivation
    assert MOMENTUM_V1.vol_floor == ENTRY_SAFETY_V1.vol_floor  # one shared configuration
    with pytest.raises(ValueError):
        f.for_interval(Interval.MO1)


def _flat(interval: Interval, n: int) -> PriceSeries:
    ohlc = path_from_returns([0.0] * n, wiggle=0.0)
    if interval is Interval.D1:
        return daily_series(ohlc, AS_OF_DAY, [1e6] * n)
    return intraday_series(interval, ohlc, AS_OF_DAY, [1e4] * n)


@pytest.mark.parametrize(("interval", "n"), [
    (Interval.M5, 936), (Interval.M15, 312), (Interval.H1, 168), (Interval.D1, 700),
])  # fmt: skip
def test_constant_prices_give_no_direction_in_any_period(interval: Interval, n: int) -> None:
    r = compute_momentum(make_input({interval: _flat(interval, n)}, AS_OF))
    period = r.periods[interval]
    assert period.score == 0.0 and all(v == 0.0 for v in period.families.values())
    assert f"{interval.value}:LOW_VOL" in r.flags
    for f in r.factors:
        assert f.normalized in (None, 0.0) and f.contribution == 0.0


@pytest.mark.parametrize("interval", [Interval.M5, Interval.M15, Interval.H1, Interval.D1])
def test_floor_boundary_and_small_real_moves(interval: Interval) -> None:
    floor = VolatilityFloor().for_interval(interval)
    below = ind.floored_sigma(
        [floor * 0.5, -floor * 0.5] * 15, [floor * 0.5, -floor * 0.5] * 30, floor
    )
    above = ind.floored_sigma([floor * 2, -floor * 2] * 15, [floor * 2, -floor * 2] * 30, floor)
    assert below.low_vol and below.value == floor
    assert not above.low_vol and above.value > floor


@pytest.mark.parametrize(("interval", "n"), [
    (Interval.M5, 936), (Interval.M15, 312), (Interval.H1, 168), (Interval.D1, 700),
])  # fmt: skip
def test_tiny_genuine_trend_is_not_filtered(interval: Interval, n: int) -> None:
    """A steady rise of 1/4 of the period floor per bar is a real (if tiny) trend: the noise
    tolerance (1e-9 x price) must not hide it and the floor must not flip its sign."""
    step = VolatilityFloor().for_interval(interval) / 4
    ohlc = path_from_returns([step] * n, wiggle=step / 2)
    s = (daily_series(ohlc, AS_OF_DAY, [1e6] * n) if interval is Interval.D1
         else intraday_series(interval, ohlc, AS_OF_DAY, [1e4] * n))  # fmt: skip
    r = compute_momentum(make_input({interval: s}, AS_OF))
    by_name = {f.name: f for f in r.factors if f.period is interval}
    assert by_name["PM"].status is FactorStatus.OK and (by_name["PM"].normalized or 0) > 0
    assert by_name["EMA"].status is FactorStatus.OK and (by_name["EMA"].normalized or 0) > 0
    assert r.periods[interval].score > 0


# ---- 2. C8 confidence rounding -------------------------------------------------------------------


@pytest.mark.parametrize(("conf", "level"), [
    (0.8, ConfidenceLevel.HIGH), (0.79999951, ConfidenceLevel.HIGH),
    (0.79999949, ConfidenceLevel.MEDIUM), (0.6, ConfidenceLevel.MEDIUM),
    (0.59999951, ConfidenceLevel.MEDIUM), (0.59999949, ConfidenceLevel.LOW),
    (0.4, ConfidenceLevel.LOW), (0.39999951, ConfidenceLevel.LOW),
    (0.39999949, ConfidenceLevel.INSUFFICIENT), (0.0, ConfidenceLevel.INSUFFICIENT),
])  # fmt: skip
def test_c8_rounding_boundaries(conf: float, level: ConfidenceLevel) -> None:
    """round(conf, 6) decides; raw values just below a threshold still reach it."""
    assert confidence_level(conf, MOMENTUM_V1.confidence) is level
    assert confidence_level(conf, ENTRY_SAFETY_V1.confidence) is level
    raw = ConfidenceParams(round_digits=None)
    if conf in (0.79999951, 0.59999951, 0.39999951):  # only C8 lifts these to the threshold
        assert confidence_level(conf, raw) is not level


def test_c8_is_on_by_default_and_identical_for_both_scores() -> None:
    assert ConfidenceParams().round_digits == 6
    assert MOMENTUM_V1.confidence == ENTRY_SAFETY_V1.confidence
    for module in ("momentum.py", "entry_safety.py"):
        tree = ast.parse((FACTORS / module).read_text())
        defined = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
        assert "confidence_level" not in defined  # both use pqp.factors.scoring only


def test_c8_changes_only_the_level_not_the_reported_confidence() -> None:
    inp = make_input(instrument_series(drift=0.003, vol=0.008), AS_OF)
    m, s = compute_momentum(inp), compute_entry_safety(inp)
    assert m.confidence_level is confidence_level(m.confidence, MOMENTUM_V1.confidence)
    assert s.confidence_level is confidence_level(s.confidence, ENTRY_SAFETY_V1.confidence)
    raw_spec = replace(MOMENTUM_V1, confidence=ConfidenceParams(round_digits=None))
    assert compute_momentum(inp, raw_spec).confidence == m.confidence  # value is unchanged


# ---- 3a. T16: naive evaluation time through the full entry points ------------------------------


def test_t16_naive_as_of_is_refused_without_partial_results() -> None:
    inp = make_input(instrument_series(drift=0.003, vol=0.008), AS_OF)
    naive = replace(inp, as_of=datetime(2026, 11, 13, 22, 0))  # noqa: DTZ001
    for entry in (evaluate, compute_momentum, compute_entry_safety):
        with pytest.raises(FactorInputError, match="timezone-aware"):
            entry(naive)  # type: ignore[operator]


def test_t16_naive_bar_timestamp_is_an_invalid_bar_not_a_crash() -> None:
    s = instrument_series(intraday=False)[Interval.D1]
    b = s.bars[100]
    naive_bar = replace(b, ts=b.ts.replace(tzinfo=None))
    bars = (*s.bars[:100], naive_bar, *s.bars[101:])
    r = evaluate(make_input({Interval.D1: replace(s, bars=bars)}, AS_OF))
    q = r.momentum.periods[Interval.D1].quality
    assert q.excluded["INVALID"] == 1 and q.q_valid == pytest.approx(1 - 1 / 700)


# ---- 3b. T19: breakout thresholds through compute_momentum ------------------------------------

SPEC = MOMENTUM_V1
PP = SPEC.periods[Interval.D1]
N_BARS = 300


def _base() -> list[list[float]]:
    """[open, high, low, close, volume] rows; gentle zig-zag so ATR is far above its floor."""
    rows = []
    for i in range(N_BARS):
        c = 100.0 + (1.0 if i % 2 else -1.0)
        rows.append([c, c + 1.0, c - 1.0, c, 1_000_000.0])
    return rows


def _series(rows: list[list[float]]) -> PriceSeries:
    ohlc = [(r[0], r[1], r[2], r[3]) for r in rows]
    return daily_series(ohlc, AS_OF_DAY, [r[4] for r in rows])


def _atr_at(rows: list[list[float]], j: int) -> float:
    h, lo, c = [r[1] for r in rows], [r[2] for r in rows], [r[3] for r in rows]
    a = ind.atr_wilder(h, lo, c, 14)[j]
    assert a is not None
    return max(a, SPEC.vol_floor.for_interval(Interval.D1) * c[j])


Rows = list[list[float]]


def _breakout_rows(close_offset: str = "above", volume: float = 1.5e6,
                   location: float | None = None, j_back: int = 2,
                   follow: float | None = None) -> tuple[Rows, int, float]:  # fmt: skip
    """Event bar j = t - j_back. The bar's high/low are solved by fixed-point iteration so that
    ATR_j (which depends on them, not on C_j) and the edge level + 0.25 * ATR_j are consistent.

    location=None: close at the price edge (offset above / equal / below by one ulp) and in the
    top of the range. location=x: close comfortably above the edge, at (C - L) / (H - L) = x.
    """
    rows = _base()
    t = N_BARS - 1
    j = t - j_back
    level = max(r[1] for r in rows[j - PP.bo_n : j])
    edge = level
    for _ in range(50):
        atr_j = _atr_at(rows, j)
        edge = level + SPEC.bo_atr_buffer * atr_j  # identical expression to the implementation
        anchor = edge + (0.3 if location is not None else 0.0)
        frac = 0.9 if location is None else location
        rows[j][1], rows[j][2] = anchor + (1 - frac) * 0.5, anchor - frac * 0.5
    atr_j = _atr_at(rows, j)
    edge = level + SPEC.bo_atr_buffer * atr_j
    if location is None:
        close = {"above": nextafter(edge, 200.0), "equal": edge,
                 "below": nextafter(edge, 0.0)}[close_offset]  # fmt: skip
    else:
        close = edge + 0.3
        assert close > edge
    rows[j][3], rows[j][0], rows[j][4] = close, rows[j][2], volume
    for i in range(j + 1, t + 1):  # later bars: closes above the level, below the new high
        c = level + 0.1 if follow is None else follow
        rows[i] = [c, c + 0.05, c - 0.05, c, 1_000_000.0]
    return rows, j, level


def _bo(rows: list[list[float]]) -> tuple[float | None, str | None, object]:
    r = compute_momentum(make_input({Interval.D1: _series(rows)}, AS_OF))
    f = next(x for x in r.factors if x.name == "BO" and x.period is Interval.D1)
    # contribution and explanation agree with the reported value
    assert f.contribution == pytest.approx(50 * r.shrink_factor * f.weight * (f.normalized or 0))
    return f.normalized, f.note, r


def test_t19_price_threshold_is_strict_without_rounding() -> None:
    assert _bo(_breakout_rows("above")[0])[0] == 1.0  # confirmed, age 0
    assert _bo(_breakout_rows("equal")[0])[0] == 0.0  # exactly level + 0.25 ATR: no event
    assert _bo(_breakout_rows("below")[0])[0] == 0.0


def test_t19_relative_volume_threshold_is_inclusive() -> None:
    assert _bo(_breakout_rows(volume=1.5e6)[0])[0] == 1.0  # rv = 1.5 exactly
    assert _bo(_breakout_rows(volume=nextafter(1.5e6, 0.0))[0])[0] == 0.0


def test_t19_close_location_threshold() -> None:
    assert _bo(_breakout_rows(location=0.71)[0])[0] == 1.0
    assert _bo(_breakout_rows(location=0.69)[0])[0] == 0.0


def test_t19_pending_failed_and_decay() -> None:
    value, note, _ = _bo(_breakout_rows(j_back=1)[0])  # only one bar after the event
    assert value == 0.0 and note == "BO_PENDING"
    rows, j, level = _breakout_rows(j_back=5, follow=None)
    rows[j + 1] = [level - 0.01, level + 0.04, level - 0.06, level - 0.01, 1_000_000.0]
    value, note, _ = _bo(rows)
    t = N_BARS - 1
    assert note == "failed breakout"
    assert value == pytest.approx(-0.5 * (1 - (t - (j + 1)) / PP.bo_decay))
    hold, decay = PP.bo_hold, PP.bo_decay
    assert _bo(_breakout_rows(j_back=hold + decay)[0])[0] == 0.0  # age == M -> fully decayed
    assert _bo(_breakout_rows(j_back=hold + decay - 1)[0])[0] == pytest.approx(1 / decay)


# ---- 3c. E-20: NaN close through the full entry point -----------------------------------------


def _all_finite(d: DualScore) -> None:
    values: list[float] = [d.momentum.confidence, d.entry_safety.confidence,
                           d.momentum.agreement, d.momentum.shrink_factor,
                           d.entry_safety.cap_adjustment]  # fmt: skip
    for score in (d.momentum.score, d.momentum.score_exact, d.entry_safety.score,
                  d.entry_safety.score_exact, d.entry_safety.base, d.entry_safety.cap):  # fmt: skip
        if score is not None:
            values.append(score)
    for f in (*d.momentum.factors, *d.entry_safety.factors):
        values.extend(x for x in (f.raw, f.normalized, f.weight, f.contribution) if x is not None)
    for p in d.momentum.periods.values():
        values.extend([p.score, p.coverage, p.quality.q, *p.families.values()])
    values.extend(x for x in d.entry_safety.measures.values() if isinstance(x, float))
    assert all(isfinite(v) for v in values)


@pytest.mark.parametrize("where", ["middle", "last"])
def test_e20_nan_close_is_excluded_and_never_propagates(where: str) -> None:
    inst = instrument_series(drift=0.003, vol=0.008)
    d1 = inst[Interval.D1]
    k = 350 if where == "middle" else len(d1.bars) - 1
    bars = list(d1.bars)
    bars[k] = replace(bars[k], close=float("nan"))
    inst[Interval.D1] = replace(d1, bars=tuple(bars))
    market = instrument_series(drift=0.0004, seed=77, symbol="ZZMKT", asset_type=AssetType.ETF)
    d = evaluate(make_input(inst, AS_OF, market=market))
    _all_finite(d)
    q = d.momentum.periods[Interval.D1].quality
    assert q.excluded["INVALID"] == 1 and q.q_valid == pytest.approx(1 - 1 / 700)
    if where == "last":  # the last valid bar is one session behind: fresh factor 0.9
        assert q.lag == 1 and q.q_fresh == 0.9
    assert d.quadrant in Quadrant
    names = {f.name for f in fields(DualScore)}
    assert "average" not in names


def test_e20_all_closes_nan_refuses_both_scores() -> None:
    s = instrument_series(intraday=False)[Interval.D1]
    bad = tuple(replace(b, close=float("nan")) for b in s.bars)
    d = evaluate(FactorInput(as_of=AS_OF, series={Interval.D1: replace(s, bars=bad)}))
    assert d.momentum.score is None and d.entry_safety.score is None
    assert d.quadrant is Quadrant.INSUFFICIENT_DATA
    _all_finite(d)


def test_bar_point_rejects_nothing_silently() -> None:
    """NaN bars are counted, never repaired: the INVALID count equals the NaN bars injected."""
    s = instrument_series(intraday=False)[Interval.D1]
    bars = tuple(replace(b, close=float("nan")) if i % 50 == 7 else b for i, b in enumerate(s.bars))
    r = compute_momentum(FactorInput(as_of=AS_OF, series={Interval.D1: replace(s, bars=bars)}))
    assert r.periods[Interval.D1].quality.excluded["INVALID"] == sum(
        1 for i in range(len(bars)) if i % 50 == 7
    )
    assert isinstance(BarPoint, type)
