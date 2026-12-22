"""Portfolio optimisation (WP8-5, `optimize-v1`): TARGET-WEIGHT SUGGESTIONS only - nothing is
rebalanced or ordered. Long-only, fully invested in the risky assets (weights sum to 1), each
weight in [0, max_weight]. Methods:

* EQUAL_WEIGHT          w_i = 1 / n
* INVERSE_VOLATILITY    w_i proportional to 1 / sigma_i
* RISK_PARITY (ERC)     equal risk contributions RC_i = w_i (S w)_i / (w' S w); cyclical
                        coordinate descent on x_i: S_ii x_i^2 + (S x)_{-i} x_i - b = 0, then
                        normalised (Griveau-Billion et al.)
* MIN_VARIANCE          minimise f(w) = w' S w on C = {0 <= w <= u, sum w = 1} by FISTA
                        (accelerated projected gradient, gradient-based adaptive restart
                        of O'Donoghue & Candes - no objective comparisons, which rounding
                        noise would decide near the optimum) with the SAFE step
                        1 / L, L = 2 * min(Gershgorin bound, Frobenius norm) >= 2 lambda_max
                        (both are proven upper bounds; a power-iteration estimate is a LOWER
                        bound and is not used - R8-12). Projection onto C by bisection on the
                        shift. Convergence is CERTIFIED by the Frank-Wolfe gap
                        g(w) = grad f(w) . (w - s*), s* = argmin_{s in C} grad f(w) . s, which by
                        convexity bounds f(w) - f* from above; converged <=> g(w) <= GAP_TOL f(w)

Caps: EQUAL_WEIGHT / INVERSE_VOLATILITY / RISK_PARITY results above max_weight are capped by
water-filling (excess redistributed proportionally among uncapped names; flagged CAPPED - a
capped ERC is no longer exact ERC, the contributions are reported). n * max_weight < 1 is
infeasible -> INVALID_INPUT. The covariance must be symmetric, finite, with a positive diagonal
and positive definite (Cholesky) for RISK_PARITY / MIN_VARIANCE. Non-convergence is reported,
never presented as an optimum.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from math import sqrt
from types import MappingProxyType

from pqp.portfolio.types import (
    CALIBRATION,
    NO_EXECUTION,
    PERIODS_PER_YEAR,
    Errors,
    NonFinite,
    Status,
    chk,
    finite,
)

VERSION = "optimize-v1"
METHODS = ("EQUAL_WEIGHT", "INVERSE_VOLATILITY", "RISK_PARITY", "MIN_VARIANCE")
MAX_ITER = 20_000
TOL = 1e-10
GAP_TOL = 1e-9  # MIN_VARIANCE: certified relative sub-optimality (f(w) - f*) / f(w) <= 1e-9


@dataclass(frozen=True, slots=True)
class TargetWeights:
    method: str
    status: Status
    weights: Mapping[int, float]
    expected_volatility: float | None  # annualised sqrt(w' S w N)
    risk_contributions: Mapping[int, float]  # share of variance, sums to 1
    iterations: int
    converged: bool
    flags: tuple[str, ...]
    errors: tuple[str, ...]
    calibration: str = CALIBRATION
    version: str = VERSION
    note: str = NO_EXECUTION
    optimality_gap: float | None = None  # MIN_VARIANCE: Frank-Wolfe bound on f(w) - f* (daily)


def _fail(method: str, errors: Sequence[str]) -> TargetWeights:
    return TargetWeights(method, Status.INVALID_INPUT, MappingProxyType({}), None,
                         MappingProxyType({}), 0, False, (), tuple(errors))  # fmt: skip


def _mv(cov: Sequence[Sequence[float]], w: Sequence[float]) -> list[float]:
    return [chk("S w", sum(cov[i][j] * w[j] for j in range(len(w)))) for i in range(len(w))]


def cholesky_ok(cov: Sequence[Sequence[float]]) -> bool:
    n = len(cov)
    lo = [[0.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(i + 1):
            s = cov[i][j] - sum(lo[i][k] * lo[j][k] for k in range(j))
            if i == j:
                if s <= 0 or not finite(s):
                    return False
                lo[i][j] = sqrt(s)
            else:
                lo[i][j] = s / lo[j][j]
    return True


def validate(ids: Sequence[int], cov: Sequence[Sequence[float]], max_weight: float,
             need_pd: bool) -> list[str]:  # fmt: skip
    e = Errors()
    n = len(ids)
    if n == 0:
        e.add("no instruments")
        return e.items
    if len(set(ids)) != n:
        e.add("duplicate instrument ids")
    e.num("max_weight", max_weight, 0.0, 1.0, lo_open=True)
    if finite(max_weight) and max_weight * n < 1 - 1e-12:
        e.add(f"infeasible: {n} names x max_weight {max_weight} < 1")
    if len(cov) != n or any(len(r) != n for r in cov):
        e.add(f"covariance must be {n} x {n}")
        return e.items
    for i in range(n):
        for j in range(n):
            if not finite(cov[i][j]):
                e.add(f"covariance[{i}][{j}] not finite")
                return e.items
            if abs(cov[i][j] - cov[j][i]) > 1e-12 * max(1.0, abs(cov[i][j])):
                e.add(f"covariance not symmetric at [{i}][{j}]")
                return e.items
        if cov[i][i] <= 0:
            e.add(f"covariance[{i}][{i}] (variance) must be > 0")
    if need_pd and not e.items and not cholesky_ok(cov):
        e.add("covariance not positive definite")
    return e.items


def _cap(w: list[float], u: float) -> tuple[list[float], bool]:
    """Water-filling: clip to u and redistribute the excess proportionally (sum stays 1)."""
    capped = False
    for _ in range(len(w) + 1):
        over = [i for i, x in enumerate(w) if x > u + 1e-15]
        if not over:
            break
        capped = True
        excess = sum(w[i] - u for i in over)
        for i in over:
            w[i] = u
        free = [i for i, x in enumerate(w) if x < u - 1e-15]
        base = sum(w[i] for i in free)
        for i in free:
            w[i] += excess * (w[i] / base if base > 0 else 1 / len(free))
    return w, capped


def _project(v: Sequence[float], u: float) -> list[float]:
    """Euclidean projection onto {0 <= w <= u, sum w = 1} (bisection on the shift tau)."""
    lo, hi = min(v) - u, max(v)
    for _ in range(80):  # interval halves each step: 80 steps reach float resolution
        tau = (lo + hi) / 2
        s = sum(min(max(x - tau, 0.0), u) for x in v)
        if s > 1:
            lo = tau
        else:
            hi = tau
    tau = (lo + hi) / 2
    return [min(max(x - tau, 0.0), u) for x in v]


def _fw_gap(g: Sequence[float], w: Sequence[float], u: float) -> float:
    """Frank-Wolfe gap on the capped simplex: the linear minimiser fills the smallest gradient
    components up to the cap u until the weights sum to 1."""
    rest, lin = 1.0, 0.0
    for i in sorted(range(len(g)), key=lambda k: g[k]):
        take = min(u, rest)
        lin += take * g[i]
        rest -= take
        if rest <= 0:
            break
    return sum(gi * wi for gi, wi in zip(g, w, strict=True)) - lin


def lipschitz_bound(cov: Sequence[Sequence[float]]) -> float:
    """A PROVEN upper bound of lambda_max for a symmetric matrix: min(||S||_inf, ||S||_F)."""
    gersh = max(sum(abs(v) for v in row) for row in cov)
    frob = sqrt(sum(v * v for row in cov for v in row))
    return min(gersh, frob)


def optimize(method: str, ids: Sequence[int], cov: Sequence[Sequence[float]],
             max_weight: float = 1.0) -> TargetWeights:  # fmt: skip
    """`cov` = daily covariance of the instruments in `ids` (risk.covariance_matrix)."""
    if method not in METHODS:
        return _fail(method, [f"unknown method {method!r}; one of {METHODS}"])
    errors = validate(ids, cov, max_weight, method in ("RISK_PARITY", "MIN_VARIANCE"))
    if errors:
        return _fail(method, errors)
    n, flags, it, converged = len(ids), [], 0, True
    gap: float | None = None
    try:
        if method == "EQUAL_WEIGHT":
            w = [1.0 / n] * n
        elif method == "INVERSE_VOLATILITY":
            inv = [1 / sqrt(cov[i][i]) for i in range(n)]
            w = [x / sum(inv) for x in inv]
        elif method == "RISK_PARITY":
            x = [1 / sqrt(cov[i][i]) for i in range(n)]
            b = 1.0 / n
            converged = False
            for it in range(1, MAX_ITER + 1):  # noqa: B007
                prev = list(x)
                for i in range(n):
                    c = sum(cov[i][j] * x[j] for j in range(n) if j != i)
                    x[i] = chk("ERC step", (-c + sqrt(c * c + 4 * cov[i][i] * b)) / (2 * cov[i][i]))
                if max(abs(a - p) for a, p in zip(x, prev, strict=True)) < TOL * max(x):
                    converged = True
                    break
            w = [v / sum(x) for v in x]
        else:  # MIN_VARIANCE - FISTA, certified by the Frank-Wolfe gap (R8-12)
            step = 1 / (2 * lipschitz_bound(cov))  # 1 / L with L >= 2 lambda_max: always safe
            w = _project([1.0 / n] * n, max_weight)
            y, t = list(w), 1.0
            converged = False
            for it in range(1, MAX_ITER + 1):  # noqa: B007
                gy = _mv(cov, y)
                nw = _project([y[i] - step * 2 * gy[i] for i in range(n)], max_weight)
                # restart when the momentum points against the projected-gradient step
                if sum((y[i] - nw[i]) * (nw[i] - w[i]) for i in range(n)) > 0:
                    t = 1.0
                t_next = (1 + sqrt(1 + 4 * t * t)) / 2
                y = [nw[i] + (t - 1) / t_next * (nw[i] - w[i]) for i in range(n)]
                w, t = nw, t_next
                g = _mv(cov, w)
                f_w = chk("objective", sum(a * b for a, b in zip(w, g, strict=True)))
                if _fw_gap([2 * x for x in g], w, max_weight) <= GAP_TOL * f_w:
                    converged = True
                    break
            gap = chk("optimality gap", _fw_gap([2 * x for x in _mv(cov, w)], w, max_weight))
            flags.append(f"OPTIMALITY_GAP: {gap:.3e} (f(w) - f* <= gap, daily variance)")
        if method != "MIN_VARIANCE":
            w, capped = _cap(w, max_weight)
            if capped:
                flags.append("CAPPED: weights above max_weight redistributed")
        if not converged:
            flags.append(f"NOT_CONVERGED after {MAX_ITER} iterations")
        sw = _mv(cov, w)
        var = chk("portfolio variance", sum(w[i] * sw[i] for i in range(n)))
        if var <= 0:
            raise NonFinite("portfolio variance <= 0")
        rc = {ids[i]: chk("risk contribution", w[i] * sw[i] / var) for i in range(n)}
        vol = chk("expected volatility", sqrt(var * PERIODS_PER_YEAR))
        weights = {ids[i]: chk("weight", w[i]) for i in range(n)}
    except (NonFinite, ZeroDivisionError, OverflowError) as exc:
        return _fail(method, [str(exc)])
    status = Status.OK if converged else Status.PARTIAL
    return TargetWeights(method, status, MappingProxyType(weights), vol, MappingProxyType(rc), it,
                         converged, tuple(flags), (),
                         optimality_gap=gap if method == "MIN_VARIANCE" else None)  # fmt: skip
