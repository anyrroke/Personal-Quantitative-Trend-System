"""3.5 Market regime (`cta-v1`): TRENDING / RANGING / HIGH_VOLATILITY / TRANSITION.

Evidence at bar t (all from bars <= t):
- ADX(14) (Wilder), realised volatility HV20 vs its own trailing `regime_lookback` history
  (percentile and ratio to the median), EMA50 slope, momentum agreement, breakout strength,
  trend persistence = share of the last 20 closes on the same side of EMA50 as today.

Rules (first match wins):
  HIGH_VOLATILITY  HV20 percentile >= 0.9 AND HV20 >= 1.5 x its median
  TRENDING         ADX >= 25 AND persistence >= 0.7
  RANGING          ADX < 20 AND (persistence < 0.7 OR |breakout strength| < 0.5)
  TRANSITION       otherwise
Confidence = share of the evidence items that support the chosen regime."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from pqp.factors.indicators import ema
from pqp.strategies.cta.config import CtaConfig

REGIMES = ("TRENDING", "RANGING", "HIGH_VOLATILITY", "TRANSITION")


def adx(
    highs: Sequence[float], lows: Sequence[float], closes: Sequence[float], n: int
) -> list[float | None]:
    """Wilder ADX; first value at index 2n - 1."""
    m = len(closes)
    out: list[float | None] = [None] * m
    if m < 2 * n:
        return out
    pdm, ndm, tr = [0.0], [0.0], [highs[0] - lows[0]]
    for i in range(1, m):
        up, dn = highs[i] - highs[i - 1], lows[i - 1] - lows[i]
        pdm.append(up if up > dn and up > 0 else 0.0)
        ndm.append(dn if dn > up and dn > 0 else 0.0)
        pc = closes[i - 1]
        tr.append(max(highs[i] - lows[i], abs(highs[i] - pc), abs(lows[i] - pc)))
    sp, sn, st = sum(pdm[1 : n + 1]), sum(ndm[1 : n + 1]), sum(tr[1 : n + 1])
    dx: list[float] = []

    def _dx() -> float:
        if st <= 0:
            return 0.0
        p, q = 100 * sp / st, 100 * sn / st
        return 0.0 if p + q == 0 else 100 * abs(p - q) / (p + q)

    dx.append(_dx())
    val: float | None = None
    for i in range(n + 1, m):
        sp += pdm[i] - sp / n
        sn += ndm[i] - sn / n
        st += tr[i] - st / n
        dx.append(_dx())
        if len(dx) == n:
            val = sum(dx) / n
            out[i] = val
        elif len(dx) > n and val is not None:
            val = (val * (n - 1) + dx[-1]) / n
            out[i] = val
    return out


def persistence(closes: Sequence[float], mid: Sequence[float | None], n: int) -> list[float | None]:
    side = [
        None if m is None else (1 if c > m else -1 if c < m else 0)
        for c, m in zip(closes, mid, strict=True)
    ]
    out: list[float | None] = [None] * len(closes)
    for t in range(n - 1, len(closes)):
        w = side[t - n + 1 : t + 1]
        if any(x is None for x in w) or side[t] in (None, 0):
            continue
        out[t] = sum(1 for x in w if x == side[t]) / n
    return out


def _pct_rank(
    values: Sequence[float | None], t: int, lookback: int
) -> tuple[float | None, float | None]:
    """(percentile of values[t] in the trailing window incl. t, median of the window)."""
    w = [v for v in values[max(0, t - lookback + 1) : t + 1] if v is not None]
    x = values[t]
    if x is None or len(w) < lookback // 2:
        return None, None
    s = sorted(w)
    med = s[len(s) // 2] if len(s) % 2 else (s[len(s) // 2 - 1] + s[len(s) // 2]) / 2
    return sum(1 for v in w if v <= x) / len(w), med


def classify(
    ev: dict[str, float | None], cfg: CtaConfig
) -> tuple[str, float, list[dict[str, Any]]]:
    a, p, pct, ratio = ev["adx"], ev["persistence"], ev["vol_percentile"], ev["vol_ratio"]
    bs, mom, slope = ev["breakout_strength"], ev["momentum"], ev["slope"]
    items: list[dict[str, Any]] = []

    def item(name: str, value: float | None, test: str, ok: bool | None) -> None:
        items.append({"name": name, "value": value, "test": test, "supports": ok})

    hv = (
        pct is not None
        and ratio is not None
        and pct >= cfg.high_vol_percentile
        and ratio >= cfg.high_vol_ratio
    )
    trending = (
        a is not None and p is not None and a >= cfg.adx_trending and p >= cfg.persistence_trending
    )
    ranging = (
        a is not None
        and a < cfg.adx_ranging
        and ((p is not None and p < cfg.persistence_trending) or (bs is not None and abs(bs) < 0.5))
    )
    regime = (
        "HIGH_VOLATILITY"
        if hv
        else "TRENDING"
        if trending
        else "RANGING"
        if ranging
        else "TRANSITION"
    )
    want_trend = regime in ("TRENDING",)
    item(
        "adx",
        a,
        f">= {cfg.adx_trending} trending, < {cfg.adx_ranging} ranging",
        None
        if a is None
        else (
            a >= cfg.adx_trending
            if want_trend
            else a < cfg.adx_ranging
            if regime == "RANGING"
            else cfg.adx_ranging <= a < cfg.adx_trending
            if regime == "TRANSITION"
            else None
        ),
    )
    item(
        "persistence",
        p,
        f">= {cfg.persistence_trending}",
        None
        if p is None
        else (
            p >= cfg.persistence_trending
            if want_trend
            else p < cfg.persistence_trending
            if regime == "RANGING"
            else None
        ),
    )
    item(
        "vol_percentile",
        pct,
        f">= {cfg.high_vol_percentile} high volatility",
        None if pct is None else (pct >= cfg.high_vol_percentile) == (regime == "HIGH_VOLATILITY"),
    )
    item(
        "vol_ratio_to_median",
        ratio,
        f">= {cfg.high_vol_ratio} high volatility",
        None if ratio is None else (ratio >= cfg.high_vol_ratio) == (regime == "HIGH_VOLATILITY"),
    )
    agree = mom is not None and slope is not None and mom * slope > 0
    item(
        "momentum_and_slope_agree",
        None if mom is None else mom,
        "same sign as EMA50 slope",
        None
        if mom is None or slope is None
        else (agree if want_trend else (not agree) if regime == "RANGING" else None),
    )
    item(
        "breakout_strength",
        bs,
        "|x| >= 1 outside the 55-day channel",
        None
        if bs is None
        else ((abs(bs) >= 1) if want_trend else (abs(bs) < 0.5) if regime == "RANGING" else None),
    )
    judged = [i for i in items if i["supports"] is not None]
    conf = sum(1 for i in judged if i["supports"]) / len(judged) if judged else 0.0
    return regime, round(conf, 4), items


def series(
    closes: Sequence[float],
    highs: Sequence[float],
    lows: Sequence[float],
    hv20: Sequence[float | None],
    mom: Sequence[float | None],
    slope: Sequence[float | None],
    bstrength: Sequence[float | None],
    cfg: CtaConfig,
) -> dict[str, Any]:
    ax = adx(highs, lows, closes, cfg.adx_window)
    pers = persistence(closes, ema(closes, cfg.ema_windows[1]), cfg.persistence_window)
    regimes: list[str | None] = [None] * len(closes)
    conf: list[float | None] = [None] * len(closes)
    evidence: list[dict[str, float | None] | None] = [None] * len(closes)
    for t in range(len(closes)):
        pct, med = _pct_rank(hv20, t, cfg.regime_lookback)
        v = hv20[t]
        ev = {
            "adx": ax[t],
            "persistence": pers[t],
            "vol_percentile": pct,
            "vol_ratio": (v / med) if v is not None and med else None,
            "breakout_strength": bstrength[t],
            "momentum": mom[t],
            "slope": slope[t],
        }
        if ax[t] is None or pers[t] is None:
            continue
        regimes[t], conf[t], _ = classify(ev, cfg)
        evidence[t] = ev
    return {
        "regime": regimes,
        "confidence": conf,
        "evidence": evidence,
        "adx": ax,
        "persistence": pers,
    }


def explain(blk: dict[str, Any], cfg: CtaConfig, t: int) -> dict[str, Any]:
    ev = blk["evidence"][t]
    if ev is None:
        return {
            "regime": None,
            "confidence": None,
            "evidence": [],
            "status": "NOT_AVAILABLE: needs about 30 bars for ADX / persistence",
        }
    regime, conf, items = classify(ev, cfg)
    return {
        "regime": regime,
        "confidence": conf,
        "evidence": items,
        "rules": "HIGH_VOLATILITY > TRENDING > RANGING > TRANSITION (first match)",
    }
