"""11.8 Strategy-to-portfolio what-if (`strategy-whatif-v1`). Runs on a WHAT_IF copy through
portfolio_risk.whatif; the stored portfolio is never changed.

Extra edit types (translated into what-if edits first, and shown):
    {"op": "scale_group", "dimension": "sector", "group": "Semiconductors", "factor": 0.8}
        every held stock / ETF of that group (taxonomy) scaled by the factor
    {"op": "replace_same_risk", "sell": "NVDA", "buy": "XLU", "weight": 0.03}
        sell `weight` of `sell`; buy the largest amount y <= weight of `buy` that keeps the
        parametric portfolio volatility <= today's (bisection on y)
Strategy alignment before / after (weights from the valuations):
    CTA alignment  = sum |w_i| over positions whose sign matches a usable CTA direction
                     / sum |w_i| over positions with a usable CTA signal
    MTF alignment  = same with the share of usable multi-timeframe rows that match the position
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from pqp.coordination.signals import Signal
from pqp.portfolio_risk import book, whatif
from pqp.portfolio_risk import covariance as cv
from pqp.portfolio_risk.common import RiskError
from pqp.portfolio_risk.data import align
from pqp.portfolio_risk.engine import Context, MarketData, prices_for

VERSION = "strategy-whatif-v1"


def _weights(pf: book.Portfolio, md: MarketData) -> dict[str, float]:
    prices, _ = prices_for(pf, md)
    v = book.value(pf, prices, md.fx)
    return {p.symbol: p.weight for p in v.positions if p.weight is not None}


def translate(pf: book.Portfolio, edits: Sequence[Mapping[str, Any]], md: MarketData,
              ctx: Context) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:  # fmt: skip
    out: list[dict[str, Any]] = []
    notes: list[dict[str, Any]] = []
    for e in edits:
        op = e.get("op")
        if op == "scale_group":
            dim, grp, k = str(e["dimension"]), str(e["group"]), float(e["factor"])
            if dim == "theme":
                members = [p for p in pf.positions if p.option is None and
                           grp in ctx.taxonomy.of(p.symbol).themes]  # fmt: skip
            else:
                members = [p for p in pf.positions if p.option is None and
                           ctx.taxonomy.of(p.symbol).get(dim) == grp]  # fmt: skip
            for p in members:
                out.append({"op": "set_quantity", "symbol": p.symbol, "quantity": p.quantity * k})
            notes.append({"edit": dict(e), "translated": len(members),
                          "members": [p.symbol for p in members]})  # fmt: skip
        elif op == "replace_same_risk":
            sell, buy, wt = str(e["sell"]).upper(), str(e["buy"]).upper(), float(e["weight"])
            y, info = _same_risk(pf, md, ctx, sell, buy, wt)
            out += [
                {"op": "add_weight", "symbol": sell, "weight": -wt},
                {"op": "add_weight", "symbol": buy, "weight": y},
            ]
            notes.append({"edit": dict(e), "buy_weight": y, **info})
        else:
            out.append(dict(e))
    return out, notes


def _same_risk(pf: book.Portfolio, md: MarketData, ctx: Context, sell: str, buy: str,
               wt: float) -> tuple[float, dict[str, Any]]:  # fmt: skip
    w = _weights(pf, md)
    syms = list(dict.fromkeys([*w, buy]))
    cfg = ctx.risk_cfg
    al = align(md.closes, syms, md.as_of, cfg.window, cfg.min_obs, cfg.stale_days)
    if buy not in al.returns or sell not in al.returns:
        raise RiskError(f"no aligned history for {sell} / {buy}")
    s2 = [s for s in syms if s in al.returns]
    est = cv.estimate([al.returns[s] for s in s2], cfg.estimator)

    def vol(x: Mapping[str, float]) -> float:
        return math.sqrt(max(cv.quad([x.get(s, 0.0) for s in s2], est.matrix), 0.0) * 252)

    v0 = vol(w)

    def after(y: float) -> float:
        x = dict(w)
        x[sell] = x.get(sell, 0.0) - wt
        x[buy] = x.get(buy, 0.0) + y
        return vol(x)

    if after(wt) <= v0 + 1e-12:
        y = wt
    elif after(0.0) > v0 + 1e-12:
        y = 0.0
    else:
        lo, hi = 0.0, wt
        for _ in range(50):
            mid = (lo + hi) / 2
            lo, hi = (mid, hi) if after(mid) <= v0 else (lo, mid)
        y = lo
    return y, {"volatility_before": v0, "volatility_after": after(y),
               "rest_to_cash": wt - y}  # fmt: skip


def alignment(weights: Mapping[str, float], signals: Sequence[Signal]) -> dict[str, Any]:
    by: dict[str, list[Signal]] = {}
    for s in signals:
        by.setdefault(s.instrument, []).append(s)
    cta_num = cta_den = mtf_num = mtf_den = 0.0
    rows = []
    for sym, w in weights.items():
        if abs(w) < 1e-12:
            continue
        side = 1 if w > 0 else -1
        sigs = by.get(sym, [])
        cta = next((s for s in sigs if s.strategy == "CTA" and s.usable), None)
        tfs = [s for s in sigs if s.family == "TIMEFRAME" and s.usable]
        row: dict[str, Any] = {"symbol": sym, "weight": w, "cta": cta.direction if cta else None}
        if cta:
            cta_den += abs(w)
            cta_num += abs(w) if cta.sign == side else 0.0
        if tfs:
            share = sum(1 for s in tfs if s.sign == side) / len(tfs)
            mtf_den += abs(w)
            mtf_num += abs(w) * share
            row["mtf_share"] = share
        rows.append(row)
    return {"cta_alignment": cta_num / cta_den if cta_den else None,
            "mtf_alignment": mtf_num / mtf_den if mtf_den else None,
            "covered_weight": cta_den, "rows": rows}  # fmt: skip


def run(pf: book.Portfolio, edits: Sequence[Mapping[str, Any]], md: MarketData, ctx: Context,
        signals: Sequence[Signal], computed_at: datetime) -> dict[str, Any]:  # fmt: skip
    plain, notes = translate(pf, edits, md, ctx)
    sim = whatif.simulate(
        pf,
        plain,
        md,
        ctx,
        computed_at,
        ("valuation", "risk", "exposure", "stress", "budget", "options"),
    )
    new, _ = whatif.apply(pf, plain, md)
    a0 = alignment(_weights(pf, md), signals)
    a1 = alignment(_weights(new, md), signals)
    diff = {k: (a1[k] - a0[k]) if a0[k] is not None and a1[k] is not None else None
            for k in ("cta_alignment", "mtf_alignment")}  # fmt: skip
    opt = {}
    for side, rep in (("before", sim["before"]), ("after", sim["after"])):
        o = rep.get("options") or {}
        opt[side] = {u: {k: v.get(k) for k in ("total_dollar_delta", "dollar_gamma_1pct",
                                               "vega_per_vol_point", "theta_per_day")}
                     for u, v in (o.get("by_underlying") or {}).items()}  # fmt: skip
    return sim | {
        "version": VERSION,
        "translations": notes,
        "strategy_alignment": {"before": a0, "after": a1, "difference": diff},
        "options_exposure": opt,
    }
