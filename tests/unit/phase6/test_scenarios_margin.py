"""Phase 6 Bull / Base / Bear scenarios and margin of safety (SYNTHETIC TEST DATA only)."""

from dataclasses import replace

import pytest

from pqp.valuation.dcf import DCFAssumptions
from pqp.valuation.scenarios import (
    Scenario,
    ScenarioResult,
    ScenarioSet,
    evaluate,
    evaluate_set,
    margin_of_safety,
)
from pqp.valuation.types import Status, ValuationStatus
from tests.unit.phase6.fixtures import NORMAL, assumptions, scenarios


def test_three_independent_scenarios_in_order() -> None:
    s = evaluate_set(NORMAL.view(), *scenarios())
    assert s.result_order_ok is True and s.assumption_flags == ()
    for r in (s.bear, s.base, s.bull):
        assert r.status is Status.OK and r.fair_value is not None
        assert {"revenue_growth", "operating_margin", "wacc", "terminal_growth"} <= set(
            r.assumptions)  # fmt: skip
        assert r.key_risks and 0 < r.data_completeness <= 1 and r.confidence <= 0.5


def test_changing_bull_does_not_change_base() -> None:
    bear, base, bull = scenarios()
    s1 = evaluate_set(NORMAL.view(), bear, base, bull)
    bull2 = replace(bull, dcf=assumptions(growth=0.25, margin=0.35, wacc=0.08))
    s2 = evaluate_set(NORMAL.view(), bear, base, bull2)
    assert s1.base == s2.base and s1.bear == s2.bear and s1.bull != s2.bull


def test_exit_multiple_method_reported_separately() -> None:
    s = evaluate_set(NORMAL.view(), *scenarios(exit_multiples=(10.0, 14.0, 18.0)))
    m = s.base.methods
    assert set(m) == {"dcf", "multiple:ev_ebitda"}
    assert s.base.fair_value == pytest.approx(sum(m.values()) / 2)  # type: ignore[arg-type]


def test_assumption_order_violation_flagged() -> None:
    bear, base, bull = scenarios()
    bad_bear = replace(bear, dcf=assumptions(growth=0.20, margin=0.30, wacc=0.07, g=0.03))
    s = evaluate_set(NORMAL.view(), bad_bear, base, bull)
    assert {"ASSUMPTION_ORDER:revenue_growth", "ASSUMPTION_ORDER:operating_margin",
            "ASSUMPTION_ORDER:wacc"} <= set(s.assumption_flags)  # fmt: skip
    assert s.result_order_ok is False and "RESULT_ORDER_VIOLATION" in s.assumption_flags


def test_identical_scenarios_flagged() -> None:
    a = Scenario("BEAR", assumptions())
    s = evaluate_set(NORMAL.view(), a, replace(a, name="BASE"), replace(a, name="BULL"))
    assert "SCENARIOS_IDENTICAL" in s.assumption_flags


def test_scenario_names_must_be_bear_base_bull() -> None:
    bear, base, bull = scenarios()
    with pytest.raises(ValueError):
        evaluate_set(NORMAL.view(), bull, base, bear)


def test_insufficient_data_scenario() -> None:
    v = NORMAL.view()
    thin = replace(v, current={k: x for k, x in v.current.items() if k != "revenue"})
    r = evaluate(thin, scenarios()[1])
    assert r.status is Status.INSUFFICIENT_DATA and r.fair_value is None
    assert any("missing inputs" in x for x in r.reasons)


def _set(bear: float | None, base: float | None, bull: float | None,
         order: bool | None = True) -> ScenarioSet:  # fmt: skip
    def res(name: str, v: float | None) -> ScenarioResult:
        return ScenarioResult(name, Status.OK if v else Status.INSUFFICIENT_DATA, v, {}, None,
                              {}, (), 1.0, 0.5, ())  # fmt: skip

    return ScenarioSet(res("BEAR", bear), res("BASE", base), res("BULL", bull), (), order)


@pytest.mark.parametrize(
    "price,status",
    [(70.0, ValuationStatus.UNDERVALUED), (80.0, ValuationStatus.UNDERVALUED),
     (80.1, ValuationStatus.FAIRLY_VALUED), (115.0, ValuationStatus.FAIRLY_VALUED),
     (116.0, ValuationStatus.OVERVALUED), (150.0, ValuationStatus.OVERVALUED),
     (151.0, ValuationStatus.SEVERELY_OVERVALUED)],
)  # fmt: skip
def test_margin_of_safety_bands(price: float, status: ValuationStatus) -> None:
    m = margin_of_safety(price, _set(60.0, 100.0, 150.0))
    assert m.status is status
    assert m.margin_of_safety == pytest.approx((100 - price) / 100)
    assert m.upside_to_base == pytest.approx(100 / price - 1)
    assert m.downside_to_bear == pytest.approx(60 / price - 1)
    assert m.calibration == "UNVALIDATED"


@pytest.mark.parametrize("args,price", [((None, 100.0, 150.0), 90.0), ((60.0, 100.0, 150.0), None),
                                        ((60.0, -5.0, 150.0), 90.0)])  # fmt: skip
def test_margin_insufficient_data(args: tuple[float | None, ...], price: float | None) -> None:
    m = margin_of_safety(price, _set(*args))  # type: ignore[arg-type]
    assert m.status is ValuationStatus.INSUFFICIENT_DATA and m.margin_of_safety is None


def test_out_of_order_scenarios_give_no_verdict() -> None:
    m = margin_of_safety(90.0, _set(120.0, 100.0, 150.0, order=False))
    assert m.status is ValuationStatus.INSUFFICIENT_DATA and "out of order" in m.reason


def test_dcf_failure_in_one_scenario_is_reported() -> None:
    bear, base, bull = scenarios()
    broken = replace(bear, dcf=DCFAssumptions((0.0,), (0.2,), 0.04, 0.05, 0.1, 0.05, 0.06))
    s = evaluate_set(NORMAL.view(), broken, base, bull)
    assert s.bear.status is Status.INSUFFICIENT_DATA and s.result_order_ok is None
    assert any("INVALID_INPUT" in x for x in s.bear.reasons)
    assert margin_of_safety(40.0, s).status is ValuationStatus.INSUFFICIENT_DATA
