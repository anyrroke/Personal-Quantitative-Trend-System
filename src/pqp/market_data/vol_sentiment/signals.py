"""Pure calculations (no I/O) on Cboe index bars and daily statistics.

Term structure: VIX / VIX3M is the usual stress gauge. Below 1 the curve is in contango (calm:
near-term volatility priced below 3-month); at or above 1 it is inverted (backwardation: near-term
fear). VIX9D / VIX shows the very front of the curve.
Readings: each value gets its percentile and z-score within a trailing window of its own history.
The label only says where it sits: HIGH (>= 90th percentile), LOW (<= 10th), else NORMAL. For the
equity put/call ratio a HIGH reading means unusually heavy put buying (crowd fear), which
sentiment research often reads contrarian; that interpretation is left to the caller."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
from statistics import mean, pstdev
from typing import Any

CONTANGO_STEEP = Decimal("0.90")
ONE = Decimal("1")


class TermState(StrEnum):
    STEEP_CONTANGO = "STEEP_CONTANGO"  # VIX / VIX3M < 0.90
    CONTANGO = "CONTANGO"  # 0.90 .. < 1.00
    BACKWARDATION = "BACKWARDATION"  # >= 1.00: near-term stress priced above 3-month


@dataclass(frozen=True)
class TermPoint:
    session_date: date
    vix9d: Decimal | None
    vix: Decimal
    vix3m: Decimal
    vix_vix3m: Decimal
    vix9d_vix: Decimal | None
    state: TermState


@dataclass(frozen=True)
class Reading:
    name: str
    as_of: date
    value: float
    percentile: float | None  # 0..100 within the window (share of values <= this one)
    zscore: float | None
    window: int  # observations actually used
    label: str  # HIGH / LOW / NORMAL / INSUFFICIENT_HISTORY


def _state(ratio: Decimal) -> TermState:
    if ratio >= ONE:
        return TermState.BACKWARDATION
    return TermState.STEEP_CONTANGO if ratio < CONTANGO_STEEP else TermState.CONTANGO


def term_structure(indices: Mapping[str, Sequence[Any]]) -> list[TermPoint]:
    """Aligned on the dates where both VIX and VIX3M closed; VIX9D is optional."""
    close = {n: {b.session_date: b.close for b in bars} for n, bars in indices.items()}
    vix, vix3m, vix9d = close.get("VIX", {}), close.get("VIX3M", {}), close.get("VIX9D", {})
    out = []
    for d in sorted(vix.keys() & vix3m.keys()):
        if not vix3m[d] or not vix[d]:
            continue
        r = (vix[d] / vix3m[d]).quantize(Decimal("0.0001"))
        nine = vix9d.get(d)
        r9 = (nine / vix[d]).quantize(Decimal("0.0001")) if nine is not None else None
        out.append(TermPoint(d, nine, vix[d], vix3m[d], r, r9, _state(r)))
    return out


def reading(name: str, series: Sequence[tuple[date, float]], window: int = 252,
            min_obs: int = 20) -> Reading:  # fmt: skip
    """The last value of `series` (oldest first) against the trailing `window` values."""
    if not series:
        raise ValueError(f"{name}: empty series")
    tail = [v for _, v in series[-window:]]
    as_of, value = series[-1]
    if len(tail) < min_obs:
        return Reading(name, as_of, value, None, None, len(tail), "INSUFFICIENT_HISTORY")
    pct = 100.0 * sum(v <= value for v in tail) / len(tail)
    sd = pstdev(tail)
    z = (value - mean(tail)) / sd if sd else 0.0
    label = "HIGH" if pct >= 90 else "LOW" if pct <= 10 else "NORMAL"
    return Reading(name, as_of, value, round(pct, 1), round(z, 2), len(tail), label)


def pc_history(stats: Iterable[Any], section: str) -> list[tuple[date, float]]:
    """Exact put/call volume ratio per day for one section, e.g. "EQUITY OPTIONS"."""
    out = []
    for s in stats:
        cp = s.volume.get(section)
        if cp is not None and cp.put_call is not None:
            out.append((s.session_date, float(cp.put_call)))
    return out


def snapshot(
    indices: Mapping[str, Sequence[Any]],
    stats: Sequence[Any],
    window: int = 252,
    pc_series: Mapping[str, Sequence[tuple[date, float]]] | None = None,
) -> dict[str, Any]:
    """Latest term structure + readings. Index readings use `window` sessions of index history;
    put/call readings use `pc_series` (section -> (date, ratio), oldest first; e.g. a saved
    archive) when given, else the fetched daily statistics. The window used is reported."""
    ts = term_structure(indices)
    out: dict[str, Any] = {"term_structure": ts[-1] if ts else None, "readings": []}
    if ts:
        out["readings"].append(reading("VIX/VIX3M", [(p.session_date, float(p.vix_vix3m))
                                                     for p in ts], window))  # fmt: skip
    for name in ("VIX", "VVIX", "SKEW"):
        bars = indices.get(name) or []
        if bars:
            out["readings"].append(reading(name, [(b.session_date, float(b.close)) for b in bars],
                                           window))  # fmt: skip
    for label, section in (("EQUITY P/C", "EQUITY OPTIONS"), ("INDEX P/C", "INDEX OPTIONS"),
                           ("TOTAL P/C", "SUM OF ALL PRODUCTS"),
                           ("SPX P/C", "SPX + SPXW + SPXO")):  # fmt: skip
        hist = (
            list(pc_series[section])
            if pc_series and section in pc_series
            else pc_history(stats, section)
        )
        if hist:
            out["readings"].append(reading(label, hist, window))
    return out
