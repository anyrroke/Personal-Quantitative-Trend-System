"""Module 7 - constrained portfolio optimisation (`optimizer-v2`). SIMULATED target weights only:
nothing is ordered or rebalanced.

Variables x = (risky weights x_1..x_n, cash x_c), annual covariance S (cash has zero risk).
Feasible set C = intersection of
    box        lo_i <= x_i <= hi_i (per-asset min / max, max deviation from the current weight
               folded in), min_cash <= x_c <= max_cash (default = min_cash: cash fixed;
               TARGET_VOLATILITY alone may raise it to 1); shorts only if lo_i < 0 is allowed
    budget     sum x = 1
    groups     sum_{i in G} x_i <= cap_G           (sector / theme caps; themes may overlap)
    gross      sum_i |x_i| <= gross_max            (with shorts)
    turnover   sum_i |x_i - x0_i| <= turnover_max
Projection onto C: exact for box + budget (bisection on the shift); with more sets, Dykstra's
alternating projections (converges to the Euclidean projection onto the intersection).
Infeasibility is detected before solving (bounds vs budget, group caps vs lower bounds) and after
(constraint residuals > 1e-6) and reported - never a "best effort" presented as feasible.

Objectives (minimised by FISTA with the safe step 1 / L, L = Gershgorin bound of the Hessian
plus the cost-smoothing curvature; convergence = projected-gradient residual):
    MIN_VARIANCE         x' S x + cost(x)
    MEAN_VARIANCE        -mu' x + gamma / 2 x' S x + cost(x)          (= CONSTRAINED)
    MAX_SHARPE           MEAN_VARIANCE solved on a gamma grid; the point with the highest
                         mu'x / sqrt(x'Sx) (frontier reported)
    MAX_DIVERSIFICATION  maximise DR = sigma' x / sqrt(x' S x) (projected gradient ascent with
                         backtracking; DR is scale-free, so cash is held at its minimum)
    RISK_PARITY          ERC weights (budget module) scaled to (1 - min_cash), then projected on
                         C; the remaining risk-contribution error is reported
    TARGET_VOLATILITY    MAX_SHARPE risky mix scaled to the target volatility, cash the rest
                         (no leverage: a target above the mix's volatility is NOT reached and
                         says so)
cost(x) = c sum_i (sqrt((x_i - x0_i)^2 + eps^2) - eps)   (smoothed one-way cost, c = bps / 1e4)

Expected returns mu are an ASSUMPTION, never the historical best Sharpe:
    EQUILIBRIUM        pi = gamma S w_eq (w_eq = equal weight of the candidates): no views
    SHRUNK_HISTORICAL  mu_i = (1 - d) mean_i + d grand mean (annual), with standard errors
    USER               given by the caller
Sensitivity: the problem is re-solved on bootstrap resamples of the return rows (seeded); the
mean absolute weight change is reported and flagged UNSTABLE above the configured threshold.
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from pqp.portfolio_risk import covariance as cv
from pqp.portfolio_risk.budget import risk_budget_weights
from pqp.portfolio_risk.common import (
    INFEASIBLE,
    INFEASIBLE_OPTIMIZATION,
    OK,
    PARTIAL,
    RiskError,
)
from pqp.portfolio_risk.config import OptimizerConfig

VERSION = "optimizer-v2"
METHODS = ("MIN_VARIANCE", "MEAN_VARIANCE", "MAX_SHARPE", "RISK_PARITY", "MAX_DIVERSIFICATION",
           "TARGET_VOLATILITY", "CONSTRAINED")  # fmt: skip
EPS_COST = 1e-3
TOL_FEAS = 1e-6


@dataclass(frozen=True)
class Constraints:
    lower: Mapping[str, float] = field(default_factory=dict)
    upper: Mapping[str, float] = field(default_factory=dict)
    default_lower: float = 0.0
    default_upper: float = 1.0
    min_cash: float = 0.0
    # cash is a choice, not a free asset: by default it is held at min_cash (otherwise a
    # minimum-variance solution is trivially "all cash"); max_cash opens a range
    max_cash: float | None = None
    allow_short: bool = False
    groups: Mapping[str, tuple[tuple[str, ...], float]] = field(default_factory=dict)
    gross_max: float | None = None
    turnover_max: float | None = None
    max_deviation: float | None = None  # |x_i - x0_i| <= this
    cost_bps: float | None = None
    target_volatility: float | None = None


@dataclass
class Problem:
    symbols: list[str]
    cov: list[list[float]]  # annual
    mu: list[float]  # annual
    x0: list[float]  # current weights (risky), cash x0c
    x0c: float
    cons: Constraints
    cfg: OptimizerConfig
    lo: list[float] = field(default_factory=list)
    hi: list[float] = field(default_factory=list)

    def __post_init__(self) -> None:
        c = self.cons
        n = len(self.symbols)
        lo_def = c.default_lower if c.allow_short else max(0.0, c.default_lower)
        self.lo = [c.lower.get(s, lo_def) for s in self.symbols]
        self.hi = [c.upper.get(s, c.default_upper) for s in self.symbols]
        if not c.allow_short:
            self.lo = [max(0.0, v) for v in self.lo]
        if c.max_deviation is not None:
            self.lo = [max(self.lo[i], self.x0[i] - c.max_deviation) for i in range(n)]
            self.hi = [min(self.hi[i], self.x0[i] + c.max_deviation) for i in range(n)]
        self.lo.append(c.min_cash)
        self.hi.append(max(c.min_cash, c.max_cash) if c.max_cash is not None else c.min_cash)


def _proj_box_budget(y: Sequence[float], lo: Sequence[float], hi: Sequence[float]
                     ) -> list[float]:  # fmt: skip
    def total(t: float) -> float:
        return sum(min(hi[i], max(lo[i], y[i] - t)) for i in range(len(y)))

    a = min(y[i] - hi[i] for i in range(len(y))) - 1.0
    b = max(y[i] - lo[i] for i in range(len(y))) + 1.0
    for _ in range(200):
        m = (a + b) / 2
        if total(m) > 1.0:
            a = m
        else:
            b = m
    t = (a + b) / 2
    return [min(hi[i], max(lo[i], y[i] - t)) for i in range(len(y))]


def _proj_halfspace(y: list[float], idx: Sequence[int], cap: float) -> list[float]:
    s = sum(y[i] for i in idx)
    if s <= cap:
        return y
    d = (s - cap) / len(idx)
    out = list(y)
    for i in idx:
        out[i] -= d
    return out


def _proj_l1(y: list[float], center: Sequence[float], radius: float, n: int) -> list[float]:
    """Project the first n coordinates onto {x : sum |x_i - c_i| <= r} (Duchi et al. 2008)."""
    d = [y[i] - center[i] for i in range(n)]
    if sum(abs(v) for v in d) <= radius:
        return y
    u = sorted((abs(v) for v in d), reverse=True)
    css, theta = 0.0, 0.0
    for j, uj in enumerate(u, start=1):
        css += uj
        t = (css - radius) / j
        if uj - t > 0:
            theta = t
    out = list(y)
    for i in range(n):
        out[i] = center[i] + math.copysign(max(abs(d[i]) - theta, 0.0), d[i])
    return out


@dataclass(frozen=True)
class _Half:
    idx: Sequence[int]
    cap: float

    def __call__(self, v: list[float]) -> list[float]:
        return _proj_halfspace(v, self.idx, self.cap)


@dataclass(frozen=True)
class _L1:
    center: Sequence[float]
    radius: float
    n: int

    def __call__(self, v: list[float]) -> list[float]:
        return _proj_l1(v, self.center, self.radius, self.n)


class Projector:
    def __init__(self, p: Problem) -> None:
        self.p = p
        n = len(p.symbols)
        self.n = n
        idx = {s: i for i, s in enumerate(p.symbols)}
        self.groups = [(g, [idx[s] for s in mem if s in idx], cap)
                       for g, (mem, cap) in p.cons.groups.items()]  # fmt: skip
        self.groups = [g for g in self.groups if g[1]]
        self.extra = (
            bool(self.groups)
            or (p.cons.turnover_max is not None)
            or (p.cons.gross_max is not None and p.cons.allow_short)
        )

    def _box(self, v: list[float]) -> list[float]:
        return _proj_box_budget(v, self.p.lo, self.p.hi)

    def __call__(self, y: Sequence[float]) -> list[float]:
        p = self.p
        if not self.extra:
            return _proj_box_budget(y, p.lo, p.hi)
        sets: list[Callable[[list[float]], list[float]]] = [self._box]
        for _g, ix, cap in self.groups:
            sets.append(_Half(ix, cap))
        if p.cons.turnover_max is not None:
            sets.append(_L1(p.x0, p.cons.turnover_max, self.n))
        if p.cons.gross_max is not None and p.cons.allow_short:
            sets.append(_L1([0.0] * self.n, p.cons.gross_max, self.n))
        x = list(y)
        incr = [[0.0] * len(x) for _ in sets]
        for _ in range(3000):
            prev = x
            for k, proj in enumerate(sets):
                z = [x[i] + incr[k][i] for i in range(len(x))]
                nx = proj(z)
                incr[k] = [z[i] - nx[i] for i in range(len(x))]
                x = nx
            if max(abs(x[i] - prev[i]) for i in range(len(x))) < 1e-12:
                break
        return x

    def violations(self, x: Sequence[float]) -> list[str]:
        p, out = self.p, []
        if abs(sum(x) - 1) > TOL_FEAS:
            out.append(f"budget: sum = {sum(x):.6f}")
        for i in range(len(x)):
            if x[i] < p.lo[i] - TOL_FEAS or x[i] > p.hi[i] + TOL_FEAS:
                name = p.symbols[i] if i < self.n else "CASH"
                out.append(f"bounds {name}: {x[i]:.6f} not in [{p.lo[i]}, {p.hi[i]}]")
        for g, ix, cap in self.groups:
            if sum(x[i] for i in ix) > cap + TOL_FEAS:
                out.append(f"group {g}: {sum(x[i] for i in ix):.6f} > {cap}")
        if p.cons.turnover_max is not None:
            t = sum(abs(x[i] - p.x0[i]) for i in range(self.n))
            if t > p.cons.turnover_max + TOL_FEAS:
                out.append(f"turnover {t:.6f} > {p.cons.turnover_max}")
        if p.cons.gross_max is not None:
            gr = sum(abs(x[i]) for i in range(self.n))
            if gr > p.cons.gross_max + TOL_FEAS:
                out.append(f"gross {gr:.6f} > {p.cons.gross_max}")
        return out


def precheck(p: Problem) -> list[str]:
    out = []
    if sum(p.lo) > 1 + TOL_FEAS:
        out.append(f"lower bounds sum to {sum(p.lo):.4f} > 1")
    if sum(p.hi) < 1 - TOL_FEAS:
        out.append(f"upper bounds (incl. cash) sum to {sum(p.hi):.4f} < 1")
    if any(p.lo[i] > p.hi[i] + TOL_FEAS for i in range(len(p.lo))):
        out.append("a lower bound exceeds its upper bound")
    idx = {s: i for i, s in enumerate(p.symbols)}
    for g, (mem, cap) in p.cons.groups.items():
        lo = sum(p.lo[idx[s]] for s in mem if s in idx)
        if lo > cap + TOL_FEAS:
            out.append(f"group {g}: lower bounds {lo:.4f} exceed the cap {cap}")
    return out


def _cost(p: Problem) -> float:
    c = p.cons.cost_bps if p.cons.cost_bps is not None else p.cfg.cost_bps
    return c / 1e4


def _objective(p: Problem, kind: str, gamma: float
               ) -> tuple[Callable[[list[float]], float], Callable[[list[float]], list[float]],
                          float]:  # fmt: skip
    n, s, mu, c = len(p.symbols), p.cov, p.mu, _cost(p)
    lam = max(sum(abs(v) for v in row) for row in s) if n else 0.0

    def cost(x: list[float]) -> float:
        return c * sum(math.sqrt((x[i] - p.x0[i]) ** 2 + EPS_COST ** 2) - EPS_COST
                       for i in range(n))  # fmt: skip

    def gcost(x: list[float]) -> list[float]:
        return [c * (x[i] - p.x0[i]) / math.sqrt((x[i] - p.x0[i]) ** 2 + EPS_COST ** 2)
                for i in range(n)]  # fmt: skip

    if kind == "MIN_VARIANCE":

        def f(x: list[float]) -> float:
            return cv.quad(x[:n], s) + cost(x)

        def g(x: list[float]) -> list[float]:
            sx = cv.mat_vec(s, x[:n])
            gc = gcost(x)
            return [2 * sx[i] + gc[i] for i in range(n)] + [0.0]

        return f, g, 2 * lam + c / EPS_COST

    def f2(x: list[float]) -> float:
        return -sum(mu[i] * x[i] for i in range(n)) + gamma / 2 * cv.quad(x[:n], s) + cost(x)

    def g2(x: list[float]) -> list[float]:
        sx = cv.mat_vec(s, x[:n])
        gc = gcost(x)
        return [-mu[i] + gamma * sx[i] + gc[i] for i in range(n)] + [0.0]

    return f2, g2, gamma * lam + c / EPS_COST


def _fista(p: Problem, proj: Projector, f: Callable[[list[float]], float],
           g: Callable[[list[float]], list[float]], lip: float,
           start: list[float]) -> tuple[list[float], dict[str, Any]]:  # fmt: skip
    step = 1.0 / max(lip, 1e-12)
    x = proj(start)
    y, t = list(x), 1.0
    resid = math.inf
    it = 0
    for it in range(1, p.cfg.max_iter + 1):  # noqa: B007
        gy = g(y)
        xn = proj([y[i] - step * gy[i] for i in range(len(y))])
        # gradient-based adaptive restart (O'Donoghue & Candes)
        if sum(gy[i] * (xn[i] - x[i]) for i in range(len(x))) > 0:
            t = 1.0
        tn = (1 + math.sqrt(1 + 4 * t * t)) / 2
        y = [xn[i] + (t - 1) / tn * (xn[i] - x[i]) for i in range(len(x))]
        move = max(abs(xn[i] - x[i]) for i in range(len(x)))
        x, t = xn, tn
        if move < p.cfg.tol:
            break
    gx = g(x)
    px = proj([x[i] - step * gx[i] for i in range(len(x))])
    resid = max(abs(px[i] - x[i]) for i in range(len(x))) / step
    return x, {"iterations": it, "objective": f(x), "projected_gradient_residual": resid,
               "converged": resid < 1e-5 * max(1.0, abs(f(x)) * lip)}  # fmt: skip


def _stats(p: Problem, x: Sequence[float], periods: int = 252) -> dict[str, Any]:
    n = len(p.symbols)
    w = list(x[:n])
    v = cv.quad(w, p.cov)
    sd = math.sqrt(max(v, 0.0))
    er = sum(p.mu[i] * w[i] for i in range(n))
    sw = cv.mat_vec(p.cov, w)
    rc = {p.symbols[i]: w[i] * sw[i] / v for i in range(n)} if v > 0 else {}
    gross = sum(abs(a) for a in w)
    hhi = sum((abs(a) / gross) ** 2 for a in w) if gross > 0 else None
    turnover = sum(abs(w[i] - p.x0[i]) for i in range(n))
    dvol = sd / math.sqrt(periods)
    return {
        "expected_return": er, "volatility": sd,
        "sharpe": (er - p.cfg.risk_free) / sd if sd > 0 else None,
        "var_95_1d": 1.6448536269514722 * dvol,
        "cash": x[n] if len(x) > n else None,
        "max_risk_contribution": max(rc.values()) if rc else None,
        "risk_contribution": rc, "hhi": hhi, "effective_n": 1 / hhi if hhi else None,
        "turnover": turnover, "estimated_cost": turnover * _cost(p),
        "gross": gross, "net": sum(w),
    }  # fmt: skip


def expected_returns(kind: str, cov_annual: Sequence[Sequence[float]], gamma: float,
                     hist_cols: Sequence[Sequence[float]] | None = None, shrink: float = 0.7,
                     user: Sequence[float] | None = None,
                     periods: int = 252) -> tuple[list[float], dict[str, Any]]:  # fmt: skip
    n = len(cov_annual)
    if kind == "EQUILIBRIUM":
        weq = [1.0 / n] * n
        mu = [gamma * v for v in cv.mat_vec([list(r) for r in cov_annual], weq)]
        return mu, {"source": "EQUILIBRIUM", "formula": "pi = gamma S w_eq (equal weight)",
                     "note": "no return views: the optimiser is driven by risk"}  # fmt: skip
    if kind == "SHRUNK_HISTORICAL":
        if not hist_cols:
            raise RiskError("SHRUNK_HISTORICAL needs the return history")
        means = [sum(c) / len(c) * periods for c in hist_cols]
        grand = sum(means) / n
        mu = [(1 - shrink) * m + shrink * grand for m in means]
        se = [math.sqrt(cov_annual[i][i] / (len(hist_cols[i]) / periods)) for i in range(n)]
        return mu, {"source": "SHRUNK_HISTORICAL", "shrinkage": shrink,
                    "formula": "mu_i = (1 - d) mean_i + d grand mean (annual)",
                    "raw_means": means, "standard_errors": se,
                    "warning": "historical means have large estimation error; shrunk towards "
                               "the cross-sectional mean"}  # fmt: skip
    if kind == "USER":
        if user is None or len(user) != n:
            raise RiskError("USER expected returns need one value per asset")
        return list(user), {"source": "USER"}
    raise RiskError(f"unknown expected-return source {kind}")


def solve(p: Problem, method: str) -> dict[str, Any]:
    if method not in METHODS:
        raise RiskError(f"unknown method {method}")
    issues = precheck(p)
    proj = Projector(p)
    n = len(p.symbols)
    if issues:
        return {"status": INFEASIBLE, "flags": [INFEASIBLE_OPTIMIZATION], "violations": issues,
                "method": method}  # fmt: skip
    start = [*p.x0, p.x0c] if sum(p.x0) + p.x0c > 0 else [1.0 / (n + 1)] * (n + 1)
    extra: dict[str, Any] = {}
    gamma = p.cfg.risk_aversion
    if method == "MIN_VARIANCE":
        f, g, lip = _objective(p, method, gamma)
        x, info = _fista(p, proj, f, g, lip, start)
    elif method in ("MEAN_VARIANCE", "CONSTRAINED"):
        f, g, lip = _objective(p, "MEAN_VARIANCE", gamma)
        x, info = _fista(p, proj, f, g, lip, start)
    elif method in ("MAX_SHARPE", "TARGET_VOLATILITY"):
        x, info, frontier = _max_sharpe(p, proj, start)
        extra["frontier"] = frontier
        if method == "TARGET_VOLATILITY":
            # the target is reached by holding more cash: cash may rise up to 1 here
            relaxed = Problem(p.symbols, p.cov, p.mu, p.x0, p.x0c,
                              replace(p.cons, max_cash=1.0), p.cfg)  # fmt: skip
            proj = Projector(relaxed)
            x, tinfo = _target_vol(relaxed, proj, x)
            extra["target"] = tinfo
    elif method == "MAX_DIVERSIFICATION":
        x, info = _max_div(p, proj, start)
    else:  # RISK_PARITY
        erc = risk_budget_weights(p.cov)
        scale = 1 - p.cons.min_cash
        raw = [v * scale for v in erc["weights"]] + [p.cons.min_cash]
        x = proj(raw)
        dev = max(abs(x[i] - raw[i]) for i in range(len(x)))
        info = {"iterations": erc["iterations"], "erc_budget_error": erc["max_budget_error"],
                "projection_deviation": dev,
                "constrained": dev > 1e-6}  # fmt: skip
        if dev > 1e-6:
            extra["note"] = "constraints moved the portfolio away from exact equal risk"
    viol = proj.violations(x)
    status = OK if not viol else INFEASIBLE
    flags = [INFEASIBLE_OPTIMIZATION] if viol else []
    if not info.get("converged", True):
        status = PARTIAL if status == OK else status
        flags.append("NOT_CONVERGED")
    before = _stats(p, [*p.x0, p.x0c])
    after = _stats(p, x)
    return {
        "status": status, "method": method, "flags": flags, "violations": viol,
        "weights": {p.symbols[i]: x[i] for i in range(n)}, "cash": x[n],
        "changes": {p.symbols[i]: x[i] - p.x0[i] for i in range(n)},
        "before": before, "after": after, "solver": info, **extra,
    }  # fmt: skip


def _max_sharpe(p: Problem, proj: Projector, start: list[float]
                ) -> tuple[list[float], dict[str, Any], list[dict[str, Any]]]:  # fmt: skip
    grid = [0.25 * 2**k for k in range(11)]  # 0.25 .. 256
    best: tuple[float, list[float], dict[str, Any]] | None = None
    frontier = []
    x = start
    for gm in grid:
        f, g, lip = _objective(p, "MEAN_VARIANCE", gm)
        x, info = _fista(p, proj, f, g, lip, x)
        st = _stats(p, x)
        frontier.append({"gamma": gm, "expected_return": st["expected_return"],
                         "volatility": st["volatility"], "sharpe": st["sharpe"]})  # fmt: skip
        if st["sharpe"] is not None and (best is None or st["sharpe"] > best[0]):
            best = (st["sharpe"], x, info | {"gamma": gm})
    if best is None:
        raise RiskError("no portfolio with positive volatility on the frontier")
    return best[1], best[2], frontier


def _target_vol(p: Problem, proj: Projector, x: list[float]) -> tuple[list[float],
                                                                      dict[str, Any]]:  # fmt: skip
    n = len(p.symbols)
    target = p.cons.target_volatility
    if target is None:
        raise RiskError("TARGET_VOLATILITY needs target_volatility")
    vol = math.sqrt(max(cv.quad(x[:n], p.cov), 0.0))
    if vol <= 0:
        raise RiskError("the risky mix has no volatility")
    risky = sum(x[:n])
    k = target / vol
    kmax = (1 - p.cons.min_cash) / risky if risky > 0 else k
    reached = k <= kmax + 1e-12
    k = min(k, kmax)
    y = [v * k for v in x[:n]]
    y.append(1 - sum(y))
    z = proj(y)
    return z, {
        "target": target,
        "risky_mix_volatility": vol,
        "scale": k,
        "reached": reached,
        "note": None if reached else "target above the unlevered mix: not reached",
    }


def _max_div(p: Problem, proj: Projector, start: list[float]) -> tuple[list[float],
                                                                       dict[str, Any]]:  # fmt: skip
    n = len(p.symbols)
    sig = [math.sqrt(max(p.cov[i][i], 0.0)) for i in range(n)]

    def dr(x: list[float]) -> float:
        v = cv.quad(x[:n], p.cov)
        return sum(sig[i] * x[i] for i in range(n)) / math.sqrt(v) if v > 0 else 0.0

    def grad(x: list[float]) -> list[float]:
        v = cv.quad(x[:n], p.cov)
        sd = math.sqrt(v)
        num = sum(sig[i] * x[i] for i in range(n))
        sx = cv.mat_vec(p.cov, x[:n])
        return [sig[i] / sd - num * sx[i] / (sd**3) for i in range(n)] + [0.0]

    x = proj(start)
    step = 0.5
    it = 0
    for it in range(1, p.cfg.max_iter + 1):  # noqa: B007
        g = grad(x)
        cur = dr(x)
        while step > 1e-12:
            xn = proj([x[i] + step * g[i] for i in range(len(x))])
            if dr(xn) >= cur:
                break
            step /= 2
        move = max(abs(xn[i] - x[i]) for i in range(len(x)))
        x = xn
        step = min(step * 2, 1.0)
        if move < p.cfg.tol:
            break
    return x, {"iterations": it, "diversification_ratio": dr(x), "converged": True}


def sensitivity(
    p: Problem,
    method: str,
    rows: Sequence[Sequence[float]],
    build: Callable[[Sequence[Sequence[float]]], Problem],
) -> dict[str, Any]:
    """Re-solve on bootstrap resamples of the daily return rows (rows[t][i])."""
    base = solve(p, method)
    if base["status"] not in (OK, PARTIAL):
        return {"status": base["status"]}
    rng = random.Random(p.cfg.sensitivity_seed)
    t = len(rows)
    changes: list[float] = []
    per: dict[str, list[float]] = {s: [] for s in p.symbols}
    for _ in range(p.cfg.sensitivity_resamples):
        sample = [rows[rng.randrange(t)] for _ in range(t)]
        q = build(sample)
        r = solve(q, method)
        if r["status"] not in (OK, PARTIAL):
            continue
        for s in p.symbols:
            per[s].append(r["weights"][s])
        changes.append(sum(abs(r["weights"][s] - base["weights"][s]) for s in p.symbols)
                       / len(p.symbols))  # fmt: skip
    mean_change = sum(changes) / len(changes) if changes else None
    spread = {s: (min(v), max(v)) for s, v in per.items() if v}
    return {
        "resamples": len(changes), "mean_abs_weight_change": mean_change,
        "weight_range": spread,
        "stability": None if mean_change is None else (
            "UNSTABLE" if mean_change > p.cfg.unstable_weight_change else "STABLE"),
        "method": "bootstrap of daily return rows (seeded)",
    }  # fmt: skip
