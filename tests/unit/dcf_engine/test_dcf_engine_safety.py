"""DCF engine numerical safety and input validation (SYNTHETIC TEST DATA).

Missing / invalid / NaN / Inf inputs, overflow, invalid WACC, WACC <= g, invalid multiple, share
count and price, NOT_MEANINGFUL results and invalid-scenario propagation. A bad input is always an
explicit status with a reason - never a silent default, clip, zero or neutral value.
"""

import math
from dataclasses import replace
from typing import Any

import pytest

from pqp.valuation.dcf_engine.model import CalcStatus, SteadyState
from pqp.valuation.dcf_engine.report import report_to_dict, report_to_json, run_dcf_engine
from pqp.valuation.dcf_engine.valuation import value_scenario
from tests.unit.dcf_engine.fixtures import BASE, WACC, dcf_input, four, scenario

BAD = [math.nan, math.inf, -math.inf]


def non_finite_paths(x: Any, path: str = "r") -> list[str]:
    if isinstance(x, float):
        return [] if math.isfinite(x) else [path]
    if isinstance(x, dict):
        return [p for k, v in x.items() for p in non_finite_paths(v, f"{path}.{k}")]
    if isinstance(x, list):
        return [p for i, v in enumerate(x) for p in non_finite_paths(v, f"{path}[{i}]")]
    return []


def invalid(v: Any, needle: str) -> None:
    assert v.status is CalcStatus.INVALID_INPUT and v.gordon is None and v.exit_multiple is None
    assert any(needle in e for e in v.errors), v.errors


# ---- 20 missing input --------------------------------------------------------------------------


def test_missing_inputs_are_reported_never_defaulted() -> None:
    s = scenario()
    invalid(value_scenario(BASE, replace(s, terminal_growth=None)), "terminal_growth: MISSING")  # type: ignore[arg-type]
    invalid(value_scenario(BASE, replace(s, wacc=replace(WACC, beta=None))), "beta: MISSING")  # type: ignore[arg-type]
    invalid(value_scenario(BASE, replace(s, years=s.years[:4])), "exactly 5 explicit years")
    invalid(value_scenario(BASE, replace(s, annual_dilution=())), "use 0.0 explicitly")
    y = replace(s.years[0], tax_rate=None)  # type: ignore[arg-type]
    invalid(value_scenario(BASE, replace(s, years=(y, *s.years[1:]))), "year1.tax_rate: MISSING")
    r = run_dcf_engine(dcf_input(base=replace(BASE, cash=None)))  # type: ignore[arg-type]
    assert r.calculation_status is CalcStatus.INVALID_INPUT
    assert "base.cash: MISSING" in r.validation_errors
    assert all(sv.status is CalcStatus.INVALID_INPUT for sv in r.scenarios)


def test_missing_exit_multiple_runs_gordon_only_and_is_partial() -> None:
    v = value_scenario(BASE, scenario(multiple=None))
    assert v.status is CalcStatus.PARTIAL and v.gordon is not None and v.exit_multiple is not None
    assert v.gordon.status is CalcStatus.OK and v.exit_multiple.status is CalcStatus.MISSING
    assert v.exit_multiple.enterprise_value is None and "no default" in v.exit_multiple.reason


def test_missing_scenario_makes_the_report_invalid() -> None:
    r = run_dcf_engine(dcf_input(scenarios=four()[:3]))
    assert r.calculation_status is CalcStatus.INVALID_INPUT
    assert any("EXTREME_BEAR must appear exactly once (found 0)" in e for e in r.validation_errors)
    dup = run_dcf_engine(dcf_input(scenarios=(*four(), four()[1])))
    assert any("BASE must appear exactly once (found 2)" in e for e in dup.validation_errors)


# ---- 21-23 invalid / NaN / Inf -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("field", "value", "needle"),
    [
        ("operating_margin", 1.5, "operating_margin: 1.5 above"),
        ("tax_rate", -0.1, "tax_rate: -0.1 below"),
        ("revenue_growth", -0.95, "revenue_growth: -0.95 below"),
        ("capex_pct_revenue", 1.2, "capex_pct_revenue: 1.2 above"),
    ],
)
def test_out_of_range_drivers_are_invalid(field: str, value: float, needle: str) -> None:
    s = scenario()
    y = replace(s.years[2], **{field: value})
    invalid(value_scenario(BASE, replace(s, years=(*s.years[:2], y, *s.years[3:]))), needle)


@pytest.mark.parametrize("bad", BAD)
def test_nan_and_inf_are_rejected_everywhere(bad: float) -> None:
    s = scenario()
    cases = [
        replace(s, years=(replace(s.years[0], revenue_growth=bad), *s.years[1:])),
        replace(s, steady=replace(s.steady, operating_margin=bad)),
        replace(s, wacc=replace(WACC, risk_free_rate=bad)),
        replace(s, wacc=replace(WACC, equity_value=bad)),
        replace(s, terminal_growth=bad),
        replace(s, exit_multiple=bad),
        replace(s, annual_dilution=(bad,) + (0.0,) * 9),
    ]
    for c in cases:
        invalid(value_scenario(BASE, c), "not a finite number")
    for base in (replace(BASE, revenue=bad), replace(BASE, debt=bad),
                 replace(BASE, other_adjustments=(("x", bad),))):  # fmt: skip
        r = run_dcf_engine(dcf_input(base=base))
        assert r.calculation_status is CalcStatus.INVALID_INPUT
        assert any("not a finite number" in e for e in r.validation_errors)
        assert non_finite_paths(report_to_dict(r)) == []
    invalid(value_scenario(BASE, s, price=bad), "market_price: not a finite number")


# ---- 24 overflow -------------------------------------------------------------------------------


def test_forecast_overflow_is_invalid_not_inf() -> None:
    huge = replace(BASE, revenue=1e306, net_working_capital=0.0)
    v = value_scenario(huge, scenario(growth=(2.0,) * 5))
    invalid(v, "revenue not finite")  # caught where it happens, in the forecast itself
    r = run_dcf_engine(dcf_input(base=huge, scenarios=tuple(replace(s, years=tuple(
        replace(y, revenue_growth=2.0) for y in s.years)) for s in four())))  # fmt: skip
    assert r.calculation_status is CalcStatus.INVALID_INPUT
    assert non_finite_paths(report_to_dict(r)) == []
    report_to_json(r)  # allow_nan=False: would raise if any NaN / Infinity survived


def test_terminal_value_and_bridge_overflow_is_invalid() -> None:
    big = replace(BASE, revenue=1e307, net_working_capital=1e306)  # EBITDA_10 x 99 > float max
    invalid(
        value_scenario(big, scenario(multiple=99.0, growth=(0.0,) * 5)),
        "exit-multiple terminal value not finite",
    )
    v = value_scenario(replace(BASE, other_adjustments=(("a", 1e308), ("b", 1e308))), scenario())
    invalid(v, "equity bridge not finite")


# ---- 25-26 WACC --------------------------------------------------------------------------------


def test_invalid_wacc_is_never_replaced_by_a_default() -> None:
    hot = replace(WACC, risk_free_rate=0.25, beta=5.0, equity_risk_premium=0.25)
    invalid(value_scenario(BASE, scenario(wacc=hot)), "outside (0.0, 0.5]")
    neg = replace(WACC, risk_free_rate=-0.05, beta=-1.0, equity_risk_premium=0.1, debt_value=0.0)
    invalid(value_scenario(BASE, scenario(wacc=neg)), "outside (0.0, 0.5]")
    invalid(value_scenario(BASE, scenario(wacc=replace(WACC, equity_value=0.0))),
            "equity_value: 0.0 below (0.0")  # fmt: skip
    for w in (0.0, -0.01, 0.6):
        invalid(value_scenario(BASE, scenario(), wacc_override=w), "wacc_override")


@pytest.mark.parametrize("g", [0.09024, 0.095])
def test_wacc_must_exceed_terminal_growth(g: float) -> None:
    v = value_scenario(BASE, scenario(g=g), wacc_override=0.09024)
    invalid(v, "must be greater than terminal growth")


def test_thin_spread_is_flagged() -> None:
    v = value_scenario(BASE, scenario(g=0.085), wacc_override=0.09)
    assert v.status is CalcStatus.OK and any(f.startswith("THIN_TERMINAL_SPREAD") for f in v.flags)


# ---- 27-29 multiple, shares, price -------------------------------------------------------------


@pytest.mark.parametrize("m", [0.0, -5.0, 150.0])
def test_invalid_exit_multiple(m: float) -> None:
    invalid(value_scenario(BASE, scenario(multiple=m)), "exit_multiple")


@pytest.mark.parametrize("shares", [0.0, -100.0])
def test_zero_or_negative_shares(shares: float) -> None:
    r = run_dcf_engine(dcf_input(base=replace(BASE, shares_outstanding=shares)))
    assert r.calculation_status is CalcStatus.INVALID_INPUT
    assert any(e.startswith("base.shares_outstanding") for e in r.validation_errors)
    assert all(s.gordon is None for s in r.scenarios)


def test_dilution_cannot_wipe_out_the_share_count() -> None:
    invalid(value_scenario(BASE, scenario(dilution=-0.5)), "annual_dilution[1]")


@pytest.mark.parametrize("price", [0.0, -1.0, math.nan, math.inf])
def test_invalid_market_price(price: float) -> None:
    r = run_dcf_engine(dcf_input(market_price=price))
    assert r.calculation_status is CalcStatus.INVALID_INPUT and r.market_price is None
    assert any(e.startswith("market_price") for e in r.validation_errors)
    for s in r.scenarios:  # valuations still shown, margin of safety withheld
        assert s.gordon is not None and s.gordon.intrinsic_value_per_share is not None
        assert s.gordon.margin_of_safety is None
    assert non_finite_paths(report_to_dict(r)) == []


# ---- NOT_MEANINGFUL ----------------------------------------------------------------------------


def test_negative_equity_and_terminal_cash_flow_are_not_meaningful() -> None:
    v = value_scenario(replace(BASE, debt=1e6), scenario())
    assert v.status is CalcStatus.NOT_MEANINGFUL and v.gordon is not None
    assert v.gordon.status is CalcStatus.NOT_MEANINGFUL and v.gordon.equity_value is not None
    assert v.gordon.equity_value < 0 and v.gordon.intrinsic_value_per_share is None
    s = scenario()
    loss = replace(s, steady=SteadyState(-0.20, 0.21, 0.04, 0.05, 0.10))
    lv = value_scenario(BASE, loss)
    assert lv.gordon is not None and lv.gordon.status is CalcStatus.NOT_MEANINGFUL
    assert lv.exit_multiple is not None and lv.exit_multiple.status is CalcStatus.NOT_MEANINGFUL
    assert "terminal-year FCFF <= 0" in lv.gordon.reason and lv.gordon.terminal.value is None


# ---- 34 invalid scenario propagation -----------------------------------------------------------


def test_one_invalid_scenario_makes_the_report_invalid_without_hiding_the_others() -> None:
    bad = tuple(replace(s, terminal_growth=0.2) if s.name.value == "BEAR" else s for s in four())
    r = run_dcf_engine(dcf_input(scenarios=bad))
    assert r.calculation_status is CalcStatus.INVALID_INPUT
    by = {s.name: s.status for s in r.scenarios}
    assert by == {"BULL": CalcStatus.OK, "BASE": CalcStatus.OK, "BEAR": CalcStatus.INVALID_INPUT,
                  "EXTREME_BEAR": CalcStatus.OK}  # fmt: skip
    assert any("scenario[BEAR].terminal_growth" in e for e in r.validation_errors)
    partial = tuple(replace(s, exit_multiple=None) if s.name.value == "BULL" else s for s in four())
    assert run_dcf_engine(dcf_input(scenarios=partial)).calculation_status is CalcStatus.PARTIAL
