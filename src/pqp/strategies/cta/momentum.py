"""3.1 Time-series momentum (`cta-v1`; Moskowitz-Ooi-Pedersen style). For each lookback L the
signal at bar t uses ONLY closes t-L..t:

    ret_L    = close_t / close_{t-L} - 1
    sigma    = annualised stdev of the last `momentum_vol_window` daily log returns
    z_L      = ln(close_t / close_{t-L}) / (sigma * sqrt(L / 252))   (volatility-normalised)
    signal_L = clip(z_L / momentum_z_scale, -1, 1)

Family score = weighted mean of the available lookbacks (weights renormalised; a lookback
without enough history is reported as NOT_AVAILABLE, never as 0)."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

from pqp.strategies.cta.config import CtaConfig
from pqp.strategies.cta.volatility_target import ANNUAL, hist_vol


def _clip(x: float) -> float:
    return max(-1.0, min(1.0, x))


def tsmom(
    closes: Sequence[float], cfg: CtaConfig, periods: int = ANNUAL
) -> dict[int, list[float | None]]:
    sig = hist_vol(closes, cfg.momentum_vol_window, periods)
    out: dict[int, list[float | None]] = {}
    for lb in cfg.momentum_lookbacks:
        col: list[float | None] = [None] * len(closes)
        for t in range(lb, len(closes)):
            s, a, b = sig[t], closes[t - lb], closes[t]
            if s is None or s <= 0 or a <= 0 or b <= 0:
                continue
            z = math.log(b / a) / (s * math.sqrt(lb / periods))
            col[t] = _clip(z / cfg.momentum_z_scale)
        out[lb] = col
    return out


def family(cols: dict[int, list[float | None]], cfg: CtaConfig, n: int) -> list[float | None]:
    w = dict(zip(cfg.momentum_lookbacks, cfg.momentum_weights, strict=True))
    out: list[float | None] = [None] * n
    for t in range(n):
        num = den = 0.0
        for lb, col in cols.items():
            v = col[t]
            if v is not None:
                num += w[lb] * v
                den += w[lb]
        if den > 0:
            out[t] = num / den
    return out


def explain(
    closes: Sequence[float], cols: dict[int, list[float | None]], score: float | None, t: int
) -> dict[str, Any]:
    rows = []
    for lb, col in cols.items():
        ret = closes[t] / closes[t - lb] - 1 if t >= lb and closes[t - lb] > 0 else None
        v = col[t]
        rows.append(
            {
                "lookback": lb,
                "return": ret,
                "signal": v,
                "direction": None
                if v is None
                else ("UP" if v > 0 else "DOWN" if v < 0 else "FLAT"),
                "status": "OK" if v is not None else "NOT_AVAILABLE",
            }
        )
    return {
        "family": "momentum",
        "score": score,
        "lookbacks": rows,
        "method": "vol-normalised log return over each lookback, clipped to [-1, 1]",
    }
