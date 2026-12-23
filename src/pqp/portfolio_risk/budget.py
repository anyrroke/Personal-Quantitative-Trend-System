"""Module 6 - risk budgets (`budget-v1`). Limits are the user's (BudgetConfig); None = not set.

Checks (status WITHIN < NEAR (>= near_fraction x limit; for the drawdown, >= drawdown_warning
when set) < BREACH, or UNKNOWN when the metric
cannot be computed - never assumed fine):
    single-asset risk contribution   max_i RC_i
    sector risk contribution         max_g sum_{i in g} RC_i
    theme exposure                   max_theme sum_{i in theme} |e_i|   (themes overlap)
    portfolio volatility (annual)    sigma_p
    drawdown threshold               |max drawdown| of the current-weights path
    gross / net exposure             sum |e_i| ,  sum e_i
    cash reserve                     cash weight >= min_cash
    beta / 1-day 95% VaR             beta_p , VaR
For each breach: the object, current value, allowed value, the main contributors and
adjustment PROPOSALS, each with the portfolio risk recomputed before and after:
    scale the offending asset / group by s (bisection on s so the limit is just met; the freed
    weight goes to cash), or scale the whole risky book (volatility, gross, beta, VaR, cash).

Allocation methods (long-only, fully invested risky budget):
    ERC / risk parity        RC_i = 1 / n
    risk budget allocation   RC_i = b_i / sum b
  solved by cyclical coordinate descent (Griveau-Billion, Richard & Roncalli 2013) on
  x_i: S_ii x_i^2 + (S x)_{-i} x_i - b_i = 0, x_i > 0, then w = x / sum x.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from pqp.portfolio_risk import covariance as cv
from pqp.portfolio_risk.common import RiskError
from pqp.portfolio_risk.config import BudgetConfig
from pqp.portfolio_risk.exposure import Taxonomy, group_weights

VERSION = "budget-v1"
WITHIN, NEAR, BREACH, UNKNOWN = "WITHIN", "NEAR", "BREACH", "UNKNOWN"

RiskFn = Callable[[Mapping[str, float]], dict[str, Any]]  # weights -> risk summary


def risk_summary(cov: Sequence[Sequence[float]], syms: Sequence[str], z: float = 1.6448536269514722,
                 betas: Mapping[str, float | None] | None = None,
                 periods: int = 252) -> RiskFn:  # fmt: skip
    """Parametric summary used to evaluate proposals (same covariance as the risk report)."""
    m = [list(r) for r in cov]

    def fn(w: Mapping[str, float]) -> dict[str, Any]:
        x = [w.get(s, 0.0) for s in syms]
        v = cv.quad(x, m)
        sd = math.sqrt(max(v, 0.0))
        sx = cv.mat_vec(m, x)
        rc = {s: x[i] * sx[i] / v for i, s in enumerate(syms)} if v > 0 else {}
        beta = None
        if betas:
            beta = sum(x[i] * (betas.get(s) or 0.0) for i, s in enumerate(syms))
        return {"volatility": sd * math.sqrt(periods), "var_95_1d": z * sd,
                "risk_contribution": rc, "beta": beta,
                "gross": sum(abs(v) for v in x), "net": sum(x)}  # fmt: skip

    return fn


def _status(value: float | None, limit: float | None, near: float, lower: bool = False) -> str:
    if limit is None:
        return "NOT_SET"
    if value is None:
        return UNKNOWN
    if lower:  # value must stay >= limit
        return BREACH if value < limit else (NEAR if value < limit / near else WITHIN)
    return BREACH if value > limit else (NEAR if value >= near * limit else WITHIN)


def _scale(w: Mapping[str, float], members: Sequence[str], s: float) -> dict[str, float]:
    return {k: (v * s if k in members else v) for k, v in w.items()}


def _solve_scale(fn: Callable[[float], float | None], limit: float) -> float | None:
    """Largest s in [0, 1] with fn(s) <= limit (fn increasing in s); None if even s = 0 fails."""
    v0 = fn(0.0)
    if v0 is None or v0 > limit + 1e-12:
        return None
    lo, hi = 0.0, 1.0
    for _ in range(60):
        mid = (lo + hi) / 2
        v = fn(mid)
        if v is not None and v <= limit:
            lo = mid
        else:
            hi = mid
    return lo


def evaluate(weights: Mapping[str, float], cash_weight: float | None, cfg: BudgetConfig,
             risk: RiskFn, taxonomy: Taxonomy, max_drawdown: float | None = None,
             label: str = "user") -> dict[str, Any]:  # fmt: skip
    base = risk(weights)
    rc = base["risk_contribution"]
    near = cfg.near_fraction
    checks: list[dict[str, Any]] = []

    def add(obj: str, metric_: str, value: float | None, limit: float | None,
            contributors: list[dict[str, Any]], proposals: list[dict[str, Any]],
            lower: bool = False, near_at: float | None = None) -> None:  # fmt: skip
        nf = near_at / limit if near_at is not None and limit else near
        st = _status(value, limit, nf, lower)
        if st == "NOT_SET":
            return
        checks.append({"object": obj, "metric": metric_, "current": value, "allowed": limit,
                       "status": st, "contributors": contributors,
                       "proposals": proposals if st == BREACH else []})  # fmt: skip

    def top(members: Sequence[str]) -> list[dict[str, Any]]:
        return [{"symbol": s, "risk_contribution": rc.get(s), "weight": weights.get(s)}
                for s in sorted(members, key=lambda s: -(rc.get(s) or 0.0))[:5]]  # fmt: skip

    def proposal(name: str, members: Sequence[str], measure: Callable[[dict[str, Any]],
                 float | None], limit: float) -> list[dict[str, Any]]:  # fmt: skip
        s = _solve_scale(lambda k: measure(risk(_scale(weights, members, k))), limit)
        if s is None:
            return [{"action": f"cannot meet the limit by scaling {name} alone",
                     "feasible": False}]  # fmt: skip
        new = _scale(weights, members, s)
        after = risk(new)
        return [{
            "action": f"scale {name} to {s:.0%} of its current size; freed weight to cash",
            "scale": s, "feasible": True, "metric_after": measure(after),
            "weight_changes": {m: new[m] - weights[m] for m in members if m in weights},
            "before": _brief(base), "after": _brief(after),
            "note": "other limits are re-checked separately; scaling one group can raise the "
                    "risk share of the rest",
        }]  # fmt: skip

    # single asset
    if cfg.max_asset_risk_contribution is not None and rc:
        sym, v = max(rc.items(), key=lambda kv: kv[1])
        lim = cfg.max_asset_risk_contribution
        add(sym, "asset_risk_contribution", v, lim, top([sym]),
            proposal(sym, [sym], lambda r: r["risk_contribution"].get(sym), lim)
            if v > lim else [])  # fmt: skip
    elif cfg.max_asset_risk_contribution is not None:
        add("portfolio", "asset_risk_contribution", None, cfg.max_asset_risk_contribution, [],
            [])  # fmt: skip
    # sectors
    groups = group_weights(weights, taxonomy, "sector")
    if cfg.max_sector_risk_contribution is not None and rc:
        lim = cfg.max_sector_risk_contribution
        for g, mem in groups.items():
            v = sum(rc.get(s, 0.0) for s in mem)
            if _status(v, lim, near) == WITHIN:
                continue

            def sec_rc(r: dict[str, Any], mem: Sequence[str] = mem) -> float:
                return float(sum(r["risk_contribution"].get(s, 0.0) for s in mem))

            add(g, "sector_risk_contribution", v, lim, top(mem),
                proposal(f"sector {g}", mem, sec_rc, lim) if v > lim else [])  # fmt: skip
    # themes
    if cfg.max_theme_exposure is not None:
        lim = cfg.max_theme_exposure
        for g, mem in group_weights(weights, taxonomy, "theme").items():
            if g == "UNCLASSIFIED":
                continue
            v = sum(abs(weights[s]) for s in mem)
            if _status(v, lim, near) == WITHIN:
                continue

            s = lim / v if v > 0 else 0.0
            props = []
            if v > lim:
                new = _scale(weights, mem, s)
                props = [{"action": f"scale theme {g} holdings to {s:.0%}; freed weight to cash",
                          "scale": s, "feasible": True,
                          "weight_changes": {m: new[m] - weights[m] for m in mem},
                          "before": _brief(base), "after": _brief(risk(new))}]  # fmt: skip
            add(g, "theme_exposure", v, lim, top(mem), props)
    everything = [s for s, v in weights.items() if v]
    # volatility / beta / VaR / gross: scale the whole risky book
    for key, metric_, book_lim in (
        ("volatility", "portfolio_volatility", cfg.max_volatility),
        ("beta", "portfolio_beta", cfg.max_beta),
        ("var_95_1d", "var_95_1d", cfg.max_var_95_1d),
        ("gross", "gross_exposure", cfg.max_gross),
    ):
        if book_lim is None:
            continue
        lim = book_lim
        cur = base.get(key)

        def measure(r: dict[str, Any], k: str = key) -> float | None:
            x = r.get(k)
            return float(x) if x is not None else None

        add("portfolio", metric_, cur, lim, top(everything),
            proposal("all risky positions", everything, measure, lim)
            if cur is not None and cur > lim else [])  # fmt: skip
    if cfg.max_net is not None:
        add("portfolio", "net_exposure", abs(base["net"]), cfg.max_net, [], [])
    if cfg.max_drawdown is not None:
        add("portfolio", "max_drawdown", abs(max_drawdown) if max_drawdown is not None else None,
            cfg.max_drawdown, top(everything), [], near_at=cfg.drawdown_warning)  # fmt: skip
    if cfg.min_cash is not None:
        st_props = []
        if cash_weight is not None and cash_weight < cfg.min_cash:
            gross = sum(abs(v) for v in weights.values())
            need = cfg.min_cash - cash_weight
            s = max(0.0, 1 - need / gross) if gross > 0 else 0.0
            new = _scale(weights, everything, s)
            st_props = [{"action": f"scale all risky positions to {s:.0%} to free cash",
                         "scale": s, "feasible": True, "before": _brief(base),
                         "after": _brief(risk(new))}]  # fmt: skip
        add("portfolio", "cash_reserve", cash_weight, cfg.min_cash, [], st_props, lower=True)
    breaches = [c for c in checks if c["status"] == BREACH]
    return {
        "version": VERSION, "limits": cfg.record(), "label": label,
        "checks": checks, "breaches": len(breaches),
        "unknown": sum(1 for c in checks if c["status"] == UNKNOWN),
        "utilization": _utilization(checks),
        "summary": _brief(base),
        "note": "limits are the user's configuration; proposals are simulations, not orders",
    }  # fmt: skip


def _brief(r: Mapping[str, Any]) -> dict[str, Any]:
    rc = r.get("risk_contribution") or {}
    top = max(rc.items(), key=lambda kv: kv[1]) if rc else None
    return {
        "volatility": r.get("volatility"),
        "var_95_1d": r.get("var_95_1d"),
        "beta": r.get("beta"),
        "gross": r.get("gross"),
        "net": r.get("net"),
        "max_risk_contribution": {"symbol": top[0], "value": top[1]} if top else None,
    }


def _utilization(checks: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for c in checks:
        if c["current"] is None or not c["allowed"]:
            continue
        u = (
            c["allowed"] / c["current"]
            if c["metric"] == "cash_reserve" and c["current"]
            else (c["current"] / c["allowed"])
        )
        out.append({"object": c["object"], "metric": c["metric"], "utilization": u,
                    "status": c["status"]})  # fmt: skip
    return sorted(out, key=lambda r: -r["utilization"])


def risk_budget_weights(
    cov: Sequence[Sequence[float]],
    budgets: Sequence[float] | None = None,
    tol: float = 1e-12,
    max_iter: int = 10_000,
) -> dict[str, Any]:
    """Long-only weights whose risk contributions match the budgets (ERC when None)."""
    n = len(cov)
    if n == 0:
        raise RiskError("empty covariance")
    b = list(budgets) if budgets is not None else [1.0 / n] * n
    if len(b) != n or any(x <= 0 for x in b):
        raise RiskError("budgets must be positive, one per asset")
    tb = sum(b)
    b = [x / tb for x in b]
    if any(cov[i][i] <= 0 for i in range(n)):
        raise RiskError("every asset needs a positive variance")
    x = [1.0 / math.sqrt(cov[i][i]) for i in range(n)]
    it = 0
    for it in range(1, max_iter + 1):  # noqa: B007
        moved = 0.0
        for i in range(n):
            c = sum(cov[i][j] * x[j] for j in range(n) if j != i)
            a = cov[i][i]
            new = (-c + math.sqrt(c * c + 4 * a * b[i])) / (2 * a)
            moved = max(moved, abs(new - x[i]) / max(x[i], 1e-300))
            x[i] = new
        if moved < tol:
            break
    s = sum(x)
    w = [v / s for v in x]
    sw = cv.mat_vec([list(r) for r in cov], w)
    var = cv.quad(w, [list(r) for r in cov])
    rc = [w[i] * sw[i] / var for i in range(n)]
    return {"weights": w, "risk_contributions": rc, "budgets": b, "iterations": it,
            "max_budget_error": max(abs(rc[i] - b[i]) for i in range(n)),
            "method": "cyclical coordinate descent (Griveau-Billion et al. 2013)"}  # fmt: skip
