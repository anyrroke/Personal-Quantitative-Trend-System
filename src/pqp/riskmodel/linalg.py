"""Small dense linear algebra for the factor models (lists of floats; n <= a few hundred)."""

from __future__ import annotations

from collections.abc import Sequence

Matrix = list[list[float]]
PIVOT_EPS = 1e-14


class SingularMatrixError(ValueError):
    pass


def solve(a: Sequence[Sequence[float]], b: Sequence[float]) -> list[float]:
    """Solve a x = b by Gaussian elimination with partial pivoting."""
    n = len(a)
    if n == 0 or any(len(row) != n for row in a) or len(b) != n:
        raise ValueError("solve: square system of matching size required")
    m = [[float(v) for v in row] + [float(b[i])] for i, row in enumerate(a)]
    scale = max((abs(v) for row in m for v in row[:n]), default=0.0) or 1.0
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[piv][col]) <= PIVOT_EPS * scale:
            raise SingularMatrixError(f"singular system at column {col}")
        m[col], m[piv] = m[piv], m[col]
        p = m[col][col]
        for r in range(col + 1, n):
            f = m[r][col] / p
            if f:
                row_r, row_c = m[r], m[col]
                for c in range(col, n + 1):
                    row_r[c] -= f * row_c[c]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        s = m[r][n] - sum(m[r][c] * x[c] for c in range(r + 1, n))
        x[r] = s / m[r][r]
    return x


def mean(xs: Sequence[float]) -> float:
    return sum(xs) / len(xs)


def covariance(cols: Sequence[Sequence[float]]) -> Matrix:
    """Sample covariance (n - 1) of equally long columns."""
    k = len(cols)
    n = len(cols[0]) if k else 0
    if n < 2:
        raise ValueError("covariance needs at least 2 observations")
    means = [mean(c) for c in cols]
    dev = [[v - mu for v in c] for c, mu in zip(cols, means, strict=True)]
    out = [[0.0] * k for _ in range(k)]
    for i in range(k):
        for j in range(i, k):
            v = sum(a * b for a, b in zip(dev[i], dev[j], strict=True)) / (n - 1)
            out[i][j] = out[j][i] = v
    return out


def mat_vec(m: Sequence[Sequence[float]], v: Sequence[float]) -> list[float]:
    return [sum(a * b for a, b in zip(row, v, strict=True)) for row in m]


def dot(a: Sequence[float], b: Sequence[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


def eigh(a: Sequence[Sequence[float]], tol: float = 1e-12,
         max_sweeps: int = 100) -> tuple[list[float], Matrix]:  # fmt: skip
    """Eigenvalues (descending) and eigenvectors (columns, unit length) of a symmetric matrix by
    the cyclic Jacobi method. Returns (values, vectors) with vectors[i][k] = component i of the
    k-th eigenvector."""
    n = len(a)
    if any(len(row) != n for row in a):
        raise ValueError("eigh: square matrix required")
    m = [[float(v) for v in row] for row in a]
    for i in range(n):
        for j in range(i + 1, n):
            if abs(m[i][j] - m[j][i]) > 1e-9 * (abs(m[i][j]) + abs(m[j][i]) + 1.0):
                raise ValueError("eigh: matrix is not symmetric")
    v = [[1.0 if i == j else 0.0 for j in range(n)] for i in range(n)]
    scale = sum(m[i][j] ** 2 for i in range(n) for j in range(n)) or 1.0
    for _ in range(max_sweeps):
        off = sum(m[i][j] ** 2 for i in range(n) for j in range(n) if i != j)
        if off <= tol * tol * scale:
            break
        for p in range(n - 1):
            for q in range(p + 1, n):
                apq = m[p][q]
                if abs(apq) < 1e-300:
                    continue
                theta = (m[q][q] - m[p][p]) / (2.0 * apq)
                t = (1.0 if theta >= 0 else -1.0) / (abs(theta) + (theta * theta + 1.0) ** 0.5)
                c = 1.0 / (t * t + 1.0) ** 0.5
                s = t * c
                for k in range(n):
                    mkp, mkq = m[k][p], m[k][q]
                    m[k][p] = c * mkp - s * mkq
                    m[k][q] = s * mkp + c * mkq
                for k in range(n):
                    mpk, mqk = m[p][k], m[q][k]
                    m[p][k] = c * mpk - s * mqk
                    m[q][k] = s * mpk + c * mqk
                for k in range(n):
                    vkp, vkq = v[k][p], v[k][q]
                    v[k][p] = c * vkp - s * vkq
                    v[k][q] = s * vkp + c * vkq
    else:
        raise ValueError("eigh: Jacobi did not converge")
    order = sorted(range(n), key=lambda k: -m[k][k])
    values = [m[k][k] for k in order]
    vectors = [[v[i][k] for k in order] for i in range(n)]
    return values, vectors
