"""Module 9 - what-if simulation (`whatif-v1`). Edits are applied to a WHAT_IF COPY of the
portfolio; the original, its transactions and any broker account are never touched.

Edits (applied in order, at the current prices, NAV unchanged before costs):
    {"op": "set_quantity", "symbol": s, "quantity": q}         shares / contracts (0 removes)
    {"op": "add_quantity", "symbol": s, "quantity": dq}
    {"op": "set_weight",   "symbol": s, "weight": w}           q = w NAV / (price x mult x fx)
    {"op": "add_weight",   "symbol": s, "weight": dw}
    {"op": "set_cash_weight", "weight": c}                     risky positions scaled pro rata
    {"op": "target_weights", "weights": {s: w}}                every listed symbol set; unlisted
                                                               risky positions removed
    {"op": "add_option", "symbol": code, "underlying": u, "right": C|P, "strike": k,
     "expiry": "YYYY-MM-DD", "multiplier": m, "quantity": n}
Cash absorbs every change (cash_base -= traded notional), so NAV is preserved; costs are not
deducted here (the optimiser reports them). A new symbol needs a price in the market data,
otherwise the edit is rejected with a reason.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime
from typing import Any

from pqp.portfolio_risk import book
from pqp.portfolio_risk.common import RiskError, finite
from pqp.portfolio_risk.data import last_prices
from pqp.portfolio_risk.engine import Context, MarketData, build, prices_for

VERSION = "whatif-v1"
COMPARE = (
    ("volatility", ("risk", "volatility", "value")),
    ("beta", ("risk", "beta", "value")),
    ("max_drawdown", ("risk", "drawdown", "max", "value")),
    ("gross", ("valuation", "gross")),
    ("net", ("valuation", "net")),
    ("cash_weight", ("valuation", "cash_weight")),
    ("budget_breaches", ("budget", "breaches")),
)


def _unit_value(p: book.Position | None, symbol: str, prices: Mapping[str, float],
                fx: Mapping[str, float], base: str, mult: float = 1.0,
                currency: str = "USD") -> float:  # fmt: skip
    px = prices.get(symbol)
    if px is None or not finite(px) or px <= 0:
        raise RiskError(f"{symbol}: no price, cannot size the edit")
    ccy = p.currency if p else currency
    rate = 1.0 if ccy == base else fx.get(ccy)
    if rate is None:
        raise RiskError(f"{symbol}: no FX rate for {ccy}")
    return px * (p.multiplier if p else mult) * rate


def apply(pf: book.Portfolio, edits: Sequence[Mapping[str, Any]], md: MarketData
          ) -> tuple[book.Portfolio, list[dict[str, Any]]]:  # fmt: skip
    wf = pf.as_what_if()
    pos = {p.symbol: p for p in wf.positions}
    cash = dict(wf.cash)
    base = wf.base_currency
    log: list[dict[str, Any]] = []
    prices, _ = prices_for(wf, md)
    for s, (_, px) in last_prices(md.closes, md.as_of).items():
        prices.setdefault(s, px)
    for code, oq in md.options.items():
        if oq.price is not None:
            prices.setdefault(code, oq.price)

    def nav_now() -> float:
        cur = replace(wf, positions=tuple(pos.values()), cash=dict(cash))
        v = book.value(cur, prices, md.fx)
        if v.nav is None:
            raise RiskError("NAV unknown: cannot apply weight edits")
        return v.nav

    def set_qty(sym: str, q: float, spec: book.OptionSpec | None = None,
                asset_type: book.AssetType | None = None) -> None:  # fmt: skip
        old = pos.get(sym)
        mult = spec.multiplier if spec else (old.multiplier if old else 1.0)
        unit = _unit_value(old, sym, prices, md.fx, base, mult)
        dq = q - (old.quantity if old else 0.0)
        cash[base] = cash.get(base, 0.0) - dq * unit
        if abs(q) < 1e-12:
            pos.pop(sym, None)
            return
        if q < 0 and not wf.allow_short:
            raise RiskError(f"{sym}: short positions are not allowed in this portfolio")
        at = old.asset_type if old else (asset_type or book.AssetType.STOCK)
        cost = old.cost_basis if old else None
        if old and old.cost_basis is not None and dq:
            cost = old.cost_basis + dq * unit if dq > 0 else old.cost_basis * q / old.quantity
        elif not old:
            cost = abs(q) * unit
        pos[sym] = book.Position(sym, at, q, old.currency if old else base, cost,
                                 old.option if old else spec)  # fmt: skip

    for e in edits:
        op = e.get("op")
        try:
            if op in ("set_quantity", "add_quantity"):
                sym = str(e["symbol"]).strip().upper()
                q = float(e["quantity"])
                cur = pos[sym].quantity if sym in pos else 0.0
                set_qty(
                    sym,
                    q if op == "set_quantity" else cur + q,
                    asset_type=book.AssetType(e.get("asset_type", "STOCK")),
                )
            elif op in ("set_weight", "add_weight"):
                sym = str(e["symbol"]).upper()
                nav = nav_now()
                unit = _unit_value(pos.get(sym), sym, prices, md.fx, base)
                cur_w = (pos[sym].quantity * unit / nav) if sym in pos else 0.0
                w = float(e["weight"]) + (cur_w if op == "add_weight" else 0.0)
                set_qty(
                    sym, w * nav / unit, asset_type=book.AssetType(e.get("asset_type", "STOCK"))
                )
            elif op == "set_cash_weight":
                nav = nav_now()
                target = float(e["weight"])
                cur_cash = book.value(replace(wf, positions=tuple(pos.values()), cash=cash),
                                      prices, md.fx).cash or 0.0  # fmt: skip
                risky = nav - cur_cash
                if risky <= 0:
                    raise RiskError("no risky positions to scale")
                k = (1 - target) * nav / risky
                for sym in list(pos):
                    set_qty(sym, pos[sym].quantity * k)
            elif op == "target_weights":
                nav = nav_now()
                tw = {str(k).upper(): float(v) for k, v in dict(e["weights"]).items()}
                for sym in list(pos):
                    if sym not in tw and pos[sym].option is None:
                        set_qty(sym, 0.0)
                for sym, w in tw.items():
                    unit = _unit_value(pos.get(sym), sym, prices, md.fx, base)
                    set_qty(sym, w * nav / unit)
            elif op == "add_option":
                spec = book.OptionSpec(str(e["underlying"]).upper(), str(e["right"]),
                                       float(e["strike"]), date.fromisoformat(str(e["expiry"])),
                                       float(e["multiplier"]))  # fmt: skip
                code = str(e.get("symbol") or spec.code)
                cur = pos[code].quantity if code in pos else 0.0
                set_qty(code, cur + float(e["quantity"]), spec, book.AssetType.OPTION)
            else:
                raise RiskError(f"unknown edit {op}")
            log.append({"edit": dict(e), "status": "APPLIED"})
        except (RiskError, KeyError, ValueError, TypeError) as err:
            log.append({"edit": dict(e), "status": "REJECTED", "reason": str(err)})
    new = replace(wf, positions=tuple(pos.values()), cash=cash)
    return new, log


def _get(d: Mapping[str, Any], path: Sequence[str]) -> Any:
    cur: Any = d
    for k in path:
        if cur is None:
            return None
        cur = getattr(cur, k, None) if not isinstance(cur, Mapping) else cur.get(k)
    return cur


def compare(before: Mapping[str, Any], after: Mapping[str, Any]) -> dict[str, Any]:
    rows = []
    for name, path in COMPARE:
        b, a = _get(before, path), _get(after, path)
        rows.append({"metric": name, "before": b, "after": a,
                     "difference": a - b if isinstance(a, int | float) and
                     isinstance(b, int | float) else None})  # fmt: skip
    vb = {
        (r["confidence"], r["horizon_days"]): r for r in (before.get("risk") or {}).get("var", [])
    }
    for r in (after.get("risk") or {}).get("var", []):
        k = (r["confidence"], r["horizon_days"])
        if k[1] != 1 or k not in vb:
            continue
        for m in ("historical", "parametric", "historical_es"):
            b, a = vb[k][m]["value"], r[m]["value"]
            rows.append(
                {
                    "metric": f"{m}_{int(k[0] * 100)}_1d",
                    "before": b,
                    "after": a,
                    "difference": a - b if a is not None and b is not None else None,
                }
            )
    return {"rows": rows,
            "sector_risk": _group_diff(before, after, "sector"),
            "theme_exposure": _group_diff(before, after, "theme"),
            "stress": _stress_diff(before, after)}  # fmt: skip


def _group_diff(b: Mapping[str, Any], a: Mapping[str, Any], dim: str) -> list[dict[str, Any]]:
    def rows(x: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
        return {r["group"]: r for r in ((x.get("exposure") or {}).get("dimensions") or {})
                .get(dim, [])}  # fmt: skip

    rb, ra = rows(b), rows(a)
    out = []
    for g in sorted(set(rb) | set(ra)):
        x, y = rb.get(g, {}), ra.get(g, {})
        out.append({"group": g,
                    "gross_before": x.get("gross"), "gross_after": y.get("gross"),
                    "risk_before": x.get("risk_contribution"),
                    "risk_after": y.get("risk_contribution")})  # fmt: skip
    return out


def _stress_diff(b: Mapping[str, Any], a: Mapping[str, Any]) -> list[dict[str, Any]]:
    sb = {s["key"]: s for s in (b.get("stress") or {}).get("scenarios", [])}
    out = []
    for s in (a.get("stress") or {}).get("scenarios", []):
        x = sb.get(s["key"], {})
        pb, pa = x.get("pnl"), s.get("pnl")
        out.append(
            {
                "key": s["key"],
                "label": s["label"],
                "before": pb,
                "after": pa,
                "difference": pa - pb if pa is not None and pb is not None else None,
            }
        )
    return out


def simulate(pf: book.Portfolio, edits: Sequence[Mapping[str, Any]], md: MarketData,
             ctx: Context, computed_at: datetime,
             parts: Sequence[str] = ("valuation", "risk", "exposure", "stress", "budget",
                                     "options")) -> dict[str, Any]:  # fmt: skip
    if not edits:
        raise RiskError("no edits")
    new, log = apply(pf, edits, md)
    before = build(pf, md, ctx, computed_at, parts)
    after = build(new, md, ctx, computed_at, parts)
    return {
        "version": VERSION, "edits": log,
        "applied": sum(1 for x in log if x["status"] == "APPLIED"),
        "before": before, "after": after, "comparison": compare(before, after),
        "positions_after": [{"symbol": p.symbol, "quantity": p.quantity,
                             "asset_type": p.asset_type.value} for p in new.positions],
        "cash_after": dict(new.cash),
        "original_untouched": True,
        "note": "simulation on a WHAT_IF copy; the stored portfolio and accounts are unchanged",
    }  # fmt: skip


def isclose(a: float, b: float) -> bool:
    return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-12)
