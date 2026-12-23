"""Hand-checkable mathematical validation of the Phase 11 risk engine (Modules 1, 3)."""

from __future__ import annotations

import math
from datetime import date
from statistics import NormalDist

import pytest

from pqp.portfolio_risk import book, covariance, risk
from pqp.portfolio_risk.common import INSUFFICIENT_DATA, RiskError
from pqp.portfolio_risk.config import RiskConfig
from pqp.portfolio_risk.data import align
from tests.unit.portfolio_risk.synthetic import closes_from_returns, days

Z95 = NormalDist().inv_cdf(0.95)


def two_asset(n: int = 120) -> tuple[dict[str, dict[date, float]], list[date]]:
    # alternating pattern: exact sample moments are easy to compute by hand
    a = [0.01 if t % 2 == 0 else -0.01 for t in range(n)]
    b = [0.02 if t % 4 < 2 else -0.02 for t in range(n)]
    d = days(n + 1)
    return closes_from_returns({"A": a, "B": b}, d), d


def test_portfolio_volatility_var_and_contributions_match_hand_calculation() -> None:
    closes, d = two_asset()
    cfg = RiskConfig(estimator="SAMPLE", window=120, horizons=(1,), mc_sims=4000)
    al = align(closes, ["A", "B"], d[-1], 120, cfg.min_obs)
    assert al.n == 120
    r = risk.analyse(al, {"A": 0.6, "B": 0.4}, cfg)
    a, b = al.col("A"), al.col("B")
    n = len(a)
    ma, mb = sum(a) / n, sum(b) / n
    va = sum((x - ma) ** 2 for x in a) / (n - 1)
    vb = sum((x - mb) ** 2 for x in b) / (n - 1)
    cab = sum((x - ma) * (y - mb) for x, y in zip(a, b, strict=True)) / (n - 1)
    var_p = 0.36 * va + 0.16 * vb + 2 * 0.24 * cab
    sd = math.sqrt(var_p)
    assert r["volatility"]["value"] == pytest.approx(sd * math.sqrt(252), rel=1e-12)
    row = next(x for x in r["var"] if x["confidence"] == 0.95)
    assert row["parametric"]["value"] == pytest.approx(Z95 * sd, rel=1e-12)
    es = sd * NormalDist().pdf(Z95) / 0.05
    assert row["parametric_es"]["value"] == pytest.approx(es, rel=1e-12)
    # Euler: component VaRs add up to VaR; risk contributions add up to 1
    comp = sum(x["component_var_95_1d"] for x in r["assets"].values())
    assert comp == pytest.approx(Z95 * sd, rel=1e-10)
    assert sum(r["risk_contribution"].values()) == pytest.approx(1.0, rel=1e-12)
    rc_a = 0.6 * (va * 0.6 + cab * 0.4) / var_p
    assert r["risk_contribution"]["A"] == pytest.approx(rc_a, rel=1e-12)


def test_historical_var_and_es_use_the_kth_worst_return() -> None:
    closes, d = two_asset(100)
    cfg = RiskConfig(estimator="SAMPLE", horizons=(1,), mc_sims=1000)
    al = align(closes, ["A"], d[-1], 100, 40)
    r = risk.analyse(al, {"A": 1.0}, cfg)
    s = sorted(al.col("A"))
    k = math.ceil(100 * 0.05)  # 5
    row = next(x for x in r["var"] if x["confidence"] == 0.95)
    assert row["historical"]["value"] == pytest.approx(-s[k - 1])
    assert row["historical_es"]["value"] == pytest.approx(-sum(s[:k]) / k)


def test_monte_carlo_var_agrees_with_parametric_for_a_linear_book() -> None:
    closes, d = two_asset(200)
    cfg = RiskConfig(estimator="SAMPLE", horizons=(1, 10), mc_sims=20000)
    al = align(closes, ["A", "B"], d[-1], 200, 40)
    r = risk.analyse(al, {"A": 0.5, "B": 0.5}, cfg)
    for row in r["var"]:
        p, m = row["parametric"]["value"], row["monte_carlo"]["value"]
        assert m == pytest.approx(p, rel=0.04), row["horizon_days"]
        lo, hi = row["monte_carlo"]["inputs"]["band95"]
        assert lo <= m <= hi
    # 10-day parametric = sqrt(10) x 1-day
    p1 = next(x for x in r["var"] if x["horizon_days"] == 1 and x["confidence"] == 0.95)
    p10 = next(x for x in r["var"] if x["horizon_days"] == 10 and x["confidence"] == 0.95)
    assert p10["parametric"]["value"] == pytest.approx(math.sqrt(10) * p1["parametric"]["value"])


def test_monte_carlo_is_reproducible_with_its_seed() -> None:
    closes, d = two_asset(120)
    cfg = RiskConfig(horizons=(1,), mc_sims=3000)
    al = align(closes, ["A", "B"], d[-1], 120, 40)
    r1 = risk.analyse(al, {"A": 0.5, "B": 0.5}, cfg)
    r2 = risk.analyse(al, {"A": 0.5, "B": 0.5}, cfg)
    assert r1["var"][0]["monte_carlo"] == r2["var"][0]["monte_carlo"]


def test_drawdown_on_a_known_path() -> None:
    rets = [0.10, -0.20, 0.05, -0.10, 0.30]
    dd = risk.path_drawdowns(rets)
    # levels 1.1, .88, .924, .8316, 1.08108; the peak stays 1.1
    assert dd[1] == pytest.approx(0.88 / 1.1 - 1)
    assert min(dd) == pytest.approx(0.8316 / 1.1 - 1)
    assert dd[-1] == pytest.approx(1.08108 / 1.1 - 1)
    roll = risk.rolling_drawdown(rets, 2)
    assert roll[0] is None and roll[1] == pytest.approx(-0.2)


def test_concentration_hhi_and_effective_n() -> None:
    c = risk.concentration({"A": 0.5, "B": 0.3, "C": -0.2})
    assert c["hhi"] == pytest.approx(0.25 + 0.09 + 0.04)
    assert c["effective_n"] == pytest.approx(1 / 0.38)
    assert c["largest"]["symbol"] == "A"


def test_ledoit_wolf_shrinks_towards_scaled_identity_and_stays_psd() -> None:
    closes, d = two_asset(60)
    al = align(closes, ["A", "B"], d[-1], 60, 20)
    est = covariance.estimate([al.col("A"), al.col("B")], "LEDOIT_WOLF")
    assert 0 <= (est.shrinkage or 0) <= 1
    assert est.psd and est.eigenvalues[-1] > 0
    s = covariance.sample([al.col("A"), al.col("B")])
    # shrinkage pulls the off-diagonal towards 0
    assert abs(est.matrix[0][1]) <= abs(s[0][1]) + 1e-15


def test_non_psd_matrix_is_repaired_and_flagged() -> None:
    m = [[1.0, 0.9, 0.9], [0.9, 1.0, -0.9], [0.9, -0.9, 1.0]]
    fixed, vals, _cond, psd, repaired, flags = covariance.check(m)
    assert not psd and repaired and any("MODEL_INSTABILITY" in f for f in flags)
    assert min(vals) > 0
    low, _ = covariance.cholesky(fixed)
    assert low[0][0] > 0


def test_short_sample_is_insufficient_not_a_number() -> None:
    closes, d = two_asset(20)
    al = align(closes, ["A"], d[-1], 252, 40)
    r = risk.analyse(al, {"A": 1.0}, RiskConfig())
    assert r["status"] == INSUFFICIENT_DATA and "volatility" not in r


def test_valuation_with_fx_shorts_and_missing_price() -> None:
    pf = book.Portfolio("p", "t", book.Kind.MANUAL, "USD", (
        book.Position("A", book.AssetType.STOCK, 10, "USD", 900.0),
        book.Position("E", book.AssetType.STOCK, 5, "EUR"),
        book.Position("B", book.AssetType.STOCK, -4, "USD"),
        book.Position("X", book.AssetType.STOCK, 1, "USD"),
    ), {"USD": 1000.0}, allow_short=True)  # fmt: skip
    v = book.value(pf, {"A": 100.0, "E": 20.0, "B": 50.0}, {"EUR": 1.1})
    # NAV = 1000 + 110 - 200 + 1000 (X unpriced: not 0, listed)
    assert v.nav == pytest.approx(1910.0)
    assert v.unvalued == ("X",) and v.status == "PARTIAL"
    w = v.weights()
    assert w["E"] == pytest.approx(110 / 1910)
    assert v.gross == pytest.approx(1310 / 1910) and v.net == pytest.approx(910 / 1910)
    a = next(p for p in v.positions if p.symbol == "A")
    assert a.unrealized_pnl == pytest.approx(100.0)


def test_shorts_rejected_unless_allowed() -> None:
    with pytest.raises(RiskError):
        book.Portfolio("p", "t", book.Kind.ACTUAL,
                       positions=(book.Position("A", book.AssetType.STOCK, -1),))  # fmt: skip


def test_average_cost_replay_realised_pnl_and_fees() -> None:
    tx = (
        book.Transaction(date(2026, 1, 2), "DEPOSIT", amount=10_000),
        book.Transaction(date(2026, 1, 5), "BUY", "A", 10, 100.0, 1.0),
        book.Transaction(date(2026, 1, 6), "BUY", "A", 10, 120.0, 1.0),
        book.Transaction(date(2026, 1, 7), "SELL", "A", 5, 130.0, 1.0),
        book.Transaction(date(2026, 1, 8), "DIVIDEND", "A", amount=7.0),
    )
    r = book.replay(tx)
    # avg cost 110; realised = 5 x (130 - 110) - 1 (sell fee) - 2 (buy fees) = 97
    assert r.realized["A"] == pytest.approx(97.0)
    assert r.positions[0].quantity == 15 and r.positions[0].cost_basis == pytest.approx(1650)
    assert r.cash["USD"] == pytest.approx(10_000 - 1001 - 1201 + 649 + 7)
    assert r.fees == 3.0 and r.dividends == 7.0


def test_nav_curve_excludes_external_flows_from_returns() -> None:
    d = [date(2026, 1, 5), date(2026, 1, 6), date(2026, 1, 7)]
    tx = (book.Transaction(d[0], "DEPOSIT", amount=1000),
          book.Transaction(d[0], "BUY", "A", 10, 100.0),
          book.Transaction(d[2], "DEPOSIT", amount=500))  # fmt: skip
    c = {"A": {d[0]: 100.0, d[1]: 110.0, d[2]: 110.0}}
    out = book.nav_curve(tx, c, d)
    pts = out["points"]
    assert pts[1]["nav"] == pytest.approx(1100) and pts[1]["return"] == pytest.approx(0.1)
    assert pts[2]["nav"] == pytest.approx(1600) and pts[2]["return"] == pytest.approx(0.0)


def test_what_if_copy_is_a_separate_kind() -> None:
    pf = book.Portfolio("real", "mine", book.Kind.ACTUAL,
                        positions=(book.Position("A", book.AssetType.STOCK, 1),))  # fmt: skip
    w = pf.as_what_if()
    assert w.kind is book.Kind.WHAT_IF and w.id != pf.id and pf.kind is book.Kind.ACTUAL


def test_option_needs_its_real_multiplier() -> None:
    with pytest.raises(RiskError):
        book.OptionSpec("MU", "C", 100.0, date(2027, 1, 15), 0)
