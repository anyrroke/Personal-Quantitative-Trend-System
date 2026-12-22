"""Black-Scholes-Merton (European, continuous dividend yield q) prices, Greeks and implied
volatility. Units: S, K in currency; T in years (ACT/365); r, q, sigma as decimals per year.
Theta per calendar DAY, vega and rho per 1 vol / rate POINT (0.01) - the convention most
vendors use. American early exercise is ignored (stated as an assumption wherever used)."""

from __future__ import annotations

import math
from dataclasses import dataclass

SQRT2 = math.sqrt(2.0)


def _ncdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / SQRT2))


def _npdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


@dataclass(frozen=True)
class Greeks:
    price: float
    delta: float
    gamma: float
    theta: float  # per calendar day
    vega: float  # per 1 vol point
    rho: float  # per 1 rate point


def _d1d2(s: float, k: float, t: float, r: float, q: float, sigma: float) -> tuple[float, float]:
    vt = sigma * math.sqrt(t)
    d1 = (math.log(s / k) + (r - q + 0.5 * sigma * sigma) * t) / vt
    return d1, d1 - vt


def _valid(s: float, k: float, t: float, sigma: float) -> bool:
    return (
        all(math.isfinite(x) for x in (s, k, t, sigma)) and s > 0 and k > 0 and t > 0 and sigma > 0
    )


def price(call: bool, s: float, k: float, t: float, r: float, q: float, sigma: float) -> float:
    if not _valid(s, k, t, sigma):
        raise ValueError("S, K, T and sigma must be finite and positive")
    d1, d2 = _d1d2(s, k, t, r, q, sigma)
    df_r, df_q = math.exp(-r * t), math.exp(-q * t)
    if call:
        return s * df_q * _ncdf(d1) - k * df_r * _ncdf(d2)
    return k * df_r * _ncdf(-d2) - s * df_q * _ncdf(-d1)


def greeks(call: bool, s: float, k: float, t: float, r: float, q: float, sigma: float) -> Greeks:
    if not _valid(s, k, t, sigma):
        raise ValueError("S, K, T and sigma must be finite and positive")
    d1, d2 = _d1d2(s, k, t, r, q, sigma)
    df_r, df_q, sq = math.exp(-r * t), math.exp(-q * t), math.sqrt(t)
    pdf = _npdf(d1)
    gamma = df_q * pdf / (s * sigma * sq)
    vega = s * df_q * pdf * sq / 100.0
    common = -s * df_q * pdf * sigma / (2.0 * sq)
    if call:
        delta = df_q * _ncdf(d1)
        theta = (common - r * k * df_r * _ncdf(d2) + q * s * df_q * _ncdf(d1)) / 365.0
        rho = k * t * df_r * _ncdf(d2) / 100.0
    else:
        delta = -df_q * _ncdf(-d1)
        theta = (common + r * k * df_r * _ncdf(-d2) - q * s * df_q * _ncdf(-d1)) / 365.0
        rho = -k * t * df_r * _ncdf(-d2) / 100.0
    return Greeks(price(call, s, k, t, r, q, sigma), delta, gamma, theta, vega, rho)


def implied_vol(call: bool, target: float, s: float, k: float, t: float, r: float, q: float,
                lo: float = 1e-4, hi: float = 5.0, tol: float = 1e-8,
                max_iter: int = 200) -> float | None:  # fmt: skip
    """Bisection (monotone in sigma, always converges). None when the price is outside the
    no-arbitrage bounds or inputs are invalid - never a made-up volatility."""
    if not (math.isfinite(target) and target > 0 and s > 0 and k > 0 and t > 0):
        return None
    df_r, df_q = math.exp(-r * t), math.exp(-q * t)
    intrinsic = max(0.0, s * df_q - k * df_r) if call else max(0.0, k * df_r - s * df_q)
    upper = s * df_q if call else k * df_r
    if not (intrinsic - 1e-12 <= target < upper):
        return None
    f_lo, f_hi = price(call, s, k, t, r, q, lo) - target, price(call, s, k, t, r, q, hi) - target
    if f_lo > 0 or f_hi < 0:
        return None
    for _ in range(max_iter):
        mid = 0.5 * (lo + hi)
        f = price(call, s, k, t, r, q, mid) - target
        if abs(f) < tol or hi - lo < tol:
            return mid
        if f > 0:
            hi = mid
        else:
            lo = mid
    return 0.5 * (lo + hi)
