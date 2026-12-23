"""Orchestration of Modules 1-8 for one portfolio (`portfolio-risk-v1`): valuation -> exposure
-> risk -> stress -> factors -> budgets -> options. Pure: market data come in as a MarketData
value; the caller fetched them. Each part reports its own status; a failing part never hides
behind the others. Governance fields (section 7): computed_at, data_as_of, sources, model and
config versions, input fingerprint, statuses and data-quality flags."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from pqp.portfolio_risk import book, budget, exposure, factors, options_risk, risk, stress
from pqp.portfolio_risk.common import (
    CALIBRATION,
    ENGINE_VERSION,
    INSUFFICIENT_DATA,
    NO_EXECUTION,
    OK,
    PARTIAL,
    STALE_DATA,
    UNSUPPORTED_ASSET,
    RiskError,
    fingerprint,
    worst,
)
from pqp.portfolio_risk.config import BudgetConfig, RiskConfig
from pqp.portfolio_risk.data import align, last_prices
from pqp.riskmodel import pca_model
from pqp.riskmodel.etf_model import FACTOR_ETFS

PARTS = ("valuation", "risk", "windows", "exposure", "stress", "factors", "budget", "options")


@dataclass(frozen=True)
class OptionQuote:
    spot: float | None
    iv: float | None
    price: float | None
    delta: float | None = None
    gamma: float | None = None
    vega: float | None = None
    theta: float | None = None
    quote_time: str | None = None
    source: str = ""


@dataclass(frozen=True)
class MarketData:
    closes: Mapping[str, Mapping[date, float]]
    as_of: date
    fx: Mapping[str, float] = field(default_factory=dict)
    options: Mapping[str, OptionQuote] = field(default_factory=dict)
    sources: Mapping[str, str] = field(default_factory=dict)
    failed: Mapping[str, str] = field(default_factory=dict)  # symbol -> error

    def fingerprint(self, symbols: Sequence[str]) -> str:
        tail = {s: sorted(self.closes.get(s, {}).items())[-3:] for s in sorted(symbols)}
        return fingerprint(self.as_of, tail, dict(self.fx), dict(self.options))


@dataclass(frozen=True)
class Context:
    taxonomy: exposure.Taxonomy
    risk_cfg: RiskConfig = field(default_factory=RiskConfig)
    budget_cfg: BudgetConfig = field(default_factory=BudgetConfig)
    scenarios: Sequence[stress.Scenario] = stress.DEFAULT_SCENARIOS
    stress_factors: Sequence[stress.FactorDef] = stress.DEFAULT_FACTORS
    factor_specs: Sequence[factors.FactorSpec] = factors.DEFAULT_FACTORS


def required_symbols(pf: book.Portfolio, ctx: Context) -> list[str]:
    """Everything the full report needs: holdings' underlyings, benchmark, stress factors,
    factor ETFs and the PCA ETF set."""
    held = [p.underlying for p in pf.positions]
    out = [*held, ctx.risk_cfg.benchmark, *(f.symbol for f in ctx.stress_factors),
           *factors.factor_symbols(ctx.factor_specs), *FACTOR_ETFS]  # fmt: skip
    return list(dict.fromkeys(out))


def prices_for(pf: book.Portfolio, md: MarketData) -> tuple[dict[str, float], list[str]]:
    lp = last_prices(md.closes, md.as_of)
    prices: dict[str, float] = {}
    stale: list[str] = []
    for p in pf.positions:
        if p.asset_type is book.AssetType.OPTION:
            q = md.options.get(p.symbol)
            if q is not None and q.price is not None:
                prices[p.symbol] = q.price
            continue
        if p.symbol in lp:
            d, px = lp[p.symbol]
            prices[p.symbol] = px
            if (md.as_of - d).days > 5:
                stale.append(p.symbol)
    return prices, stale


def option_positions(pf: book.Portfolio, md: MarketData) -> list[options_risk.OptionPosition]:
    out = []
    lp = last_prices(md.closes, md.as_of)
    for p in pf.positions:
        if p.option is None:
            continue
        q = md.options.get(p.symbol)
        spot = (q.spot if q and q.spot else None) or (lp.get(p.option.underlying, (None, None))[1])
        out.append(options_risk.OptionPosition(
            p.symbol, p.option.underlying, p.option.right, p.option.strike, p.option.expiry,
            p.quantity, p.option.multiplier, spot, q.iv if q else None, q.price if q else None,
            q.delta if q else None, q.gamma if q else None, q.vega if q else None,
            q.theta if q else None, quote_time=q.quote_time if q else None,
            source=q.source if q else "NO_QUOTE"))  # fmt: skip
    return out


def exposures_of(pf: book.Portfolio, val: book.Valuation, md: MarketData
                 ) -> tuple[dict[str, float], dict[str, float], list[risk.NonLinear],
                            list[options_risk.OptionPosition], list[str]]:  # fmt: skip
    """(linear weights per symbol, delta-equivalent exposure per underlying, option NonLinears,
    option positions, unsupported). Options in non-base currencies are unsupported."""
    linear: dict[str, float] = {}
    expo: dict[str, float] = {}
    unsupported: list[str] = []
    for v in val.positions:
        if v.asset_type == book.AssetType.OPTION.value or v.weight is None:
            continue
        linear[v.symbol] = linear.get(v.symbol, 0.0) + v.weight
        expo[v.symbol] = expo.get(v.symbol, 0.0) + v.weight
    nls: list[risk.NonLinear] = []
    opts = option_positions(pf, md)
    nav = val.nav
    for o in opts:
        if not nav:
            continue
        pos = next(p for p in pf.positions if p.symbol == o.code)
        if pos.currency != pf.base_currency:
            unsupported.append(o.code)
            continue
        g = options_risk.greeks(o, md.as_of)
        if g["status"] != OK or o.spot is None:
            continue
        dw = g["delta"] * o.multiplier * o.contracts * o.spot / nav
        expo[o.underlying] = expo.get(o.underlying, 0.0) + dw
        ex = options_risk.Exposure(o.code, o.underlying, o, md.as_of, nav)
        nls.append(risk.NonLinear(o.code, o.underlying, dw, ex.pnl))
    return linear, expo, nls, opts, unsupported


def _rate_sensitivity(al_s: Any, moves: Mapping[str, Sequence[float]], syms: Sequence[str]
                      ) -> dict[str, float | None]:  # fmt: skip
    dy = moves.get("US10Y")
    out: dict[str, float | None] = {}
    if not dy:
        return {s: None for s in syms}
    m = sum(dy) / len(dy)
    var = sum((x - m) ** 2 for x in dy) / (len(dy) - 1)
    for s in syms:
        r = al_s.returns.get(s)
        if r is None or var <= 0:
            out[s] = None
            continue
        mr = sum(r) / len(r)
        cov = sum((a - mr) * (b - m) for a, b in zip(r, dy, strict=True)) / (len(r) - 1)
        out[s] = cov / var * 100  # per +100 bp
    return out


def window_table(md: MarketData, weights: Mapping[str, float], cfg: RiskConfig,
                 nls: Sequence[risk.NonLinear]) -> list[dict[str, Any]]:  # fmt: skip
    out = []
    syms = list(dict.fromkeys([*weights, *(n.underlying for n in nls)]))
    lite = cfg.with_(horizons=(1,), confidences=(0.95, 0.99), mc_sims=2000)
    for w in cfg.windows:
        al = align(md.closes, syms, md.as_of, w, min(cfg.min_obs, max(20, w // 3)),
                   cfg.stale_days)  # fmt: skip
        r = risk.analyse(al, weights, lite.with_(window=w, min_obs=min(cfg.min_obs, w // 3)),
                         nls)  # fmt: skip
        if r.get("status") == INSUFFICIENT_DATA:
            out.append({"window": w, "status": INSUFFICIENT_DATA, "reason": r.get("reason")})
            continue
        v95 = next(x for x in r["var"] if x["confidence"] == 0.95)
        v99 = next(x for x in r["var"] if x["confidence"] == 0.99)
        out.append({
            "window": w, "status": r["status"], "observations": r["observations"],
            "volatility": r["volatility"]["value"],
            "historical_var_95": v95["historical"]["value"],
            "parametric_var_95": v95["parametric"]["value"],
            "historical_var_99": v99["historical"]["value"],
            "historical_es_95": v95["historical_es"]["value"],
            "max_drawdown": r["drawdown"]["max"]["value"],
        })  # fmt: skip
    return out


def build(pf: book.Portfolio, md: MarketData, ctx: Context, computed_at: datetime,
          parts: Sequence[str] = PARTS) -> dict[str, Any]:  # fmt: skip
    cfg = ctx.risk_cfg
    prices, stale = prices_for(pf, md)
    val = book.value(pf, prices, md.fx)
    out: dict[str, Any] = {
        "portfolio": {"id": pf.id, "name": pf.name, "kind": pf.kind.value,
                      "base_currency": pf.base_currency, "version": pf.version,
                      "source": pf.source, "allow_short": pf.allow_short},
        "valuation": val,
        "pnl": book.pnl(pf, val),
    }  # fmt: skip
    statuses = [val.status]
    flags: dict[str, list[str]] = {}
    for s in stale:
        flags.setdefault(s, []).append(STALE_DATA)
    if val.nav is None:
        out["status"] = INSUFFICIENT_DATA
        out["governance"] = _gov(pf, md, ctx, computed_at, [])
        return out
    linear, expo, nls, opts, unsupported = exposures_of(pf, val, md)
    for u in unsupported:
        flags.setdefault(u, []).append(UNSUPPORTED_ASSET)
    held = list(dict.fromkeys([*expo]))
    bench = cfg.benchmark
    al = align(md.closes, [*held, bench], md.as_of, cfg.window, cfg.min_obs, cfg.stale_days)
    for s, f in al.flags.items():
        flags.setdefault(s, []).extend(f)
    rk = risk.analyse(al, linear, cfg, nls, bench) if "risk" in parts else None
    if rk is not None:
        out["risk"] = {k: v for k, v in rk.items() if k != "portfolio_returns"}
        out["alignment"] = {"excluded": al.excluded, "notes": al.notes,
                            "observations": al.n, "window": cfg.window}  # fmt: skip
        statuses.append(rk["status"])
    if "windows" in parts:
        out["windows"] = window_table(md, linear, cfg, nls)
    al_s = align(md.closes, [*held, *(f.symbol for f in ctx.stress_factors)], md.as_of,
                 cfg.window, cfg.min_obs, cfg.stale_days)  # fmt: skip
    sinp = stress.StressInput(
        al_s, md.closes, linear,
        {s: ctx.taxonomy.of(s).sector for s in held},
        {s: ctx.taxonomy.of(s).themes for s in held}, val.nav,
        [options_risk.Exposure(o.code, o.underlying, o, md.as_of, val.nav) for o in opts
         if any(n.code == o.code for n in nls)],
        rk["drawdown"]["current"]["value"] if rk and rk.get("drawdown") else None,
        ctx.stress_factors)  # fmt: skip
    moves = stress.factor_moves(sinp)
    betas = {s: a.get("beta") for s, a in (rk or {}).get("assets", {}).items()}
    rates = _rate_sensitivity(al_s, moves, held)
    if "exposure" in parts:
        out["exposure"] = exposure.analyse(
            {v.symbol: v.weight for v in val.positions if v.weight is not None}, expo,
            ctx.taxonomy, (rk or {}).get("risk_contribution"), betas, rates)  # fmt: skip
    if "stress" in parts:
        out["stress"] = stress.run(sinp, ctx.scenarios)
    if "factors" in parts:
        al_f = align(md.closes, [*held, *factors.factor_symbols(ctx.factor_specs)], md.as_of,
                     cfg.window, cfg.min_obs, cfg.stale_days)  # fmt: skip
        fr = factors.analyse(al_f, expo, ctx.factor_specs, periods=cfg.periods_per_year)
        long_only = all(v >= 0 for v in expo.values())
        if long_only and expo:
            try:
                fr["pca"] = pca_model.analyse(md.closes, {k: v for k, v in expo.items() if v > 0},
                                              md.as_of)  # fmt: skip
            except (ValueError, ZeroDivisionError) as e:
                fr["pca"] = {"status": INSUFFICIENT_DATA, "reason": str(e)}
        else:
            fr["pca"] = {"status": INSUFFICIENT_DATA,
                         "reason": "the reused PCA model supports long-only books"}  # fmt: skip
        out["factors"] = fr
    if "budget" in parts and rk is not None and rk.get("covariance"):
        cov = rk["covariance"]
        fn = budget.risk_summary(cov["matrix"], cov["symbols"], betas=betas,
                                 periods=cfg.periods_per_year)  # fmt: skip
        out["budget"] = budget.evaluate(
            {s: expo.get(s, 0.0) for s in cov["symbols"]}, val.cash_weight, ctx.budget_cfg, fn,
            ctx.taxonomy, rk["drawdown"]["max"]["value"])  # fmt: skip
    if "options" in parts and opts:
        stock_qty = {p.symbol: p.quantity for p in pf.positions if p.option is None}
        out["options"] = options_risk.analyse(opts, stock_qty, val.nav, md.as_of)
        statuses.append(out["options"]["status"])
    out["data_quality"] = _quality(flags, al, md, val, unsupported)
    statuses.append(out["data_quality"]["status"])
    out["status"] = worst(statuses)
    out["governance"] = _gov(pf, md, ctx, computed_at, [*held, bench])
    return out


def _quality(flags: Mapping[str, list[str]], al: Any, md: MarketData, val: book.Valuation,
             unsupported: Sequence[str]) -> dict[str, Any]:  # fmt: skip
    rows = []
    for s, f in sorted(flags.items()):
        fl = sorted(set(f))
        lp = last_prices(md.closes, md.as_of).get(s)
        rows.append({"symbol": s, "flags": fl, "last_close": lp[1] if lp else None,
                     "last_date": lp[0] if lp else None, "source": md.sources.get(s),
                     "excluded": al.excluded.get(s)})  # fmt: skip
    serious = [r for r in rows if r["excluded"] or any(
        x.startswith(("MISSING", "STALE", "INVALID", "INSUFFICIENT", "UNSUPPORTED"))
        for x in r["flags"])]  # fmt: skip
    return {
        "status": OK if not serious and not val.unvalued else PARTIAL,
        "symbols": rows, "unvalued": list(val.unvalued), "unsupported": list(unsupported),
        "fetch_failures": dict(md.failed),
        "note": "CORPORATE_ACTION_ADJUSTED = closes are split + dividend adjusted by the source",
    }  # fmt: skip


def _gov(pf: book.Portfolio, md: MarketData, ctx: Context, computed_at: datetime,
         syms: Sequence[str]) -> dict[str, Any]:  # fmt: skip
    return {
        "engine_version": ENGINE_VERSION, "calibration": CALIBRATION,
        "computed_at": computed_at, "data_as_of": md.as_of,
        "risk_config": ctx.risk_cfg.record(), "budget_config": ctx.budget_cfg.record(),
        "taxonomy_version": ctx.taxonomy.version,
        "input_version": fingerprint(pf.version, md.fingerprint(syms)),
        "sources": sorted(set(md.sources.values())),
        "no_execution": NO_EXECUTION,
    }  # fmt: skip


def finite_or_none(x: Any) -> float | None:
    return float(x) if isinstance(x, int | float) and math.isfinite(x) else None


__all__ = [
    "PARTS",
    "Context",
    "MarketData",
    "OptionQuote",
    "RiskError",
    "build",
    "exposures_of",
    "required_symbols",
    "window_table",
]
