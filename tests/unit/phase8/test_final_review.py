"""Phase 8 final-review remediation R8-01, 02, 06, 10, 11, 12, 13 (2026-12-03, SYNTHETIC TEST
DATA). R8-03/04/05/07/08/09 are covered in test_adapters_assessment_report.py."""

import math
from dataclasses import replace
from datetime import timedelta

import pytest

from pqp.portfolio.contract import Holding, InstrumentData, PortfolioInput, PricePoint, snapshot
from pqp.portfolio.optimize import optimize
from pqp.portfolio.risk import risk_report
from pqp.portfolio.sizing import SizingRequest, atr, suggest
from pqp.portfolio.types import Status
from tests.unit.phase8.fixtures import AS_OF, SRC, inst, known, market, path, portfolio, weekdays


def test_r8_01_stale_or_unverified_marks_are_partial_and_visible_at_the_top() -> None:
    days = weekdays(30)
    stale = InstrumentData(
        1, (PricePoint(days[0], 100.0, known(days[0]), is_final=True),), "X", SRC
    )
    s = snapshot(PortfolioInput(AS_OF, "USD", 0.0, (Holding(1, "Z", 1.0),), {1: stale}))
    assert s.status is Status.PARTIAL and s.positions[0].status is Status.PARTIAL
    assert any(f.startswith("Z:STALE_PRICE") for f in s.flags)
    mkt = market(3)
    short = mkt[3].prices[:-20]  # one series stops 20 sessions before as_of
    mkt[3] = replace(mkt[3], prices=short)
    r = risk_report(portfolio(3, mkt=mkt))
    assert r.status is not Status.OK
    assert any(f.startswith("RISK_WINDOW_ENDS") for f in r.flags)


def test_r8_02_plain_string_trust_is_flagged_like_the_enum() -> None:
    d = replace(inst(1, [100.0, 101.0]), trust="UNVERIFIED")  # type: ignore[arg-type]
    s = snapshot(PortfolioInput(AS_OF, "USD", 0.0, (Holding(1, "Z", 1.0),), {1: d}))
    assert "UNVERIFIED_MARKET_DATA" in s.positions[0].flags and s.status is Status.PARTIAL
    junk = replace(d, trust="TRUSTED")  # type: ignore[arg-type]
    bad = snapshot(PortfolioInput(AS_OF, "USD", 0.0, (Holding(1, "Z", 1.0),), {1: junk}))
    assert bad.status is Status.INVALID_INPUT


def test_r8_06_an_infeasible_stop_is_reported_not_dropped_silently() -> None:
    s = suggest(SizingRequest("ZZA", 100.0, 100_000.0, 50_000.0, atr_value=80.0, stop_pct=0.08))
    assert s.stop_method == "PERCENT" and s.stop == pytest.approx(92.0)
    assert any(f.startswith("ATR_STOP_INFEASIBLE") for f in s.flags)


def test_r8_10_conflicting_versions_known_at_the_same_time_are_invalid() -> None:
    d = weekdays(2)
    a = PricePoint(d[1], 100.0, known(d[1]), is_final=True)
    for prices in (
        (PricePoint(d[0], 99.0, known(d[0]), is_final=True), a, replace(a, close=101.0)),
        (PricePoint(d[0], 99.0, known(d[0]), is_final=True), replace(a, close=101.0), a),
    ):
        s = snapshot(
            PortfolioInput(
                AS_OF, "USD", 0.0, (Holding(1, "Z", 1.0),), {1: InstrumentData(1, prices, "X", SRC)}
            )
        )
        assert s.status is Status.INVALID_INPUT and any("same time" in e for e in s.errors)
    same = (
        PricePoint(d[0], 99.0, known(d[0]), is_final=True),
        a,
        a,
    )  # an exact duplicate is not a conflict
    ok = snapshot(PortfolioInput(AS_OF, "USD", 0.0, (Holding(1, "Z", 1.0),),
                                 {1: InstrumentData(1, same, "X", SRC)}))  # fmt: skip
    assert ok.status is Status.OK


@pytest.mark.parametrize(
    "bad",
    [
        {"high": math.nan},
        {"low": -1.0},
        {"close": math.inf},
        {"low": 10.5},  # low > close
        {"high": 9.5},
        {"high": None},
    ],
)
def test_r8_11_atr_never_skips_an_invalid_bar(bad: dict[str, float | None]) -> None:
    pts = [PricePoint(x, 10.0, known(x), 11.0, 9.0, is_final=True) for x in weekdays(16)]
    assert atr(pts) == pytest.approx(2.0)
    pts[7] = replace(pts[7], **bad)  # type: ignore[arg-type]
    assert atr(pts) is None


@pytest.mark.parametrize("n", [0, -1, 2.5, True])
def test_r8_11_atr_period_must_be_a_positive_int(n: object) -> None:
    pts = [PricePoint(x, 10.0, known(x), 11.0, 9.0, is_final=True) for x in weekdays(16)]
    with pytest.raises(ValueError, match="ATR period"):
        atr(pts, n)  # type: ignore[arg-type]


def diag(var: list[float]) -> list[list[float]]:
    return [[var[i] if i == j else 0.0 for j in range(len(var))] for i in range(len(var))]


def test_r8_12_min_variance_matches_the_closed_form_when_conditioning_allows() -> None:
    # uncorrelated -> w_i proportional to 1 / var_i (hand-checkable)
    var = [1e-4, 2e-4, 4e-4, 3e-3]
    tw = optimize("MIN_VARIANCE", [1, 2, 3, 4], diag(var))
    inv = [1 / v for v in var]
    assert tw.converged and tw.status is Status.OK
    for i, x in enumerate(inv):
        assert tw.weights[i + 1] == pytest.approx(x / sum(inv), abs=1e-6)


def test_r8_12_negative_correlation_does_not_shrink_the_step_to_gershgorin() -> None:
    # anti-correlated pair: the Gershgorin bound (2 sigma^2) is twice lambda_max-of-interest;
    # the closed form is 50/50 and the power-iteration step must reach it
    s2, rho = 4e-4, -0.9
    cov = [[s2, rho * s2], [rho * s2, s2]]
    tw = optimize("MIN_VARIANCE", [1, 2], cov)
    assert tw.converged and tw.weights[1] == pytest.approx(0.5, abs=1e-9)


def test_r8_12_extreme_conditioning_is_reported_not_presented_as_an_optimum() -> None:
    tw = optimize("MIN_VARIANCE", [1, 2, 3, 4], diag([1e-6, 2e-6, 4e-6, 1.0]))
    assert not tw.converged and tw.status is Status.PARTIAL
    assert any(f.startswith("NOT_CONVERGED") for f in tw.flags)
    assert sum(tw.weights.values()) == pytest.approx(1.0) and min(tw.weights.values()) >= 0


def test_r8_13_missing_core_metrics_are_never_plain_ok() -> None:
    mkt = {1: inst(1, path(5, 0.0, 0.01, 7))}  # too short for any volatility
    r = risk_report(portfolio(1, mkt=mkt))
    assert r.portfolio_volatility.value is None and r.status is not Status.OK


def test_r8_13_cash_only_portfolio_is_partial_with_a_reason() -> None:
    r = risk_report(PortfolioInput(AS_OF, "USD", 1000.0, (), {}))
    assert r.status is Status.PARTIAL and r.portfolio_volatility.value is None
    assert any(f.startswith("CORE_METRICS_MISSING") for f in r.flags)


def test_rr_03_limits_on_stale_data_are_never_plain_ok() -> None:
    from pqp.portfolio.limits import check_limits

    fresh = check_limits(risk_report(portfolio()))
    mkt = {i: replace(d, prices=d.prices[:-30]) for i, d in market().items()}  # 6 weeks old
    r = risk_report(portfolio(mkt=mkt))
    lr = check_limits(r)
    assert r.status is Status.PARTIAL and lr.status is not Status.OK
    assert any("STALE_PRICE" in f for f in lr.flags)
    assert not any("STALE" in f for f in fresh.flags) and lr.level == fresh.level


@pytest.mark.parametrize("field", ["cash", "quantity"])
def test_rr_p2_huge_ints_are_controlled_errors(field: str) -> None:
    inp = portfolio(cash=10**400) if field == "cash" else portfolio(qty=10**400)
    s = snapshot(inp)
    assert s.status is Status.INVALID_INPUT and s.errors


def test_rr_p2_extreme_equity_curve_is_a_controlled_error() -> None:
    from pqp.portfolio.risk import equity_curve_risk

    r = equity_curve_risk([1e-300] + [1e300] * 70)
    assert r.status is Status.INVALID_INPUT and r.volatility is None


# ---- RR-06: unfinished daily bars are never closes ------------------------------------------


def one(prices: tuple[PricePoint, ...]) -> PortfolioInput:
    return PortfolioInput(AS_OF, "USD", 0.0, (Holding(1, "Z", 1.0),),
                          {1: InstrumentData(1, prices, "X", SRC)})  # fmt: skip


def test_rr_06_running_session_bar_is_ignored_and_flagged() -> None:
    d = weekdays(2)
    done = PricePoint(d[0], 100.0, known(d[0]), is_final=True)
    running = PricePoint(d[1], 999.0, AS_OF - timedelta(hours=6), is_final=False)  # mid-session
    s = snapshot(one((done, running)))
    assert s.positions[0].price == 100.0 and s.positions[0].price_session == d[0]
    assert s.status is Status.PARTIAL
    assert any(f.startswith("Z:NOT_FINAL_BAR_IGNORED") for f in s.flags)


def test_rr_06_unknown_finality_is_not_assumed_final() -> None:
    d = weekdays(2)
    done = PricePoint(d[0], 100.0, known(d[0]), is_final=True)
    unknown = PricePoint(d[1], 999.0, known(d[1]))  # is_final not stated
    s = snapshot(one((done, unknown)))
    assert s.positions[0].price == 100.0 and s.status is Status.PARTIAL
    only = snapshot(one((unknown,)))
    assert only.status is Status.INSUFFICIENT_DATA and only.positions[0].market_value is None


@pytest.mark.parametrize("flag", [1, 0, "yes", "True"])
def test_rr_06_is_final_must_be_a_real_bool(flag: object) -> None:
    d = weekdays(1)
    s = snapshot(one((PricePoint(d[0], 100.0, known(d[0]), is_final=flag),)))  # type: ignore[arg-type]
    assert s.status is Status.INVALID_INPUT and any("is_final" in e for e in s.errors)


def test_rr_06_final_revision_keeps_pit_rules() -> None:
    d = weekdays(1)
    running = PricePoint(d[0], 101.0, known(d[0]) - timedelta(hours=3), is_final=False)
    final = PricePoint(d[0], 100.0, known(d[0]), is_final=True)
    before = snapshot(replace(one((running, final)), as_of=known(d[0]) - timedelta(hours=1)))
    assert before.positions[0].market_value is None  # only the running bar was known then
    after = snapshot(replace(one((running, final)), as_of=known(d[0]) + timedelta(minutes=1)))
    assert after.positions[0].price == 100.0 and after.status is Status.OK


def test_rr_06_risk_and_atr_use_only_final_bars() -> None:
    from pqp.portfolio.contract import known_points

    mkt = market(2)
    last = mkt[1].prices[-1]
    spike = replace(last, close=last.close * 3, high=last.close * 3.1, is_final=False,
                    known_at=last.known_at + timedelta(minutes=30))  # fmt: skip
    mkt[1] = replace(mkt[1], prices=(*mkt[1].prices, spike))
    assert known_points(mkt[1], AS_OF)[-1].close == last.close
    clean = risk_report(portfolio(2, mkt=market(2)))
    dirty = risk_report(portfolio(2, mkt=mkt))
    assert dirty.portfolio_volatility.value == clean.portfolio_volatility.value
    pts = [PricePoint(x, 10.0, known(x), 11.0, 9.0, is_final=True) for x in weekdays(16)]
    assert atr(pts) == pytest.approx(2.0)
    assert atr([*pts[:-1], replace(pts[-1], is_final=None)]) is None


# ---- R8-12: safe step, accelerated solver, certified convergence ---------------------------


def random_cov(n: int, seed: int, cond: float = 1.0) -> list[list[float]]:
    import numpy as np

    rng = np.random.default_rng(seed)
    q, _ = np.linalg.qr(rng.normal(size=(n, n)))
    eig = np.geomspace(1e-4, 1e-4 * cond, n) if cond > 1 else rng.uniform(1e-5, 1e-3, n)
    m = q @ np.diag(eig) @ q.T
    return ((m + m.T) / 2).tolist()  # type: ignore[no-any-return]


def test_r8_12_step_bound_is_a_proven_upper_bound_of_lambda_max() -> None:
    import numpy as np

    from pqp.portfolio.optimize import lipschitz_bound

    for seed in range(200):
        cov = random_cov(2 + seed % 9, seed)
        assert lipschitz_bound(cov) >= float(np.linalg.eigvalsh(np.array(cov))[-1]) * (1 - 1e-12)


@pytest.mark.parametrize("cond", [1e2, 1e4])
def test_r8_12_high_condition_numbers_converge_with_a_certificate(cond: float) -> None:
    from pqp.portfolio.optimize import GAP_TOL

    for seed in range(5):
        cov = random_cov(6, seed, cond)
        tw = optimize("MIN_VARIANCE", list(range(1, 7)), cov, max_weight=0.5)
        w = [tw.weights[i] for i in range(1, 7)]
        f = sum(w[i] * cov[i][j] * w[j] for i in range(6) for j in range(6))
        assert tw.converged and tw.status is Status.OK
        assert tw.iterations <= 1_000  # accelerated + restarted: observed <= ~400 (2026-12-03)
        assert tw.optimality_gap is not None and 0 <= tw.optimality_gap <= GAP_TOL * f
        assert all(-1e-12 <= x <= 0.5 + 1e-12 for x in w) and sum(w) == pytest.approx(1.0)


def test_r8_12_gap_really_bounds_the_suboptimality() -> None:
    var = [1e-4, 2e-4, 4e-4, 3e-3]  # closed form: w_i proportional to 1 / var_i
    inv = [1 / v for v in var]
    w_star = [x / sum(inv) for x in inv]
    f_star = sum(w * w * v for w, v in zip(w_star, var, strict=True))
    tw = optimize("MIN_VARIANCE", [1, 2, 3, 4], diag(var))
    f = sum(tw.weights[i + 1] ** 2 * var[i] for i in range(4))
    assert tw.optimality_gap is not None and f - f_star <= tw.optimality_gap + 1e-18


def test_r8_12_unconverged_result_is_partial_with_its_gap() -> None:
    tw = optimize("MIN_VARIANCE", [1, 2, 3, 4], diag([1e-6, 2e-6, 4e-6, 1.0]))
    assert tw.status is Status.PARTIAL and not tw.converged
    assert tw.optimality_gap is not None and tw.optimality_gap > 0
    assert any(f.startswith("OPTIMALITY_GAP") for f in tw.flags)
