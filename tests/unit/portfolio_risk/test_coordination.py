"""Strategy coordination tests: adapters, consensus, conflicts, sizing and the 11.10 scenarios
A-I on a fixed synthetic market (seeded; not market data)."""

from __future__ import annotations

import random
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from pqp.coordination import consensus, regime_map, signals, simulate
from pqp.coordination.config import CoordinationConfig
from pqp.coordination.coordinate import Inputs, run
from pqp.portfolio_risk import book
from pqp.portfolio_risk.config import BudgetConfig, RiskConfig
from pqp.portfolio_risk.engine import Context, MarketData
from pqp.portfolio_risk.exposure import Taxonomy
from tests.unit.portfolio_risk.synthetic import closes_from_returns, days

NOW = datetime(2026, 12, 18, 21, 0, tzinfo=UTC)
AS_OF = date(2026, 12, 18)
CFG = CoordinationConfig()
SEMIS = ("MU", "NVDA", "AMD", "MRVL")
TAX = Taxonomy.from_mapping({
    "version": "test-coord-v1", "updated": "2026-12-23",
    "symbols": {
        **{s: {"sector": "Semiconductors", "themes": ["Semiconductor", "AI Infrastructure"]}
           for s in SEMIS},
        "XLU": {"sector": "Utilities", "asset_class": "ETF"},
        "SPY": {"sector": "Index", "asset_class": "ETF"},
    },
})  # fmt: skip
LOOSE = BudgetConfig(max_asset_risk_contribution=None, max_sector_risk_contribution=None,
                     max_theme_exposure=None, max_volatility=None, max_drawdown=None,
                     max_gross=1.0, max_net=1.0, min_cash=0.0, max_beta=None,
                     max_var_95_1d=None)  # fmt: skip


def market(n: int = 300) -> dict[str, dict[date, float]]:
    rng = random.Random(11)
    d = days(n + 1)
    m = [rng.gauss(0.0003, 0.009) for _ in range(n)]
    sox = [1.5 * x + rng.gauss(0, 0.008) for x in m]
    rets = {"SPY": m, "XLU": [0.3 * x + rng.gauss(0, 0.007) for x in m]}
    for i, s in enumerate(SEMIS):
        rets[s] = [(1.0 + 0.1 * i) * x + rng.gauss(0, 0.01) for x in sox]
    return closes_from_returns(rets, d)


CLOSES = market()


def cta_row(sym: str, comp: float, tfs: dict[str, float | None] | None = None,
            target: float = 0.08, day: date = AS_OF, regime: str = "TRENDING",
            vol_pct: float = 0.5) -> dict[str, Any]:  # fmt: skip
    d = "LONG" if comp >= 0.2 else "NEUTRAL"  # the CTA pool runs long-only
    return {"symbol": sym, "date": day, "composite": comp, "direction": d,
            "strength_label": "STRONG" if abs(comp) >= 0.6 else "MODERATE",
            "confidence": 0.8, "confidence_label": "HIGH", "regime": regime,
            "vol_percentile": vol_pct, "close": 100.0,
            "timeframes": tfs if tfs is not None else
            {"1d": comp, "4h": 0.5, "1h": 0.5, "30m": 0.4, "15m": 0.4},
            "position": {"weight": target if d == "LONG" else 0.0, "binding": "VOL_TARGET"},
            "flags": []}  # fmt: skip


def sigs_for(sym: str, comp: float = 0.7, tfs: dict[str, float | None] | None = None,
             options: float | None = 0.4, valuation: str | None = "FAIRLY_VALUED",
             target: float = 0.08, day: date = AS_OF) -> list[signals.Signal]:  # fmt: skip
    out = signals.from_cta(cta_row(sym, comp, tfs, target, day), sym, NOW, CFG)
    sent = ({"as_of": NOW.isoformat(), "components": {"directional_optimism":
            {"score": options, "confidence": 0.7}}} if options is not None else None)  # fmt: skip
    out.append(signals.from_options(sym, NOW, CFG, sentiment=sent))
    val = {"report": {"valuation_status": valuation, "fair_value": 90.0, "current_price": 100.0,
                      "margin_of_safety": -0.1}} if valuation else None  # fmt: skip
    out.append(signals.from_valuation(sym, val, NOW - timedelta(days=10), NOW, CFG))
    return out


def inputs(weights: dict[str, float], sigs: list[signals.Signal], budget: BudgetConfig,
           **kw: Any) -> Inputs:  # fmt: skip
    cash = 1 - sum(weights.values())
    return Inputs(weights, cash, CLOSES, AS_OF, sigs, TAX, budget, RiskConfig(), **kw)


def row(out: dict[str, Any], sym: str) -> dict[str, Any]:
    return next(r for r in out["instruments"] if r["symbol"] == sym)


def codes(r: dict[str, Any]) -> set[str]:
    return {c["code"] for c in r["conflicts"]}


# ------------------------------------------------------------------ adapters
def test_direction_thresholds_and_unknown() -> None:
    assert signals.direction_of(None, CFG) == "UNKNOWN"
    assert signals.direction_of(0.1, CFG) == "NEUTRAL"
    assert signals.direction_of(-0.3, CFG) == "BEARISH"
    assert signals.direction_of(0.7, CFG) == "STRONG_BULLISH"


def test_cta_adapter_keeps_raw_and_reads_long_only_negative_trend_as_bearish() -> None:
    r = cta_row("MU", -0.4)
    s = signals.from_cta(r, "MU", NOW, CFG)
    cta = s[0]
    assert cta.direction == "BEARISH" and cta.raw["direction"] == "NEUTRAL"
    assert "CTA_LONG_ONLY_NO_SHORT_POSITION" in cta.flags
    assert cta.raw == r  # raw output untouched
    hz = {x.strategy: x.horizon for x in s}
    assert hz["MTF_4H"] == "SHORT" and hz["MTF_15M"] == "INTRADAY" and hz["MTF_1D"] == "MEDIUM"


def test_options_unknown_when_missing_and_risk_reversal_fallback() -> None:
    assert signals.from_options("X", NOW, CFG).direction == "UNKNOWN"
    edge = {
        "generated_at": NOW.isoformat(),
        "options_edge": {"summary": {"call25_iv": 0.30, "put25_iv": 0.34}},
    }
    s = signals.from_options("X", NOW, CFG, edge=edge)
    assert s.score == pytest.approx(-0.8) and s.direction == "STRONG_BEARISH"
    assert "UNCALIBRATED" in s.flags


def test_dcf_is_valuation_context_not_a_trading_signal() -> None:
    s = signals.from_valuation("X", {"report": {"valuation_status": "SEVERELY_OVERVALUED"}},
                               NOW, NOW, CFG)  # fmt: skip
    assert s.kind == "VALUATION_CONTEXT" and s.horizon == "LONG"
    assert s.risk_context["valuation"] == "EXTREMELY_EXPENSIVE"


# ------------------------------------------------------------------ consensus
def test_requirement_example_mu_mixed() -> None:
    s = sigs_for("MU", 0.6, {"1d": 0.5, "4h": 0.4, "1h": 0.3, "30m": 0.1, "15m": -0.3},
                 options=0.05, valuation="OVERVALUED")  # fmt: skip
    c = consensus.analyse(s)
    assert c["long_term_trend"]["direction"] == "BULLISH"
    assert c["short_term_trend"]["direction"] == "WEAKENING"
    assert c["options_confirmation"] == "NEUTRAL"
    assert c["fundamental_valuation"] == "EXPENSIVE"
    assert c["overall_alignment"] == "MIXED"
    assert c["time_horizon_conflict"] is True


def test_15m_never_overturns_the_long_term_view() -> None:
    s = sigs_for("MU", 0.7, {"1d": 0.6, "4h": 0.5, "1h": 0.5, "30m": 0.4, "15m": -0.9})
    c = consensus.analyse(s)
    assert c["long_term_trend"]["direction"] == "BULLISH"
    assert c["short_term_trend"]["direction"] == "WEAKENING"  # flagged, not ignored


# ------------------------------------------------------------------ scenarios A-I
def test_scenario_a_all_confirmed_budget_available() -> None:
    out = run(inputs({"XLU": 0.2}, sigs_for("MU", target=0.10), LOOSE), NOW)
    r = row(out, "MU")
    assert r["consensus"]["overall_alignment"] == "ALIGNED"
    assert r["sizing"]["status"] == "INCREASE"
    assert r["sizing"]["suggested_weight"] == pytest.approx(0.10)
    assert not out["plans"][1]["breaches_after"]


def semis_book() -> dict[str, float]:
    return {"MU": 0.12, "NVDA": 0.12, "AMD": 0.08, "MRVL": 0.08, "XLU": 0.25}


def test_scenario_b_sector_budget_breached_blocks_semiconductor_adds() -> None:
    b = LOOSE.__class__(**{**LOOSE.__dict__, "max_sector_risk_contribution": 0.45})
    sigs = [x for s in SEMIS for x in sigs_for(s, target=0.20)]
    out = run(inputs(semis_book(), sigs, b), NOW)
    sec = out["current_risk"]["sector_risk"]["Semiconductors"]
    assert sec > 0.45
    for s in SEMIS:
        r = row(out, s)
        assert r["sizing"]["suggested_change"] <= 1e-9, s
        assert "D" in codes(r)
    restore = next(p for p in out["plans"] if p["name"] == "RESTORE_LIMITS")
    assert restore["after"]["sector_risk"]["Semiconductors"] <= 0.45 + 1e-6
    unc = next(p for p in out["plans"] if p["name"] == "UNCONSTRAINED_TARGETS")
    assert unc["breaches_after"] and not unc["recommended"]
    assert out["risk_adjustments"][0]["metric"] == "sector_risk_contribution"


def test_scenario_c_timing_conflict_stages_the_increase() -> None:
    s = sigs_for("MU", 0.7, {"1d": 0.6, "4h": -0.3, "1h": 0.3, "30m": -0.1, "15m": 0.2},
                 target=0.10)  # fmt: skip
    out = run(inputs({"XLU": 0.2}, s, LOOSE), NOW)
    r = row(out, "MU")
    assert "B" in codes(r)
    assert r["consensus"]["long_term_trend"]["direction"] == "BULLISH"
    assert r["consensus"]["short_term_trend"]["direction"] == "BREAKDOWN"
    assert r["sizing"]["suggested_change"] == pytest.approx(0.05)  # 0.5 x allowed 0.10


def test_scenario_d_options_weakening_is_confirmation_not_reversal() -> None:
    out = run(inputs({"XLU": 0.2}, sigs_for("NVDA", options=-0.3), LOOSE), NOW)
    r = row(out, "NVDA")
    c = next(x for x in r["conflicts"] if x["code"] == "CONFIRMATION")
    assert c["type"] == "CONFIRMATION_CONFLICT"
    assert "not a predicted reversal" in c["handling"]
    assert "A" not in codes(r)
    assert r["sizing"]["status"] == "INCREASE"


def test_scenario_e_valuation_conflict_does_not_negate_trend() -> None:
    out = run(inputs({"XLU": 0.2}, sigs_for("NVDA", valuation="SEVERELY_OVERVALUED"), LOOSE),
              NOW)  # fmt: skip
    r = row(out, "NVDA")
    c = next(x for x in r["conflicts"] if x["code"] == "C")
    assert c["severity"] == "HIGH" and "not negated" in c["handling"]
    assert r["consensus"]["long_term_trend"]["direction"] == "BULLISH"
    assert r["sizing"]["status"] == "INCREASE"


def test_scenario_f_beta_and_var_limits_take_precedence() -> None:
    b = LOOSE.__class__(**{**LOOSE.__dict__, "max_beta": 0.3, "max_var_95_1d": 0.004})
    sigs = [x for s in ("MU", "NVDA") for x in sigs_for(s, target=0.2)]
    out = run(inputs(semis_book(), sigs, b), NOW)
    assert any(c["status"] == "BREACH" for c in out["current_risk"]["checks"]
               if c["metric"] in ("portfolio_beta", "var_95_1d"))  # fmt: skip
    for s in ("MU", "NVDA"):
        r = row(out, s)
        assert r["sizing"]["suggested_change"] <= 1e-9 and "D" in codes(r)


def test_scenario_g_bull_to_high_volatility_recomputes_budget_and_targets() -> None:
    b = LOOSE.__class__(**{**LOOSE.__dict__, "max_volatility": 0.12,
                           "max_sector_risk_contribution": 0.9})  # fmt: skip
    sig = sigs_for("MU", target=0.3)
    bull = run(inputs({"XLU": 0.2}, sig, b,
                      benchmark_row=cta_row("SPY", 0.5, regime="TRENDING")), NOW)  # fmt: skip
    hv = run(inputs({"XLU": 0.2}, sig, b,
                    benchmark_row=cta_row("SPY", 0.5, regime="HIGH_VOLATILITY")), NOW)  # fmt: skip
    assert bull["regime"]["regime"] == "BULL_TREND"
    assert hv["regime"]["regime"] == "HIGH_VOLATILITY"
    assert any(c["limit"] == "max_volatility" for c in hv["regime"]["limit_changes"])
    sb, sh = row(bull, "MU")["sizing"], row(hv, "MU")["sizing"]
    assert sh["suggested_weight"] < sb["suggested_weight"]
    assert "D" in codes(row(hv, "MU"))


def test_scenario_h_stale_signal_is_not_a_current_confirmation() -> None:
    s = sigs_for("MU", day=AS_OF - timedelta(days=12))
    out = run(inputs({"XLU": 0.2}, s, LOOSE), NOW)
    r = row(out, "MU")
    cta = next(x for x in r["signals"] if x["strategy"] == "CTA")
    assert cta["validity"] == "STALE"
    assert r["consensus"]["long_term_trend"]["direction"] == "UNKNOWN"
    assert r["sizing"]["status"] == "UNKNOWN" and r["sizing"]["suggested_change"] == 0.0
    assert "E" in codes(r)


def test_scenario_i_asset_risk_falls_but_sector_concentration_rises() -> None:
    b = LOOSE.__class__(**{**LOOSE.__dict__, "max_asset_risk_contribution": 0.5,
                           "max_sector_risk_contribution": 0.6})  # fmt: skip
    w = {"NVDA": 0.3, "XLU": 0.3}
    out = run(inputs(w, sigs_for("MU", target=0.2), b), NOW)
    checks = {(c["object"], c["metric"]): c for c in out["current_risk"]["checks"]}
    assert checks[("NVDA", "asset_risk_contribution")]["status"] == "BREACH"
    sz = row(out, "MU")["sizing"]
    mr = sz["marginal_risk"]
    bind = {(c["object"], c["metric"]) for c in sz["binding_constraints"]}
    assert ("Semiconductors", "sector_risk_contribution") in bind
    # sector already above its limit: adding MU would make it worse -> no new risk
    assert mr["sector_risk_contribution"][0] > 0.6
    assert mr["sector_risk_contribution"][1] == pytest.approx(mr["sector_risk_contribution"][0])
    assert sz["suggested_change"] <= 1e-9 and sz["status"] == "NO_NEW_RISK"
    # ...although the same trade WOULD lower NVDA's single-asset risk share
    unc = next(p for p in out["plans"] if p["name"] == "UNCONSTRAINED_TARGETS")
    after = {(c["object"], c["metric"]): c["value"] for c in unc["breaches_after"]}
    nv_before = checks[("NVDA", "asset_risk_contribution")]["value"]
    assert after.get(("NVDA", "asset_risk_contribution"), 0.0) < nv_before
    assert unc["after"]["sector_risk"]["Semiconductors"] > mr["sector_risk_contribution"][0]


def test_sector_budget_is_shared_between_bullish_names() -> None:
    b = LOOSE.__class__(**{**LOOSE.__dict__, "max_sector_risk_contribution": 0.8})
    sigs = [x for s in SEMIS for x in sigs_for(s, target=0.15)]
    out = run(inputs({"XLU": 0.4}, sigs, b), NOW)
    plan = next(p for p in out["plans"] if p["name"] == "RISK_CONSTRAINED_TARGETS")
    assert plan["after"]["sector_risk"]["Semiconductors"] <= 0.8 + 1e-6
    assert len(out["sizing_order"]) == 4
    every = [s for s in out["suggestions"] if s["symbol"] in SEMIS]
    assert all(s["trace"]["signals"] and s["trace"]["config"]["budget"] for s in every)


# ------------------------------------------------------------------ regime map
def test_regime_classification() -> None:
    assert regime_map.classify(None, CFG)["regime"] == "UNKNOWN"
    assert regime_map.classify(cta_row("SPY", -0.5), CFG)["regime"] == "BEAR_TREND"
    assert regime_map.classify(cta_row("SPY", 0.0, regime="RANGING"), CFG)["regime"] == "SIDEWAYS"
    assert regime_map.classify(cta_row("SPY", 0.0, regime="RANGING", vol_pct=0.1),
                               CFG)["regime"] == "LOW_VOLATILITY"  # fmt: skip


# ------------------------------------------------------------------ strategy what-if
def pf() -> book.Portfolio:
    return book.Portfolio("m", "model", book.Kind.MODEL, "USD", (
        book.Position("MU", book.AssetType.STOCK, 100),
        book.Position("NVDA", book.AssetType.STOCK, 100),
        book.Position("XLU", book.AssetType.STOCK, 100),
    ), {"USD": 20_000.0})  # fmt: skip


def test_strategy_what_if_group_scale_replace_and_alignment() -> None:
    md = MarketData(CLOSES, AS_OF)
    ctx = Context(TAX, RiskConfig(mc_sims=1000), LOOSE, ())
    sigs = sigs_for("MU") + sigs_for("NVDA", comp=-0.5) + sigs_for("XLU")
    out = simulate.run(pf(), [
        {"op": "scale_group", "dimension": "sector", "group": "Semiconductors", "factor": 0.5},
        {"op": "replace_same_risk", "sell": "NVDA", "buy": "XLU", "weight": 0.02},
    ], md, ctx, sigs, NOW)  # fmt: skip
    assert out["translations"][0]["members"] == ["MU", "NVDA"]
    rep = out["translations"][1]
    assert rep["volatility_after"] <= rep["volatility_before"] + 1e-9
    al = out["strategy_alignment"]
    assert al["before"]["cta_alignment"] is not None
    assert al["difference"]["cta_alignment"] is not None
    assert out["original_untouched"] and pf().kind is book.Kind.MODEL


def test_long_only_book_never_gets_a_short_suggestion() -> None:
    # real CTA output (seen on live data 2026-12-23): SHORT with a negative weight
    raw = {**cta_row("NVDA", -0.68), "direction": "SHORT",
           "position": {"weight": -0.0127, "binding": "VOL_TARGET"}}  # fmt: skip
    sigs = signals.from_cta(raw, "NVDA", NOW, CFG)
    out = run(inputs({"NVDA": 0.10, "XLU": 0.2}, sigs, LOOSE), NOW)
    z = row(out, "NVDA")["sizing"]
    assert z["model_target_weight"] == 0.0 and z["suggested_weight"] == pytest.approx(0.0)
    assert z["cta_raw_target_weight"] == pytest.approx(-0.0127)
    assert "long-only" in z["explanation"][0]
    unc = next(p for p in out["plans"] if p["name"] == "UNCONSTRAINED_TARGETS")
    assert unc["weight_changes"]["NVDA"] == pytest.approx(-0.10)  # to zero, not below
    # a book that allows shorts keeps the CTA target
    short_ok = run(inputs({"NVDA": 0.10, "XLU": 0.2}, sigs, LOOSE, allow_short=True), NOW)
    assert row(short_ok, "NVDA")["sizing"]["model_target_weight"] == pytest.approx(-0.0127)
