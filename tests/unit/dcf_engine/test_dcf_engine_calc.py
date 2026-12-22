"""DCF engine calculations against hand-computed / closed-form values (SYNTHETIC TEST DATA).

Covers: 10-year FCFF (years 1-5 explicit, 6-10 convergence), WACC, Gordon and exit-multiple
terminal values, EV, equity bridge, per-share value, dilution / SBC, four scenarios, margin of
safety.
"""

from dataclasses import replace

import pytest

from pqp.valuation.dcf_engine.forecast import drivers_for_year, forecast
from pqp.valuation.dcf_engine.model import (
    SBC_DISCLOSURE,
    CalcStatus,
    SBCPolicy,
    ScenarioAssumptions,
    ScenarioName,
    SteadyState,
)
from pqp.valuation.dcf_engine.report import run_dcf_engine
from pqp.valuation.dcf_engine.valuation import EXIT, GORDON, value_scenario
from pqp.valuation.dcf_engine.wacc import compute_wacc
from tests.unit.dcf_engine.fixtures import BASE, WACC, dcf_input, four, scenario, years

REL = 1e-12


def flat_scenario(margin: float = 0.20, tax: float = 0.25, da: float = 0.04, capex: float = 0.06,
                  nwc: float = 0.10, multiple: float = 10.0) -> ScenarioAssumptions:  # fmt: skip
    """Zero growth, constant drivers, base NWC = nwc * revenue -> FCFF constant, dNWC = 0."""
    s = scenario(growth=(0.0,) * 5, g=0.0, multiple=multiple, dilution=0.0)
    return replace(s, years=years((0.0,) * 5, margin, tax, da, capex, nwc),
                   steady=SteadyState(margin, tax, da, capex, nwc))  # fmt: skip


FLAT_BASE = replace(BASE, revenue=1000.0, net_working_capital=100.0, other_adjustments=())


# ---- 1-3 forecast ------------------------------------------------------------------------------


def test_ten_year_fcff_matches_an_independent_computation() -> None:
    s = scenario()
    yrs, y11 = forecast(BASE, s)
    assert len(yrs) == 10 and [y.year for y in yrs] == list(range(1, 11)) and y11.year == 11
    rev, nwc = BASE.revenue, BASE.net_working_capital
    for y in yrs:
        d = drivers_for_year(s, y.year)
        rev *= 1 + d.revenue_growth
        ebit = rev * d.operating_margin
        new_nwc = rev * d.nwc_pct_revenue
        fcff = ebit * (1 - d.tax_rate) + rev * d.da_pct_revenue - rev * d.capex_pct_revenue - (
            new_nwc - nwc)  # FCFF = EBIT(1-t) + D&A - CapEx - dNWC  # fmt: skip
        nwc = new_nwc
        assert y.revenue == pytest.approx(rev, rel=REL) and y.fcff == pytest.approx(fcff, rel=REL)
        assert y.ebitda == pytest.approx(ebit + rev * d.da_pct_revenue, rel=REL)
        assert y.delta_nwc == pytest.approx(y.nwc - (yrs[y.year - 2].nwc if y.year > 1 else 100.0))


def test_years_one_to_five_use_the_explicit_drivers() -> None:
    s = scenario(growth=(0.30, 0.20, 0.10, 0.05, 0.01))
    yrs, _ = forecast(BASE, s)
    assert [y.revenue_growth for y in yrs[:5]] == [0.30, 0.20, 0.10, 0.05, 0.01]
    assert all(y.explicit for y in yrs[:5]) and not any(y.explicit for y in yrs[5:])
    custom = replace(s, years=(*s.years[:2], replace(s.years[2], operating_margin=0.05),
                               *s.years[3:]))  # fmt: skip
    assert forecast(BASE, custom)[0][2].operating_margin == 0.05  # each year independent


def test_years_six_to_ten_converge_linearly_to_the_steady_state() -> None:
    s = scenario(growth=(0.10, 0.10, 0.10, 0.10, 0.10), margin=0.30, steady_margin=0.20, g=0.02)
    yrs, y11 = forecast(BASE, s)
    growths = [y.revenue_growth for y in yrs[4:]]  # years 5..10
    assert growths == pytest.approx([0.10, 0.084, 0.068, 0.052, 0.036, 0.02])
    margins = [y.operating_margin for y in yrs[4:]]
    assert margins == pytest.approx([0.30, 0.28, 0.26, 0.24, 0.22, 0.20])
    assert y11.revenue_growth == pytest.approx(0.02) and y11.operating_margin == pytest.approx(0.20)
    assert growths != [0.10] * 6  # not a copy of the early years


def test_no_tax_credit_on_operating_losses() -> None:
    s = flat_scenario(margin=-0.05)
    yrs, _ = forecast(FLAT_BASE, s)
    assert all(y.taxes == 0.0 and y.nopat == y.ebit < 0 for y in yrs)


# ---- 4 WACC ------------------------------------------------------------------------------------


def test_wacc_capm_and_after_tax_debt() -> None:
    r = compute_wacc(WACC)
    assert r.cost_of_equity == pytest.approx(0.04 + 1.1 * 0.05)
    assert r.after_tax_cost_of_debt == pytest.approx(0.06 * (1 - 0.21))
    assert (r.equity_weight, r.debt_weight) == pytest.approx((0.9, 0.1))
    assert r.wacc == pytest.approx(0.9 * 0.095 + 0.1 * 0.0474) and r.flags == ()
    no_debt = compute_wacc(replace(WACC, debt_value=0.0))
    assert no_debt.wacc == pytest.approx(0.095) and no_debt.debt_weight == 0.0


# ---- 5-9 terminal values, EV, bridge, per share ------------------------------------------------


def test_gordon_closed_form_zero_growth_equals_perpetuity() -> None:
    w = 0.10
    v = value_scenario(FLAT_BASE, flat_scenario(), wacc_override=w)
    fcff = 1000.0 * (0.20 * (1 - 0.25) + 0.04 - 0.06)
    assert all(y.fcff == pytest.approx(fcff) for y in v.forecast)
    g = v.gordon
    assert g is not None and g.status is CalcStatus.OK
    assert g.terminal.value == pytest.approx(fcff / w) and g.terminal.year == 10
    assert g.terminal.present_value == pytest.approx(fcff / w / 1.1**10)
    assert g.enterprise_value == pytest.approx(fcff / w)  # annuity + discounted perpetuity


def test_exit_multiple_terminal_value_and_ev() -> None:
    w = 0.10
    v = value_scenario(FLAT_BASE, flat_scenario(multiple=8.0), wacc_override=w)
    fcff = 1000.0 * (0.20 * 0.75 + 0.04 - 0.06)
    ebitda = 1000.0 * (0.20 + 0.04)
    annuity = sum(1 / 1.1**t for t in range(1, 11))
    x = v.exit_multiple
    assert x is not None and x.status is CalcStatus.OK
    assert x.terminal.value == pytest.approx(ebitda * 8.0)
    assert x.terminal.driver == pytest.approx(ebitda)
    assert x.pv_forecast_fcff == pytest.approx(fcff * annuity)
    assert x.enterprise_value == pytest.approx(fcff * annuity + ebitda * 8.0 / 1.1**10)
    assert x.enterprise_value is not None
    assert x.terminal_share_of_ev == pytest.approx(ebitda * 8.0 / 1.1**10 / x.enterprise_value)
    assert v.gordon is not None and x.enterprise_value != v.gordon.enterprise_value  # not averaged


def test_gordon_uses_year_eleven_fcff() -> None:
    v = value_scenario(BASE, scenario())
    g = v.gordon
    assert g is not None and v.terminal_year is not None and v.wacc_used is not None
    assert g.terminal.driver == v.terminal_year.fcff != v.forecast[-1].fcff
    assert g.terminal.value == pytest.approx(v.terminal_year.fcff / (v.wacc_used - 0.025))


def test_equity_bridge_and_per_share_value() -> None:
    b = replace(BASE, other_adjustments=(("minority interest", -50.0), ("investments", 25.0)))
    v = value_scenario(b, scenario(dilution=0.01))
    g = v.gordon
    assert g is not None and g.enterprise_value is not None and g.equity_value is not None
    assert dict(v.equity_bridge) == {"cash": 300.0, "debt": -200.0,
                                     "adjustment:minority interest": -50.0,
                                     "adjustment:investments": 25.0}  # fmt: skip
    assert g.equity_value == pytest.approx(g.enterprise_value + 300 - 200 - 50 + 25)
    assert g.equity_value != g.enterprise_value
    diluted = 100.0 * 1.01**10
    assert v.shares_diluted == pytest.approx(diluted) and v.shares_current == 100.0
    # P1-01: every amount over the shares outstanding when it arises (independent re-derivation)
    w = v.wacc_used
    assert w is not None and g.terminal.value is not None
    expected = (300 - 200 - 50 + 25) / 100.0
    expected += sum(y.fcff / (1 + w) ** y.year / (100.0 * 1.01**y.year) for y in v.forecast)
    expected += g.terminal.value / (1 + w) ** 10 / diluted
    assert g.intrinsic_value_per_share == pytest.approx(expected, rel=1e-12)
    assert g.value_per_share_no_dilution == pytest.approx(g.equity_value / 100.0)
    assert g.intrinsic_value_per_share is not None
    assert g.equity_value / diluted < g.intrinsic_value_per_share < g.equity_value / 100.0


# ---- 10 SBC / dilution -------------------------------------------------------------------------


def test_dilution_lowers_value_per_share_only_through_the_share_count() -> None:
    none = value_scenario(BASE, scenario(dilution=0.0))
    dil = value_scenario(BASE, scenario(dilution=0.03))
    assert none.gordon is not None and dil.gordon is not None
    assert none.gordon.equity_value == dil.gordon.equity_value  # cash flows unchanged
    assert dil.gordon.intrinsic_value_per_share < none.gordon.intrinsic_value_per_share  # type: ignore[operator]
    # P1-01 contract: buybacks (negative rates) are not modelled - rejected, not silently used
    buyback = value_scenario(BASE, scenario(dilution=-0.02))
    assert buyback.status is CalcStatus.INVALID_INPUT and buyback.gordon is None
    assert any("annual_dilution[1]: -0.02 below [0.0" in e for e in buyback.errors)


@pytest.mark.parametrize("policy", list(SBCPolicy))
def test_sbc_policy_is_disclosed_and_applied_once(policy: SBCPolicy) -> None:
    v = value_scenario(BASE, scenario(policy=policy))
    assert v.sbc_policy == policy.value and v.sbc_disclosure == SBC_DISCLOSURE[policy]
    assert "not counted twice" in v.sbc_disclosure
    other = value_scenario(BASE, scenario(policy=next(p for p in SBCPolicy if p is not policy)))
    assert other.gordon == v.gordon  # the policy is a declared convention, not a hidden charge


# ---- 11-14 scenarios, 15 margin of safety ------------------------------------------------------


def test_four_independent_scenarios_are_ordered_and_reported() -> None:
    r = run_dcf_engine(dcf_input())
    assert r.calculation_status is CalcStatus.OK
    names = [s.name for s in r.scenarios]
    assert names == ["BULL", "BASE", "BEAR", "EXTREME_BEAR"]
    for method in ("gordon", "exit_multiple"):
        vals = [getattr(s, method).intrinsic_value_per_share for s in r.scenarios]
        assert vals == sorted(vals, reverse=True) and len(set(vals)) == 4
    for s in r.scenarios:
        assert s.status is CalcStatus.OK and len(s.forecast) == 10
        assert s.gordon is not None and s.exit_multiple is not None
        assert s.gordon.terminal.method == GORDON and s.exit_multiple.terminal.method == EXIT
        assert s.gordon.terminal_share_of_ev is not None


@pytest.mark.parametrize("name", list(ScenarioName))
def test_each_scenario_depends_only_on_its_own_assumptions(name: ScenarioName) -> None:
    ref = run_dcf_engine(dcf_input())
    changed = tuple(replace(s, terminal_growth=s.terminal_growth - 0.005)
                    if s.name is name else s for s in four())  # fmt: skip
    new = run_dcf_engine(dcf_input(scenarios=changed))
    for a, b in zip(ref.scenarios, new.scenarios, strict=True):
        assert (a == b) is (a.name != name.value)


def test_margin_of_safety_sign_and_formula() -> None:
    r = run_dcf_engine(dcf_input(market_price=20.0))
    for s in r.scenarios:
        for m in (s.gordon, s.exit_multiple):
            assert m is not None and m.intrinsic_value_per_share is not None
            assert m.margin_of_safety == pytest.approx(m.intrinsic_value_per_share / 20.0 - 1)
    bull, xbear = r.scenario("BULL"), r.scenario("EXTREME_BEAR")
    assert bull is not None and bull.gordon is not None and bull.gordon.margin_of_safety > 0  # type: ignore[operator]
    assert xbear is not None and xbear.gordon is not None and xbear.gordon.margin_of_safety < 0  # type: ignore[operator]
    no_price = run_dcf_engine(dcf_input(market_price=None))
    assert all(s.gordon is not None and s.gordon.margin_of_safety is None
               for s in no_price.scenarios)  # fmt: skip
    assert "NO_MARKET_PRICE: margin of safety not computed" in no_price.flags
    assert "not a trading signal" in r.note and "not a buy or sell" in r.note
