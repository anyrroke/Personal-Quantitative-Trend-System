"""Stress, factor, budget, optimiser, options, what-if, alignment and regime tests (Modules 2,
4-9, 11.6) on fixed, reproducible data."""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta

import pytest

from pqp.portfolio_risk import (
    book,
    budget,
    exposure,
    factors,
    optimize,
    options_risk,
    regime,
    stress,
    whatif,
)
from pqp.portfolio_risk.common import INFEASIBLE, OK, RiskError
from pqp.portfolio_risk.config import DEFAULT_REGIME_MAP, BudgetConfig, OptimizerConfig, RiskConfig
from pqp.portfolio_risk.data import align
from pqp.portfolio_risk.engine import Context, MarketData, OptionQuote, build
from tests.unit.portfolio_risk.synthetic import TAXONOMY, closes_from_returns, days, factor_market

UTC_NOW = datetime(2026, 12, 18, 21, 0, tzinfo=UTC)


# ---------------------------------------------------------------- alignment / data quality
def test_alignment_ignores_future_prices_and_excludes_short_history() -> None:
    d = days(80)
    c: dict[str, dict[date, float]] = {
        "A": {x: 100.0 + i for i, x in enumerate(d)},
        "B": {x: 50.0 for x in d[60:]},
    }
    c["A"][d[-1] + timedelta(days=3)] = 1e9  # a "future" print
    al = align(c, ["A", "B"], d[-1], 60, 20)
    assert "B" in al.excluded and al.symbols == ("A",)
    assert all(x <= d[-1] for x in al.dates)
    assert al.col("A")[-1] == pytest.approx((100 + 79) / (100 + 78) - 1)


def test_alignment_skips_sessions_not_shared_and_flags_invalid_and_stale() -> None:
    d = days(70)
    a = {x: 100.0 + i for i, x in enumerate(d)}
    b = {x: 10.0 for x in d}
    del b[d[30]]  # halted one day
    b[d[40]] = -1.0  # bad print
    c = {"A": a, "B": b, "C": {x: 5.0 for x in d[:-10]}}
    al = align(c, ["A", "B", "C"], d[-1], 60, 20)
    assert d[30] not in al.dates and d[40] not in al.dates
    assert "INVALID_PRICE" in al.flags["B"]
    assert "STALE_DATA" in al.flags["C"] or "C" in al.excluded


# ---------------------------------------------------------------- stress
def stress_input(weights: dict[str, float], extra: tuple[str, ...] = ()) -> stress.StressInput:
    closes, d = factor_market()
    syms = [*weights, *extra, "^NDX", "^GSPC", "^SOX", "^VIX"]
    al = align(closes, syms, d[-1], 252, 40)
    return stress.StressInput(
        al,
        closes,
        weights,
        {s: TAXONOMY.of(s).sector for s in weights},
        {s: TAXONOMY.of(s).themes for s in weights},
        1_000_000.0,
    )


def test_factor_shock_propagates_through_correlation_not_by_adding_drops() -> None:
    inp = stress_input({"TECH": 0.4, "UTIL": 0.3, "HEDGE": 0.3})
    sc = stress.Scenario("NDX_-10", "NDX -10%", "FACTOR", {"NDX": -0.10})
    r = stress.run(inp, [sc])["scenarios"][0]
    moves = {a["symbol"]: a["return"] for a in r["assets"]}
    assert moves["TECH"] == pytest.approx(-0.12, abs=0.01)  # beta 1.2
    assert abs(moves["UTIL"]) < 0.02  # independent
    assert moves["HEDGE"] == pytest.approx(0.08, abs=0.01)  # beta -0.8: an offset
    assert r["best_offsets"][0]["symbol"] == "HEDGE"
    assert r["pnl"] == pytest.approx(
        sum(0.4 * moves["TECH"] + 0.3 * moves["UTIL"] + 0.3 * moves["HEDGE"] for _ in [0])
    )
    assert r["residual_sd"] > 0
    # other factors move by their conditional expectation (SPX implied down)
    assert r["implied_factor_moves"]["SPX"] < 0


def test_semiconductor_crash_and_overlay_and_drawdown() -> None:
    inp = stress_input({"SEMI": 0.5, "TECH": 0.5})
    inp.current_drawdown = -0.05
    sc = stress.Scenario("AI", "AI", "FACTOR", {"SOX": -0.30}, {"AI Infrastructure": -0.10})
    r = stress.run(inp, [sc])["scenarios"][0]
    semi = next(a for a in r["assets"] if a["symbol"] == "SEMI")
    assert semi["overlay"] == -0.10 and semi["return"] < -0.5
    assert r["scenario_drawdown"] == pytest.approx(0.95 * (1 + r["pnl"]) - 1)
    assert r["sectors"]["Semiconductors"] < 0
    assert r["risk_concentration"]["asset_before"]


def test_correlation_breakdown_raises_var_and_historical_replay() -> None:
    inp = stress_input({"TECH": 0.5, "UTIL": 0.5})
    out = stress.run(inp, [stress.Scenario("C", "c", "CORRELATION", theta=0.8),
                           stress.Scenario("H", "h", "HISTORICAL", start=inp.aligned.dates[10],
                                           end=inp.aligned.dates[50])])  # fmt: skip
    c, h = out["scenarios"]
    assert c["after"]["var_95_1d"] > c["before"]["var_95_1d"]
    closes = inp.closes
    exp = 0.5 * (closes["TECH"][inp.aligned.dates[50]] / closes["TECH"][inp.aligned.dates[10]] - 1)
    exp += 0.5 * (closes["UTIL"][inp.aligned.dates[50]] / closes["UTIL"][inp.aligned.dates[10]] - 1)
    assert h["pnl"] == pytest.approx(exp)


def test_unknown_factor_is_reported_not_invented() -> None:
    inp = stress_input({"TECH": 1.0})
    r = stress.run(inp, [stress.Scenario("U", "u", "FACTOR", {"USD": 0.03})])["scenarios"][0]
    assert r["status"] == "INSUFFICIENT_DATA" and r["pnl"] is None


def test_long_put_gains_in_a_crash_by_full_repricing() -> None:
    p = options_risk.OptionPosition("P", "TECH", "P", 95.0, date(2027, 3, 19), 10, 100, 100.0,
                                    0.4)  # fmt: skip
    ex = options_risk.Exposure("P", "TECH", p, date(2026, 12, 18), 1_000_000.0)
    inp = stress_input({"UTIL": 0.5}, ("TECH",))
    inp.options = [ex]
    r = stress.run(inp, [stress.Scenario("N", "n", "FACTOR", {"NDX": -0.20}, iv_shift=0.5)])
    row = next(a for a in r["scenarios"][0]["assets"] if a["symbol"] == "P")
    assert row["pnl"] > 0 and row["method"].startswith("Black-Scholes")
    missing = stress_input({"UTIL": 0.5})
    missing.options = [ex]
    r2 = stress.run(missing, [stress.Scenario("N", "n", "FACTOR", {"NDX": -0.20})])
    row2 = next(a for a in r2["scenarios"][0]["assets"] if a["symbol"] == "P")
    assert row2["pnl"] is None  # underlying without history: not invented


# ---------------------------------------------------------------- factors
def test_factor_regression_recovers_known_loadings_and_flags_collinearity() -> None:
    rng = random.Random(3)
    n = 300
    d = days(n + 1)
    m = [rng.gauss(0, 0.01) for _ in range(n)]
    semi_sp = [rng.gauss(0, 0.008) for _ in range(n)]
    rets = {"SPY": m, "SOXX": [a + b for a, b in zip(m, semi_sp, strict=True)],
            "XLK": [a + rng.gauss(0, 0.005) for a in m],
            "XLK2": [a + rng.gauss(0, 0.005) for a in m]}  # fmt: skip
    rets["X"] = [1.2 * a + 0.5 * b + rng.gauss(0, 0.002) for a, b in zip(m, semi_sp, strict=True)]
    closes = closes_from_returns(rets, d)
    specs = (factors.FactorSpec("MKT", "m", "SPY"), factors.FactorSpec("SEMI", "s", "SOXX", "SPY"),
             factors.FactorSpec("TECH", "t", "XLK", "SPY"))  # fmt: skip
    al = align(closes, ["X", "SPY", "SOXX", "XLK"], d[-1], 300, 40)
    r = factors.analyse(al, {"X": 1.0}, specs)
    b = r["exposure"]
    assert b["MKT"] == pytest.approx(1.2, abs=0.08)
    assert b["SEMI"] == pytest.approx(0.5, abs=0.08)
    assert abs(b["TECH"]) < 0.15
    assert sum(v for v in r["risk_contribution"].values()) + r[
        "residual_share_of_variance"
    ] == pytest.approx(1.0, abs=1e-9)
    assert r["interpretation"].startswith("statistical association")
    short = align(closes, ["X", "SPY", "SOXX", "XLK"], d[-1], 25, 10)  # < 3k + 20 = 29
    assert factors.analyse(short, {"X": 1.0}, specs)["status"] == "INSUFFICIENT_DATA"
    # two near-identical factors -> collinearity flagged
    v = factors.vif({"a": m, "b": [x + 1e-6 * i for i, x in enumerate(m)]})
    assert v["a"] is None or v["a"] > 5


# ---------------------------------------------------------------- budget
COV3 = [[0.04, 0.006, 0.0], [0.006, 0.09, 0.0], [0.0, 0.0, 0.01]]


def test_equal_risk_contribution_and_risk_budgets() -> None:
    r = budget.risk_budget_weights(COV3)
    assert max(abs(x - 1 / 3) for x in r["risk_contributions"]) < 1e-9
    rb = budget.risk_budget_weights(COV3, [0.5, 0.3, 0.2])
    assert rb["risk_contributions"] == pytest.approx([0.5, 0.3, 0.2], abs=1e-9)
    assert sum(rb["weights"]) == pytest.approx(1.0)


def test_budget_breach_lists_contributors_and_feasible_proposal() -> None:
    syms = ["SEMI", "TECH", "UTIL"]
    fn = budget.risk_summary(COV3, syms, periods=1)
    cfg = BudgetConfig(max_asset_risk_contribution=None, max_sector_risk_contribution=0.45,
                       max_theme_exposure=None, max_volatility=None, max_drawdown=None,
                       max_gross=None, max_net=None, min_cash=0.10, max_beta=None,
                       max_var_95_1d=None)  # fmt: skip
    w = {"SEMI": 0.6, "TECH": 0.2, "UTIL": 0.15}
    out = budget.evaluate(w, 0.05, cfg, fn, TAXONOMY)
    sec = next(c for c in out["checks"] if c["metric"] == "sector_risk_contribution")
    assert sec["object"] == "Semiconductors" and sec["status"] == "BREACH"
    assert sec["allowed"] == 0.45 and sec["contributors"][0]["symbol"] == "SEMI"
    prop = sec["proposals"][0]
    assert prop["feasible"]
    assert prop["metric_after"] == pytest.approx(0.45, abs=1e-6)
    assert prop["after"]["volatility"] < prop["before"]["volatility"]
    cash = next(c for c in out["checks"] if c["metric"] == "cash_reserve")
    assert cash["status"] == "BREACH"
    assert not any(c["metric"] == "portfolio_volatility" for c in out["checks"])  # not set


def test_unknown_metric_is_unknown_not_within() -> None:
    fn = budget.risk_summary(COV3, ["SEMI", "TECH", "UTIL"], periods=1)
    out = budget.evaluate({"SEMI": 0.3}, 0.0, BudgetConfig(), fn, TAXONOMY, max_drawdown=None)
    dd = next(c for c in out["checks"] if c["metric"] == "max_drawdown")
    assert dd["status"] == "UNKNOWN"


def test_drawdown_warning_line_and_limit() -> None:
    fn = budget.risk_summary(COV3, ["SEMI", "TECH", "UTIL"], periods=1)
    cfg = BudgetConfig(max_drawdown=0.05, drawdown_warning=0.04)

    def status(dd: float) -> str:
        out = budget.evaluate({"SEMI": 0.3}, 0.0, cfg, fn, TAXONOMY, max_drawdown=-dd)
        return str(next(c for c in out["checks"] if c["metric"] == "max_drawdown")["status"])

    assert [status(d) for d in (0.039, 0.04, 0.05, 0.0501)] == [
        "WITHIN", "NEAR", "NEAR", "BREACH"]  # fmt: skip
    # without a warning line the general near_fraction (0.9 x 5% = 4.5%) applies
    plain = BudgetConfig(max_drawdown=0.05)
    out = budget.evaluate({"SEMI": 0.3}, 0.0, plain, fn, TAXONOMY, max_drawdown=-0.04)
    assert next(c for c in out["checks"] if c["metric"] == "max_drawdown")["status"] == "WITHIN"


# ---------------------------------------------------------------- optimiser
def problem(cov: list[list[float]], **cons: object) -> optimize.Problem:
    n = len(cov)
    syms = [f"S{i}" for i in range(n)]
    c = optimize.Constraints(**cons)  # type: ignore[arg-type]
    return optimize.Problem(syms, cov, [0.08] * n, [1.0 / n] * n, 0.0, c,
                            OptimizerConfig(cost_bps=0.0))  # fmt: skip


def test_min_variance_two_assets_matches_the_closed_form() -> None:
    s1, s2, c = 0.04, 0.09, 0.006
    r = optimize.solve(problem([[s1, c], [c, s2]]), "MIN_VARIANCE")
    w1 = (s2 - c) / (s1 + s2 - 2 * c)
    assert r["status"] == OK
    assert r["weights"]["S0"] == pytest.approx(w1, abs=1e-5)


def test_bounds_groups_cash_and_turnover_are_respected() -> None:
    p = problem(COV3, default_upper=0.5, min_cash=0.1,
                groups={"G": (("S0", "S1"), 0.4)}, turnover_max=0.5)  # fmt: skip
    r = optimize.solve(p, "MIN_VARIANCE")
    w = r["weights"]
    assert r["status"] == OK, r["violations"]
    assert all(v <= 0.5 + 1e-6 for v in w.values())
    assert w["S0"] + w["S1"] <= 0.4 + 1e-6 and r["cash"] >= 0.1 - 1e-6
    assert sum(abs(w[s] - 1 / 3) for s in w) <= 0.5 + 1e-6
    assert sum(w.values()) + r["cash"] == pytest.approx(1.0, abs=1e-6)


def test_infeasible_constraints_are_reported() -> None:
    p = problem(COV3, lower={"S0": 0.5, "S1": 0.5}, groups={"G": (("S0", "S1"), 0.6)})
    r = optimize.solve(p, "MIN_VARIANCE")
    assert r["status"] == INFEASIBLE and r["violations"]


def test_max_sharpe_two_uncorrelated_assets_tangency() -> None:
    cov = [[0.04, 0.0], [0.0, 0.01]]
    p = optimize.Problem(["A", "B"], cov, [0.08, 0.04], [0.5, 0.5], 0.0,
                         optimize.Constraints(), OptimizerConfig(cost_bps=0.0))  # fmt: skip
    r = optimize.solve(p, "MAX_SHARPE")
    # tangency w ~ S^-1 mu = (2, 4) -> (1/3, 2/3), Sharpe = sqrt(mu' S^-1 mu) = sqrt(0.32)
    assert r["after"]["sharpe"] == pytest.approx(math.sqrt(0.32), rel=0.01)
    assert r["frontier"]


def test_target_volatility_scales_with_cash_and_risk_parity() -> None:
    p = problem(COV3, target_volatility=0.08)
    r = optimize.solve(p, "TARGET_VOLATILITY")
    assert r["after"]["volatility"] == pytest.approx(0.08, rel=1e-3) and r["cash"] > 0
    rp = optimize.solve(problem(COV3), "RISK_PARITY")
    rc = rp["after"]["risk_contribution"]
    assert max(rc.values()) - min(rc.values()) < 1e-6
    md = optimize.solve(problem(COV3), "MAX_DIVERSIFICATION")
    assert md["status"] == OK and md["solver"]["diversification_ratio"] > 1


def test_equilibrium_returns_carry_no_views_and_history_is_shrunk() -> None:
    mu, info = optimize.expected_returns("EQUILIBRIUM", COV3, 4.0)
    assert info["source"] == "EQUILIBRIUM" and mu[0] == pytest.approx(4 * (0.04 + 0.006) / 3)
    cols = [[0.001] * 100, [0.003] * 100, [0.0] * 100]
    mu2, info2 = optimize.expected_returns("SHRUNK_HISTORICAL", COV3, 4.0, cols, 0.5)
    grand = sum(info2["raw_means"]) / 3
    assert mu2[1] == pytest.approx(0.5 * info2["raw_means"][1] + 0.5 * grand)


def test_sensitivity_is_deterministic() -> None:
    rng = random.Random(5)
    rows = [[rng.gauss(0, 0.01), rng.gauss(0, 0.02), rng.gauss(0, 0.005)] for _ in range(250)]

    def build_p(rs: Sequence[Sequence[float]]) -> optimize.Problem:
        cols = [[r[i] for r in rs] for i in range(3)]
        from pqp.riskmodel.linalg import covariance as cv_

        cov = [[v * 252 for v in row] for row in cv_(cols)]
        return problem(cov)

    p = build_p(rows)
    a = optimize.sensitivity(p, "MIN_VARIANCE", rows, build_p)
    b = optimize.sensitivity(p, "MIN_VARIANCE", rows, build_p)
    assert a == b and a["stability"] in ("STABLE", "UNSTABLE")


# ---------------------------------------------------------------- options
def test_option_exposures_use_multiplier_sign_and_never_premium() -> None:
    today = date(2026, 12, 18)
    long_call = options_risk.OptionPosition("C", "MU", "C", 100.0, date(2027, 3, 19), 2, 100,
                                            100.0, 0.5, price=12.0)  # fmt: skip
    short_put = options_risk.OptionPosition("P", "MU", "P", 90.0, date(2027, 3, 19), -3, 100,
                                            100.0, 0.5, price=6.0)  # fmt: skip
    no_iv = options_risk.OptionPosition("X", "MU", "C", 120.0, date(2027, 3, 19), 1, 100,
                                        100.0, None)  # fmt: skip
    r = options_risk.analyse([long_call, short_put, no_iv], {"MU": 50}, 1_000_000.0, today)
    rows = {x["code"]: x for x in r["positions"]}
    g = options_risk.greeks(long_call, today)
    assert rows["C"]["dollar_delta"] == pytest.approx(g["delta"] * 100 * 2 * 100.0)
    assert rows["P"]["delta_shares"] > 0  # written put = long delta
    assert rows["P"]["vega_per_vol_point"] < 0  # short vega
    assert rows["X"]["status"] == "INSUFFICIENT_DATA" and "X" in r["missing"]
    assert rows["C"]["premium_value"] == pytest.approx(12 * 100 * 2)
    grid = r["scenario_grid"]
    zero = grid["pnl"][grid["spot"].index(0.0)][grid["iv"].index(0.0)]
    assert zero == pytest.approx(0.0, abs=1e-12)
    assert r["by_underlying"]["MU"]["stock_dollar_delta"] == pytest.approx(5000.0)


def test_vendor_greeks_are_used_when_complete() -> None:
    p = options_risk.OptionPosition("C", "MU", "C", 100.0, date(2027, 3, 19), 1, 100, 100.0,
                                    0.5, vendor_delta=0.55, vendor_gamma=0.01,
                                    vendor_vega=0.2, vendor_theta=-0.05)  # fmt: skip
    g = options_risk.greeks(p, date(2026, 12, 18))
    assert g["source"] == "VENDOR" and g["delta"] == 0.55


# ---------------------------------------------------------------- full engine + what-if
def market() -> MarketData:
    closes, d = factor_market()
    return MarketData(closes, d[-1], sources={s: "synthetic" for s in closes})


def model_pf() -> book.Portfolio:
    return book.Portfolio("m", "model", book.Kind.MODEL, "USD", (
        book.Position("SEMI", book.AssetType.STOCK, 300),
        book.Position("TECH", book.AssetType.STOCK, 200),
        book.Position("UTIL", book.AssetType.STOCK, 200),
    ), {"USD": 20_000.0})  # fmt: skip


def ctx() -> Context:
    return Context(TAXONOMY, RiskConfig(mc_sims=2000), BudgetConfig(),
                   (stress.Scenario("NDX", "n", "FACTOR", {"NDX": -0.1}),))  # fmt: skip


def test_full_engine_report_has_every_part_and_governance() -> None:
    r = build(model_pf(), market(), ctx(), UTC_NOW)
    for k in (
        "valuation",
        "risk",
        "windows",
        "exposure",
        "stress",
        "factors",
        "budget",
        "data_quality",
        "governance",
    ):
        assert k in r, k
    g = r["governance"]
    assert g["risk_config"]["hash"] and g["input_version"] and g["calibration"]
    sec = {x["group"]: x for x in r["exposure"]["dimensions"]["sector"]}
    assert sec["Semiconductors"]["members"] == ["SEMI"]
    # only SPY (MKT) exists in this synthetic market: the others are listed, not invented
    assert r["factors"]["status"] == "PARTIAL"
    assert "MOM" in r["factors"]["missing_factors"] and "MKT" not in r["factors"]["missing_factors"]
    themes = r["exposure"]["dimensions"]["theme"]
    assert sum(t["gross"] for t in themes) > r["valuation"].gross - 1e-9  # overlap shown
    assert "must not be added" in r["exposure"]["theme_note"]


def test_what_if_leaves_the_original_untouched_and_preserves_nav() -> None:
    pf = model_pf()
    md = market()
    before_version = pf.version
    out = whatif.simulate(pf, [{"op": "add_weight", "symbol": "UTIL", "weight": 0.05},
                               {"op": "set_quantity", "symbol": "NOPE", "quantity": 5}],
                          md, ctx(), UTC_NOW)  # fmt: skip
    assert pf.version == before_version and pf.kind is book.Kind.MODEL
    assert out["applied"] == 1 and out["edits"][1]["status"] == "REJECTED"
    b, a = out["before"]["valuation"], out["after"]["valuation"]
    assert a.nav == pytest.approx(b.nav)
    wu = {p.symbol: p.weight for p in a.positions}["UTIL"]
    wb = {p.symbol: p.weight for p in b.positions}["UTIL"]
    assert wu - wb == pytest.approx(0.05, abs=1e-9)
    assert out["after"]["portfolio"]["kind"] == "WHAT_IF"
    assert any(r["metric"] == "volatility" for r in out["comparison"]["rows"])


def test_engine_mixed_book_with_an_option() -> None:
    md = market()
    spec = book.OptionSpec("TECH", "P", 90.0, date(2027, 3, 19), 100)
    pf = book.Portfolio("o", "o", book.Kind.PAPER, "USD", (
        book.Position("TECH", book.AssetType.STOCK, 200),
        book.Position(spec.code, book.AssetType.OPTION, 2, option=spec),
    ), {"USD": 10_000.0})  # fmt: skip
    spot = list(md.closes["TECH"].values())[-1]
    md2 = MarketData(md.closes, md.as_of,
                     options={spec.code: OptionQuote(spot, 0.45, 3.0)})  # fmt: skip
    r = build(pf, md2, ctx(), UTC_NOW)
    assert r["options"]["positions"][0]["greeks_source"] == "MODEL_FROM_IV"
    assert (
        r["risk"]["assets"]["TECH"]["delta_equivalent_weight"]
        < r["risk"]["assets"]["TECH"]["weight"]
    )  # the long put hedges delta


def test_unpriced_book_is_insufficient() -> None:
    pf = book.Portfolio("x", "x", book.Kind.MANUAL,
                        positions=(book.Position("NOPE", book.AssetType.STOCK, 1),))  # fmt: skip
    r = build(pf, market(), ctx(), UTC_NOW)
    assert r["status"] == "INSUFFICIENT_DATA"


# ---------------------------------------------------------------- regime + taxonomy
def test_regime_mapping_scales_limits_and_adds_checks() -> None:
    out = regime.apply("HIGH_VOLATILITY", BudgetConfig(), DEFAULT_REGIME_MAP,
                       {"SEMI": 0.5}, {"SEMI": 1.6})  # fmt: skip
    assert out["budget"].max_volatility == pytest.approx(0.15 * 0.75)
    assert out["budget"].max_sector_risk_contribution == pytest.approx(0.45 * 0.8)
    assert out["checks"][0]["check"] == "HIGH_BETA_CONCENTRATION"
    assert regime.apply("UNKNOWN_REGIME", BudgetConfig(), DEFAULT_REGIME_MAP)["rule"] is None


def test_taxonomy_needs_a_version_and_rejects_duplicates() -> None:
    with pytest.raises(RiskError):
        exposure.Taxonomy.from_mapping({"symbols": {}})
    with pytest.raises(RiskError):
        exposure.Taxonomy.from_mapping({"version": "v", "symbols": {"a": {}, "A": {}}})
    assert TAXONOMY.of("ZZZ").source == "NOT_CLASSIFIED"


def test_align_lists_a_symbol_once_even_when_requested_twice() -> None:
    # SPY held AND used as the benchmark: the covariance / heatmap must not show it twice
    from pqp.portfolio_risk.data import align

    closes, dates = factor_market(120)
    al = align(closes, ["SEMI", "SPY", "SPY", "SEMI"], dates[-1], 100, 40)
    assert al.symbols == ("SEMI", "SPY")
