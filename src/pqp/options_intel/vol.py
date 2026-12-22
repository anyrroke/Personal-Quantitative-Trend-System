"""Volatility metrics: ATM IV, constant-maturity IV, term structure, 25-delta risk reversal and
skews, historical / realized volatility, IV / RV, IV rank and percentile.

Each function returns a `Metric` that carries its formula, the data it used, assumptions,
a confidence in [0, 1] and flags; missing inputs give value None with a reason, never a
substitute number."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from itertools import pairwise

from pqp.options_intel.contracts import ChainSnapshot, OptionContract, year_fraction


@dataclass(frozen=True)
class Metric:
    name: str
    value: float | None
    formula: str
    unit: str
    confidence: float = 0.0  # 0..1, from data completeness / quality
    inputs: dict[str, object] = field(default_factory=dict)
    assumptions: tuple[str, ...] = ()
    flags: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "value": self.value,
            "formula": self.formula,
            "unit": self.unit,
            "confidence": round(self.confidence, 3),
            "inputs": self.inputs,
            "assumptions": list(self.assumptions),
            "flags": list(self.flags),
        }


def missing(name: str, formula: str, unit: str, why: str) -> Metric:
    return Metric(name, None, formula, unit, 0.0, flags=(why,))


def _iv(c: OptionContract) -> float | None:
    v = c.implied_volatility
    return v if v is not None and math.isfinite(v) and v > 0 else None


def expiries(snap: ChainSnapshot, now: datetime, min_days: float = 1.0) -> list[date]:
    return sorted(
        {
            c.expiration_date
            for c in snap.usable
            if year_fraction(c.expiration_date, now) * 365 >= min_days
        }
    )


def atm_iv(snap: ChainSnapshot, expiry: date) -> float | None:
    """IV at the money for one expiry: per side, linear interpolation of IV in strike at the
    spot; the mean of the call and put values (one side when the other is missing)."""
    s = snap.underlying_price
    if s is None:
        return None
    out = []
    for call in (True, False):
        pts = sorted(
            (c.strike, iv)
            for c in snap.usable
            if c.expiration_date == expiry and c.is_call == call and (iv := _iv(c)) is not None
        )
        below = [p for p in pts if p[0] <= s]
        above = [p for p in pts if p[0] >= s]
        if below and above:
            (k0, v0), (k1, v1) = below[-1], above[0]
            out.append(v0 if k1 == k0 else v0 + (v1 - v0) * (s - k0) / (k1 - k0))
    return sum(out) / len(out) if out else None


def term_structure(snap: ChainSnapshot, now: datetime) -> list[tuple[date, float, float]]:
    """(expiry, years, ATM IV) for every expiry with an ATM IV."""
    rows = []
    for e in expiries(snap, now):
        iv = atm_iv(snap, e)
        if iv is not None:
            rows.append((e, year_fraction(e, now), iv))
    return rows


def constant_maturity_iv(ts: Sequence[tuple[date, float, float]], days: int) -> float | None:
    """Linear interpolation of total variance sigma^2 * T between the bracketing expiries; no
    extrapolation beyond the listed range."""
    t = days / 365.0
    for (_, t0, v0), (_, t1, v1) in pairwise(ts):
        if t0 <= t <= t1 and t1 > t0:
            w0, w1 = v0 * v0 * t0, v1 * v1 * t1
            return math.sqrt((w0 + (w1 - w0) * (t - t0) / (t1 - t0)) / t)
    for _, t0, v0 in ts:
        if abs(t0 - t) < 1e-9:
            return v0
    return None


def term_slope(snap: ChainSnapshot, now: datetime) -> Metric:
    ts = term_structure(snap, now)
    a, b = constant_maturity_iv(ts, 30), constant_maturity_iv(ts, 90)
    f = "IV90 - IV30 (constant maturity, total-variance interpolation); < 0 = inverted"
    if a is None or b is None:
        return missing("term_structure_slope", f, "vol points", "TERM_STRUCTURE_INCOMPLETE")
    return Metric(
        "term_structure_slope",
        b - a,
        f,
        "decimal",
        min(1.0, len(ts) / 6),
        {"iv30": a, "iv90": b, "expiries": len(ts)},
    )


def delta_iv(snap: ChainSnapshot, expiry: date, target: float, call: bool) -> float | None:
    """IV at |delta| = target for one side, linear interpolation in delta (Greeks must be set:
    vendor or MODEL_COMPUTED)."""
    pts = sorted(
        (abs(c.delta), iv)
        for c in snap.usable
        if c.expiration_date == expiry
        and c.is_call == call
        and c.delta is not None
        and (iv := _iv(c)) is not None
    )
    for (d0, v0), (d1, v1) in pairwise(pts):
        if d0 <= target <= d1 and d1 > d0:
            return v0 + (v1 - v0) * (target - d0) / (d1 - d0)
    return None


def nearest_expiry(snap: ChainSnapshot, now: datetime, days: int) -> date | None:
    es = expiries(snap, now, min_days=7)
    return min(es, key=lambda e: abs(year_fraction(e, now) * 365 - days)) if es else None


def skews(snap: ChainSnapshot, now: datetime, days: int = 30) -> dict[str, Metric]:
    e = nearest_expiry(snap, now, days)
    f_rr = "IV(25-delta call) - IV(25-delta put), expiry nearest to 30 days"
    if e is None:
        return {
            n: missing(n, f_rr, "decimal", "NO_EXPIRY_7D_PLUS")
            for n in ("risk_reversal_25d", "put_skew_25d", "call_skew_25d")
        }
    c25, p25, atm = (delta_iv(snap, e, 0.25, True), delta_iv(snap, e, 0.25, False), atm_iv(snap, e))
    basis = {c.greeks_basis.value for c in snap.usable if c.expiration_date == e}
    inputs: dict[str, object] = {"expiry": e.isoformat(), "greeks_basis": sorted(basis)}
    assume = ("Greeks from the provider or Black-Scholes on the provider IV (basis listed)",)

    def mk(name: str, v: float | None, f: str) -> Metric:
        if v is None:
            return missing(name, f, "decimal", "DELTA_STRIKES_MISSING")
        return Metric(name, v, f, "decimal", 0.8, inputs, assume)

    return {
        "risk_reversal_25d": mk(
            "risk_reversal_25d", None if c25 is None or p25 is None else c25 - p25, f_rr
        ),
        "put_skew_25d": mk(
            "put_skew_25d",
            None if p25 is None or atm is None else p25 - atm,
            "IV(25-delta put) - ATM IV",
        ),
        "call_skew_25d": mk(
            "call_skew_25d",
            None if c25 is None or atm is None else c25 - atm,
            "IV(25-delta call) - ATM IV",
        ),
    }


def realized_vol(closes: Sequence[float], window: int) -> float | None:
    """Close-to-close log-return standard deviation (sample, n-1) * sqrt(252) over the last
    `window` returns; None with fewer than `window` + 1 prices."""
    px = [c for c in closes if c is not None and c > 0]
    if len(px) < window + 1:
        return None
    rets = [math.log(b / a) for a, b in zip(px[-window - 1 : -1], px[-window:], strict=True)]
    m = sum(rets) / len(rets)
    var = sum((r - m) ** 2 for r in rets) / (len(rets) - 1)
    return math.sqrt(var * 252.0)


def iv_rv(iv30: float | None, closes: Sequence[float]) -> Metric:
    rv = realized_vol(closes, 20)
    f = "IV30 / RV20 (RV20 = close-to-close, 20 trading days, annualised x sqrt(252))"
    if iv30 is None or rv is None or rv <= 0:
        return missing("iv_rv_ratio", f, "ratio", "IV30_OR_RV20_MISSING")
    return Metric(
        "iv_rv_ratio",
        iv30 / rv,
        f,
        "ratio",
        0.8,
        {"iv30": iv30, "rv20": rv},
        ("RV uses the provider's daily closes (stated in the result)",),
    )


def iv_rank_percentile(
    current: float | None, history: Sequence[float], min_obs: int = 60
) -> tuple[Metric, Metric]:
    """Rank = (IV - min) / (max - min) over the history; percentile = share of history days
    with IV below the current value. History must be point-in-time (values known then)."""
    fr = "(IV - min(IV_hist)) / (max(IV_hist) - min(IV_hist))"
    fp = "share of history observations below the current IV"
    h = [v for v in history if v is not None and math.isfinite(v)]
    if current is None or len(h) < min_obs:
        why = "INSUFFICIENT_IV_HISTORY" if current is not None else "NO_CURRENT_IV"
        return (missing("iv_rank", fr, "0..1", why), missing("iv_percentile", fp, "0..1", why))
    lo, hi = min(h), max(h)
    conf = min(1.0, len(h) / 252)
    rank = (current - lo) / (hi - lo) if hi > lo else 0.5
    pct = sum(v < current for v in h) / len(h)
    inputs: dict[str, object] = {"observations": len(h)}
    return (
        Metric("iv_rank", rank, fr, "0..1", conf, inputs),
        Metric("iv_percentile", pct, fp, "0..1", conf, inputs),
    )
