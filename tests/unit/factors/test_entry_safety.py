"""Step 5: Entry Safety Score (synthetic test data; expected values follow spec v1.1/v1.2)."""

import random
from dataclasses import replace
from datetime import date

import pytest

from pqp.core.enums import AssetType, Interval
from pqp.factors.entry_safety import (
    DOWN,
    MIXED,
    UP,
    Measures,
    Sub,
    classify,
    compute_entry_safety,
    finalize,
    subscores,
)
from pqp.factors.params import ENTRY_SAFETY_V1
from pqp.factors.types import FactorStatus, SafetyResult, SafetyState
from tests.unit.factors.synthetic import (
    AS_OF,
    AS_OF_DAY,
    daily_series,
    instrument_series,
    make_input,
    path_from_returns,
    random_returns,
    volumes,
)

SPEC = ENTRY_SAFETY_V1
CAPS = {s: SPEC.state_caps[s.value] for s in SafetyState}


def measures(**kw: object) -> Measures:
    base: dict[str, object] = dict(
        close=100.0, atr=2.0, dd=0.05, sma20=98.0, sma50=95.0, sma100=92.0, sma200=90.0,
        slope20=0.5, slope50=0.5, slope200=0.2, dev_atr=(1.0, 2.5, 4.0, 5.0),
        dev_pct=(0.02, 0.05, 0.09, 0.11), extension=0.6, extension_short=0.5, atr_pct=0.02,
        atr_pct_rank=0.5, rsi_d=55.0, rsi_h=55.0, ret5=0.01, ret10_z=0.5, new_high20=False,
        dvr_recent=0.5, dvr_prior=0.5, divergence=False, distribution_days=2, pullback_atr=0.5,
        pullback_bars=1, pullback_volume_low=None, new_low20=False, up_vol10=5.0,
        down_vol10=5.0, support=97.0, support_atr=1.5, trend=UP, env_market=1.0,
        env_sector=1.0, volume_applicable=True,
    )  # fmt: skip
    base.update(kw)
    return Measures(**base)  # type: ignore[arg-type]


def identity(r: SafetyResult) -> None:
    assert r.score_exact is not None
    total = 50 + sum(f.contribution for f in r.factors) + r.cap_adjustment
    assert total == pytest.approx(r.score_exact, abs=1e-9)


# ---- classification ----------------------------------------------------------------------------


VT = dict(dd=0.4, trend=DOWN, slope200=-0.5, new_low20=True)
BR = dict(trend=DOWN, ret5=0.03, close=80.0, sma50=85.0, up_vol10=3.0, down_vol10=6.0, rsi_d=50.0)


def test_overlapping_states_take_the_lowest_cap() -> None:
    assert (
        classify(measures(**VT, **{k: v for k, v in BR.items() if k != "trend"}), SPEC)
        is SafetyState.VALUE_TRAP
    )
    vt_ch = measures(dd=0.3, trend=MIXED, slope200=-0.1, new_low20=True, rsi_d=80.0)
    assert classify(vt_ch, SPEC) is SafetyState.VALUE_TRAP
    ch_pb = measures(rsi_d=50.0, pullback_atr=2.0, pullback_bars=3, pullback_volume_low=True,
                     close=98.5, extension_short=1.2)  # fmt: skip
    assert classify(replace(ch_pb, extension_short=0.5), SPEC) is SafetyState.PULLBACK
    assert classify(ch_pb, SPEC) is SafetyState.CHASE
    assert classify(measures(**BR), SPEC) is SafetyState.BEAR_RALLY
    assert classify(measures(), SPEC) is SafetyState.BASE


def test_random_measures_always_get_the_lowest_cap_state() -> None:
    rng = random.Random(20261114)
    for _ in range(10_000):
        m = measures(
            dd=rng.uniform(0, 0.6), trend=rng.choice([UP, DOWN, MIXED]),
            slope200=rng.uniform(-1, 1), slope50=rng.uniform(-1, 1), slope20=rng.uniform(-1, 1),
            new_low20=rng.random() < 0.3, distribution_days=rng.randint(0, 8),
            ret5=rng.uniform(-0.05, 0.05), close=rng.uniform(80, 120), sma50=rng.uniform(80, 120),
            sma20=rng.uniform(80, 120), up_vol10=rng.uniform(0, 10), down_vol10=rng.uniform(0, 10),
            rsi_d=rng.uniform(20, 90), extension_short=rng.uniform(-1, 2),
            support_atr=rng.choice([None, rng.uniform(0, 6)]), ret10_z=rng.uniform(-4, 4),
            pullback_atr=rng.uniform(0, 4), pullback_bars=rng.randint(0, 10),
            pullback_volume_low=rng.choice([True, False, None]), atr=rng.uniform(0.5, 4),
        )  # fmt: skip
        state = classify(m, SPEC)
        hits = [s for s in (SafetyState.VALUE_TRAP, SafetyState.BEAR_RALLY, SafetyState.CHASE,
                            SafetyState.PULLBACK) if classify_only(m, s)]  # fmt: skip
        expected = min(hits, key=lambda s: CAPS[s]) if hits else SafetyState.BASE
        assert state is expected


def classify_only(m: Measures, s: SafetyState) -> bool:
    """Whether predicate `s` holds on its own (checked by masking the stricter predicates)."""
    order = [
        SafetyState.VALUE_TRAP,
        SafetyState.BEAR_RALLY,
        SafetyState.CHASE,
        SafetyState.PULLBACK,
    ]
    masked = m
    for earlier in order[: order.index(s)]:
        masked = _disable(masked, earlier)
    return classify(masked, SPEC) is s


def _disable(m: Measures, s: SafetyState) -> Measures:
    # each change only breaks predicate s and keeps the inputs of the others
    if s is SafetyState.VALUE_TRAP:
        return replace(m, dd=0.0)
    if s is SafetyState.BEAR_RALLY:
        return replace(m, up_vol10=None) if m.trend == DOWN else m
    return replace(m, extension_short=-9.0, rsi_d=min(m.rsi_d, 75.0), support_atr=None,
                   ret10_z=-9.0) if m.trend != DOWN else m  # fmt: skip


def test_c12_long_term_extension_alone_is_not_chase() -> None:
    m = measures(extension=1.3, extension_short=0.6, dev_atr=(0.6, 2.0, 6.0, 11.1))
    assert classify(m, SPEC) is not SafetyState.CHASE
    subs = subscores(m, SafetyState.BASE, SPEC)
    assert subs["X"].value < 0.1  # the 100/200-day distance still costs points via X


# ---- sub-scores, caps and the identity --------------------------------------------------------


def test_drawdown_never_raises_the_score() -> None:
    previous = None
    for trend in (UP, MIXED, DOWN):
        for dd in [x / 100 for x in range(0, 61, 5)]:
            m = measures(dd=dd, trend=trend, slope200=-0.1 if trend == DOWN else 0.2)
            st = classify(m, SPEC)
            f = finalize(m, st, subscores(m, st, SPEC), SPEC)
            if previous is not None and previous[0] == trend:
                assert f.score <= previous[1] + 1e-12
            if trend != UP and dd > 0.25:
                assert f.score <= 50.0
            previous = (trend, f.score)


def test_cap_identity_hand_example_s_ex1b() -> None:
    values = {"X": 0.19697, "P": 1.0, "Vo": 0.575, "H": 0.393333, "Dv": 1.0, "En": 0.8, "St": 0.4}
    subs = {k: Sub(v, FactorStatus.OK, 0.6 if k == "En" else 1.0, None) for k, v in values.items()}
    f = finalize(measures(), SafetyState.CHASE, subs, SPEC)
    assert f.base == pytest.approx(59.4825, abs=1e-3) and f.score == 40.0
    assert f.binding == "STATE" and f.cap_adjustment == pytest.approx(40.0 - f.base)
    assert 50 + sum(f.contributions.values()) + f.cap_adjustment == pytest.approx(40.0, abs=1e-12)
    assert f.coverage == pytest.approx(0.96)


def test_missing_components_are_neutral_and_lower_coverage() -> None:
    m = measures(rsi_h=None, env_sector=None, rsi_d=78.0)
    subs = subscores(m, SafetyState.BASE, SPEC)
    h_d = 1 - (78 - 65) / 15
    assert subs["H"].value == pytest.approx(0.7 * h_d + 0.3 * 0.5) and subs["H"].availability == 0.7
    assert subs["En"].value == pytest.approx(0.6 * 1.0 + 0.4 * 0.5)
    assert subs["En"].availability == pytest.approx(0.6)
    f = finalize(m, SafetyState.BASE, subs, SPEC)
    assert f.coverage == pytest.approx((25 + 20 + 15 + 10 * 0.7 + 10 + 10 * 0.6 + 10) / 100)
    gone = subscores(measures(divergence=None), SafetyState.BASE, SPEC)
    assert gone["Dv"].value == 0.5 and gone["Dv"].status is FactorStatus.MISSING


def test_no_volume_instrument_drops_divergence_from_the_denominator() -> None:
    m = measures(volume_applicable=False, divergence=None, distribution_days=None)
    subs = subscores(m, SafetyState.BASE, SPEC)
    f = finalize(m, SafetyState.BASE, subs, SPEC)
    assert subs["Dv"].status is FactorStatus.NOT_APPLICABLE and "Dv" not in f.contributions
    assert sum(f.weight_share.values()) == pytest.approx(1.0)


# ---- full computation on synthetic paths -------------------------------------------------------


def run(returns: list[float], vols: list[float | None] | None = None, **kw: object) -> SafetyResult:
    s = daily_series(path_from_returns(returns, wiggle=0.004), AS_OF_DAY, vols)
    market = instrument_series(drift=0.0004, seed=77, intraday=False, symbol="ZZMKT",
                               asset_type=AssetType.ETF)  # fmt: skip
    return compute_entry_safety(make_input({Interval.D1: s}, AS_OF, market=market, **kw))  # type: ignore[arg-type]


def test_parabolic_rise_is_chase() -> None:
    r = run(random_returns(290, 0.0005, 0.01, 3) + [0.025] * 10)
    assert r.state is SafetyState.CHASE and r.score is not None and r.score <= 40
    identity(r)


def test_long_decline_with_new_lows_is_value_trap() -> None:
    r = run(random_returns(400, -0.002, 0.01, 4))
    assert r.measures["dd"] > 0.25  # type: ignore[operator]
    assert r.state is SafetyState.VALUE_TRAP and r.score is not None and r.score <= 25
    assert any("基本面未检查" in line for line in r.explanation)
    identity(r)


def test_long_term_winner_in_a_calm_pullback_is_not_chase() -> None:
    rets = [0.004 + 0.002 * ((i % 5) - 2) / 2 for i in range(395)] + [-0.006] * 5
    vols: list[float | None] = [1e6] * 395 + [6e5] * 5
    r = run(rets, vols)
    assert r.measures["extension"] > 1.0  # type: ignore[operator]  # the v1.1 rule: CHASE
    assert r.measures["extension_short"] <= 1.0  # type: ignore[operator]
    assert r.state is not SafetyState.CHASE
    identity(r)


def test_fundamentals_missing_is_flagged_not_penalised() -> None:
    r = run(random_returns(300, 0.0005, 0.01, 6))
    assert "FUNDAMENTALS_NOT_AVAILABLE" in r.flags and "SECTOR_BENCHMARK_MISSING" in r.flags
    assert sum(f.weight for f in r.factors) == pytest.approx(1.0)  # no fundamental weight
    identity(r)


def test_short_history_and_stale_daily_are_refused() -> None:
    short = run(random_returns(260, 0.0005, 0.01, 7))
    assert short.score is None and "daily history 260 < 270 sessions" in short.refusal_reasons
    old = daily_series(path_from_returns(random_returns(300, 0, 0.01, 8)), date(2026, 11, 10))
    stale = compute_entry_safety(make_input({Interval.D1: old}, AS_OF))
    assert stale.score is None and stale.refusal_reasons == ("daily data STALE",)


def test_scores_stay_within_bounds_and_are_deterministic() -> None:
    for seed in range(5):
        r1 = run(random_returns(320, 0.0, 0.02, seed), volumes(320, 1e6, seed))
        r2 = run(random_returns(320, 0.0, 0.02, seed), volumes(320, 1e6, seed))
        assert r1 == r2 and r1.score is not None and 0.0 <= r1.score <= 100.0
        identity(r1)
