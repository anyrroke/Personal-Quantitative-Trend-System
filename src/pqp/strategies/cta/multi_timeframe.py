"""3.6 Multi-timeframe trend (`cta-v1`): Daily / 4H / 1H / 30M / 15M.

Each timeframe is scored from its own COMPLETED regular-session bars (no forming bar, no
pre/post-market bar inside the series):
  ema    sign and size of EMA(fast) - EMA(slow) in ATR units, clipped to [-1, 1]
  tsmom  volatility-normalised momentum over `intraday_fast` and `intraday_slow` bars
  chan   position inside the prior `intraday_fast`-bar Donchian channel
score = mean of the available components. Weights (default 35/30/20/10/5) are renormalised over
timeframes that have data; a missing timeframe is reported, never scored as 0.

Long-term view = Daily + 4H; short-term (execution) view = 1H + 30M + 15M.
Extended hours (pre / post market) are scored separately: the move from the last regular close
to the last extended-hours print, in 1H ATR units. When it points against the short-term view
it may damp that view by at most `extended_max_influence`; it never changes the long-term
view or flips any sign (thin pre-market trading cannot overturn the daily trend)."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from pqp.factors.indicators import atr_wilder, ema
from pqp.strategies.cta.breakout import strength
from pqp.strategies.cta.config import CtaConfig
from pqp.strategies.cta.data_adapter import CBar
from pqp.strategies.cta.volatility_target import hist_vol

BARS_PER_YEAR = {"1d": 252, "4h": 504, "1h": 1764, "30m": 3276, "15m": 6552}
LONG_TERM = ("1d", "4h")
SHORT_TERM = ("1h", "30m", "15m")


def _clip(x: float) -> float:
    return max(-1.0, min(1.0, x))


def score_tf(bars: Sequence[CBar], tf: str, cfg: CtaConfig) -> dict[str, Any]:
    fast, slow = cfg.intraday_fast, cfg.intraday_slow
    n = len(bars)
    if n < slow + 2:
        return {
            "timeframe": tf,
            "status": "INSUFFICIENT_BARS",
            "bars": n,
            "score": None,
            "components": {},
        }
    c = [b.close for b in bars]
    h = [b.high for b in bars]
    lw = [b.low for b in bars]
    a = atr_wilder(h, lw, c, 14)[-1]
    ef, es = ema(c, fast)[-1], ema(c, slow)[-1]
    comp: dict[str, float | None] = {}
    comp["ema"] = _clip((ef - es) / a) if ef is not None and es is not None and a else None
    vol = hist_vol(c, min(slow, n - 1), BARS_PER_YEAR[tf])[-1]
    for k in (fast, slow):
        if vol and vol > 0 and c[-1 - k] > 0:
            z = math.log(c[-1] / c[-1 - k]) / (vol * math.sqrt(k / BARS_PER_YEAR[tf]))
            comp[f"tsmom_{k}"] = _clip(z / cfg.momentum_z_scale)
        else:
            comp[f"tsmom_{k}"] = None
    st = strength(c, h, lw, fast)[-1]
    comp["channel"] = None if st is None else _clip(st)
    vals = [v for v in comp.values() if v is not None]
    sc = sum(vals) / len(vals) if vals else None
    return {
        "timeframe": tf,
        "status": "OK" if sc is not None else "INSUFFICIENT_BARS",
        "bars": n,
        "score": sc,
        "components": comp,
        "last_bar": bars[-1].ts.isoformat(),
    }


def _weighted(
    rows: Mapping[str, dict[str, Any]], tfs: Sequence[str], w: Mapping[str, float]
) -> float | None:
    num = den = 0.0
    for tf in tfs:
        r = rows.get(tf)
        if r is not None and r["score"] is not None:
            num += w.get(tf, 0.0) * r["score"]
            den += w.get(tf, 0.0)
    return num / den if den > 0 else None


def extended_view(
    ext: Sequence[CBar], last_regular_close: float | None, h1_atr: float | None
) -> dict[str, Any]:
    if not ext or last_regular_close is None:
        return {"status": "NO_EXTENDED_DATA", "move_atr": None}
    last = ext[-1]
    move = (last.close - last_regular_close) / h1_atr if h1_atr else None
    vols = [b.volume for b in ext if b.volume is not None]
    return {
        "status": "OK",
        "session": last.session,
        "last": last.close,
        "last_ts": last.ts.isoformat(),
        "move_pct": last.close / last_regular_close - 1,
        "move_atr": move,
        "bars": len(ext),
        "volume": sum(vols) if vols else None,
    }


def combine(
    series: Mapping[str, Sequence[CBar]], cfg: CtaConfig, extended_bars: Sequence[CBar] = ()
) -> dict[str, Any]:
    w = cfg.tf_weights()
    rows = {tf: score_tf(series.get(tf, ()), tf, cfg) for tf in w}
    flags = [f"TIMEFRAME_MISSING:{tf}" for tf, r in rows.items() if r["score"] is None]
    long_term = _weighted(rows, LONG_TERM, w)
    short_term = _weighted(rows, SHORT_TERM, w)
    h1 = series.get("1h", ())
    h1_atr = (
        atr_wilder([b.high for b in h1], [b.low for b in h1], [b.close for b in h1], 14)[-1]
        if len(h1) > 15
        else None
    )
    last_reg = h1[-1].close if h1 else None
    ext = [b for b in extended_bars if not h1 or b.ts > h1[-1].ts]
    xv = extended_view(ext, last_reg, h1_atr)
    damp = 0.0
    if (
        short_term is not None
        and xv.get("move_atr") is not None
        and xv["move_atr"] * short_term < 0
    ):
        damp = min(cfg.extended_max_influence, 0.05 * abs(xv["move_atr"]))
        short_term *= 1 - damp
        flags.append("EXTENDED_HOURS_AGAINST_SHORT_TERM")
    xv["damping_applied"] = damp
    total_w = sum(w.get(tf, 0) for tf, r in rows.items() if r["score"] is not None)
    combined = None
    if total_w > 0:
        num = 0.0
        for tf, r in rows.items():
            if r["score"] is None:
                continue
            s = r["score"] * (1 - damp) if tf in SHORT_TERM else r["score"]
            num += w[tf] * s
        combined = num / total_w
    signs = [
        1 if r["score"] > 0 else -1
        for r in rows.values()
        if r["score"] is not None and r["score"] != 0
    ]
    agree = (max(signs.count(1), signs.count(-1)) / len(signs)) if signs else None
    if long_term is not None and short_term is not None and long_term * short_term < 0:
        flags.append("SHORT_TERM_AGAINST_LONG_TERM")
    return {
        "score": combined,
        "long_term": long_term,
        "short_term": short_term,
        "agreement": agree,
        "timeframes": list(rows.values()),
        "extended_hours": xv,
        "weights": w,
        "flags": flags,
        "note": "regular-session bars only; extended hours shown separately and can only "
        "damp the short-term view",
    }
