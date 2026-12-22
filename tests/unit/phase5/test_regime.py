"""Phase 5-E market regime analysis (SYNTHETIC stylized scenarios, not historical data)."""

from dataclasses import replace
from datetime import date, timedelta

import pytest

from pqp.intelligence.regime import MarketInput, analyse, observe
from pqp.intelligence.replay import truncate
from tests.unit.phase5.market_synthetic import build, close_of
from tests.unit.phase5.series_helpers import with_future

SEEDS = range(1, 7)


@pytest.mark.parametrize("seed", SEEDS)
def test_bull_scenario_is_risk_on_or_trending_up(seed: int) -> None:
    r = analyse(build("BULL", seed).inp)
    assert r.primary in ("RISK_ON", "TRENDING_UP")
    assert not any(i.active for i in r.inferences if i.label in ("RISK_OFF", "TRENDING_DOWN"))


@pytest.mark.parametrize("seed", SEEDS)
def test_bear_scenario_is_risk_off_below_sma200(seed: int) -> None:
    r = analyse(build("BEAR", seed).inp)
    assert r.primary == "RISK_OFF"
    # a bear-market rally may switch TRENDING_DOWN off (20d return > 0); the index stays
    # below its SMA200 with weak structure
    assert r.value("SPX.above_sma200") == 0.0
    structure = r.value("SPX.structure")
    assert structure is not None and structure <= 0.4


@pytest.mark.parametrize("seed", SEEDS)
def test_high_vol_scenario_flags_high_volatility(seed: int) -> None:
    r = analyse(build("HIGH_VOL", seed).inp)
    assert "HIGH_VOLATILITY" in {i.label for i in r.inferences if i.active}


@pytest.mark.parametrize("seed", SEEDS)
def test_range_scenario_never_called_a_trend(seed: int) -> None:
    r = analyse(build("RANGE", seed).inp)
    assert r.primary not in ("TRENDING_UP", "TRENDING_DOWN", "RISK_ON", "RISK_OFF")


def test_observed_vs_inferred_are_labelled_and_unvalidated() -> None:
    r = analyse(build("BULL").inp)
    assert all(o.kind == "OBSERVED" for o in r.observations.values())
    assert all(i.kind == "INFERRED" for i in r.inferences)
    assert r.calibration == "UNVALIDATED" and "MODEL_UNVALIDATED" in r.flags
    assert r.coverage == 1.0
    assert r.observations["SPX.structure"].source == "SPX"


def test_missing_inputs_lower_coverage_and_block_rules() -> None:
    full = build("BULL").inp
    bare = MarketInput(full.as_of, {"SPX": full.indices["SPX"]})
    r = analyse(bare)
    assert r.observations["VIX.level"].status == "MISSING"
    assert r.observations["BREADTH.above_sma50"].status == "MISSING"
    risk_on = next(i for i in r.inferences if i.label == "RISK_ON")
    assert risk_on.active is False and risk_on.confidence < 1.0
    assert r.coverage < 0.5 and "LOW_OBSERVATION_COVERAGE" in r.flags


def test_short_history_is_insufficient_not_guessed() -> None:
    full = build("BULL").inp
    cut = truncate(full, close_of(build("BULL").days[150]))
    obs = observe(cut)
    assert obs["SPX.structure"].status == "INSUFFICIENT_HISTORY"
    assert obs["BREADTH.above_sma50"].status == "MISSING"


def test_few_members_do_not_make_breadth() -> None:
    full = build("BULL").inp
    r = observe(replace(full, members=full.members[:5]))
    assert r["BREADTH.above_sma50"].status == "MISSING"


def test_point_in_time_future_data_cannot_leak() -> None:
    m = build("CRASH_REPLAY")
    as_of = close_of(m.days[480])
    poisoned = replace(
        m.inp,
        indices={k: with_future(v, as_of, 0.5) for k, v in m.inp.indices.items()},
        vix=with_future(m.inp.vix, as_of, 3.0) if m.inp.vix else None,
        members=[with_future(s, as_of, 0.5) for s in m.inp.members],
        rates={k: [(d, x * (5 if d > as_of.date() else 1)) for d, x in v]
               for k, v in m.inp.rates.items()},
    )  # fmt: skip
    a = analyse(replace(m.inp, as_of=as_of))
    b = analyse(replace(poisoned, as_of=as_of))
    assert a.observations == b.observations and a.primary == b.primary


def test_rates_published_after_as_of_are_ignored() -> None:
    m = build("BULL")
    as_of = close_of(m.days[-10])
    rates = dict(m.inp.rates)
    rates["HY_OAS"] = [*rates["HY_OAS"], (as_of.date() + timedelta(days=1), 99.0)]
    r = observe(replace(m.inp, as_of=as_of, rates=rates))
    assert r["HY_OAS.level"].value != 99.0


def test_regime_is_deterministic() -> None:
    a, b = analyse(build("RANGE", 3).inp), analyse(build("RANGE", 3).inp)
    assert a == b


def test_dates_are_exchange_local() -> None:
    assert build("BULL").days[-1] == date(2026, 11, 13)
