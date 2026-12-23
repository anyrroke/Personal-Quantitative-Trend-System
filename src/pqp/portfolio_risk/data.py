"""Point-in-time return alignment (`align-v1`).

Input: adjusted closes {symbol: {session date: close}} (split + dividend adjusted by the source;
flagged CORPORATE_ACTION_ADJUSTED). Rules - nothing is filled in:

* only sessions <= as_of are used (no future data);
* a non-finite or non-positive close is dropped and flagged INVALID_PRICE;
* the window is the last `window` + 1 sessions of the REFERENCE calendar (the union of the
  sessions of all requested symbols inside the look-back), so a halted or late-listed symbol
  cannot silently shorten everyone's window;
* a symbol missing more than `max_missing_share` of those sessions is EXCLUDED
  (INCOMPLETE_HISTORY) and listed - never estimated from a shorter sample presented as normal;
* the kept symbols are aligned on the sessions they ALL have (intersection), and returns are
  taken between consecutive common sessions, so every return in one row spans the same interval
  (a holiday or halt never pairs a 2-day return with a 1-day return);
* a symbol whose last close is more than `stale_days` before as_of is flagged STALE_DATA;
* fewer than `min_obs` aligned returns -> INSUFFICIENT_SAMPLE.

    r_t = close_t / close_{t-1} - 1    (daily simple return)
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from itertools import pairwise

from pqp.portfolio_risk.common import (
    CORPORATE_ACTION_ADJUSTED,
    INCOMPLETE_HISTORY,
    INSUFFICIENT_DATA,
    INSUFFICIENT_SAMPLE,
    INVALID_PRICE,
    MISSING_DATA,
    OK,
    PARTIAL,
    STALE_DATA,
    finite,
)

VERSION = "align-v1"
Closes = Mapping[str, Mapping[date, float]]


@dataclass(frozen=True)
class Aligned:
    symbols: tuple[str, ...]  # kept, in request order
    dates: tuple[date, ...]  # common sessions (len = returns + 1)
    returns: dict[str, list[float]]  # symbol -> aligned daily returns
    excluded: dict[str, str]  # symbol -> reason
    flags: dict[str, list[str]]  # symbol -> data-quality flags
    status: str
    window: int
    reference_sessions: int
    notes: list[str] = field(default_factory=list)

    @property
    def n(self) -> int:
        return len(self.dates) - 1 if self.dates else 0

    def col(self, s: str) -> list[float]:
        return self.returns[s]


def clean(series: Mapping[date, float], as_of: date) -> tuple[dict[date, float], int]:
    out: dict[date, float] = {}
    bad = 0
    for d, v in series.items():
        if d > as_of:
            continue
        if finite(v) and v > 0:
            out[d] = float(v)
        else:
            bad += 1
    return out, bad


def align(closes: Closes, symbols: Sequence[str], as_of: date, window: int = 252,
          min_obs: int = 40, stale_days: int = 5,
          max_missing_share: float = 0.05) -> Aligned:  # fmt: skip
    flags: dict[str, list[str]] = {s: [CORPORATE_ACTION_ADJUSTED] for s in symbols}
    excluded: dict[str, str] = {}
    cleaned: dict[str, dict[date, float]] = {}
    for s in dict.fromkeys(symbols):
        raw = closes.get(s)
        if not raw:
            excluded[s] = MISSING_DATA
            flags[s].append(MISSING_DATA)
            continue
        c, bad = clean(raw, as_of)
        if bad:
            flags[s].append(INVALID_PRICE)
        if not c:
            excluded[s] = MISSING_DATA
            flags[s].append(MISSING_DATA)
            continue
        if (as_of - max(c)).days > stale_days:
            flags[s].append(STALE_DATA)
        cleaned[s] = c
    if not cleaned:
        return Aligned((), (), {}, excluded, flags, INSUFFICIENT_DATA, window, 0,
                       ["no usable price series"])  # fmt: skip
    union = sorted({d for c in cleaned.values() for d in c})
    ref = union[-(window + 1) :]
    start = ref[0]
    kept: list[str] = []
    for s, c in cleaned.items():
        have = sum(1 for d in ref if d in c)
        if (len(ref) - have) > max_missing_share * len(ref):
            excluded[s] = f"{INCOMPLETE_HISTORY}: {have}/{len(ref)} sessions"
            flags[s].append(INCOMPLETE_HISTORY)
        else:
            kept.append(s)
    common = [d for d in ref if all(d in cleaned[s] for s in kept)] if kept else []
    rets: dict[str, list[float]] = {}
    for s in kept:
        c = cleaned[s]
        rets[s] = [c[b] / c[a] - 1 for a, b in pairwise(common)]
    notes = []
    dropped = len(ref) - len(common)
    if dropped and kept:
        notes.append(f"{dropped} reference sessions not shared by every kept symbol were skipped")
        for s in kept:
            if any(d not in cleaned[s] for d in ref):
                flags[s].append(MISSING_DATA)
    n = max(0, len(common) - 1)
    status = OK
    if n < min_obs:
        status = INSUFFICIENT_DATA
        notes.append(f"{INSUFFICIENT_SAMPLE}: {n} aligned returns < {min_obs}")
        for s in kept:
            flags[s].append(INSUFFICIENT_SAMPLE)
    elif excluded:
        status = PARTIAL
    if start > as_of:
        status = INSUFFICIENT_DATA
    order = [s for s in dict.fromkeys(symbols) if s in rets]  # a held benchmark appears once
    return Aligned(tuple(order), tuple(common), rets, excluded,
                   {s: sorted(set(f)) for s, f in flags.items()}, status, window, len(ref),
                   notes)  # fmt: skip


def last_prices(closes: Closes, as_of: date) -> dict[str, tuple[date, float]]:
    """Latest valid close on or before as_of per symbol."""
    out = {}
    for s, series in closes.items():
        c, _ = clean(series, as_of)
        if c:
            d = max(c)
            out[s] = (d, c[d])
    return out
