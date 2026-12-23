"""Covariance estimation and numerical checks (`covariance-v1`). Daily units unless stated.

SAMPLE        S_ij = sum_t (r_it - m_i)(r_jt - m_j) / (n - 1)
EWMA          S_t = lambda S_{t-1} + (1 - lambda) r_t r_t'  (demeaned, seeded with the sample
              covariance of the first 20 returns; RiskMetrics lambda = 0.94)
LEDOIT_WOLF   Ledoit & Wolf (2004) shrinkage towards mu I:
              S = X'X / n (X demeaned), mu = tr(S) / p,
              d2 = ||S - mu I||_F^2 / p,
              b2_bar = (1 / n^2) sum_t ||x_t x_t' - S||_F^2 / p,  b2 = min(b2_bar, d2),
              delta = b2 / d2,  S_LW = delta mu I + (1 - delta) S,
              then rescaled by n / (n - 1) so the diagonal is comparable with SAMPLE.
Checks: eigenvalues (Jacobi), condition number lambda_max / lambda_min, PSD. A matrix with a
negative eigenvalue is repaired by clipping to EPS x lambda_max and FLAGGED (MODEL_INSTABILITY);
it is never used silently.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field

from pqp.portfolio_risk.common import MODEL_INSTABILITY, RiskError
from pqp.riskmodel.linalg import Matrix, covariance, eigh

VERSION = "covariance-v1"
EPS = 1e-10


@dataclass(frozen=True)
class CovEstimate:
    matrix: Matrix
    method: str
    n: int
    shrinkage: float | None
    eigenvalues: list[float]
    condition: float | None
    psd: bool
    repaired: bool
    flags: list[str] = field(default_factory=list)


def sample(cols: Sequence[Sequence[float]]) -> Matrix:
    return covariance(cols)


def ewma(cols: Sequence[Sequence[float]], lam: float = 0.94, seed: int = 20) -> Matrix:
    p, n = len(cols), len(cols[0])
    if n <= seed + 1:
        raise RiskError("EWMA needs more observations than its seed window")
    s = covariance([c[:seed] for c in cols])
    means = [sum(c) / n for c in cols]
    for t in range(seed, n):
        x = [cols[i][t] - means[i] for i in range(p)]
        for i in range(p):
            for j in range(i, p):
                v = lam * s[i][j] + (1 - lam) * x[i] * x[j]
                s[i][j] = s[j][i] = v
    return s


def ledoit_wolf(cols: Sequence[Sequence[float]]) -> tuple[Matrix, float]:
    p, n = len(cols), len(cols[0])
    if n < 2:
        raise RiskError("Ledoit-Wolf needs at least 2 observations")
    x = [[v - sum(c) / n for v in c] for c in cols]  # p x n, demeaned
    s = [[sum(x[i][t] * x[j][t] for t in range(n)) / n for j in range(p)] for i in range(p)]
    mu = sum(s[i][i] for i in range(p)) / p
    d2 = sum((s[i][j] - (mu if i == j else 0.0)) ** 2 for i in range(p) for j in range(p)) / p
    b2_bar = 0.0
    for t in range(n):
        acc = 0.0
        for i in range(p):
            xi = x[i][t]
            for j in range(p):
                acc += (xi * x[j][t] - s[i][j]) ** 2
        b2_bar += acc
    b2_bar /= n * n * p
    b2 = min(b2_bar, d2)
    delta = b2 / d2 if d2 > 0 else 1.0
    k = n / (n - 1)
    out = [[k * (delta * (mu if i == j else 0.0) + (1 - delta) * s[i][j]) for j in range(p)]
           for i in range(p)]  # fmt: skip
    return out, delta


def check(m: Matrix, condition_warn: float = 1e6) -> tuple[Matrix, list[float], float | None,
                                                          bool, bool, list[str]]:  # fmt: skip
    vals, vecs = eigh(m)
    flags: list[str] = []
    psd = vals[-1] >= -1e-12 * max(1.0, abs(vals[0]))
    repaired = False
    out = m
    if not psd:
        floor = EPS * max(vals[0], EPS)
        clipped = [max(v, floor) for v in vals]
        p = len(m)
        out = [[sum(vecs[i][k] * clipped[k] * vecs[j][k] for k in range(p)) for j in range(p)]
               for i in range(p)]  # fmt: skip
        vals, repaired = sorted(clipped, reverse=True), True
        flags.append(f"{MODEL_INSTABILITY}: covariance was not positive semi-definite (repaired)")
    cond = vals[0] / vals[-1] if vals and vals[-1] > 0 else None
    if cond is None or cond > condition_warn:
        flags.append(f"{MODEL_INSTABILITY}: covariance ill-conditioned (condition {cond})")
    return out, vals, cond, psd, repaired, flags


def estimate(cols: Sequence[Sequence[float]], method: str = "LEDOIT_WOLF",
             lam: float = 0.94, condition_warn: float = 1e6) -> CovEstimate:  # fmt: skip
    if not cols or len(cols[0]) < 2:
        raise RiskError("covariance needs at least one series with 2 returns")
    shrink = None
    if method == "SAMPLE":
        m = sample(cols)
    elif method == "EWMA":
        m = ewma(cols, lam)
    elif method == "LEDOIT_WOLF":
        m, shrink = ledoit_wolf(cols)
    else:
        raise RiskError(f"unknown covariance method {method}")
    m2, vals, cond, psd, repaired, flags = check(m, condition_warn)
    return CovEstimate(m2, method, len(cols[0]), shrink, vals, cond, psd, repaired, flags)


def correlation(m: Matrix) -> Matrix:
    d = [math.sqrt(m[i][i]) if m[i][i] > 0 else 0.0 for i in range(len(m))]
    return [[(m[i][j] / (d[i] * d[j]) if d[i] and d[j] else (1.0 if i == j else 0.0))
             for j in range(len(m))] for i in range(len(m))]  # fmt: skip


def from_correlation(corr: Matrix, vols: Sequence[float]) -> Matrix:
    return [[corr[i][j] * vols[i] * vols[j] for j in range(len(vols))] for i in range(len(vols))]


def cholesky(m: Matrix) -> tuple[Matrix, float]:
    """Lower-triangular L with L L' = m + jitter I; returns (L, jitter used)."""
    p = len(m)
    scale = max((m[i][i] for i in range(p)), default=1.0) or 1.0
    jitter = 0.0
    for _ in range(8):
        a = [[m[i][j] + (jitter if i == j else 0.0) for j in range(p)] for i in range(p)]
        low = [[0.0] * p for _ in range(p)]
        ok = True
        for i in range(p):
            for j in range(i + 1):
                s = a[i][j] - sum(low[i][k] * low[j][k] for k in range(j))
                if i == j:
                    if s <= 0:
                        ok = False
                        break
                    low[i][i] = math.sqrt(s)
                else:
                    low[i][j] = s / low[j][j]
            if not ok:
                break
        if ok:
            return low, jitter
        jitter = scale * (1e-12 if jitter == 0 else jitter / scale * 100)
    raise RiskError("covariance is not positive definite even with jitter")


def quad(w: Sequence[float], m: Matrix) -> float:
    return sum(w[i] * sum(m[i][j] * w[j] for j in range(len(w))) for i in range(len(w)))


def mat_vec(m: Matrix, w: Sequence[float]) -> list[float]:
    return [sum(m[i][j] * w[j] for j in range(len(w))) for i in range(len(m))]
