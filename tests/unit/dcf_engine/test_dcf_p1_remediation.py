"""DCF P1-01 (per-share time basis), P1-02 (equity-bridge labels) and P2-02 (date types)
remediation - SYNTHETIC TEST DATA. Expected values are derived independently (closed forms /
explicit arithmetic), never by calling the function under test."""

import math
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any

import pytest

from pqp.valuation.dcf_engine.model import (
    CalcStatus,
    ScenarioAssumptions,
    ScenarioName,
    SteadyState,
    validate_provenance,
)
from pqp.valuation.dcf_engine.report import report_to_dict, run_dcf_engine
from pqp.valuation.dcf_engine.valuation import value_scenario
from tests.unit.dcf_engine.fixtures import AS_OF, BASE, PROV, dcf_input, four, scenario, years

W = 0.10  # explicit WACC for closed forms
F = 1000.0 * (0.20 * (1 - 0.25) + 0.04 - 0.06)  # constant FCFF of the flat scenario = 130
B = 300.0 - 200.0  # cash - debt
N0 = 100.0
FLAT_BASE = replace(BASE, revenue=1000.0, net_working_capital=100.0, other_adjustments=())


def flat(dilution: tuple[float, ...] = (0.0,) * 10) -> ScenarioAssumptions:
    """Zero growth, constant drivers, base NWC = 10% of revenue -> FCFF_t = F, dNWC = 0; Gordon
    TV_10 = F / W (g = 0)."""
    s = scenario(growth=(0.0,) * 5, g=0.0, multiple=10.0)
    return replace(s, years=years((0.0,) * 5, 0.20, 0.25, 0.04, 0.06, 0.10),
                   steady=SteadyState(0.20, 0.25, 0.04, 0.06, 0.10),
                   annual_dilution=dilution)  # fmt: skip


def closed_form(dilution: tuple[float, ...], bridge: float = B, n0: float = N0) -> float:
    """V_0 = B / N_0 + sum F / (1+W)^t / N_t + (F / W) / (1+W)^10 / N_10, N_t = N_0 prod(1+d)."""
    n, v = n0, bridge / n0
    for t, d in enumerate(dilution, start=1):
        n *= 1 + d
        v += F / (1 + W) ** t / n
    return v + (F / W) / (1 + W) ** 10 / n


def gordon(s: ScenarioAssumptions, **kw: Any):  # type: ignore[no-untyped-def]
    v = value_scenario(FLAT_BASE, s, wacc_override=W, **kw)
    assert v.gordon is not None
    return v, v.gordon


# ---- P1-01 ---------------------------------------------------------------------------------


def test_p1_01_zero_dilution_equals_equity_over_current_shares() -> None:
    _, g = gordon(flat())
    assert g.intrinsic_value_per_share == pytest.approx((F / W + B) / N0)  # = 14.0
    assert g.intrinsic_value_per_share == pytest.approx(14.0)
    assert g.value_per_share_no_dilution == pytest.approx(14.0)
    assert g.dilution_cost_per_share == pytest.approx(0.0, abs=1e-12)


def test_p1_01_positive_dilution_geometric_closed_form() -> None:
    d = 0.02
    _, g = gordon(flat((d,) * 10))
    q = 1 / ((1 + W) * (1 + d))  # sum_{t=1..10} q^t = q (1 - q^10) / (1 - q)
    expected = B / N0 + F / N0 * q * (1 - q**10) / (1 - q) + (F / W) / N0 * q**10
    assert g.intrinsic_value_per_share == pytest.approx(expected, rel=1e-12)
    assert g.intrinsic_value_per_share == pytest.approx(closed_form((d,) * 10), rel=1e-12)
    assert g.dilution_cost_per_share == pytest.approx(14.0 - expected, rel=1e-9)
    assert g.dilution_cost_per_share > 0


def test_p1_01_negative_share_change_is_rejected_by_contract() -> None:
    v = value_scenario(FLAT_BASE, flat((-0.01,) + (0.0,) * 9), wacc_override=W)
    assert v.status is CalcStatus.INVALID_INPUT and v.gordon is None
    assert any("annual_dilution[1]: -0.01 below [0.0" in e for e in v.errors)


@pytest.mark.parametrize("d", [0.25, 0.49])
def test_p1_01_extreme_dilution(d: float) -> None:
    _, g = gordon(flat((d,) * 10))
    assert g.intrinsic_value_per_share == pytest.approx(closed_form((d,) * 10), rel=1e-12)
    n10 = N0 * (1 + d) ** 10
    assert (F / W + B) / n10 < g.intrinsic_value_per_share < (F / W + B) / N0
    assert value_scenario(FLAT_BASE, flat((0.5,) * 10)).status is CalcStatus.INVALID_INPUT


def test_p1_01_share_path_from_current_shares_and_yearly_rates() -> None:
    rates = (0.0, 0.01, 0.03, 0.0, 0.05, 0.02, 0.0, 0.04, 0.01, 0.0)
    v, g = gordon(flat(rates))
    n = N0
    for y, d in zip(v.forecast, rates, strict=True):
        n *= 1 + d
        assert y.shares == pytest.approx(n, rel=1e-15)
    assert v.shares_current == N0 and v.shares_diluted == pytest.approx(n)
    assert g.intrinsic_value_per_share == pytest.approx(closed_form(rates), rel=1e-12)


def test_p1_01_new_shares_share_only_cash_flows_after_their_issue() -> None:
    """Dilution only in year 10: bridge and years 1-9 belong to N_0 alone; FCFF_10 and TV_10 are
    shared with the year-10 shares."""
    d10 = 0.25
    _, g = gordon(flat((0.0,) * 9 + (d10,)))
    first9 = sum(F / (1 + W) ** t for t in range(1, 10)) / N0
    year10 = (F + F / W) / (1 + W) ** 10 / (N0 * (1 + d10))
    assert g.intrinsic_value_per_share == pytest.approx(B / N0 + first9 + year10, rel=1e-12)


def test_p1_01_margin_of_safety_uses_the_valuation_date_value() -> None:
    d, price = 0.02, 12.0
    _, g = gordon(flat((d,) * 10), price=price)
    assert g.margin_of_safety == pytest.approx(closed_form((d,) * 10) / price - 1, rel=1e-12)
    _, g0 = gordon(flat(), price=price)
    assert g0.margin_of_safety == pytest.approx(14.0 / price - 1)


def test_p1_01_four_scenarios_use_one_method() -> None:
    r = run_dcf_engine(dcf_input())
    assert r.calculation_status is CalcStatus.OK
    base_by = {s.name: s for s in four()}
    for sv in r.scenarios:
        s = base_by[ScenarioName(sv.name)]
        w = sv.wacc_used
        assert w is not None and sv.per_share_basis.startswith("valuation date")
        for m in (sv.gordon, sv.exit_multiple):
            assert m is not None and m.terminal.value is not None and m.equity_value is not None
            n, v = BASE.shares_outstanding, (BASE.cash - BASE.debt) / BASE.shares_outstanding
            for y, dd in zip(sv.forecast, s.annual_dilution, strict=True):
                n *= 1 + dd
                v += y.fcff / (1 + w) ** y.year / n
            v += m.terminal.value / (1 + w) ** 10 / n
            assert m.intrinsic_value_per_share == pytest.approx(v, rel=1e-12)
            assert m.margin_of_safety == pytest.approx(v / 40.0 - 1, rel=1e-12)


@pytest.mark.parametrize("dilution", [(), (0.0,) * 9, (0.0,) * 11, None])
def test_p1_01_missing_dilution_assumption(dilution: Any) -> None:
    v = value_scenario(FLAT_BASE, replace(flat(), annual_dilution=dilution))
    assert v.status is CalcStatus.INVALID_INPUT and v.gordon is None
    assert any("annual_dilution" in e for e in v.errors)


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_p1_01_non_finite_shares_or_dilution(bad: float) -> None:
    r = run_dcf_engine(dcf_input(base=replace(BASE, shares_outstanding=bad)))
    assert r.calculation_status is CalcStatus.INVALID_INPUT
    assert any(
        e.startswith("base.shares_outstanding: not a finite number") for e in r.validation_errors
    )
    v = value_scenario(FLAT_BASE, flat((bad,) + (0.0,) * 9))
    assert v.status is CalcStatus.INVALID_INPUT and v.gordon is None


def test_p1_01_shares_near_zero() -> None:
    tiny = 1e-300
    v, g = gordon(
        flat(),
    )
    small = replace(FLAT_BASE, shares_outstanding=tiny)
    sv = value_scenario(small, flat(), wacc_override=W)
    assert sv.gordon is not None
    assert sv.gordon.intrinsic_value_per_share == pytest.approx(closed_form((0.0,) * 10, n0=tiny),
                                                                rel=1e-12)  # fmt: skip
    sub = value_scenario(replace(FLAT_BASE, shares_outstanding=1e-310), flat(), wacc_override=W)
    assert sub.status is CalcStatus.INVALID_INPUT and sub.gordon is None  # 100 / 1e-310 = inf
    assert any("not finite" in e for e in sub.errors)
    assert g.intrinsic_value_per_share == pytest.approx(14.0) and v.status is CalcStatus.OK


def test_p1_01_enterprise_and_equity_values_unchanged() -> None:
    """Regression anchor recorded on the pre-fix code (evidence/reproduction.txt): only the
    per-share step changed - EV / equity are the same."""
    v = value_scenario(BASE, scenario(dilution=0.03), price=40.0)
    assert v.gordon is not None and v.gordon.equity_value == pytest.approx(3114.3715, abs=5e-5)
    assert v.shares_diluted == pytest.approx(100.0 * 1.03**10)


# ---- P1-02 ---------------------------------------------------------------------------------


def run_with(adjustments: tuple[Any, ...]):  # type: ignore[no-untyped-def]
    return run_dcf_engine(dcf_input(base=replace(BASE, other_adjustments=adjustments)))


@pytest.mark.parametrize(
    "adjustments",
    [
        (("minority interest", -50.0), ("minority interest", -30.0)),
        (("minority interest", -30.0), ("minority interest", -50.0)),
        (("a", 1.0), ("b", 2.0), ("a", 3.0)),
        (("Minority Interest", -50.0), (" minority interest ", -30.0)),
    ],
)
def test_p1_02_duplicate_labels_are_rejected_in_any_order(adjustments: tuple[Any, ...]) -> None:
    r = run_with(adjustments)
    assert r.calculation_status is CalcStatus.INVALID_INPUT
    assert any("duplicate label" in e for e in r.validation_errors)
    assert all(s.status is CalcStatus.INVALID_INPUT and s.gordon is None for s in r.scenarios)
    direct = value_scenario(replace(BASE, other_adjustments=adjustments), scenario())
    assert direct.status is CalcStatus.INVALID_INPUT and direct.gordon is None  # never silent


@pytest.mark.parametrize(
    ("adjustments", "total"),
    [
        ((), 0.0),
        ((("investments", 25.0),), 25.0),
        ((("minority interest", -50.0),), -50.0),
        ((("minority interest", -50.0), ("investments", 25.0), ("preferred", -10.0)), -35.0),
    ],
)
def test_p1_02_unique_labels_each_amount_counted_once(adjustments: tuple[Any, ...],
                                                       total: float) -> None:  # fmt: skip
    r = run_with(adjustments)
    assert r.calculation_status is CalcStatus.OK
    for sv in r.scenarios:
        assert sv.gordon is not None and sv.gordon.enterprise_value is not None
        assert sv.gordon.equity_value == pytest.approx(sv.gordon.enterprise_value + 100.0 + total)
        assert len(sv.equity_bridge) == 2 + len(adjustments)
        assert sum(sv.equity_bridge.values()) == pytest.approx(100.0 + total)


@pytest.mark.parametrize(
    "bad",
    [("", 5.0), ("   ", 5.0), ("only-label",), "not-a-tuple", (5, 1.0), ("x", 1.0, 2.0)],
)
def test_p1_02_invalid_adjustment_items(bad: Any) -> None:
    r = run_with((bad,))
    assert r.calculation_status is CalcStatus.INVALID_INPUT
    assert any("other_adjustments[0]" in e for e in r.validation_errors)


@pytest.mark.parametrize("amount", [math.nan, math.inf, -math.inf])
def test_p1_02_non_finite_adjustment_amount(amount: float) -> None:
    r = run_with((("x", amount),))
    assert r.calculation_status is CalcStatus.INVALID_INPUT
    assert any("not a finite number" in e for e in r.validation_errors)


def test_p1_02_bridge_regression_and_report_consistency() -> None:
    r = run_with((("minority interest", -50.0), ("investments", 25.0)))
    d = report_to_dict(r)
    for sv, sd in zip(r.scenarios, d["scenarios"], strict=True):  # type: ignore[call-overload]
        assert sd["equity_bridge"] == {"cash": 300.0, "debt": -200.0,
                                       "adjustment:minority interest": -50.0,
                                       "adjustment:investments": 25.0}  # fmt: skip
        for m in (sv.gordon, sv.exit_multiple):
            assert m is not None and m.equity_value is not None and m.enterprise_value is not None
            assert m.equity_value - m.enterprise_value == pytest.approx(75.0)


# ---- P2-02 ---------------------------------------------------------------------------------


def prov_check(**kw: Any) -> tuple[list[str], str]:
    errors, status, _ = validate_provenance(replace(PROV, **kw))
    return errors, status


def test_p2_02_plain_date_is_accepted() -> None:
    assert prov_check() == ([], "PIT_COMPLETE")


@pytest.mark.parametrize(
    "ts",
    [
        datetime(2025, 12, 31, 23, tzinfo=UTC),
        datetime(2025, 12, 31, 23),  # noqa: DTZ001
        datetime(2025, 12, 31, tzinfo=timezone(timedelta(hours=8))),
    ],
)
def test_p2_02_datetime_is_rejected_without_type_error(ts: datetime) -> None:
    errors, status = prov_check(financials_period_end=ts)
    assert status == "DATA_INVALID"
    assert any("must be a datetime.date, not datetime" in e for e in errors)
    r = run_dcf_engine(dcf_input(provenance=replace(PROV, financials_period_end=ts)))
    assert r.calculation_status is CalcStatus.INVALID_INPUT


def test_p2_02_period_end_relative_to_the_valuation_date() -> None:
    valuation_day = AS_OF.astimezone(UTC).date()  # 2026-03-31
    pub = AS_OF - timedelta(hours=1)  # published on the valuation day, before valuation_as_of
    assert prov_check(financials_period_end=valuation_day,
                      financials_published_at=pub)[1] == "PIT_COMPLETE"  # fmt: skip
    assert prov_check(financials_period_end=valuation_day - timedelta(days=1),
                      financials_published_at=pub)[1] == "PIT_COMPLETE"  # fmt: skip
    errors, status = prov_check(financials_period_end=valuation_day + timedelta(days=1),
                                financials_published_at=pub)  # fmt: skip
    assert status == "PIT_VIOLATION" and any("future data" in e for e in errors)


def test_p2_02_utc_calendar_date_policy() -> None:
    """valuation_as_of 2026-01-01 02:00 +08:00 is 2025-12-31 18:00 UTC: a period ending
    2026-01-01 is in the future on the UTC calendar."""
    local = datetime(2026, 1, 1, 2, tzinfo=timezone(timedelta(hours=8)))
    kw = {"valuation_as_of": local, "assumptions_as_of": local - timedelta(hours=1),
          "financials_published_at": local - timedelta(hours=2)}  # fmt: skip
    assert prov_check(financials_period_end=date(2026, 1, 1), **kw)[1] == "PIT_VIOLATION"
    assert prov_check(financials_period_end=date(2025, 12, 31), **kw)[1] == "PIT_COMPLETE"


@pytest.mark.parametrize("bad", ["2025-12-31", 20251231, 2025.12, ["2025-12-31"], object()])
def test_p2_02_invalid_date_types_are_controlled_errors(bad: object) -> None:
    errors, status = prov_check(financials_period_end=bad)
    assert status == "DATA_INVALID"
    assert any("financials_period_end: must be a datetime.date" in e for e in errors)
    errors2, _ = prov_check(financials_period_end=None)
    assert "provenance.financials_period_end: MISSING" in errors2


@pytest.mark.parametrize(
    "field",
    [
        "valuation_as_of",
        "assumptions_as_of",
        "financials_published_at",
        "financials_period_end",
        "data_quality",
        "currency",
    ],
)
@pytest.mark.parametrize("bad", ["x", 1, 1.5, date(2026, 1, 1), datetime(2026, 1, 1), [1]])  # noqa: DTZ001
def test_p2_02_no_type_error_escapes_for_any_field(field: str, bad: object) -> None:
    kw: dict[str, Any] = {field: bad}
    validate_provenance(replace(PROV, **kw))  # must not raise
    run_dcf_engine(dcf_input(provenance=replace(PROV, **kw)))


@pytest.mark.parametrize("bad", [1, 1.5, date(2026, 1, 1), "single-string", ("ok", ""), ("ok", 3)])
def test_dcf_05_invalid_lineage_is_a_controlled_error(bad: object) -> None:
    """DCF-05 (fixed 2026-12-02): a lineage that is not a tuple of non-empty strings used to raise
    TypeError while building the report (and a string was split into characters)."""
    r = run_dcf_engine(dcf_input(provenance=replace(PROV, lineage=bad)))  # type: ignore[arg-type]
    assert r.calculation_status is CalcStatus.INVALID_INPUT and r.data_status == "DATA_INVALID"
    assert "provenance.lineage: must be a tuple of non-empty strings" in r.validation_errors
    assert r.lineage == ()
