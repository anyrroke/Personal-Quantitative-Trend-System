"""CTA-1 bar loader (`cta-v1`): Yahoo daily (split-adjusted OHLCV + dividend-adjusted close),
1H and 15M bars WITH pre/post-market sessions. Read-only HTTP, in memory, never written to a
database. Only FINAL bars are returned for signals; a forming bar is reported separately.

Yahoo limits: daily unlimited, 1H about 730 days, 15M about 60 days (all delayed)."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from typing import Any

from pqp.calendar import get_calendar
from pqp.core.config import Settings
from pqp.core.enums import AssetType, Interval, PriceAdjustment, VerificationStatus
from pqp.market_data.edge_live import YAHOO, load
from pqp.market_data.providers.base import BarsRequest, SymbolRef

INTRADAY = ((Interval.H1, 729), (Interval.M15, 59))
_YAHOO: Any = None


def _yahoo() -> Any:
    global _YAHOO
    if _YAHOO is None:
        _YAHOO = load(YAHOO)(Settings())
    return _YAHOO


def _ref(symbol: str) -> SymbolRef:
    return SymbolRef(
        instrument_id=0,
        vendor_symbol=symbol,
        asset_type=AssetType.STOCK,
        verification=VerificationStatus.UNVERIFIED,
    )


def _f(x: Any) -> float | None:
    return None if x is None else float(x)


async def daily(symbol: str, now: datetime, years: int = 20) -> dict[str, Any]:
    req = BarsRequest(
        symbol=_ref(symbol),
        interval=Interval.D1,
        start=now - timedelta(days=int(365.25 * years)),
        end=now,
        adjustment=PriceAdjustment.SPLIT,
        also_adjustments=(PriceAdjustment.SPLIT_DIVIDEND,),
    )
    series = await _yahoo().get_historical_bars(req)
    cal = get_calendar()
    adj: dict[datetime, float | None] = {}
    rows: dict[datetime, dict[str, Any]] = {}
    forming = None
    for b in series.bars:
        if b.adjustment is PriceAdjustment.SPLIT_DIVIDEND:
            adj[b.bar_start_ts] = _f(b.close)
            continue
        if None in (b.open, b.high, b.low, b.close):
            continue
        row = {
            "ts": b.bar_start_ts,
            "day": cal.local_date(b.bar_start_ts),
            "open": _f(b.open),
            "high": _f(b.high),
            "low": _f(b.low),
            "close": _f(b.close),
            "volume": _f(b.volume),
            "session": "REGULAR",
        }
        if not b.is_final:
            forming = row
            continue
        rows[b.bar_start_ts] = row
    out = [dict(r, adj_close=adj.get(ts)) for ts, r in sorted(rows.items())]
    expected: list[date] = []
    if out:
        expected = [s.session_date for s in cal.sessions(out[0]["day"], out[-1]["day"])]
    return {
        "bars": out,
        "forming": forming,
        "expected_days": expected,
        "unavailable": list(series.unavailable),
    }


async def intraday(symbol: str, now: datetime, interval: Interval, days: int) -> dict[str, Any]:
    req = BarsRequest(
        symbol=_ref(symbol),
        interval=interval,
        start=now - timedelta(days=days),
        end=now,
        adjustment=PriceAdjustment.SPLIT,
        extended_hours=True,
    )
    series = await _yahoo().get_historical_bars(req)
    cal = get_calendar()
    out, forming = [], None
    for b in series.bars:
        if None in (b.open, b.high, b.low, b.close):
            continue
        sess = str(b.session.value if b.session is not None else "CLOSED")
        row = {
            "ts": b.bar_start_ts,
            "day": cal.local_date(b.bar_start_ts),
            "open": _f(b.open),
            "high": _f(b.high),
            "low": _f(b.low),
            "close": _f(b.close),
            "volume": _f(b.volume),
            "session": sess,
        }
        if not b.is_final:
            forming = row
            continue
        out.append(row)
    out.sort(key=lambda r: r["ts"])
    return {"bars": out, "forming": forming, "unavailable": list(series.unavailable)}


def session_bounds(d: date) -> tuple[datetime, datetime] | None:
    s = get_calendar().session(d)
    return None if s is None else (s.regular_open, s.regular_close)


async def load_symbol(
    symbol: str, now: datetime | None = None, years: int = 20, intraday_too: bool = True
) -> dict[str, Any]:
    """{daily, 1h, 15m, errors}; a failing part is an error entry, never a fake series."""
    now = now or datetime.now(UTC)
    errors: dict[str, str] = {}
    out: dict[str, Any] = {"symbol": symbol, "fetched_at": now, "errors": errors}
    jobs = {"1d": daily(symbol, now, years)}
    if intraday_too:
        for iv, days in INTRADAY:
            jobs[iv.value] = intraday(symbol, now, iv, days)
    res = await asyncio.gather(*jobs.values(), return_exceptions=True)
    for key, r in zip(jobs, res, strict=True):
        if isinstance(r, BaseException):
            errors[key] = f"{type(r).__name__}: {str(r)[:160]}"
            out[key] = None
        else:
            out[key] = r
    return out
