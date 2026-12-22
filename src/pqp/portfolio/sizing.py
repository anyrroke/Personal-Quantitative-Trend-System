"""Position-size and stop-loss SUGGESTIONS (WP8-6, `sizing-v1`). Nothing is ordered.

Stop suggestions (entry price E):
    ATR (Wilder, n = 14) from PIT high / low / close: TR_t = max(H-L, |H-C_{t-1}|, |L-C_{t-1}|),
        ATR_n = mean(TR_1..n), ATR_t = (ATR_{t-1} (n-1) + TR_t) / n
    ATR stop      = E - k * ATR             (k = atr_multiple)
    percent stop  = E * (1 - stop_pct)
    the suggested stop is the HIGHER (tighter) of the available stops; it must stay > 0.

Size candidates (shares, whole shares, floor):
    risk budget   = floor(equity * risk_fraction / (E - stop))   (loss at the stop = budget)
    weight cap    = floor(equity * max_weight / E)
    volatility    = floor(equity * min(max_weight, target_vol / asset_vol) / E)  (if vol known)
    liquidity     = floor(participation * ADV_shares * max_days)  (if ADV known)
    cash          = floor(available_cash / E)
The suggestion is the MINIMUM of the available candidates; the binding one is named. A missing
input removes that candidate only if it is optional (volatility, liquidity); the risk budget and
weight cap are always required. Unknown liquidity / volatility are flagged, never assumed fine.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from itertools import pairwise
from math import floor
from types import MappingProxyType

from pqp.portfolio.contract import PricePoint
from pqp.portfolio.types import (
    CALIBRATION,
    NO_EXECUTION,
    Errors,
    NonFinite,
    Status,
    chk,
    finite,
)

VERSION = "sizing-v1"
ATR_PERIOD = 14


def atr(points: Sequence[PricePoint], n: int = ATR_PERIOD) -> float | None:
    """Wilder ATR of PIT points (oldest first); None without n+1 VALID bars (finite, positive,
    low <= close <= high) - an invalid bar is never skipped silently (R8-11)."""
    if not isinstance(n, int) or isinstance(n, bool) or n < 1:
        raise ValueError("ATR period must be an int >= 1")
    pts = list(points)
    if len(pts) < n + 1:
        return None
    for p in pts:
        if p.is_final is not True:  # RR-06: an unfinished bar is not a true range
            return None
        vals = (p.close, p.high, p.low)
        if not all(finite(v) and v > 0 for v in vals):  # type: ignore[operator]
            return None
        if not (p.low or 0.0) <= p.close <= (p.high or 0.0):
            return None
    trs = []
    for prev, p in pairwise(pts):
        h, lo = p.high or 0.0, p.low or 0.0
        trs.append(max(h - lo, abs(h - prev.close), abs(lo - prev.close)))
    a = sum(trs[:n]) / n
    for tr in trs[n:]:
        a = (a * (n - 1) + tr) / n
    return chk("ATR", a)


@dataclass(frozen=True, slots=True)
class SizingRequest:
    symbol: str
    entry_price: float
    equity: float  # total portfolio value (base currency)
    available_cash: float
    risk_fraction: float = 0.01  # equity lost if the stop is hit (UNVALIDATED)
    max_weight: float = 0.10
    atr_value: float | None = None
    atr_multiple: float = 2.0
    stop_pct: float | None = 0.08
    asset_volatility: float | None = None  # annualised
    target_volatility: float | None = 0.15  # per-position annualised vol budget
    adv_shares: float | None = None  # average daily volume in shares
    participation: float = 0.10
    max_days: float = 1.0  # days of participation the position may take to build / exit


@dataclass(frozen=True, slots=True)
class SizingSuggestion:
    symbol: str
    status: Status
    shares: int | None
    notional: float | None
    weight: float | None
    stop: float | None
    stop_method: str | None
    loss_at_stop: float | None
    binding: str | None
    candidates: Mapping[str, int] = field(default_factory=dict)
    flags: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()
    calibration: str = CALIBRATION
    version: str = VERSION
    note: str = NO_EXECUTION


def suggest(r: SizingRequest) -> SizingSuggestion:
    e = Errors()
    e.num("entry_price", r.entry_price, 0.0, lo_open=True)
    e.num("equity", r.equity, 0.0, lo_open=True)
    e.num("available_cash", r.available_cash, 0.0)
    e.num("risk_fraction", r.risk_fraction, 0.0, 0.05, lo_open=True)
    e.num("max_weight", r.max_weight, 0.0, 1.0, lo_open=True)
    e.num("atr_multiple", r.atr_multiple, 0.0, 10.0, lo_open=True)
    e.num("participation", r.participation, 0.0, 1.0, lo_open=True)
    e.num("max_days", r.max_days, 0.0, lo_open=True)
    for k in ("atr_value", "asset_volatility", "target_volatility", "adv_shares"):
        if getattr(r, k) is not None:
            e.num(k, getattr(r, k), 0.0, lo_open=True)
    if r.stop_pct is not None:
        e.num("stop_pct", r.stop_pct, 0.0, 0.5, lo_open=True)
    if e.items:
        return SizingSuggestion(r.symbol, Status.INVALID_INPUT, None, None, None, None, None,
                                None, None, errors=tuple(e.items))  # fmt: skip
    flags: list[str] = []
    try:
        stops: dict[str, float] = {}
        if r.atr_value is not None:
            stops["ATR"] = chk("ATR stop", r.entry_price - r.atr_multiple * r.atr_value)
        else:
            flags.append("ATR_UNKNOWN: ATR stop not available")
        if r.stop_pct is not None:
            stops["PERCENT"] = chk("percent stop", r.entry_price * (1 - r.stop_pct))
        dropped = [k for k, v in stops.items() if not 0 < v < r.entry_price]
        flags += [f"{k}_STOP_INFEASIBLE: at or below 0" for k in dropped]  # R8-06: never silent
        stops = {k: v for k, v in stops.items() if 0 < v < r.entry_price}
        if not stops:
            return SizingSuggestion(r.symbol, Status.INSUFFICIENT_DATA, None, None, None, None,
                                    None, None, None, flags=(*flags, "NO_VALID_STOP: no size "
                                    "without a stop"))  # fmt: skip
        method, stop = max(stops.items(), key=lambda kv: kv[1])  # the tighter (higher) stop
        risk_per_share = r.entry_price - stop
        cands = {
            "risk_budget": floor(chk("risk budget", r.equity * r.risk_fraction / risk_per_share)),
            "weight_cap": floor(chk("weight cap", r.equity * r.max_weight / r.entry_price)),
            "cash": floor(chk("cash", r.available_cash / r.entry_price)),
        }
        if r.asset_volatility is not None and r.target_volatility is not None:
            vw = min(r.max_weight, r.target_volatility / r.asset_volatility)
            cands["volatility"] = floor(chk("volatility size", r.equity * vw / r.entry_price))
        else:
            flags.append("VOLATILITY_UNKNOWN: no volatility sizing")
        if r.adv_shares is not None:
            liq = r.participation * r.adv_shares * r.max_days
            cands["liquidity"] = floor(chk("liquidity size", liq))
        else:
            flags.append("LIQUIDITY_UNKNOWN: no liquidity cap")
        binding, shares = min(cands.items(), key=lambda kv: (kv[1], kv[0]))
        if shares <= 0:
            return SizingSuggestion(r.symbol, Status.INSUFFICIENT_DATA, 0, 0.0, 0.0, stop, method,
                                    0.0, binding, MappingProxyType(cands),
                                    (*flags, f"ZERO_SIZE: bound by {binding}"))  # fmt: skip
        notional = chk("notional", shares * r.entry_price)
        loss = chk("loss at stop", shares * risk_per_share)
    except NonFinite as exc:
        return SizingSuggestion(r.symbol, Status.INVALID_INPUT, None, None, None, None, None,
                                None, None, errors=(str(exc),))  # fmt: skip
    unknown = ("ATR_UNKNOWN", "VOLATILITY_UNKNOWN", "LIQUIDITY_UNKNOWN", "ATR_STOP_INFEASIBLE",
               "PERCENT_STOP_INFEASIBLE")  # fmt: skip
    status = Status.PARTIAL if any(f.startswith(unknown) for f in flags) else Status.OK
    return SizingSuggestion(r.symbol, status, shares, notional, notional / r.equity, stop, method,
                            loss, binding, MappingProxyType(cands), tuple(flags))  # fmt: skip
