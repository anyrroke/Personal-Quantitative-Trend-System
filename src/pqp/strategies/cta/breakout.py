"""3.3 Donchian channel breakout (`cta-v1`). Two systems: 20-day entry / 20-day exit and
55-day entry / 55-day exit. Channels at bar t use bars t-n .. t-1 ONLY (the window completed
before t; bar t never sees itself), and the decision uses the close of t:

    long entry   close_t > upper_n(t) + f x ATR_{t-1}     (ATR filter against false breaks)
    long exit    close_t < lower_exit(t)
    short entry  close_t < lower_n(t) - f x ATR_{t-1}
    short exit   close_t > upper_exit(t)

Each system holds a state (+1 / 0 / -1); the family score is their mean."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from pqp.strategies.cta.config import CtaConfig


def channel(
    highs: Sequence[float], lows: Sequence[float], n: int
) -> tuple[list[float | None], list[float | None]]:
    """(upper, lower) at t from bars t-n..t-1 (None until n prior bars exist)."""
    up: list[float | None] = [None] * len(highs)
    lo: list[float | None] = [None] * len(highs)
    for t in range(n, len(highs)):
        up[t] = max(highs[t - n : t])
        lo[t] = min(lows[t - n : t])
    return up, lo


def system(
    closes: Sequence[float],
    highs: Sequence[float],
    lows: Sequence[float],
    atrs: Sequence[float | None],
    entry: int,
    exit_: int,
    f: float,
    allow_short: bool,
) -> tuple[list[float | None], list[str | None]]:
    eu, el = channel(highs, lows, entry)
    xu, xl = channel(highs, lows, exit_)
    state: list[float | None] = [None] * len(closes)
    events: list[str | None] = [None] * len(closes)
    s = 0.0
    for t in range(len(closes)):
        a = atrs[t - 1] if t > 0 else None
        if eu[t] is None or el[t] is None or xu[t] is None or xl[t] is None or a is None:
            continue
        c = closes[t]
        ev = None
        if s > 0 and c < xl[t]:  # type: ignore[operator]
            s, ev = 0.0, "EXIT_LONG"
        elif s < 0 and c > xu[t]:  # type: ignore[operator]
            s, ev = 0.0, "EXIT_SHORT"
        if s <= 0 and c > eu[t] + f * a:  # type: ignore[operator]
            s, ev = 1.0, "BREAKOUT_UP"
        elif s >= 0 and allow_short and c < el[t] - f * a:  # type: ignore[operator]
            s, ev = -1.0, "BREAKOUT_DOWN"
        state[t], events[t] = s, ev
    return state, events


def strength(
    closes: Sequence[float], highs: Sequence[float], lows: Sequence[float], n: int
) -> list[float | None]:
    """Position inside the prior n-day channel: -1 at the low, +1 at the high (beyond: >|1|,
    clipped to 1.5)."""
    up, lo = channel(highs, lows, n)
    out: list[float | None] = [None] * len(closes)
    for t, (u, lw) in enumerate(zip(up, lo, strict=True)):
        if u is None or lw is None or u <= lw:
            continue
        x = (closes[t] - (u + lw) / 2) / ((u - lw) / 2)
        out[t] = max(-1.5, min(1.5, x))
    return out


def series(
    closes: Sequence[float],
    highs: Sequence[float],
    lows: Sequence[float],
    atrs: Sequence[float | None],
    cfg: CtaConfig,
) -> dict[str, Any]:
    f = cfg.breakout_atr_filter
    s1, e1 = system(closes, highs, lows, atrs, cfg.breakout_fast, cfg.exit_fast, f, cfg.allow_short)
    s2, e2 = system(closes, highs, lows, atrs, cfg.breakout_slow, cfg.exit_slow, f, cfg.allow_short)
    score: list[float | None] = [
        None if a is None or b is None else (a + b) / 2 for a, b in zip(s1, s2, strict=True)
    ]
    return {
        "score": score,
        "fast": s1,
        "slow": s2,
        "fast_events": e1,
        "slow_events": e2,
        "strength": strength(closes, highs, lows, cfg.breakout_slow),
    }


def _last_event(events: Sequence[str | None], t: int) -> dict[str, Any] | None:
    for i in range(t, -1, -1):
        if events[i] is not None:
            return {"event": events[i], "bars_ago": t - i}
    return None


def explain(
    closes: Sequence[float],
    highs: Sequence[float],
    lows: Sequence[float],
    blk: dict[str, Any],
    cfg: CtaConfig,
    t: int,
) -> dict[str, Any]:
    rows = []
    for name, entry, exit_, key in (
        ("fast", cfg.breakout_fast, cfg.exit_fast, "fast"),
        ("slow", cfg.breakout_slow, cfg.exit_slow, "slow"),
    ):
        eu, el = channel(highs[: t + 1], lows[: t + 1], entry)
        xu, xl = channel(highs[: t + 1], lows[: t + 1], exit_)
        rows.append(
            {
                "system": name,
                "entry_days": entry,
                "exit_days": exit_,
                "state": blk[key][t],
                "upper": eu[t],
                "lower": el[t],
                "exit_upper": xu[t],
                "exit_lower": xl[t],
                "last_event": _last_event(blk[f"{key}_events"], t),
            }
        )
    return {
        "family": "breakout",
        "score": blk["score"][t],
        "systems": rows,
        "strength": blk["strength"][t],
        "atr_filter": cfg.breakout_atr_filter,
        "method": "Donchian channels from the prior completed bars; ATR-filtered entries",
    }
