"""Phase 6 DCF valuation (SYNTHETIC TEST DATA only)."""

from dataclasses import replace

import pytest

from pqp.core.enums import AssetType
from pqp.valuation.dcf import DCFAssumptions, run_dcf, sensitivity, validate
from pqp.valuation.types import Status
from tests.unit.phase6.fixtures import (
    HIGH_DEBT,
    HIGH_DILUTION,
    HIGH_GROWTH,
    LOSS_MAKING,
    LOW_GROWTH,
    NET_CASH,
    NORMAL,
    assumptions,
)


def test_closed_form_one_year() -> None:
    a = DCFAssumptions((0.0,), (0.2,), 0.05, 0.05, 0.0, 0.10, 0.02, 0.25)
    r = run_dcf(NORMAL.view(), a)
    rev = 1210.0
    fcf = rev * 0.2 * 0.75
    ev = fcf / 1.10 + fcf * 1.02 / (0.10 - 0.02) / 1.10
    equity = ev - (200.0 - 300.0)
    assert r.status is Status.OK
    assert r.enterprise_value == pytest.approx(ev)
    assert r.fair_value_per_share == pytest.approx(equity / 102.0)
    assert r.terminal_share == pytest.approx((fcf * 1.02 / 0.08 / 1.10) / ev)


def test_growth_profiles_order_values() -> None:
    lo = run_dcf(LOW_GROWTH.view(), assumptions(growth=0.02))
    mid = run_dcf(NORMAL.view(), assumptions(growth=0.08))
    hi = run_dcf(HIGH_GROWTH.view(), assumptions(growth=0.30, margin=0.28, years=7))
    assert lo.status is mid.status is hi.status is Status.OK
    assert lo.fair_value_per_share < mid.fair_value_per_share < hi.fair_value_per_share  # type: ignore[operator]


def test_early_losses_then_profit_is_flagged_but_valued() -> None:
    a = DCFAssumptions((0.3, 0.3, 0.25, 0.2, 0.15), (-0.15, -0.05, 0.05, 0.12, 0.18), 0.04, 0.06,
                       0.1, 0.10, 0.025)  # fmt: skip
    r = run_dcf(LOSS_MAKING.view(), a)
    assert r.status is Status.OK and any(f.startswith("NEGATIVE_FCF_YEARS:1,2") for f in r.flags)
    assert r.fcf_path[0] < 0 < r.fcf_path[-1]


def test_persistent_negative_fcf_has_no_fair_value() -> None:
    r = run_dcf(LOSS_MAKING.view(), assumptions(margin=-0.05))
    assert r.status is Status.NOT_MEANINGFUL and r.fair_value_per_share is None
    assert "terminal-year FCF <= 0" in r.reasons[0]


def test_net_cash_and_debt_move_equity() -> None:
    a = assumptions()
    cash, base, debt = (run_dcf(c.view(), a) for c in (NET_CASH, NORMAL, HIGH_DEBT))
    assert cash.enterprise_value == pytest.approx(base.enterprise_value)
    assert cash.fair_value_per_share > base.fair_value_per_share > debt.fair_value_per_share  # type: ignore[operator]
    assert "NET_CASH" in cash.flags


def test_debt_larger_than_ev_is_not_meaningful() -> None:
    r = run_dcf(replace(HIGH_DEBT, debt=50_000.0).view(), assumptions())
    assert r.status is Status.NOT_MEANINGFUL and r.equity_value is not None
    assert r.equity_value <= 0 and r.fair_value_per_share is None


def test_dilution_uses_diluted_shares() -> None:
    a = assumptions()
    r = run_dcf(HIGH_DILUTION.view(), a)
    assert r.equity_value is not None
    assert r.fair_value_per_share == pytest.approx(r.equity_value / 145.0)
    no_diluted = HIGH_DILUTION.view()
    current = dict(no_diluted.current)
    del current["diluted_shares"]
    r2 = run_dcf(replace(no_diluted, current=current), a)
    assert "BASIC_SHARES_USED" in r2.flags


@pytest.mark.parametrize("wacc", [0.0, -0.05, 0.6])
def test_invalid_wacc(wacc: float) -> None:
    r = run_dcf(NORMAL.view(), assumptions(wacc=wacc, g=-0.1))
    assert r.status is Status.INVALID_INPUT and r.fair_value_per_share is None


@pytest.mark.parametrize("wacc,flag", [(0.03, "UNUSUAL_WACC"), (0.30, "UNUSUAL_WACC")])
def test_unusual_wacc_flagged(wacc: float, flag: str) -> None:
    r = run_dcf(NORMAL.view(), assumptions(wacc=wacc, g=0.01))
    assert r.status is Status.OK and any(f.startswith(flag) for f in r.flags)


@pytest.mark.parametrize("g", [0.09, 0.10, 0.2])
def test_terminal_growth_not_below_wacc_is_invalid(g: float) -> None:
    r = run_dcf(NORMAL.view(), assumptions(wacc=0.09, g=g))
    assert r.status is Status.INVALID_INPUT
    assert any("terminal growth" in x for x in r.reasons)


def test_thin_spread_and_extreme_growth_flags() -> None:
    r = run_dcf(NORMAL.view(), assumptions(wacc=0.06, g=0.055, growth=0.8))
    assert "TERMINAL_SPREAD_THIN" in r.flags and "EXTREME_GROWTH" in r.flags
    assert any(f.startswith("UNUSUAL_TERMINAL_GROWTH") for f in r.flags)
    assert any(f.startswith("TERMINAL_DOMINATED") for f in r.flags)


def test_missing_inputs_give_no_value() -> None:
    v = NORMAL.view()
    current = {k: x for k, x in v.current.items() if k not in ("cash", "tax_rate")}
    r = run_dcf(replace(v, current=current), assumptions())
    assert r.status is Status.MISSING and set(r.missing) == {"cash", "tax_rate"}
    assert r.fair_value_per_share is None and r.enterprise_value is None
    ok = run_dcf(replace(v, current=current | {"cash": v.current["cash"]}), assumptions(tax=0.2))
    assert ok.status is Status.OK  # explicit tax assumption replaces the missing reported rate


def test_bad_parameter_shapes() -> None:
    bad, _ = validate(DCFAssumptions((), (), 0.04, 0.05, 0.1, 0.09, 0.02))
    assert bad
    bad2, _ = validate(DCFAssumptions((0.1, 0.1), (0.2,), 0.04, 0.05, 0.1, 0.09, 0.02))
    assert any("length" in b for b in bad2)
    bad3, _ = validate(DCFAssumptions((0.1,), (0.2,), -0.04, 0.05, 0.1, 0.09, 0.02, 0.9))
    assert len(bad3) == 2


def test_not_applicable_for_etf() -> None:
    r = run_dcf(replace(NORMAL, asset_type=AssetType.ETF).view(), assumptions())
    assert r.status is Status.NOT_APPLICABLE


def test_sensitivity_grid() -> None:
    waccs, gs = (0.07, 0.08, 0.09, 0.10), (0.01, 0.02, 0.03, 0.08)
    s = sensitivity(NORMAL.view(), assumptions(), waccs, gs)
    for i, row in enumerate(s.values):
        valid = [(g, v) for g, v in zip(gs, row, strict=True) if g < waccs[i]]
        vals = [v for _, v in valid if v is not None]
        assert len(vals) == len(valid)
        assert vals == sorted(vals)  # value rises with terminal growth
    for j in range(3):
        col = [v for i in range(4) if (v := s.values[i][j]) is not None]
        assert len(col) == 4 and col == sorted(col, reverse=True)  # value falls with WACC
    assert s.values[0][3] is None and s.statuses[0][3] is Status.INVALID_INPUT  # g >= WACC


def test_deterministic() -> None:
    assert run_dcf(NORMAL.view(), assumptions()) == run_dcf(NORMAL.view(), assumptions())


def test_capex_path_replaces_the_constant_capex_per_year() -> None:
    flat = DCFAssumptions((0.0, 0.0), (0.2, 0.2), 0.05, 0.05, 0.0, 0.10, 0.02, 0.25)
    path = replace(flat, capex_path=(0.05, 0.05))
    assert run_dcf(NORMAL.view(), path).fair_value_per_share == pytest.approx(
        run_dcf(NORMAL.view(), flat).fair_value_per_share)  # fmt: skip
    heavy = replace(flat, capex_path=(0.30, 0.05))  # only year 1 is capex-heavy
    r = run_dcf(NORMAL.view(), heavy)
    assert r.status is Status.OK and r.fcf_path[0] < r.fcf_path[1]
    assert validate(replace(flat, capex_path=(0.05,)))[0] == [
        "capex_path length differs from revenue_growth"]  # fmt: skip
    assert "capex_path negative" in validate(replace(flat, capex_path=(0.05, -0.1)))[0]
