"""Phase 6 final-review remediation R6-01 .. R6-09 (2026-12-03, SYNTHETIC TEST DATA). Each test
asserts the controlled behaviour that replaces a silent wrong result or an uncaught exception."""

import json
import math
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone

import pytest

from pqp.core.enums import AssetType
from pqp.valuation.bubble import bubble_analysis
from pqp.valuation.contract import Datum, FinancialPeriod, MultipleObservation, point_in_time
from pqp.valuation.dcf import DCFAssumptions, run_dcf
from pqp.valuation.dcf_engine.model import CalcStatus
from pqp.valuation.dcf_engine.model import finite as engine_finite
from pqp.valuation.dcf_engine.report import run_dcf_engine
from pqp.valuation.relative import Peer, peer_valuation
from pqp.valuation.report import backtest_record, build_report, fundamentals_quality
from pqp.valuation.scenarios import Scenario, evaluate, evaluate_set
from pqp.valuation.types import Status, ValuationStatus, finite
from tests.unit.dcf_engine import fixtures as eng
from tests.unit.phase6.fixtures import AS_OF, NORMAL, assumptions, peers, scenarios

# ---- R6-01: a negative share count never yields a (sign-flipped) OK value --------------------


@pytest.mark.parametrize(("name", "m"), [("ps", 4.0), ("ev_ebitda", 15.0), ("ev_revenue", 3.0)])
def test_r6_01_negative_shares_give_no_exit_value(name: str, m: float) -> None:
    co = replace(NORMAL, diluted=(-102.0, -102.0, -102.0), shares=(-100.0, -100.0, -100.0))
    for c in (co, replace(co, debt=1e6)):  # also negative equity: two negatives never cancel
        r = evaluate(c.view(), Scenario("BASE", None, (name, m)))
        assert r.status is Status.INSUFFICIENT_DATA and r.fair_value is None
        assert "diluted shares missing or <= 0" in r.reasons


def test_r6_01_negative_shares_give_no_peer_value() -> None:
    co = replace(NORMAL, diluted=(-102.0, -102.0, -102.0), shares=(-100.0, -100.0, -100.0),
                 debt=1e6)  # fmt: skip
    rr = peer_valuation(co.view(), peers())
    assert rr.status is not Status.OK and rr.fair_value_median is None
    assert all(i.implied_price is None for i in rr.implied.values())


# ---- R6-02: NOT_APPLICABLE carries no fair value and no verdict -------------------------------


def test_r6_02_not_applicable_view_gives_no_verdict() -> None:
    v = replace(NORMAL, asset_type=AssetType.ETF).view()
    bear, base, bull = (Scenario(n, None, ("pe", x))
                        for n, x in (("BEAR", 20.0), ("BASE", 30.0), ("BULL", 40.0)))  # fmt: skip
    rep = build_report(v, bear, base, bull)
    assert rep.status is Status.NOT_APPLICABLE
    assert rep.scenarios.base.status is Status.NOT_APPLICABLE
    assert rep.scenarios.base.fair_value is None
    assert rep.valuation_status is ValuationStatus.INSUFFICIENT_DATA
    assert rep.valuation_score is None


# ---- R6-03: an empty forecast is a controlled INVALID_INPUT, not ZeroDivisionError -------------


def test_r6_03_empty_forecast_is_controlled() -> None:
    bad = Scenario("BEAR", DCFAssumptions((), (), 0.04, 0.05, 0.1, 0.1, 0.02))
    _, m, u = scenarios()
    s = evaluate_set(NORMAL.view(), bad, m, u)
    assert s.bear.status is Status.INSUFFICIENT_DATA and s.bear.fair_value is None
    assert s.bear.dcf is not None and s.bear.dcf.status is Status.INVALID_INPUT
    rep = build_report(NORMAL.view(), bad, m, u)
    assert rep.valuation_status is ValuationStatus.INSUFFICIENT_DATA


# ---- R6-04: terminal growth <= -100% is invalid ----------------------------------------------


@pytest.mark.parametrize("g", [-1.0, -1.5, -50.0])
def test_r6_04_terminal_growth_at_or_below_minus_100pct_is_invalid(g: float) -> None:
    r = run_dcf(NORMAL.view(), assumptions(g=g))
    assert r.status is Status.INVALID_INPUT and r.fair_value_per_share is None
    assert any("<= -100%" in x for x in r.reasons)


def test_r6_04_terminal_growth_just_above_minus_100pct_still_runs() -> None:
    r = run_dcf(NORMAL.view(), assumptions(g=-0.5))
    assert r.status is Status.OK and r.pv_terminal is not None and r.pv_terminal > 0


# ---- R6-05: ints beyond the float range never raise OverflowError ------------------------------


@pytest.mark.parametrize("fn", [finite, engine_finite])
def test_r6_05_finite_rejects_huge_ints(fn: object) -> None:
    assert fn(10**300) is True  # type: ignore[operator]
    assert fn(10**400) is False and fn(-(10**400)) is False  # type: ignore[operator]


def test_r6_05_huge_int_inputs_are_controlled() -> None:
    r = run_dcf(NORMAL.view(), replace(assumptions(), wacc=10**400))
    assert r.status is Status.INVALID_INPUT
    with pytest.raises(ValueError, match="finite"):
        Datum(10**400)
    assert isinstance(Datum(10**200).value, float)  # stored as float: products overflow to inf
    inp = NORMAL.input()
    mk = dict(inp.market)
    mk["price"] = replace(mk["price"], value=10**200)
    mk["shares_outstanding"] = replace(mk["price"], value=10**200)
    v = point_in_time(replace(inp, market=mk), AS_OF)
    assert v.market_cap() == math.inf  # a float overflow (handled as NON_FINITE), not a huge int
    rep = build_report(v, *scenarios(), peers=peers())  # no OverflowError
    assert "NaN" not in json.dumps(backtest_record(rep), allow_nan=True)
    assert all(finite(x) for x in (rep.scenarios.bear.fair_value, rep.scenarios.base.fair_value))
    for kw in ({"market_price": 10**400},
               {"base": replace(eng.BASE, revenue=10**400)},
               {"base": replace(eng.BASE, other_adjustments=(("x", 10**400),))}):  # fmt: skip
        erep = run_dcf_engine(eng.dcf_input(**kw))
        assert erep.calculation_status is CalcStatus.INVALID_INPUT and erep.validation_errors


# ---- R6-06: wrong date / timezone types are rejected at construction -----------------------------


def test_r6_06_naive_or_mistyped_times_are_value_errors() -> None:
    naive = datetime(2026, 11, 1)  # noqa: DTZ001
    with pytest.raises(ValueError, match=r"Peer\.known_at"):
        Peer("ZZP", "TECH", "SAAS", "USD", {"pe": 20.0}, naive)
    with pytest.raises(ValueError, match="known_at"):
        MultipleObservation("pe", 20.0, date(2026, 10, 1), naive)
    with pytest.raises(ValueError, match="observation_date"):
        MultipleObservation("pe", 20.0, datetime(2026, 10, 1, tzinfo=UTC), None)
    with pytest.raises(ValueError, match="observation_date"):
        Datum(1.0, datetime(2026, 11, 13, 21, tzinfo=UTC))
    with pytest.raises(ValueError, match="period_end"):
        FinancialPeriod(datetime(2025, 12, 31, tzinfo=UTC), {})
    # the valid forms are still accepted
    Peer("ZZP", "TECH", "SAAS", "USD", {"pe": 20.0}, datetime(2026, 11, 1, tzinfo=UTC))
    Datum(1.0, date(2026, 11, 13), known_at=datetime(2026, 11, 13, 21, tzinfo=UTC))


# ---- R6-07: the engine report's valuation date is the UTC date -------------------------------


def test_r6_07_valuation_date_follows_the_utc_date_rule() -> None:
    va = datetime(2026, 1, 1, 2, 0, tzinfo=timezone(timedelta(hours=5)))  # 2025-12-31T21:00Z
    ts = datetime(2025, 12, 31, 20, 0, tzinfo=UTC)
    prov = replace(eng.PROV, valuation_as_of=va, financials_period_end=date(2025, 12, 31),
                   financials_published_at=ts, assumptions_as_of=ts)  # fmt: skip
    r = run_dcf_engine(eng.dcf_input(provenance=prov))
    assert r.valuation_date == "2025-12-31" and r.data_status == "PIT_COMPLETE"
    future = run_dcf_engine(eng.dcf_input(provenance=replace(prov,
                                          financials_period_end=date(2026, 1, 1))))  # fmt: skip
    assert future.data_status == "PIT_VIOLATION"  # consistent with the date shown


# ---- R6-08: share growth compares like with like --------------------------------------------


def test_r6_08_share_growth_never_mixes_diluted_and_basic() -> None:
    inp = NORMAL.input()  # basic 100, diluted 102 every year: no share change
    per = list(inp.periods)
    for i in (0, 1):  # diluted reported only in the latest year
        vals = dict(per[i].values)
        vals.pop("diluted_shares")
        per[i] = replace(per[i], values=vals)
    v = point_in_time(replace(inp, periods=per), AS_OF)
    assert v.share_growth() == pytest.approx(0.0)
    dil = [c.value for c in bubble_analysis(v).components if c.name == "dilution"]
    assert dil == [pytest.approx(0.0)]
    assert fundamentals_quality(v).components["dilution"] == pytest.approx(
        fundamentals_quality(NORMAL.view()).components["dilution"])  # fmt: skip
    assert NORMAL.view().share_growth() == pytest.approx(0.0)  # diluted vs diluted


# ---- R6-09: a malformed scenario year is a validation error --------------------------------


@pytest.mark.parametrize("item", [None, 0.1, "year"])
def test_r6_09_malformed_year_is_invalid_input(item: object) -> None:
    sc = list(eng.four())
    sc[1] = replace(sc[1], years=(item,) * 5)  # type: ignore[arg-type]
    r = run_dcf_engine(eng.dcf_input(scenarios=tuple(sc)))
    assert r.calculation_status is CalcStatus.INVALID_INPUT
    assert any("must be YearDrivers" in e for e in r.validation_errors)
