"""3.2 Moving-average trend (`cta-v1`). Three components, each in [-1, 1], averaged:

- alignment: EMA20 > EMA50 > EMA100 > EMA200 (+1 per correctly ordered adjacent pair, -1 per
  inverted pair, averaged over the 3 pairs);
- slope: EMA50 change over `ma_slope_window` bars in ATR units, clipped (x / 2 ATR);
- position: share of the six averages (EMA20/50/100/200, SMA50/200) below the close, mapped
  to 2 x share - 1 (multi-horizon consistency).

Crossovers (SMA50 vs SMA200 golden / death cross, EMA20 vs EMA50) within the last
`cross_recent_days` are reported as trend-reversal evidence; they are not added again to the
score (the alignment component already contains them)."""

from __future__ import annotations

from collections.abc import Sequence
from itertools import pairwise
from typing import Any

from pqp.factors.indicators import ema, sma
from pqp.strategies.cta.config import CtaConfig


def averages(closes: Sequence[float], cfg: CtaConfig) -> dict[str, list[float | None]]:
    out = {f"EMA{n}": ema(closes, n) for n in cfg.ema_windows}
    out.update({f"SMA{n}": sma(closes, n) for n in cfg.sma_windows})
    return out


def components(
    closes: Sequence[float],
    avgs: dict[str, list[float | None]],
    atrs: Sequence[float | None],
    cfg: CtaConfig,
    t: int,
) -> dict[str, float | None]:
    raw = [avgs[f"EMA{n}"][t] for n in cfg.ema_windows]
    emas = [e for e in raw if e is not None]
    align = None
    if len(emas) == len(raw) and len(emas) > 1:
        pairs = list(pairwise(emas))
        align = sum((1.0 if a > b else -1.0 if a < b else 0.0) for a, b in pairs) / len(pairs)
    slope = None
    mid = avgs[f"EMA{cfg.ema_windows[1]}"]
    k = cfg.ma_slope_window
    a = atrs[t]
    m1, m0 = mid[t], (mid[t - k] if t >= k else None)
    if m1 is not None and m0 is not None and a is not None and a > 0:
        slope = max(-1.0, min(1.0, (m1 - m0) / a / 2.0))
    raw_vals = [v[t] for v in avgs.values()]
    vals = [v for v in raw_vals if v is not None]
    pos = None
    if vals and len(vals) == len(raw_vals):
        share = sum(1 for v in vals if closes[t] > v) / len(vals)
        pos = 2 * share - 1
    return {"alignment": align, "slope": slope, "position": pos}


def series(
    closes: Sequence[float], atrs: Sequence[float | None], cfg: CtaConfig
) -> tuple[list[float | None], dict[str, list[float | None]]]:
    avgs = averages(closes, cfg)
    out: list[float | None] = [None] * len(closes)
    for t in range(len(closes)):
        c = components(closes, avgs, atrs, cfg, t)
        if any(v is None for v in c.values()):
            continue
        out[t] = sum(v for v in c.values() if v is not None) / 3
    return out, avgs


def _cross(
    fast: Sequence[float | None], slow: Sequence[float | None], t: int, days: int
) -> dict[str, Any] | None:
    for i in range(t, max(t - days, 0), -1):
        a0, b0, a1, b1 = fast[i - 1], slow[i - 1], fast[i], slow[i]
        if None in (a0, b0, a1, b1):
            return None
        if a0 <= b0 and a1 > b1:  # type: ignore[operator]
            return {"type": "GOLDEN", "bars_ago": t - i}
        if a0 >= b0 and a1 < b1:  # type: ignore[operator]
            return {"type": "DEATH", "bars_ago": t - i}
    return None


def explain(
    closes: Sequence[float],
    avgs: dict[str, list[float | None]],
    atrs: Sequence[float | None],
    score: float | None,
    cfg: CtaConfig,
    t: int,
) -> dict[str, Any]:
    a = atrs[t]
    now = {k: v[t] for k, v in avgs.items()}
    dist = {k: ((closes[t] - v) / v if v else None) for k, v in now.items()}
    dist_atr = {k: ((closes[t] - v) / a if v is not None and a else None) for k, v in now.items()}
    s = cfg.sma_windows
    e = cfg.ema_windows
    return {
        "family": "moving_average",
        "score": score,
        "components": components(closes, avgs, atrs, cfg, t),
        "values": {k: v[t] for k, v in avgs.items()},
        "distance_pct": dist,
        "distance_atr": dist_atr,
        "crosses": {
            f"SMA{s[0]}/SMA{s[1]}": _cross(
                avgs[f"SMA{s[0]}"], avgs[f"SMA{s[1]}"], t, cfg.cross_recent_days
            ),
            f"EMA{e[0]}/EMA{e[1]}": _cross(
                avgs[f"EMA{e[0]}"], avgs[f"EMA{e[1]}"], t, cfg.cross_recent_days
            ),
        },
        "method": "mean of alignment, EMA50 slope (ATR units) and multi-average position",
    }
