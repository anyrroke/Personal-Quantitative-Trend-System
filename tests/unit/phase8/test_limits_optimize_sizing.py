"""WP8-4 limits, WP8-5 optimisation, WP8-6 sizing (SYNTHETIC TEST DATA). Expected values from
closed forms / hand arithmetic."""

import math
from dataclasses import replace

import pytest

from pqp.portfolio.contract import PricePoint
from pqp.portfolio.limits import RiskLimits, check_limits
from pqp.portfolio.optimize import optimize
from pqp.portfolio.risk import Metric, RiskReport, risk_report
from pqp.portfolio.sizing import SizingRequest, atr, suggest
from pqp.portfolio.types import Status
from tests.unit.phase8.fixtures import known, portfolio, weekdays

# ---- WP8-4 limits ------------------------------------------------------------------------------


def with_metrics(**values: float | None) -> RiskReport:
    r = risk_report(portfolio())
    kw = {k: Metric(k, v, Status.OK if v is not None else Status.INSUFFICIENT_DATA)
          for k, v in values.items()}  # fmt: skip
    return replace(r, **kw)  # type: ignore[arg-type]


CALM = {"max_position_weight": 0.05, "max_sector_weight": 0.1, "portfolio_volatility": 0.1,
        "portfolio_max_drawdown": -0.05, "portfolio_current_drawdown": -0.01,
        "max_days_to_liquidate": 1.0, "average_correlation": 0.2, "effective_n": 20.0}  # fmt: skip


def test_all_within_is_r0() -> None:
    lr = check_limits(with_metrics(**CALM))
    assert lr.level == 0 and lr.level_name == "R0" and lr.status is Status.OK
    assert all(c.status == "WITHIN" and c.review == "" for c in lr.checks)


@pytest.mark.parametrize(
    ("change", "level", "breaches"),
    [
        ({"max_position_weight": 0.09}, 1, ()),  # NEAR (>= 0.8 x 0.10)
        ({"max_position_weight": 0.12}, 2, ("max_position_weight",)),
        (
            {"max_position_weight": 0.12, "average_correlation": 0.9},
            3,
            ("max_position_weight", "average_correlation"),
        ),
        (
            {"portfolio_volatility": 0.3, "portfolio_max_drawdown": -0.25},
            4,
            ("portfolio_volatility", "max_drawdown"),
        ),
        (
            {"max_position_weight": 0.2, "max_sector_weight": 0.5, "max_days_to_liquidate": 9.0},
            4,
            ("max_position_weight", "max_sector_weight", "days_to_liquidate"),
        ),
        ({"effective_n": 5.0}, 2, ("effective_n",)),  # a floor
        ({"effective_n": 9.0}, 1, ()),  # NEAR the floor (< 8 / 0.8)
    ],
)
def test_levels(change: dict[str, float], level: int, breaches: tuple[str, ...]) -> None:
    lr = check_limits(with_metrics(**(CALM | change)))
    assert lr.level == level and set(lr.breaches) == set(breaches)
    assert all(c.review for c in lr.checks if c.status in ("NEAR", "BREACH"))


def test_unknown_metrics_are_never_assumed_within() -> None:
    lr = check_limits(with_metrics(**(CALM | {"max_days_to_liquidate": None})))
    assert lr.level == 1 and lr.unknown == ("days_to_liquidate",) and lr.status is Status.PARTIAL
    many = {k: None for k in CALM} | {"max_position_weight": 0.05}
    lr2 = check_limits(with_metrics(**many))
    assert lr2.level is None and lr2.level_name == "INSUFFICIENT_DATA"
    assert lr2.status is Status.INSUFFICIENT_DATA


@pytest.mark.parametrize("bad", [0.0, -1.0, math.nan, 1.5])
def test_invalid_limits_and_reports(bad: float) -> None:
    lr = check_limits(with_metrics(**CALM), RiskLimits(max_position_weight=bad))
    assert lr.status is Status.INVALID_INPUT and lr.level is None
    inv = risk_report(replace(portfolio(), cash=-1.0))
    assert check_limits(inv).status is Status.INVALID_INPUT


# ---- WP8-5 optimisation ------------------------------------------------------------------------

DIAG = ((0.04, 0.0), (0.0, 0.01))
TWO = ((0.04, 0.002), (0.002, 0.01))


def test_equal_and_inverse_volatility() -> None:
    eq = optimize("EQUAL_WEIGHT", [1, 2, 3, 4], [[0.01 if i == j else 0.0 for j in range(4)]
                                                for i in range(4)])  # fmt: skip
    assert dict(eq.weights) == pytest.approx({1: 0.25, 2: 0.25, 3: 0.25, 4: 0.25})
    iv = optimize("INVERSE_VOLATILITY", [1, 2], DIAG)  # vols 0.2, 0.1 -> 1/3, 2/3
    assert dict(iv.weights) == pytest.approx({1: 1 / 3, 2: 2 / 3})


def test_risk_parity_uncorrelated_equals_inverse_volatility() -> None:
    rp = optimize("RISK_PARITY", [1, 2], DIAG)
    assert rp.status is Status.OK and rp.converged
    assert dict(rp.weights) == pytest.approx({1: 1 / 3, 2: 2 / 3}, rel=1e-8)
    assert dict(rp.risk_contributions) == pytest.approx({1: 0.5, 2: 0.5}, rel=1e-8)


def test_risk_parity_correlated_equal_contributions() -> None:
    cov = ((0.04, 0.006, 0.002), (0.006, 0.0225, 0.003), (0.002, 0.003, 0.01))
    rp = optimize("RISK_PARITY", [1, 2, 3], cov)
    assert rp.converged and sum(rp.weights.values()) == pytest.approx(1.0)
    assert all(v == pytest.approx(1 / 3, rel=1e-7) for v in rp.risk_contributions.values())


def test_min_variance_two_asset_closed_form_and_cap() -> None:
    s1, s2, c = 0.04, 0.01, 0.002
    w1 = (s2 - c) / (s1 + s2 - 2 * c)  # unconstrained long-only optimum (inside [0, 1])
    mv = optimize("MIN_VARIANCE", [1, 2], TWO)
    assert mv.converged and dict(mv.weights) == pytest.approx({1: w1, 2: 1 - w1}, abs=1e-7)
    capped = optimize("MIN_VARIANCE", [1, 2], TWO, max_weight=0.6)
    assert dict(capped.weights) == pytest.approx({1: 0.4, 2: 0.6}, abs=1e-7)
    inv_var = optimize("MIN_VARIANCE", [1, 2], DIAG)  # uncorrelated -> inverse variance
    assert dict(inv_var.weights) == pytest.approx({1: 0.2, 2: 0.8}, abs=1e-7)
    assert mv.expected_volatility == pytest.approx(
        math.sqrt((w1**2 * s1 + (1 - w1) ** 2 * s2 + 2 * w1 * (1 - w1) * c) * 252), rel=1e-6
    )


def test_caps_are_applied_and_flagged() -> None:
    iv = optimize("INVERSE_VOLATILITY", [1, 2, 3], ((0.04, 0, 0), (0, 0.01, 0), (0, 0, 0.0025)),
                  max_weight=0.5)  # fmt: skip
    assert max(iv.weights.values()) <= 0.5 + 1e-12 and sum(iv.weights.values()) == pytest.approx(1)
    assert any(f.startswith("CAPPED") for f in iv.flags)


@pytest.mark.parametrize(
    ("method", "cov", "max_w", "needle"),
    [
        ("NOPE", DIAG, 1.0, "unknown method"),
        ("EQUAL_WEIGHT", DIAG, 0.4, "infeasible"),
        ("RISK_PARITY", ((0.04, 0.05), (0.05, 0.01)), 1.0, "not positive definite"),
        ("MIN_VARIANCE", ((0.04, 0.001), (0.002, 0.01)), 1.0, "not symmetric"),
        ("MIN_VARIANCE", ((math.nan, 0.0), (0.0, 0.01)), 1.0, "not finite"),
        ("INVERSE_VOLATILITY", ((0.0, 0.0), (0.0, 0.01)), 1.0, "must be > 0"),
        ("EQUAL_WEIGHT", ((0.01,),), 1.0, "must be 2 x 2"),
    ],
)
def test_invalid_optimisation_inputs(method: str, cov: object, max_w: float, needle: str) -> None:
    ids = [1, 2]
    r = optimize(method, ids, cov, max_w)  # type: ignore[arg-type]
    assert r.status is Status.INVALID_INPUT and r.weights == {}
    assert any(needle in e for e in r.errors), r.errors


def test_optimisation_on_real_risk_report_covariance() -> None:
    rr = risk_report(portfolio())
    for m in ("EQUAL_WEIGHT", "INVERSE_VOLATILITY", "RISK_PARITY", "MIN_VARIANCE"):
        t = optimize(m, rr.covariance_ids, rr.covariance, max_weight=0.6)
        assert t.status is Status.OK and sum(t.weights.values()) == pytest.approx(1.0)
        assert all(0 <= w <= 0.6 + 1e-12 for w in t.weights.values())
        assert "nothing here places, cancels or changes orders" in t.note.lower()


# ---- WP8-6 sizing ------------------------------------------------------------------------------


def test_atr_hand_computed() -> None:
    d = weekdays(16)
    pts = [PricePoint(x, 10.0, known(x), 11.0, 9.0, is_final=True) for x in d]
    assert atr(pts) == pytest.approx(2.0)
    assert atr(pts[:14]) is None
    assert atr([replace(p, high=None) for p in pts]) is None
    gap = [PricePoint(d[0], 10.0, known(d[0]), 10.5, 9.5, is_final=True)] + [
        PricePoint(x, 13.0, known(x), 13.5, 12.5, is_final=True) for x in d[1:]]  # fmt: skip
    expected = 3.5  # first TR = max(1, |13.5-10|, |12.5-10|); then 1.0 each, Wilder smoothing
    trs = [expected] + [1.0] * 14
    a = sum(trs[:14]) / 14
    a = (a * 13 + trs[14]) / 14
    assert atr(gap) == pytest.approx(a)


BASE_REQ = SizingRequest("ZZA", 100.0, 100_000.0, 50_000.0, atr_value=2.0,
                         asset_volatility=0.3, adv_shares=100_000.0)  # fmt: skip


def test_size_is_the_tightest_candidate() -> None:
    s = suggest(BASE_REQ)
    # stops: ATR 100 - 2*2 = 96, percent 92 -> tighter 96; risk/share 4
    assert s.stop == 96.0 and s.stop_method == "ATR"
    assert dict(s.candidates) == {"risk_budget": 250, "weight_cap": 100, "cash": 500,
                                  "volatility": 100, "liquidity": 10_000}  # fmt: skip
    assert s.shares == 100 and s.notional == 10_000.0 and s.loss_at_stop == 400.0
    assert s.status is Status.OK and s.weight == pytest.approx(0.1)
    tight = suggest(replace(BASE_REQ, max_weight=0.5, target_volatility=0.6))
    assert tight.binding == "risk_budget" and tight.shares == 250


def test_missing_optional_inputs_are_flagged_partial() -> None:
    s = suggest(replace(BASE_REQ, asset_volatility=None, adv_shares=None, atr_value=None))
    assert s.status is Status.PARTIAL and s.stop_method == "PERCENT" and s.stop == 92.0
    assert {"VOLATILITY_UNKNOWN", "LIQUIDITY_UNKNOWN", "ATR_UNKNOWN"} == {
        f.split(":")[0] for f in s.flags}  # fmt: skip


def test_no_stop_means_no_size() -> None:
    s = suggest(replace(BASE_REQ, atr_value=None, stop_pct=None))
    assert s.status is Status.INSUFFICIENT_DATA and s.shares is None
    huge = suggest(replace(BASE_REQ, atr_value=80.0, stop_pct=None))  # stop 100 - 160 < 0
    assert huge.status is Status.INSUFFICIENT_DATA and huge.stop is None


def test_zero_size_and_invalid_inputs() -> None:
    z = suggest(replace(BASE_REQ, available_cash=50.0))
    assert z.status is Status.INSUFFICIENT_DATA and z.shares == 0 and z.binding == "cash"
    for kw in ({"entry_price": math.nan}, {"equity": 0.0}, {"risk_fraction": 0.2},
               {"atr_value": -1.0}, {"stop_pct": 0.9}, {"max_weight": math.inf}):  # fmt: skip
        bad = suggest(replace(BASE_REQ, **kw))  # type: ignore[arg-type]
        assert bad.status is Status.INVALID_INPUT and bad.shares is None and bad.errors
