"""R10-1 glue between the live hub's bar caches and the local store (pure conversions + merge).

- `to_rows`: a vendor BarSeries -> store rows (provider, UTC bar start, received_at, trust);
- `from_rows`: stored rows -> a BarSeries labelled as restored from the local store;
- `merge`: cached + freshly fetched series of the SAME source and adjustment basis (a different
  basis is never spliced: ValueError); fresh values replace cached ones bar by bar;
- `window_start`: incremental fetch start = last stored bar - overlap (re-checks the newest bars,
  which a vendor may still revise), or the full lookback when nothing is stored.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal

from pqp.core.enums import Interval, PriceAdjustment
from pqp.core.models import Bar
from pqp.market_data.localstore import StoredRow
from pqp.market_data.providers.base import BarSeries, FeedType, TimestampBasis

RESTORED_RULE = "restored from the local store (R10-1); original vendor rule applied at ingest"
OVERLAP: dict[str, timedelta] = {"1d": timedelta(days=5), "1h": timedelta(days=2),
                                 "15m": timedelta(days=1)}  # fmt: skip


def _f(v: Decimal | None) -> float | None:
    return None if v is None else float(v)


def to_rows(series: BarSeries, trust: str) -> list[StoredRow]:
    return [StoredRow(series.vendor_symbol, series.interval.value, series.adjustment.value,
                      series.source, b.bar_start_ts, _f(b.open), _f(b.high), _f(b.low),
                      _f(b.close), _f(b.volume), b.received_at, trust)
            for b in series.bars]  # fmt: skip


def _d(v: float | None) -> Decimal | None:
    return None if v is None else Decimal(repr(v))


def from_rows(rows: Sequence[StoredRow], instrument_id: int) -> BarSeries | None:
    if not rows:
        return None
    r0 = rows[0]
    iv, adj = Interval(r0.interval), PriceAdjustment(r0.adjustment)
    bars = tuple(Bar(source=r.source, source_ts=r.bar_start_ts, received_at=r.received_at,
                     instrument_id=instrument_id, interval=iv, bar_start_ts=r.bar_start_ts,
                     adjustment=adj, open=_d(r.open), high=_d(r.high), low=_d(r.low),
                     close=_d(r.close), volume=_d(r.volume)) for r in rows)  # fmt: skip
    basis = TimestampBasis.VENDOR_AWARE if iv.is_intraday else TimestampBasis.VENDOR_SESSION_DATE
    return BarSeries(r0.source, instrument_id, r0.symbol, iv, adj, None, FeedType.HISTORICAL,
                     basis, RESTORED_RULE, bars, ())  # fmt: skip


def merge(cached: BarSeries | None, fresh: BarSeries) -> BarSeries:
    if cached is None:
        return fresh
    if (cached.source, cached.adjustment, cached.interval) != (
            fresh.source, fresh.adjustment, fresh.interval):  # fmt: skip
        raise ValueError(f"refusing to splice {cached.source}/{cached.adjustment.value} with "
                         f"{fresh.source}/{fresh.adjustment.value}")  # fmt: skip
    by_ts = {b.bar_start_ts: b for b in cached.bars}
    by_ts.update({b.bar_start_ts: b for b in fresh.bars})
    return replace(fresh, bars=tuple(by_ts[t] for t in sorted(by_ts)))


def window_start(last_stored: datetime | None, interval: str, full_start: datetime) -> datetime:
    if last_stored is None:
        return full_start
    return max(full_start, last_stored - OVERLAP.get(interval, timedelta(days=1)))
