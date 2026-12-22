"""WP8-2 return series and WP8-3 risk engine (SYNTHETIC TEST DATA). Expected values are derived
independently (hand arithmetic / closed forms)."""

import math
from dataclasses import replace
from datetime import timedelta
from statistics import pvariance

import pytest

from pqp.portfolio.contract import Holding, InstrumentData, PortfolioInput, PricePoint
from pqp.portfolio.returns import align, returns_of
from pqp.portfolio.risk import (
    correlation,
    covariance_matrix,
    drawdowns,
    equity_curve_risk,
    levels,
    risk_report,
    volatility,
)
from pqp.portfolio.types import Status
from tests.unit.phase8.fixtures import AS_OF, SRC, inst, known, market, path, portfolio, weekdays


def test_volatility_closed_form() -> None:
    a, n = 0.01, 100
    rets = [a if i % 2 == 0 else -a for i in range(n)]  # mean 0, sample var = a^2 n / (n - 1)
    assert volatility(rets) == pytest.approx(a * math.sqrt(n / (n - 1)) * math.sqrt(252))
    assert volatility([0.01]) is None


def test_drawdown_hand_computed() -> None:
    assert drawdowns([1.0, 1.2, 0.9, 1.0]) == pytest.approx((0.9 / 1.2 - 1, 1.0 / 1.2 - 1))
    assert drawdowns([1.0, 1.1, 1.2]) == (0.0, 0.0)
    assert drawdowns([1.0, 0.0, 1.0]) is None and drawdowns([1.0]) is None
    assert levels([0.1, -0.5]) == pytest.approx([1.0, 1.1, 0.55])


def test_correlation_and_covariance() -> None:
    x = [0.01, -0.02, 0.03, 0.005, -0.01]
    assert correlation(x, [2 * v + 1 for v in x]) == pytest.approx(1.0)
    assert correlation(x, [-v for v in x]) == pytest.approx(-1.0)
    assert correlation(x, [0.0] * 5) is None and correlation(x[:2], x[:2]) is None
    d = weekdays(len(x) + 1)
    data = InstrumentData(1, tuple(PricePoint(dd, c, known(dd), is_final=True) for dd, c in zip(
        d, levels(x, 100.0), strict=True)), "X", SRC)  # fmt: skip
    s1 = returns_of(data, AS_OF, min_obs=2)
    al = align([data, replace(data, instrument_id=2)], AS_OF, min_obs=2)
    cov = covariance_matrix(al)
    var = pvariance(s1.returns) * len(x) / (len(x) - 1)  # sample variance
    assert cov[0][0] == pytest.approx(var) and cov[0][1] == pytest.approx(var)


def test_returns_use_only_known_points_and_align_on_common_sessions() -> None:
    d = weekdays(5)
    pts = tuple(PricePoint(dd, 100.0 + i, known(dd), is_final=True) for i, dd in enumerate(d))
    late = PricePoint(
        d[-1], 500.0, AS_OF + timedelta(hours=1), is_final=True
    )  # revision known later
    s = returns_of(InstrumentData(1, (*pts, late), "X", SRC), AS_OF, min_obs=2)
    assert s.returns[-1] == pytest.approx(104.0 / 103.0 - 1)
    a = InstrumentData(1, (*pts, late), "X", SRC)
    b = InstrumentData(2, pts[:2] + pts[3:], "X", SRC)  # bar d[2] missing
    al = align([a, b], AS_OF, min_obs=2)
    # common PRICE sessions d0, d1, d3, d4 -> both returns of each row span the same interval
    assert al.sessions == (d[1], d[3], d[4])
    assert al.matrix[1] == pytest.approx((103.0 / 101.0 - 1, 103.0 / 101.0 - 1))
    assert returns_of(b, AS_OF, min_obs=2).gaps == 0  # weekday gap of 2 days is not > 4
    short = returns_of(InstrumentData(3, pts[:3], "X", SRC), AS_OF, min_obs=5)
    assert short.status is Status.INSUFFICIENT_DATA and "2 returns < 5" in short.reason


def test_portfolio_vol_series_matches_covariance_form() -> None:
    r = risk_report(portfolio(n_inst=4))
    assert r.status is Status.OK and r.observations == 252
    assert r.portfolio_volatility.value == pytest.approx(r.portfolio_volatility_cov.value,
                                                         rel=1e-9)  # fmt: skip
    assert r.portfolio_max_drawdown.value is not None and r.portfolio_max_drawdown.value <= 0
    assert r.average_correlation.status is Status.OK and len(r.correlations) == 6
    for i in r.instruments:
        assert i.volatility.status is Status.OK and i.days_to_liquidate.status is Status.OK


def test_concentration_and_liquidity_hand_computed() -> None:
    d = weekdays(80)
    flat = [100.0 * (1 + 0.001 * ((i % 7) - 3)) for i in range(80)]
    mkt = {1: inst(1, flat), 2: inst(2, flat)}
    p1, p2 = flat[-1] * 300, flat[-1] * 100
    holdings = (Holding(1, "A", 300.0, None, "TECH"), Holding(2, "B", 100.0, None, "HEALTH"))
    inp = PortfolioInput(AS_OF, "USD", 0.0, holdings, mkt)
    r = risk_report(inp)
    total = p1 + p2
    assert r.max_position_weight.value == pytest.approx(0.75)
    assert r.hhi.value == pytest.approx(0.75**2 + 0.25**2)
    assert r.effective_n.value == pytest.approx(1 / (0.75**2 + 0.25**2))
    assert r.max_sector_weight.value == pytest.approx(0.75)
    adv = sum(c * 1e6 for c in flat[-20:]) / 20  # fixture volume 1e6
    assert r.instruments[0].adv.value == pytest.approx(adv)
    assert r.max_days_to_liquidate.value == pytest.approx(p1 / (0.10 * adv))
    assert total == pytest.approx(r.snapshot.total_value)
    assert len(d) == 80


def test_missing_history_and_volume_are_partial_not_zero() -> None:
    mkt = market(3)
    mkt[3] = replace(mkt[3], prices=mkt[3].prices[-30:])  # 29 returns < 60
    r = risk_report(portfolio(n_inst=3, mkt=mkt))
    assert r.status is Status.PARTIAL and any("SHORT_HISTORY" in f for f in r.flags)
    assert r.portfolio_volatility.value is None
    assert r.portfolio_volatility.status is Status.INSUFFICIENT_DATA
    assert r.instruments[2].volatility.value is None
    nv = market(2)
    nv[2] = replace(nv[2], prices=tuple(replace(p, volume=None) for p in nv[2].prices))
    r2 = risk_report(portfolio(n_inst=2, mkt=nv))
    assert r2.max_days_to_liquidate.value is None and r2.status is Status.PARTIAL
    assert any(f.startswith("LIQUIDITY_UNKNOWN") for f in r2.flags)


def test_unvalued_or_invalid_portfolio_gives_no_risk_numbers() -> None:
    inp = portfolio(n_inst=2)
    mkt = dict(inp.market)
    del mkt[2]
    r = risk_report(replace(inp, market=mkt))
    assert r.status is Status.INSUFFICIENT_DATA and r.portfolio_volatility.value is None
    bad = risk_report(replace(inp, cash=math.nan))
    assert bad.status is Status.INVALID_INPUT and bad.hhi.value is None
    with pytest.raises(ValueError):
        risk_report(inp, participation=0.0)


def test_equity_curve_risk() -> None:
    eq = [100.0 * x for x in levels(path(100, 0.0, 0.01, 3, 1.0))]
    c = equity_curve_risk(eq)
    rets = [eq[i] / eq[i - 1] - 1 for i in range(1, len(eq))]
    assert c.status is Status.OK and c.volatility == pytest.approx(volatility(rets))
    assert equity_curve_risk(eq[:10]).status is Status.INSUFFICIENT_DATA
    assert equity_curve_risk([1.0, math.nan] * 40).status is Status.INVALID_INPUT
    assert equity_curve_risk([1.0, 0.0] * 40).status is Status.INVALID_INPUT


def test_risk_report_is_deterministic() -> None:
    assert risk_report(portfolio()) == risk_report(portfolio())


def test_gaps_are_flagged() -> None:
    d = weekdays(80)
    pts = tuple(PricePoint(dd, 100.0 + (i % 5), known(dd), is_final=True) for i, dd in enumerate(d))
    holed = InstrumentData(1, pts[:40] + pts[46:], "X", SRC)  # 6 sessions missing
    assert returns_of(holed, AS_OF).gaps == 1
    r = risk_report(PortfolioInput(AS_OF, "USD", 0.0, (Holding(1, "A", 1.0),), {1: holed}))
    assert any(f.startswith("PRICE_GAPS") for f in r.flags)
