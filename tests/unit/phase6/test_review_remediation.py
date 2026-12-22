"""Phase 6 review remediation: regression tests for the two P1 findings (SYNTHETIC TEST DATA).

P1-A  Datum.observation_date after as_of must be excluded as FUTURE for every Datum (financial
      and market), independently of FinancialPeriod.period_end, and must not reach derived
      metrics or valuations.
P1-B  NaN / +Infinity / -Infinity must be rejected before any valuation arithmetic (never
      zeroed, never reported as a valid result).
"""

import math
from dataclasses import replace
from datetime import date, timedelta

import pytest

from pqp.valuation.bubble import SupportEvidence, bubble_analysis
from pqp.valuation.contract import (
    Datum,
    FinancialPeriod,
    MultipleObservation,
    ValuationInput,
    point_in_time,
)
from pqp.valuation.dcf import DCFAssumptions, run_dcf, sensitivity
from pqp.valuation.relative import Peer, company_multiples, history_percentile, peer_valuation
from pqp.valuation.report import backtest_record, build_report, model_agreement
from pqp.valuation.scenarios import (
    Scenario,
    ScenarioResult,
    ScenarioSet,
    evaluate,
    margin_of_safety,
)
from pqp.valuation.types import PitStatus, Status, ValuationStatus, finite
from tests.unit.phase6.fixtures import (
    AS_OF,
    FY,
    NORMAL,
    SRC,
    assumptions,
    history,
    peers,
    scenarios,
)

NON_FINITE = [math.nan, math.inf, -math.inf]
TODAY = AS_OF.date()
FILED = AS_OF - timedelta(days=200)  # published / known well before as_of


def obs(value: float, observation_date: date) -> Datum:
    """A datum whose publication timestamps are fine but whose observation date may not be."""
    return Datum(value, observation_date, FILED, FILED + timedelta(hours=1), "v1", SRC, FILED,
                 "VALID")  # fmt: skip


def with_fields(period_index: int = 2, market: dict[str, Datum] | None = None,
                **vals: Datum) -> ValuationInput:  # fmt: skip
    inp = NORMAL.input()
    periods = list(inp.periods)
    p = periods[period_index]
    periods[period_index] = FinancialPeriod(p.period_end, {**p.values, **vals}, p.label)
    return replace(inp, periods=periods, market={**inp.market, **(market or {})})


# ==== P1-A: observation_date ====================================================================


def test_financial_datum_observed_after_as_of_is_excluded() -> None:
    v = point_in_time(with_fields(cash=obs(9999.0, TODAY + timedelta(days=1))), AS_OF)
    assert v.cur("cash") is None
    assert any(e.field == "cash" and e.reason == "FUTURE" for e in v.excluded)


def test_market_datum_observed_after_as_of_is_excluded() -> None:
    v = point_in_time(with_fields(market={"price": obs(41.0, TODAY + timedelta(days=3))}), AS_OF)
    assert v.mkt("price") is None
    assert any(e.field == "market:price" and e.reason == "FUTURE" for e in v.excluded)


def test_period_end_ok_but_field_observation_date_future() -> None:
    """FY2025 (period_end 2025-12-31) is fine; one of its fields claims a later observation."""
    inp = with_fields(total_debt=obs(200.0, date(2026, 12, 1)))
    assert inp.periods[2].period_end < TODAY
    v = point_in_time(inp, AS_OF)
    assert v.current_period == "FY2025" and v.cur("revenue") == 1210.0
    assert v.cur("total_debt") is None and v.net_debt() is None


@pytest.mark.parametrize("delta,used", [(0, True), (-1, True), (-400, True), (1, False)])
def test_observation_date_boundaries(delta: int, used: bool) -> None:
    v = point_in_time(with_fields(cash=obs(300.0, TODAY + timedelta(days=delta))), AS_OF)
    assert (v.cur("cash") == 300.0) is used


def test_excluded_fields_never_reach_derived_metrics() -> None:
    fut = TODAY + timedelta(days=30)
    inp = with_fields(free_cash_flow=obs(1.0, fut), operating_cash_flow=obs(1.0, fut),
                      ebit=obs(1.0, fut), operating_income=obs(1.0, fut),
                      market={"enterprise_value": obs(1e9, fut),
                              "market_cap": obs(1e9, fut)})  # fmt: skip
    v = point_in_time(inp, AS_OF)
    assert v.fcf() is None  # neither FCF nor its components
    assert v.margin("operating") is None and v.ebit() is None
    assert v.enterprise_value() == pytest.approx(40.0 * 100 - 100.0)  # not the future 1e9
    assert v.market_cap() == pytest.approx(4000.0)
    prev_future = with_fields(1, revenue=obs(1100.0, fut))
    vp = point_in_time(prev_future, AS_OF)
    assert vp.growth("revenue") is None  # previous revenue excluded -> no growth


def test_excluded_fields_never_reach_valuation() -> None:
    fut = TODAY + timedelta(days=30)
    v = point_in_time(with_fields(cash=obs(300.0, fut)), AS_OF)
    r = run_dcf(v, assumptions())
    assert r.status is Status.MISSING and "cash" in r.missing
    vp = point_in_time(with_fields(market={"price": obs(40.0, fut)}), AS_OF)
    rep = build_report(vp, *scenarios())
    assert rep.valuation_status is ValuationStatus.INSUFFICIENT_DATA
    assert company_multiples(vp)["pe"].status is Status.MISSING


def test_current_mode_also_excludes_future_observations() -> None:
    v = point_in_time(with_fields(cash=obs(300.0, TODAY + timedelta(days=1))), AS_OF, "CURRENT")
    assert v.cur("cash") is None


def test_legitimate_history_unchanged() -> None:
    for mode in ("HISTORICAL", "CURRENT"):
        v = NORMAL.view(mode=mode)
        assert v.pit_status is PitStatus.COMPLETE and v.excluded == ()
        assert v.cur("revenue") == 1210.0 and v.prev("revenue") == 1100.0
        assert v.mkt("price") == 40.0 and v.mkt("price_1y_ago") == 36.0
        r = run_dcf(v, assumptions())
        assert r.status is Status.OK and r.fair_value_per_share == pytest.approx(34.2088, abs=1e-3)


# ==== P1-B: non-finite numbers ==================================================================


@pytest.mark.parametrize("bad", NON_FINITE)
def test_datum_rejects_non_finite(bad: float) -> None:
    with pytest.raises(ValueError, match="finite"):
        Datum(bad, FY[2], FILED, FILED)
    assert Datum(1.5, FY[2], FILED, FILED).value == 1.5


def test_bypassed_non_finite_datum_is_excluded_not_used() -> None:
    d = Datum(300.0, FY[2], FILED, FILED)
    object.__setattr__(d, "value", math.nan)  # simulate a value that bypassed construction
    v = point_in_time(with_fields(cash=d), AS_OF)
    assert v.cur("cash") is None
    assert any(e.field == "cash" and e.reason == "NON_FINITE" for e in v.excluded)


DCF_FIELDS = ["da_pct_revenue", "capex_pct_revenue", "nwc_pct_incremental_revenue", "wacc",
              "terminal_growth", "tax_rate"]  # fmt: skip


@pytest.mark.parametrize("bad", NON_FINITE)
@pytest.mark.parametrize("field", DCF_FIELDS)
def test_dcf_scalar_non_finite_is_invalid(field: str, bad: float) -> None:
    r = run_dcf(NORMAL.view(), replace(assumptions(), **{field: bad}))  # type: ignore[arg-type]
    assert r.status is Status.INVALID_INPUT and r.fair_value_per_share is None
    assert any(field in x for x in r.reasons)


@pytest.mark.parametrize("bad", NON_FINITE)
@pytest.mark.parametrize("field", ["revenue_growth", "operating_margin"])
def test_dcf_path_element_non_finite_is_invalid(field: str, bad: float) -> None:
    a = assumptions()
    path = list(getattr(a, field))
    path[2] = bad
    r = run_dcf(NORMAL.view(), replace(a, **{field: tuple(path)}))  # type: ignore[arg-type]
    assert r.status is Status.INVALID_INPUT and f"{field}[2]" in r.reasons[0]


def test_dcf_overflow_never_ok_with_non_finite_value() -> None:
    huge = DCFAssumptions((1e200,) * 5, (0.2,) * 5, 0.04, 0.05, 0.1, 0.09, 0.02)
    r = run_dcf(NORMAL.view(), huge)
    assert r.status is not Status.OK and r.fair_value_per_share is None
    for x in (r.enterprise_value, r.equity_value, r.pv_forecast, r.pv_terminal):
        assert x is None or finite(x)


def test_dcf_finite_inputs_still_ok() -> None:
    r = run_dcf(NORMAL.view(), assumptions())
    assert r.status is Status.OK and finite(r.fair_value_per_share)


def test_sensitivity_grid_has_no_non_finite_values() -> None:
    s = sensitivity(NORMAL.view(), assumptions(), [0.08, math.nan, 0.10, math.inf],
                    [0.02, math.nan, -math.inf])  # fmt: skip
    for row, stats in zip(s.values, s.statuses, strict=True):
        for v, st in zip(row, stats, strict=True):
            assert v is None or finite(v)
            assert (st is Status.OK) == (v is not None)
    assert s.values[0][0] is not None and s.statuses[1][0] is Status.INVALID_INPUT


@pytest.mark.parametrize("bad", NON_FINITE)
def test_peer_rejects_non_finite_multiples(bad: float) -> None:
    with pytest.raises(ValueError, match="finite"):
        Peer("ZZP", "SOFTWARE", "SUBSCRIPTION", "USD", {"pe": bad}, AS_OF)
    assert Peer("ZZP", "SOFTWARE", "SUBSCRIPTION", "USD", {"pe": 20.0}, AS_OF).multiples["pe"] == 20


def test_relative_never_uses_infinite_peer_multiple() -> None:
    ps = peers()
    object.__setattr__(ps[0], "multiples", {**ps[0].multiples, "ev_ebitda": math.inf})
    object.__setattr__(ps[1], "multiples", {**ps[1].multiples, "ev_ebitda": math.nan})
    r = peer_valuation(NORMAL.view(), ps)
    ev = r.implied["ev_ebitda"]
    assert ev.status is Status.MISSING and len(ev.peers_used) == 2  # 2 finite peers < 3
    assert all(i.implied_price is None or finite(i.implied_price) for i in r.implied.values())


def test_relative_overflowing_ratio_is_invalid_not_ok() -> None:
    v = replace(NORMAL, price=1e307).view()
    m = company_multiples(v)
    for k, mult in m.items():
        assert mult.value is None or finite(mult.value), k
    assert m["ps"].status is Status.INVALID_INPUT  # market cap overflows to infinity


@pytest.mark.parametrize("bad", NON_FINITE)
def test_multiple_observation_rejects_non_finite(bad: float) -> None:
    with pytest.raises(ValueError, match="finite"):
        MultipleObservation("pe", bad, date(2026, 1, 1), FILED)


def test_history_percentile_ignores_non_finite_points() -> None:
    hist = list(history("pe", [10.0 + i for i in range(20)]))
    object.__setattr__(hist[0], "value", math.inf)
    v = replace(NORMAL, history=tuple(hist)).view()
    hp = history_percentile(v, "pe", 15.0)
    assert hp.status is Status.MISSING and hp.observations == 19  # inf dropped -> 19 < 20
    assert history_percentile(v, "pe", math.nan).status is Status.MISSING


@pytest.mark.parametrize("bad", NON_FINITE)
def test_support_evidence_rejects_non_finite(bad: float) -> None:
    with pytest.raises(ValueError):
        SupportEvidence("MOAT", bad, "CONFIRMED_FACT", "x")
    assert SupportEvidence("MOAT", 0.7, "CONFIRMED_FACT", "x").strength == 0.7


def test_bubble_score_and_components_always_finite() -> None:
    for co in (NORMAL, replace(NORMAL, price=1e307), replace(NORMAL, price=1e-300)):
        b = bubble_analysis(co.view())
        assert b.bubble_risk_score is None or finite(b.bubble_risk_score)
        assert all(c.value is None or finite(c.value) for c in b.components)
        assert finite(b.support) and finite(b.coverage) and finite(b.confidence)


def _set(vals: tuple[float, float, float]) -> ScenarioSet:
    def res(name: str, v: float) -> ScenarioResult:
        return ScenarioResult(name, Status.OK, v, {}, None, {}, (), 1.0, 0.5, ())

    return ScenarioSet(res("BEAR", vals[0]), res("BASE", vals[1]), res("BULL", vals[2]), (), True)


@pytest.mark.parametrize("bad", NON_FINITE)
def test_margin_of_safety_rejects_non_finite(bad: float) -> None:
    assert margin_of_safety(bad, _set((60.0, 100.0, 150.0))).status is (
        ValuationStatus.INSUFFICIENT_DATA)  # fmt: skip
    assert margin_of_safety(90.0, _set((60.0, 100.0, bad))).status is (
        ValuationStatus.INSUFFICIENT_DATA)  # fmt: skip
    assert margin_of_safety(90.0, _set((60.0, 100.0, 150.0))).status is (
        ValuationStatus.FAIRLY_VALUED)  # fmt: skip


@pytest.mark.parametrize("bad", NON_FINITE)
def test_exit_multiple_non_finite_not_used(bad: float) -> None:
    r = evaluate(NORMAL.view(), Scenario("BASE", None, ("ev_ebitda", bad)))
    assert r.status is Status.INSUFFICIENT_DATA and r.fair_value is None
    assert any("finite" in x for x in r.reasons)


def test_model_agreement_ignores_non_finite() -> None:
    a = model_agreement({"a": 10.0, "b": math.nan, "c": math.inf, "d": 11.0}, math.nan)
    assert set(a.method_values) == {"a", "d"} and finite(a.agreement)
    assert a.direction_conflict is False


def test_report_never_marks_non_finite_valuation_as_valid() -> None:
    huge = Scenario("BASE", DCFAssumptions((1e200,) * 5, (0.2,) * 5, 0.04, 0.05, 0.1, 0.09, 0.02))
    bear, _, bull = scenarios()
    r = build_report(NORMAL.view(), bear, huge, bull)
    assert r.status is Status.INSUFFICIENT_DATA
    assert r.valuation_status is ValuationStatus.INSUFFICIENT_DATA and r.valuation_score is None
    for k, v in backtest_record(r).items():
        assert not isinstance(v, float) or finite(v), k
    ok = build_report(NORMAL.view(), *scenarios())
    assert ok.status is Status.OK
    assert all(not isinstance(v, float) or finite(v) for v in backtest_record(ok).values())
