"""Phase 6 V-21a / V-21b / V-21c / V-22 P1 remediation (SYNTHETIC TEST DATA only).

Finite but extreme inputs (near the float limits) used to overflow aggregations and ratios into
inf / NaN while the status stayed OK. Each case below first reproduces the original input, then
checks the remediated behaviour: a numerically safe result where one exists, otherwise an explicit
INVALID_INPUT / NON_FINITE status - never inf / NaN, never silently 0, never OK with a bad field.
"""

import math
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from pqp.backtest.adapters import phase6_valuation_signals
from pqp.valuation.contract import Datum, PitView, ValuationInput, point_in_time
from pqp.valuation.relative import _median, peer_valuation
from pqp.valuation.report import backtest_record, build_report, fundamentals_quality
from pqp.valuation.scenarios import Scenario, evaluate, evaluate_set, margin_of_safety
from pqp.valuation.types import NON_FINITE, Status, ValuationStatus, finite
from tests.unit.phase6.fixtures import AS_OF, FY, NORMAL, SRC, assumptions, peers, scenarios


def with_fields(*, market: dict[str, Datum] | None = None, **kw: Any) -> ValuationInput:
    inp = NORMAL.input()
    ps = list(inp.periods)
    vals = dict(ps[2].values)
    vals.update(kw)
    ps[2] = replace(ps[2], values=vals)
    return replace(inp, periods=ps, market=market or inp.market)


def obs(v: float | None) -> Datum:
    return replace(NORMAL.input().periods[2].values["revenue"], value=v)


def all_floats_finite(obj: Any, path: str = "r") -> list[str]:
    """Paths of every non-finite float reachable in a (nested) result."""
    bad: list[str] = []
    if isinstance(obj, float):
        return [] if math.isfinite(obj) else [path]
    if isinstance(obj, dict) or hasattr(obj, "items"):
        for k, v in obj.items():
            bad += all_floats_finite(v, f"{path}[{k!r}]")
    elif isinstance(obj, (list, tuple)):
        for i, v in enumerate(obj):
            bad += all_floats_finite(v, f"{path}[{i}]")
    elif hasattr(obj, "__slots__") or hasattr(obj, "__dataclass_fields__"):
        for f in getattr(obj, "__dataclass_fields__", {}):
            bad += all_floats_finite(getattr(obj, f), f"{path}.{f}")
    return bad


def pe_scenarios(m: float = 5.0) -> tuple[Scenario, Scenario, Scenario]:
    return (Scenario("BEAR", None, ("pe", m * 0.8)), Scenario("BASE", None, ("pe", m)),
            Scenario("BULL", None, ("pe", m * 1.2)))  # fmt: skip


# ---- V-21a scenario aggregation ----------------------------------------------------------------


def huge_view() -> PitView:
    return point_in_time(with_fields(diluted_shares=obs(3.5e-305), eps_diluted=obs(1e306)), AS_OF)


def test_v21a_original_input_now_gives_the_exact_finite_mean() -> None:
    r = evaluate(huge_view(), Scenario("BASE", assumptions(), ("pe", 150.0)))
    a, b = r.methods["dcf"], r.methods["multiple:pe"]
    assert a is not None and b is not None and finite(a) and finite(b)
    assert a + b == math.inf  # the old sum / n overflowed here (OK + inf)
    assert r.status is Status.OK and r.fair_value is not None and finite(r.fair_value)
    assert r.fair_value == pytest.approx(a / 2 + b / 2, rel=1e-15)


def test_v21a_normal_inputs_keep_the_original_mean() -> None:
    for s in scenarios():
        r = evaluate(NORMAL.view(), s)
        vals = [v for v in r.methods.values() if v is not None]
        assert r.fair_value == pytest.approx(sum(vals) / len(vals), rel=1e-12)


def test_v21a_huge_scenarios_never_leak_inf_into_report_or_record() -> None:
    mults = (140.0, 150.0, 160.0)
    bear, base, bull = (replace(s, exit_multiple=("pe", m))
                        for s, m in zip(scenarios(), mults, strict=True))  # fmt: skip
    rep = build_report(huge_view(), bear, base, bull)
    assert all_floats_finite(rep) == []
    assert all_floats_finite(backtest_record(rep)) == []
    assert rep.scenarios.base.fair_value is not None and finite(rep.scenarios.base.fair_value)


# ---- V-21b relative valuation median ----------------------------------------------------------


def test_v21b_median_is_overflow_safe_and_unchanged_for_normal_values() -> None:
    assert _median([1.7e308, 1.7e308]) == 1.7e308  # (a + b) / 2 was inf
    assert _median([1.0, 2.0, 3.0, 4.0]) == 2.5 and _median([3.0, 1.0, 2.0]) == 2.0
    assert _median([1e308, 1.6e308]) == pytest.approx(1.3e308)


def test_v21b_original_input_gives_an_ok_finite_fair_value_median() -> None:
    v = point_in_time(with_fields(diluted_shares=obs(1e-300), shares_outstanding=obs(1e-300),
                                  eps_diluted=obs(1e306), eps=obs(1e306),
                                  forward_eps=obs(1e306)), AS_OF)  # fmt: skip
    ps = [replace(p, multiples={"pe": 170.0, "forward_pe": 170.0}) for p in peers()]
    r = peer_valuation(v, ps)
    assert r.status is Status.OK
    assert r.fair_value_median is not None and finite(r.fair_value_median)
    assert all_floats_finite(r) == []


# ---- V-21c margin / upside / premium -----------------------------------------------------------


def tiny_price_input() -> ValuationInput:
    price = Datum(1e-307, AS_OF.date(), AS_OF - timedelta(hours=1), AS_OF - timedelta(hours=1),
                  "v1", SRC, AS_OF, "VALID")  # fmt: skip
    return with_fields(market={"price": price})


def test_v21c_original_input_is_invalid_not_ok_and_not_undervalued() -> None:
    rep = build_report(point_in_time(tiny_price_input(), AS_OF), *scenarios())
    m = rep.margin
    assert rep.status is Status.INVALID_INPUT  # was OK + UNDERVALUED with upside_to_base = inf
    assert rep.valuation_status is ValuationStatus.INSUFFICIENT_DATA
    assert m.reason.startswith(NON_FINITE) and "upside_to_base" in m.reason
    assert (m.upside_to_base, m.downside_to_bear, m.margin_of_safety, m.premium_to_base) == (
        None, None, None, None)  # fmt: skip
    assert rep.valuation_score is None
    assert "NON_FINITE_RESULT:margin of safety" in rep.flags
    assert all_floats_finite(rep) == [] and all_floats_finite(backtest_record(rep)) == []
    assert backtest_record(rep)["status"] == "INVALID_INPUT"


def test_v21c_premium_overflow_on_a_tiny_base_is_invalid() -> None:
    sset = evaluate_set(NORMAL.view(), *scenarios())
    tiny = replace(sset, bear=replace(sset.bear, fair_value=1e-301),
                   base=replace(sset.base, fair_value=1e-300),
                   bull=replace(sset.bull, fair_value=1e-299))  # fmt: skip
    m = margin_of_safety(1e10, tiny)
    assert m.status is ValuationStatus.INSUFFICIENT_DATA and m.reason.startswith(NON_FINITE)
    assert "premium_to_base" in m.reason and m.premium_to_base is None


def test_v21c_band_edges_unchanged() -> None:
    sset = evaluate_set(NORMAL.view(), *scenarios())
    base = sset.base.fair_value
    assert base is not None
    assert margin_of_safety(base * 0.7, sset).status is ValuationStatus.UNDERVALUED
    assert margin_of_safety(base * 1.05, sset).status is ValuationStatus.FAIRLY_VALUED
    m = margin_of_safety(base * 0.7, sset)
    assert m.reason == "" and m.premium_to_base == pytest.approx(-0.3)


def test_v21c_peer_premium_overflow_is_invalid_and_flagged() -> None:
    ps = [replace(p, multiples={**p.multiples, "pe": 1e-320}) for p in peers()]
    r = peer_valuation(NORMAL.view(), ps)
    pe = r.implied["pe"]
    assert pe.status is Status.INVALID_INPUT and pe.reason.startswith(NON_FINITE)
    assert pe.premium_to_peers is None and pe.implied_price is None  # was OK + inf
    assert all_floats_finite(r) == []
    rep = build_report(NORMAL.view(), *scenarios(), peers=ps)
    assert "NON_FINITE_RESULT:relative valuation" in rep.flags
    assert all_floats_finite(rep) == []


# ---- V-22 fundamentals quality -----------------------------------------------------------------


def overflow_view() -> PitView:
    return point_in_time(with_fields(total_debt=obs(1e308), cash=obs(-1e308), ebit=obs(1e308),
                                     operating_income=obs(1e308),
                                     depreciation_amortization=obs(1e308),
                                     ebitda=Datum(None, FY[2])), AS_OF)  # fmt: skip


def test_v22_original_input_gives_no_nan_score_but_explicit_invalid() -> None:
    fq = fundamentals_quality(overflow_view())
    assert fq.score is None and fq.status is Status.INVALID_INPUT  # was score = NaN
    assert fq.components["leverage"] is None
    assert any(x.startswith(f"{NON_FINITE}: leverage") for x in fq.invalid)
    assert all_floats_finite(fq) == []


def test_v22_report_and_record_propagation() -> None:
    rep = build_report(overflow_view(), *pe_scenarios())
    assert rep.fundamentals.status is Status.INVALID_INPUT and rep.fundamentals.score is None
    assert "NON_FINITE_RESULT:fundamentals quality (score not computed)" in rep.flags
    rec = backtest_record(rep)
    assert rec["fundamentals_quality"] is None
    assert rec["fundamentals_quality_status"] == "INVALID_INPUT"
    assert all_floats_finite(rep) == [] and all_floats_finite(rec) == []
    names = {s.name for s in phase6_valuation_signals([rec], {"ZZVAL": 1}).signals}
    assert "valuation.fundamentals_quality" not in names


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_v22_non_finite_datum_smuggled_into_a_view_is_invalid(bad: float) -> None:
    v = NORMAL.view()
    d = Datum(300.0, FY[2])
    object.__setattr__(d, "value", bad)  # bypasses Datum's own check (V-20 path)
    fq = fundamentals_quality(replace(v, current={**v.current, "cash": d}))
    assert fq.score is None and fq.status is Status.INVALID_INPUT
    assert all_floats_finite(fq) == []


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_v22_non_finite_inputs_are_refused_at_construction(bad: float) -> None:
    with pytest.raises(ValueError, match="finite"):
        Datum(bad, FY[2])


def test_v22_normal_and_missing_inputs_keep_their_meaning() -> None:
    fq = fundamentals_quality(NORMAL.view())
    assert fq.status is Status.OK and fq.score is not None and fq.invalid == ()
    keep = {"revenue": NORMAL.input().periods[2].values["revenue"]}
    inp = NORMAL.input()
    sparse = replace(inp, periods=[replace(p, values=keep) for p in inp.periods])
    fq2 = fundamentals_quality(point_in_time(sparse, AS_OF))
    assert fq2.score is None and fq2.status is Status.INSUFFICIENT_DATA and fq2.invalid == ()


def test_v22_normal_report_is_unchanged_and_fully_finite() -> None:
    rep = build_report(NORMAL.view(), *scenarios(), peers=peers())
    assert rep.status is Status.OK and rep.fundamentals.status is Status.OK
    assert not any(f.startswith("NON_FINITE_RESULT") for f in rep.flags)
    assert (
        all_floats_finite(rep) == [] and backtest_record(rep)["fundamentals_quality_status"] == "OK"
    )


@pytest.mark.parametrize(
    ("fields", "component"),
    [
        ({"total_debt": 1e308, "cash": 0.0, "ebitda": 1e-300}, "leverage"),
        ({"free_cash_flow": 1e308, "revenue": 1e-300}, "fcf_margin"),
    ],
)
def test_v22_intermediate_ratio_overflow_is_invalid_not_clamped(
    fields: dict[str, float], component: str
) -> None:
    """Finite inputs whose ratio overflows (debt / tiny EBITDA, FCF / tiny revenue) used to be
    clamped by the 0..1 ramp into a normal-looking component; now the component is invalid."""
    data: dict[str, Any] = {k: obs(x) for k, x in fields.items()}
    v = point_in_time(with_fields(**data), AS_OF)
    fq = fundamentals_quality(v)
    assert fq.status is Status.INVALID_INPUT and fq.score is None
    assert f"{NON_FINITE}: {component}: intermediate ratio not finite" in fq.invalid
    assert fq.components[component] is None
