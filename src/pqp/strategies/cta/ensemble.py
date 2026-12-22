"""4 CTA ensemble (`cta-v1`): five strategy families -> one traceable trend view.

Every family first collapses its own indicators into ONE score in [-1, 1] (so the four
momentum lookbacks or the six moving averages are one piece of evidence, not four or six).
Families that are still correlated are down-weighted:

    w_i = base_i / (1 + sum_{j != i} max(corr_ij, 0))

with corr_ij over the trailing `correlation_window` bars of the two family scores. The
multi-timeframe family has no long history (intraday data is short), so it is penalised with
the mean positive correlation among the daily families instead.

    composite   = sum w_i s_i / sum w_i                    in [-1, 1]
    trend score = 50 + 50 x composite                       in [0, 100]
    direction   = LONG if composite >= threshold, SHORT if <= -threshold (and shorts allowed),
                  else NEUTRAL
    confidence  = weighted share of families agreeing with the direction x data completeness,
                  x 0.75 in RANGING / HIGH_VOLATILITY regimes
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from pqp.strategies.cta import breakout, momentum, moving_average, regime_detector
from pqp.strategies.cta.config import FAMILIES, CtaConfig
from pqp.strategies.cta.data_adapter import Series
from pqp.strategies.cta.volatility_target import vol_trend, volatility_block

DAILY_FAMILIES = ("momentum", "moving_average", "breakout", "vol_trend")


def daily_blocks(s: Series, cfg: CtaConfig) -> dict[str, Any]:
    """Every daily indicator / family series, computed once (O(n) per indicator)."""
    c, h, lw = s.closes, s.highs, s.lows
    vol = volatility_block(h, lw, c, cfg)
    cols = momentum.tsmom(c, cfg)
    mom = momentum.family(cols, cfg, len(c))
    ma, avgs = moving_average.series(c, vol["atr"], cfg)
    br = breakout.series(c, h, lw, vol["atr"], cfg)
    vt = vol_trend(c, vol["atr"], cfg)
    slope = [moving_average.components(c, avgs, vol["atr"], cfg, t)["slope"] for t in range(len(c))]
    rg = regime_detector.series(
        c, h, lw, vol.get("hv20", [None] * len(c)), mom, slope, br["strength"], cfg
    )
    return {
        "vol": vol,
        "mom_cols": cols,
        "avgs": avgs,
        "breakout": br,
        "regime": rg,
        "families": {
            "momentum": mom,
            "moving_average": ma,
            "breakout": br["score"],
            "vol_trend": vt,
        },
    }


def _corr(x: Sequence[float | None], y: Sequence[float | None]) -> float | None:
    pairs = [(a, b) for a, b in zip(x, y, strict=True) if a is not None and b is not None]
    if len(pairs) < 30:
        return None
    mx = sum(a for a, _ in pairs) / len(pairs)
    my = sum(b for _, b in pairs) / len(pairs)
    sxy = sum((a - mx) * (b - my) for a, b in pairs)
    sxx = sum((a - mx) ** 2 for a, _ in pairs)
    syy = sum((b - my) ** 2 for _, b in pairs)
    if sxx <= 0 or syy <= 0:
        return None
    return sxy / math.sqrt(sxx * syy)


def correlation_matrix(
    fams: Mapping[str, Sequence[float | None]], t: int, window: int
) -> dict[str, dict[str, float | None]]:
    lo = max(0, t - window + 1)
    names = list(fams)
    return {
        a: {b: (1.0 if a == b else _corr(fams[a][lo : t + 1], fams[b][lo : t + 1])) for b in names}
        for a in names
    }


def penalised_weights(
    present: Sequence[str], corr: Mapping[str, Mapping[str, float | None]], cfg: CtaConfig
) -> dict[str, dict[str, float]]:
    base = cfg.fam_weights()
    daily = [f for f in present if f in corr]
    pos = [max(corr[a][b] or 0.0, 0.0) for a in daily for b in daily if a < b]
    mean_pos = sum(pos) / len(pos) if pos else 0.0
    out: dict[str, dict[str, float]] = {}
    for f in present:
        if f in corr:
            pen = sum(max(corr[f][g] or 0.0, 0.0) for g in daily if g != f)
        else:  # multi-timeframe: no history -> average daily overlap with every other family
            pen = mean_pos * len(daily)
        out[f] = {
            "base": base.get(f, 0.0),
            "penalty": 1 + pen,
            "weight": base.get(f, 0.0) / (1 + pen),
        }
    return out


def decide(
    scores: Mapping[str, float | None],
    weights: Mapping[str, dict[str, float]],
    regime: str | None,
    cfg: CtaConfig,
) -> dict[str, Any]:
    have = {f: s for f, s in scores.items() if s is not None and f in weights}
    den = sum(weights[f]["weight"] for f in have)
    if not have or den <= 0:
        return {
            "composite": None,
            "trend_score": None,
            "direction": "NEUTRAL",
            "strength": None,
            "strength_label": None,
            "confidence": 0.0,
            "confidence_label": "LOW",
            "contributions": {},
            "status": "INSUFFICIENT_DATA",
        }
    comp = sum(weights[f]["weight"] * s for f, s in have.items()) / den
    th = cfg.direction_threshold
    direction = "LONG" if comp >= th else "SHORT" if comp <= -th and cfg.allow_short else "NEUTRAL"
    sign = 1 if comp > 0 else -1 if comp < 0 else 0
    agree = (
        sum(weights[f]["weight"] for f, s in have.items() if s * sign > 0) / den if sign else 0.0
    )
    completeness = len(have) / len([f for f in scores if f in weights]) if weights else 0.0
    conf = agree * completeness * (0.75 if regime in ("RANGING", "HIGH_VOLATILITY") else 1.0)
    a = abs(comp)
    return {
        "composite": comp,
        "trend_score": 50 + 50 * comp,
        "direction": direction,
        "strength": a,
        "strength_label": "STRONG"
        if a >= cfg.strong_threshold
        else "MODERATE"
        if a >= th
        else "WEAK",
        "confidence": round(conf, 4),
        "confidence_label": "HIGH" if conf >= 0.7 else "MEDIUM" if conf >= 0.45 else "LOW",
        "contributions": {
            f: {
                "score": s,
                "weight": weights[f]["weight"] / den,
                "base_weight": weights[f]["base"],
                "correlation_penalty": weights[f]["penalty"],
                "contribution": weights[f]["weight"] * s / den,
            }
            for f, s in have.items()
        },
        "missing_families": [f for f, s in scores.items() if s is None],
        "status": "PARTIAL" if len(have) < len(scores) else "OK",
    }


def composite_series(
    blocks: dict[str, Any],
    cfg: CtaConfig,
    families: Sequence[str] = DAILY_FAMILIES,
    refresh: int = 21,
) -> list[float | None]:
    """Daily composite for back-tests; correlation weights re-estimated every `refresh` bars
    from data up to that bar only (no look-ahead)."""
    fams = {f: blocks["families"][f] for f in families}
    n = len(next(iter(fams.values())))
    out: list[float | None] = [None] * n
    w: dict[str, dict[str, float]] | None = None
    for t in range(n):
        if w is None or t % refresh == 0:
            corr = correlation_matrix(fams, t, cfg.correlation_window)
            w = penalised_weights(list(families), corr, cfg)
        scores = {f: fams[f][t] for f in families}
        if any(v is None for v in scores.values()):
            continue
        d = decide(scores, w, None, cfg)
        out[t] = d["composite"]
    return out


def references(
    s: Series, blocks: dict[str, Any], direction: str, cfg: CtaConfig, t: int
) -> dict[str, Any]:
    """Entry / exit / stop REFERENCE levels in actual (unadjusted) prices - research only."""
    f = s.adj_factor_last or 1.0
    c = s.closes[t] / f
    a = blocks["vol"]["atr"][t]
    up, lo = breakout.channel(s.highs[: t + 1], s.lows[: t + 1], cfg.breakout_fast)
    xup, xlo = breakout.channel(s.highs[: t + 1], s.lows[: t + 1], cfg.exit_fast)

    def px(v: float | None) -> float | None:
        return None if v is None else v / f

    up20, lo20, xu, xl = px(up[t]), px(lo[t]), px(xup[t]), px(xlo[t])
    atr_px = a / f if a is not None else None
    if direction == "LONG":
        return {
            "entry": c,
            "entry_trigger": up20,
            "exit": xl,
            "stop": None if atr_px is None else c - cfg.stop_atr * atr_px,
            "basis": f"stop = close - {cfg.stop_atr} ATR; exit = {cfg.exit_fast}-day low",
        }
    if direction == "SHORT":
        return {
            "entry": c,
            "entry_trigger": lo20,
            "exit": xu,
            "stop": None if atr_px is None else c + cfg.stop_atr * atr_px,
            "basis": f"stop = close + {cfg.stop_atr} ATR; exit = {cfg.exit_fast}-day high",
        }
    return {
        "entry": None,
        "entry_trigger_long": up20,
        "entry_trigger_short": lo20,
        "exit": None,
        "stop": None,
        "basis": "NEUTRAL: no position; breakout triggers shown",
    }


def snapshot(
    s: Series,
    blocks: dict[str, Any],
    cfg: CtaConfig,
    t: int | None = None,
    mtf: dict[str, Any] | None = None,
) -> dict[str, Any]:
    t = len(s) - 1 if t is None else t
    fams = blocks["families"]
    corr = correlation_matrix({f: fams[f] for f in DAILY_FAMILIES}, t, cfg.correlation_window)
    present = [*DAILY_FAMILIES, "multi_timeframe"]
    w = penalised_weights(present, corr, cfg)
    scores: dict[str, float | None] = {f: fams[f][t] for f in DAILY_FAMILIES}
    scores["multi_timeframe"] = None if mtf is None else mtf.get("score")
    rg = regime_detector.explain(blocks["regime"], cfg, t)
    d = decide(scores, w, rg.get("regime"), cfg)
    d["regime"] = rg.get("regime")
    d["references"] = references(s, blocks, d["direction"], cfg, t)
    d["correlation"] = corr
    assert set(present) <= set(FAMILIES)
    return d
