"""R5-06 (2026-12-03): a frozen price feed must not get a normal Entry Safety result, and every
refusal states why (STALE / INSUFFICIENT_DATA / INVALID_INPUT). SYNTHETIC TEST DATA."""

from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from pqp.core.enums import Interval, PriceAdjustment
from pqp.factors.entry_safety import FROZEN_SESSIONS, compute_entry_safety, frozen_run
from pqp.factors.momentum import compute_momentum
from pqp.factors.types import PriceSeries, SafetyResult
from tests.unit.factors.synthetic import (
    AS_OF,
    AS_OF_DAY,
    daily_series,
    instrument_series,
    make_input,
    path_from_returns,
    random_returns,
)


def series(returns: list[float], wiggle: float = 0.004, **kw: Any) -> PriceSeries:
    return daily_series(path_from_returns(returns, wiggle=wiggle), AS_OF_DAY, **kw)


def safety(returns: list[float], **kw: Any) -> SafetyResult:
    return compute_entry_safety(make_input({Interval.D1: series(returns, **kw)}, AS_OF))


def test_frozen_run_counts_identical_closes_at_the_end() -> None:
    assert frozen_run([1.0]) == 1
    assert frozen_run([1.0, 2.0, 2.0, 2.0]) == 3
    assert frozen_run([2.0, 2.0, 1.0]) == 1
    assert frozen_run([5.0] * 7) == 7


def test_a_completely_frozen_series_is_stale_not_acceptable() -> None:
    """Historical comparison: before R5-06 this input scored 62.0 / ACCEPTABLE / HIGH."""
    r = safety([0.0] * 700, wiggle=0.0)
    assert r.score is None and r.grade is None and r.state is None
    assert r.data_status == "STALE" and "PRICE_FROZEN" in r.flags
    assert r.confidence_level.value == "INSUFFICIENT"
    assert any("price frozen" in x for x in r.refusal_reasons)


@pytest.mark.parametrize(("flat", "frozen"), [(FROZEN_SESSIONS - 1, False), (FROZEN_SESSIONS, True),
                                              (FROZEN_SESSIONS + 30, True)])  # fmt: skip
def test_boundary_of_the_frozen_tail(flat: int, frozen: bool) -> None:
    moving = random_returns(400, 0.0005, 0.012, seed=7)
    r = safety(moving + [0.0] * (flat - 1))  # flat-1 zero returns -> `flat` identical closes
    assert (r.data_status == "STALE") is frozen
    assert ("PRICE_FROZEN" in r.flags) is frozen
    if not frozen:
        assert r.data_status == "OK" and r.score is not None


def test_a_normal_series_is_unchanged_by_the_check() -> None:
    r = safety(random_returns(400, 0.0005, 0.012, seed=3))
    assert r.data_status == "OK" and r.score is not None and "PRICE_FROZEN" not in r.flags


def test_refusal_statuses_are_distinguished() -> None:
    short = safety(random_returns(100, 0.0005, 0.012, seed=1))
    assert short.score is None and short.data_status == "INSUFFICIENT_DATA"
    basis = safety(random_returns(400, 0.0005, 0.012, seed=1), basis=PriceAdjustment.NONE)
    assert basis.score is None and basis.data_status == "INVALID_INPUT"
    s = series(random_returns(400, 0.0005, 0.012, seed=1))
    old = compute_entry_safety(make_input({Interval.D1: s}, AS_OF + timedelta(days=30)))
    assert old.score is None and old.data_status == "STALE"


@pytest.mark.parametrize(
    ("drift", "vol", "seed", "safety_score", "momentum_score"),
    [(0.0008, 0.012, 1, 25.0, 46.06), (-0.001, 0.02, 2, 70.0, 54.73),
     (0.002, 0.008, 3, 63.61, 60.8), (0.0, 0.015, 4, 40.0, 54.93)],
)  # fmt: skip
def test_historical_comparison_normal_data_scores_are_unchanged(
    drift: float, vol: float, seed: int, safety_score: float, momentum_score: float
) -> None:
    """Expected values were computed with the PRE-R5-06 factors package (2026-12-03): the check
    changes nothing for moving prices and no other factor formula."""
    i = make_input(instrument_series(drift, vol, seed), AS_OF)
    assert compute_entry_safety(i).score == safety_score
    assert compute_momentum(i).score == momentum_score


def test_low_confidence_refusal_reports_insufficient_data() -> None:
    """The third refusal path (confidence below the threshold) is never reported as OK."""
    from pqp.factors.params import ENTRY_SAFETY_V1, ConfidenceParams

    strict = replace(ENTRY_SAFETY_V1, confidence=ConfidenceParams(0.9999, 0.9998, 0.9997))
    i = make_input(instrument_series(0.0008, 0.012, 1), AS_OF)
    r = compute_entry_safety(i, strict)
    assert r.score is None and r.data_status == "INSUFFICIENT_DATA"
    assert any(x.startswith("confidence") for x in r.refusal_reasons)
