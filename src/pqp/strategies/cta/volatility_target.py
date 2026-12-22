"""3.4 Volatility (`cta-v1`): ATR, historical, EWMA and annualised volatility, plus the
conservative sizing volatility. Sizing never uses a volatility below `vol_floor` and takes the
LARGER of the EWMA and the 60-day estimate, so a quiet spell cannot inflate a position."""

from __future__ import annotations

import math
from collections.abc import Sequence

from pqp.factors.indicators import atr_wilder, ema
from pqp.strategies.cta.config import CtaConfig

ANNUAL = 252


def log_returns(closes: Sequence[float]) -> list[float | None]:
    out: list[float | None] = [None]
    for i in range(1, len(closes)):
        a, b = closes[i - 1], closes[i]
        out.append(math.log(b / a) if a > 0 and b > 0 else None)
    return out


def hist_vol(closes: Sequence[float], n: int, periods: int = ANNUAL) -> list[float | None]:
    """Annualised sample standard deviation of the last n log returns (needs n returns)."""
    r = log_returns(closes)
    out: list[float | None] = [None] * len(closes)
    for i in range(n, len(closes)):
        w = r[i - n + 1 : i + 1]
        if any(x is None for x in w):
            continue
        xs = [x for x in w if x is not None]
        m = sum(xs) / n
        var = sum((x - m) ** 2 for x in xs) / (n - 1)
        out[i] = math.sqrt(var * periods)
    return out


def ewma_vol(
    closes: Sequence[float], lam: float, seed: int = 20, periods: int = ANNUAL
) -> list[float | None]:
    """RiskMetrics EWMA: var_t = lam var_{t-1} + (1 - lam) r_t^2, seeded with the mean square of
    the first `seed` returns; annualised."""
    r = log_returns(closes)
    out: list[float | None] = [None] * len(closes)
    if len(closes) <= seed:
        return out
    first = [x for x in r[1 : seed + 1] if x is not None]
    if len(first) < seed:
        return out
    var = sum(x * x for x in first) / seed
    out[seed] = math.sqrt(var * periods)
    for i in range(seed + 1, len(closes)):
        x = r[i]
        if x is None:
            out[i] = out[i - 1]
            continue
        var = lam * var + (1 - lam) * x * x
        out[i] = math.sqrt(var * periods)
    return out


def atr(
    highs: Sequence[float], lows: Sequence[float], closes: Sequence[float], n: int
) -> list[float | None]:
    return atr_wilder(highs, lows, closes, n)


def sizing_vol(ewma: float | None, hv60: float | None, floor: float) -> float | None:
    """max(EWMA, HV60, floor); None when neither estimate exists."""
    vals = [v for v in (ewma, hv60) if v is not None]
    return max(*vals, floor) if vals else None


def vol_trend(
    closes: Sequence[float], atrs: Sequence[float | None], cfg: CtaConfig
) -> list[float | None]:
    """Volatility-adjusted trend: distance from EMA(vol_trend_ema) in ATR units, scaled to
    [-1, 1] by `vol_trend_atr_scale` ATRs."""
    e = ema(closes, cfg.vol_trend_ema)
    out: list[float | None] = [None] * len(closes)
    for i, (c, m, a) in enumerate(zip(closes, e, atrs, strict=True)):
        if m is None or a is None or a <= 0:
            continue
        out[i] = max(-1.0, min(1.0, (c - m) / a / cfg.vol_trend_atr_scale))
    return out


def volatility_block(
    highs: Sequence[float], lows: Sequence[float], closes: Sequence[float], cfg: CtaConfig
) -> dict[str, list[float | None]]:
    a = atr(highs, lows, closes, cfg.atr_window)
    blk: dict[str, list[float | None]] = {"atr": a, "ewma": ewma_vol(closes, cfg.ewma_lambda)}
    for n in cfg.hv_windows:
        blk[f"hv{n}"] = hist_vol(closes, n)
    hv60 = blk.get("hv60", [None] * len(closes))
    blk["sizing_vol"] = [
        sizing_vol(e, h, cfg.vol_floor) for e, h in zip(blk["ewma"], hv60, strict=True)
    ]
    blk["atr_pct"] = [
        (x / c) if x is not None and c > 0 else None for x, c in zip(a, closes, strict=True)
    ]
    return blk
