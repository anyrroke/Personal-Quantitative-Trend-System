"""Unified read view of stored bars.

One row per bar with: symbol, timestamp, open, high, low, close, volume, adjusted_close,
price_basis, source, collected_at, quality_status.

`price_basis` states what open..close/volume are (NONE = unadjusted, SPLIT = split-adjusted).
`adjusted_close` is the vendor's split+dividend adjusted close (SPLIT_DIVIDEND row), or None
when the vendor gives none (indices, intraday). The two are never mixed in one column.
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from sqlalchemy import and_, select
from sqlalchemy.orm import Session, aliased

from pqp.core.enums import Interval, PriceAdjustment, QualityStatus
from pqp.storage.models import md, ref


@dataclass(frozen=True, slots=True)
class UnifiedBar:
    symbol: str
    timestamp: datetime  # bar_start_ts, UTC (pqp.calendar convention)
    open: Decimal | None
    high: Decimal | None
    low: Decimal | None
    close: Decimal | None
    volume: Decimal | None
    adjusted_close: Decimal | None
    price_basis: PriceAdjustment
    source: str
    collected_at: datetime  # received_at of the delivering response
    quality_status: QualityStatus
    is_final: bool


def unified_bars(
    session: Session,
    instrument_id: int,
    interval: Interval,
    source: str,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
    limit: int | None = None,
) -> list[UnifiedBar]:
    base = aliased(md.Bar)
    adj = aliased(md.Bar)
    stmt = (
        select(base, adj.close, ref.Instrument.canonical_symbol)
        .join(ref.Instrument, ref.Instrument.instrument_id == base.instrument_id)
        .outerjoin(
            adj,
            and_(
                adj.instrument_id == base.instrument_id,
                adj.source == base.source,
                adj.interval == base.interval,
                adj.bar_start_ts == base.bar_start_ts,
                adj.adjustment == PriceAdjustment.SPLIT_DIVIDEND,
            ),
        )
        .where(
            base.instrument_id == instrument_id,
            base.interval == interval,
            base.source == source,
            base.adjustment.in_([PriceAdjustment.NONE, PriceAdjustment.SPLIT]),
        )
    )
    if start is not None:
        stmt = stmt.where(base.bar_start_ts >= start)
    if end is not None:
        stmt = stmt.where(base.bar_start_ts < end)
    if limit is not None:
        stmt = stmt.order_by(base.bar_start_ts.desc()).limit(limit)
    else:
        stmt = stmt.order_by(base.bar_start_ts)
    rows = [
        UnifiedBar(
            symbol=symbol,
            timestamp=b.bar_start_ts,
            open=b.open,
            high=b.high,
            low=b.low,
            close=b.close,
            volume=b.volume,
            adjusted_close=adj_close,
            price_basis=b.adjustment,
            source=b.source,
            collected_at=b.received_at,
            quality_status=b.quality_status,
            is_final=b.is_final,
        )
        for b, adj_close, symbol in session.execute(stmt)
    ]
    return sorted(rows, key=lambda r: r.timestamp)
