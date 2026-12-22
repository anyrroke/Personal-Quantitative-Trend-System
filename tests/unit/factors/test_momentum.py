"""Step 4: Momentum Score (synthetic test data; expected values follow spec v1.1/v1.2)."""

from dataclasses import replace
from datetime import timedelta
from zoneinfo import ZoneInfo

import pytest

from pqp.core.enums import AssetType, Interval
from pqp.factors.momentum import (
    _Factor,
    _family_scores,
    combine_periods,
    compute_momentum,
    momentum_grade,
    narrow_support,
)
from pqp.factors.params import MOMENTUM_V1
from pqp.factors.types import (
    PERIODS,
    BarPoint,
    ConfidenceLevel,
    FactorInput,
    FactorStatus,
    PriceSeries,
)
from tests.unit.factors.synthetic import (
    AS_OF,
    daily_series,
    instrument_series,
    make_input,
    path_from_returns,
)

SPEC = MOMENTUM_V1


def full(drift: float = 0.0008, **kw: object) -> FactorInput:
    inst = instrument_series(drift=drift, **kw)  # type: ignore[arg-type]
    market = instrument_series(drift=0.0003, seed=77, symbol="ZZMKT", asset_type=AssetType.ETF)
    return make_input(inst, AS_OF, market=market)


def scale(series: dict[Interval, PriceSeries], k: float) -> dict[Interval, PriceSeries]:
    def bar(b: BarPoint) -> BarPoint:
        return replace(b, open=b.open * k, high=b.high * k, low=b.low * k, close=b.close * k)

    return {i: replace(s, bars=tuple(bar(b) for b in s.bars)) for i, s in series.items()}


# ---- period combination (hand-computed examples, formula-review-v1.2 M-EX1) ----------------


def test_combine_hand_example() -> None:
    scores = {Interval.M5: 0.0, Interval.M15: 0.05, Interval.H1: -0.20, Interval.D1: 0.41,
              Interval.W1: 0.295}  # fmt: skip
    s, a, lam, m = combine_periods(scores, SPEC)
    assert s == pytest.approx(0.17, abs=1e-12)
    assert a == pytest.approx(35 / 75, abs=1e-12) and lam == pytest.approx(0.786667, abs=1e-6)
    assert m == pytest.approx(56.686667, abs=1e-6)


def test_combine_edge_cases() -> None:
    neutral = dict.fromkeys(PERIODS, 0.05)
    s, a, lam, m = combine_periods(neutral, SPEC)
    assert a == 1.0 and lam == 1.0 and m == pytest.approx(52.5)
    s, a, lam, m = combine_periods({Interval.D1: 0.5}, SPEC)  # one period only
    assert a == 1.0 and m == pytest.approx(50 + 50 * 0.35 * 0.5)
    s, a, lam, m = combine_periods({}, SPEC)  # nothing available
    assert (s, a, lam, m) == (0.0, 1.0, 1.0, 50.0)
    _, a, _, _ = combine_periods({Interval.D1: 0.10, Interval.H1: -0.10}, SPEC)  # dead-zone edge
    assert a == pytest.approx(15 / 55)
    _, a, _, _ = combine_periods({Interval.D1: 0.0999999, Interval.H1: -0.10}, SPEC)
    assert a == 1.0
    _, a, lam, _ = combine_periods({Interval.D1: 0.5, Interval.H1: -0.5, Interval.W1: -0.5,
                                    Interval.M5: 0.5, Interval.M15: 0.5}, SPEC)  # fmt: skip
    assert a == pytest.approx(20 / 100) and lam == pytest.approx(0.68)


def test_narrow_support_rules() -> None:
    only_t = {"T": 17.5, "R": 0.0, "V": 0.0, "B": 0.0, "O": 0.0}
    assert narrow_support(only_t, 67.5, SPEC)
    spread = {"T": 6.0, "R": 5.0, "V": 0.0, "B": 0.0, "O": 0.0}
    assert not narrow_support(spread, 61.0, SPEC)
    equal = {"T": 8.75, "R": 5.0, "V": 3.75, "B": 3.75, "O": 3.75}
    assert not narrow_support(equal, 75.0, SPEC)
    assert not narrow_support(only_t, 59.0, SPEC)  # |M - 50| < 10


def test_missing_factor_counts_as_neutral_and_lowers_coverage() -> None:
    values = {"PM": 0.6, "EMA": 0.8, "RS_mkt": 0.5, "RS_sec": -0.9, "DV": 0.2, "VWAP": 0.4,
              "BO": 0.0, "RSI": 0.5, "MACD": 0.3}  # fmt: skip
    base = [_Factor(n, s, 0.0, FactorStatus.OK) for n, s in values.items()]
    s_full, cov_full, _, _ = _family_scores(base, SPEC)
    assert s_full["R"] == pytest.approx(0.6 * 0.5 + 0.4 * -0.9)
    missing = [f if f.name != "RS_sec" else _Factor("RS_sec", None, None, FactorStatus.MISSING)
               for f in base]  # fmt: skip
    zero = [f if f.name != "RS_sec" else _Factor("RS_sec", 0.0, 0.0, FactorStatus.OK) for f in base]
    s_miss, cov_miss, _, _ = _family_scores(missing, SPEC)
    s_zero, _, _, _ = _family_scores(zero, SPEC)
    assert s_miss["R"] == s_zero["R"] == pytest.approx(0.3)  # not re-normalised to 0.5
    assert cov_miss["R"] == pytest.approx(0.6) and cov_full["R"] == 1.0
    assert s_miss["T"] == pytest.approx(0.7) and s_miss["O"] == pytest.approx(0.4)


def test_correlated_family_members_cannot_exceed_the_family_weight() -> None:
    both_max = [_Factor(n, 1.0, 0.0, FactorStatus.OK) for n in
                ("PM", "EMA", "RS_mkt", "RS_sec", "DV", "VWAP", "BO", "RSI", "MACD")]  # fmt: skip
    s_f, _, _, share = _family_scores(both_max, SPEC)
    assert s_f["O"] == 1.0 and share["RSI"] + share["MACD"] == 1.0


def test_grades() -> None:
    assert [momentum_grade(x) for x in (80, 79.99, 60, 59.99, 40.01, 40, 20.01, 20)] == [
        "STRONG_UP", "UP", "UP", "NEUTRAL", "NEUTRAL", "DOWN", "DOWN", "STRONG_DOWN"]  # fmt: skip


# ---- full computation ---------------------------------------------------------------------


@pytest.fixture(scope="module")
def uptrend() -> FactorInput:
    return full(0.003, vol=0.008)


def test_uptrend_scores_up_with_identity_and_confidence(uptrend: FactorInput) -> None:
    r = compute_momentum(uptrend)
    assert r.score is not None and r.score_exact is not None and r.score > 55
    assert 50 + sum(f.contribution for f in r.factors) == pytest.approx(r.score_exact, abs=1e-9)
    assert 50 + sum(r.family_contributions.values()) == pytest.approx(r.score_exact, abs=1e-9)
    # sector benchmark missing: R coverage 0.6 in every period -> 0.92 overall
    assert r.confidence == pytest.approx(0.92) and r.confidence_level is ConfidenceLevel.HIGH
    assert all(p.available for p in r.periods.values())
    assert r.calibration == "UNVALIDATED" and r.spec == "momentum-v1"
    assert all(-1.0 <= (f.normalized or 0.0) <= 1.0 for f in r.factors)


def test_downtrend_scores_down() -> None:
    r = compute_momentum(full(-0.003, vol=0.008, seed=5))
    assert r.score is not None and r.score < 45


def test_determinism(uptrend: FactorInput) -> None:
    assert compute_momentum(uptrend) == compute_momentum(uptrend)


@pytest.mark.parametrize("k", [0.01, 3.7, 1000.0])
def test_price_scale_invariance(uptrend: FactorInput, k: float) -> None:
    scaled = replace(uptrend, series=scale(dict(uptrend.series), k),
                     market_benchmark=scale(dict(uptrend.market_benchmark or {}), k))  # fmt: skip
    a, b = compute_momentum(uptrend), compute_momentum(scaled)
    assert a.score_exact == pytest.approx(b.score_exact, abs=1e-9)
    for fa, fb in zip(a.factors, b.factors, strict=True):
        assert fa.status is fb.status and fa.contribution == pytest.approx(
            fb.contribution, abs=1e-9
        )


def test_only_one_period_is_refused() -> None:
    inst = instrument_series(intraday=False)
    r = compute_momentum(make_input({Interval.D1: inst[Interval.D1]}, AS_OF))
    # daily and the weekly bars aggregated from it are available: 0.55 at most -> LOW
    assert r.confidence_level is ConfidenceLevel.LOW and r.score is not None
    hourly = instrument_series()[Interval.H1]
    r1 = compute_momentum(make_input({Interval.H1: hourly}, AS_OF))
    assert r1.score is None and r1.confidence_level is ConfidenceLevel.INSUFFICIENT
    assert "1d and 1w both unavailable" in r1.refusal_reasons
    assert r1.confidence <= 0.20 + 1e-12


def test_all_periods_missing_is_refused() -> None:
    r = compute_momentum(make_input({}, AS_OF))
    assert r.score is None and r.confidence == 0.0 and r.refusal_reasons


def test_constant_prices_are_degenerate_and_neutral() -> None:
    flat = path_from_returns([0.0] * 700, wiggle=0.0)
    s = daily_series(flat, AS_OF.date(), [1e6] * 700)
    r = compute_momentum(make_input({Interval.D1: s}, AS_OF))
    pm = [f for f in r.factors if f.name == "PM"]
    assert pm and all(f.status is FactorStatus.DEGENERATE for f in pm)
    dv = next(f for f in r.factors if f.name == "DV" and f.period is Interval.D1)
    assert dv.status is FactorStatus.OK and dv.normalized == 0.0  # C13: flat is not "down"
    # daily + weekly only (0.35 + 0.20 of the weight) with coverage 0.625: refused (< 0.40)
    assert r.score is None and r.confidence == pytest.approx(0.55 * 0.625)
    assert r.raw_composite == 0.0 and all(p.score == 0.0 for p in r.periods.values())


def test_index_without_volume_drops_volume_family_from_the_denominator() -> None:
    inst = instrument_series(asset_type=AssetType.INDEX, symbol="ZZIDX")
    r = compute_momentum(make_input(inst, AS_OF))
    d1 = r.periods[Interval.D1]
    assert d1.family_status["V"] is FactorStatus.NOT_APPLICABLE and "V" not in d1.families
    # no benchmark at all: R missing (coverage 0) but V does not count against coverage
    assert d1.coverage == pytest.approx((35 + 15 + 15) / 85)


def test_outlier_bar_lowers_quality() -> None:
    inst = instrument_series()
    bars = list(inst[Interval.D1].bars)
    j = len(bars) - 3
    b = bars[j]
    bars[j] = replace(b, close=b.close * 1.6, high=b.close * 1.61)
    nxt = bars[j + 1]
    bars[j + 1] = replace(nxt, open=nxt.open * 1.6, high=nxt.high * 1.6, low=nxt.low * 1.6,
                          close=nxt.close * 1.6)  # fmt: skip
    inst[Interval.D1] = replace(inst[Interval.D1], bars=tuple(bars))
    r = compute_momentum(make_input(inst, AS_OF))
    assert "1d:OUTLIER_BAR" in r.flags and r.periods[Interval.D1].quality.q_out == 0.8


def test_provisional_last_bar_is_ignored(uptrend: FactorInput) -> None:
    d1 = uptrend.series[Interval.D1]
    last = d1.bars[-1]
    extra = replace(last, ts=last.ts + timedelta(days=3), is_final=False, close=last.close * 2,
                    high=last.close * 2)  # fmt: skip
    series = dict(uptrend.series)
    series[Interval.D1] = replace(d1, bars=(*d1.bars, extra))
    a = compute_momentum(uptrend)
    b = compute_momentum(replace(uptrend, series=series))
    assert a.score_exact == b.score_exact


def test_as_of_timezone_does_not_matter(uptrend: FactorInput) -> None:
    dubai = replace(uptrend, as_of=uptrend.as_of.astimezone(ZoneInfo("Asia/Dubai")))
    assert compute_momentum(uptrend).score_exact == compute_momentum(dubai).score_exact


def test_stale_period_counts_as_neutral(uptrend: FactorInput) -> None:
    series = dict(uptrend.series)
    m5 = series[Interval.M5]
    series[Interval.M5] = replace(m5, bars=m5.bars[:-100])
    r = compute_momentum(replace(uptrend, series=series))
    assert not r.periods[Interval.M5].available and "5m:STALE" in r.flags
    assert r.periods[Interval.M5].score == 0.0
    assert all(f.contribution == 0.0 for f in r.factors if f.period is Interval.M5)
