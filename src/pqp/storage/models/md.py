"""`md` schema: normalized market data, one row per source (CLAUDE.md 4.4-4.6)."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Computed,
    ForeignKey,
    Identity,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from pqp.core.enums import Interval, MarketSession, PriceAdjustment, QualityStatus
from pqp.storage.models.base import (
    QUANTITY,
    Base,
    TraceabilityMixin,
    instrument_fk,
    quality_score_check,
    source_fk,
    text_enum,
)

SCHEMA = "md"


class Quote(TraceabilityMixin, Base):
    """Real-time quote snapshot. `source_ts` is the exchange/vendor event time."""

    __tablename__ = "quotes"
    __table_args__ = (
        UniqueConstraint("instrument_id", "source", "source_ts"),
        Index(None, "instrument_id", "source_ts"),
        quality_score_check(),
        {"schema": SCHEMA},
    )

    quote_id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    instrument_id: Mapped[int] = instrument_fk()
    session: Mapped[MarketSession | None] = mapped_column(text_enum(MarketSession))
    last_price: Mapped[Decimal | None]
    open: Mapped[Decimal | None]
    high: Mapped[Decimal | None]
    low: Mapped[Decimal | None]
    prev_close: Mapped[Decimal | None]
    bid: Mapped[Decimal | None]
    bid_size: Mapped[Decimal | None] = mapped_column(QUANTITY)
    ask: Mapped[Decimal | None]
    ask_size: Mapped[Decimal | None] = mapped_column(QUANTITY)
    volume: Mapped[Decimal | None] = mapped_column(QUANTITY)  # cumulative for the session
    turnover: Mapped[Decimal | None] = mapped_column(Numeric(28, 4))
    change: Mapped[Decimal | None]
    change_pct: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    latency_ms: Mapped[int | None] = mapped_column(
        Integer,
        Computed("(EXTRACT(EPOCH FROM (received_at - source_ts)) * 1000)::integer", persisted=True),
    )


class Trade(TraceabilityMixin, Base):
    """Individual print. `source_ts` is the execution time reported by the source."""

    __tablename__ = "trades"
    __table_args__ = (
        Index(None, "instrument_id", "source_ts"),
        Index(
            "uq_trades_vendor_trade_id",
            "instrument_id",
            "source",
            "vendor_trade_id",
            unique=True,
            postgresql_where=text("vendor_trade_id IS NOT NULL"),
        ),
        quality_score_check(),
        {"schema": SCHEMA},
    )

    trade_id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    instrument_id: Mapped[int] = instrument_fk()
    price: Mapped[Decimal]
    size: Mapped[Decimal | None] = mapped_column(QUANTITY)
    session: Mapped[MarketSession | None] = mapped_column(text_enum(MarketSession))
    vendor_trade_id: Mapped[str | None] = mapped_column(String(64))
    venue: Mapped[str | None] = mapped_column(String(10))
    conditions: Mapped[list[str]] = mapped_column(
        ARRAY(String(16)), server_default=text("'{}'::varchar[]")
    )


class OrderBookSnapshot(TraceabilityMixin, Base):
    """Depth snapshot; levels stored best-first as JSONB [{price, size, order_count}]."""

    __tablename__ = "order_book_snapshots"
    __table_args__ = (
        UniqueConstraint("instrument_id", "source", "source_ts"),
        quality_score_check(),
        {"schema": SCHEMA},
    )

    snapshot_id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    instrument_id: Mapped[int] = instrument_fk()
    depth: Mapped[int] = mapped_column(SmallInteger)
    bids: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    asks: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))


class _BarColumns:
    open: Mapped[Decimal | None]
    high: Mapped[Decimal | None]
    low: Mapped[Decimal | None]
    close: Mapped[Decimal | None]
    volume: Mapped[Decimal | None] = mapped_column(QUANTITY)
    turnover: Mapped[Decimal | None] = mapped_column(Numeric(28, 4))
    vwap: Mapped[Decimal | None]
    trade_count: Mapped[int | None] = mapped_column(BigInteger)


class Bar(TraceabilityMixin, _BarColumns, Base):
    """OHLCV bar. Prices are stored as delivered; `adjustment` records how (NONE = raw).

    `bar_start_ts` follows the convention in pqp.calendar; `source_ts` keeps the vendor's
    own label. Value changes bump `revision` and archive the old row (trigger).
    OHLC are nullable on purpose: bad vendor rows are kept and flagged, never dropped.
    """

    __tablename__ = "bars"
    __table_args__ = (
        Index(None, "instrument_id", "interval", "bar_start_ts"),
        quality_score_check(),
        {"schema": SCHEMA},
    )

    instrument_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("ref.instruments.instrument_id"), primary_key=True
    )
    source: Mapped[str] = mapped_column(
        String(32), ForeignKey("ref.data_sources.code"), primary_key=True
    )
    interval: Mapped[Interval] = mapped_column(text_enum(Interval), primary_key=True)
    adjustment: Mapped[PriceAdjustment] = mapped_column(
        text_enum(PriceAdjustment), primary_key=True, server_default=PriceAdjustment.NONE.value
    )
    bar_start_ts: Mapped[datetime] = mapped_column(primary_key=True)
    session: Mapped[MarketSession | None] = mapped_column(text_enum(MarketSession))
    is_final: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    revision: Mapped[int] = mapped_column(Integer, server_default=text("1"))


class BarRevision(_BarColumns, Base):
    """Previous versions of md.bars rows, written by trigger on value change."""

    __tablename__ = "bar_revisions"
    __table_args__ = (
        Index(
            "ix_bar_revisions_bar_key",
            "instrument_id",
            "source",
            "interval",
            "adjustment",
            "bar_start_ts",
        ),
        {"schema": SCHEMA},
    )

    revision_id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    instrument_id: Mapped[int] = instrument_fk()
    source: Mapped[str] = source_fk()
    interval: Mapped[Interval] = mapped_column(text_enum(Interval))
    adjustment: Mapped[PriceAdjustment] = mapped_column(text_enum(PriceAdjustment))
    bar_start_ts: Mapped[datetime]
    revision: Mapped[int] = mapped_column(Integer)
    is_final: Mapped[bool] = mapped_column(Boolean)
    source_ts: Mapped[datetime]
    received_at: Mapped[datetime]
    quality_status: Mapped[QualityStatus] = mapped_column(text_enum(QualityStatus))
    raw_ref_id: Mapped[int | None] = mapped_column(BigInteger)
    replaced_at: Mapped[datetime] = mapped_column(server_default=func.now())
