"""`curated` schema: best value per key, selected by priority + quality. Rebuildable."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import BigInteger, ForeignKey, Numeric, SmallInteger, func, text
from sqlalchemy.orm import Mapped, mapped_column

from pqp.core.enums import Interval, MarketSession
from pqp.storage.models.base import QUANTITY, Base, source_fk, text_enum

SCHEMA = "curated"


class CuratedBar(Base):
    """Unadjusted bars; adjusted series are derived from ref.corporate_actions."""

    __tablename__ = "bars"
    __table_args__ = {"schema": SCHEMA}  # noqa: RUF012

    instrument_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("ref.instruments.instrument_id"), primary_key=True
    )
    interval: Mapped[Interval] = mapped_column(text_enum(Interval), primary_key=True)
    bar_start_ts: Mapped[datetime] = mapped_column(primary_key=True)
    session: Mapped[MarketSession | None] = mapped_column(text_enum(MarketSession))
    open: Mapped[Decimal | None]
    high: Mapped[Decimal | None]
    low: Mapped[Decimal | None]
    close: Mapped[Decimal | None]
    volume: Mapped[Decimal | None] = mapped_column(QUANTITY)
    vwap: Mapped[Decimal | None]
    selected_source: Mapped[str] = source_fk()
    quality_score: Mapped[int | None] = mapped_column(SmallInteger)
    # Candidates considered and why this one won.
    selection: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    built_at: Mapped[datetime] = mapped_column(server_default=func.now())


class LatestQuote(Base):
    __tablename__ = "latest_quotes"
    __table_args__ = {"schema": SCHEMA}  # noqa: RUF012

    instrument_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("ref.instruments.instrument_id"), primary_key=True
    )
    selected_source: Mapped[str] = source_fk()
    source_ts: Mapped[datetime]
    received_at: Mapped[datetime]
    session: Mapped[MarketSession | None] = mapped_column(text_enum(MarketSession))
    last_price: Mapped[Decimal | None]
    bid: Mapped[Decimal | None]
    ask: Mapped[Decimal | None]
    volume: Mapped[Decimal | None] = mapped_column(QUANTITY)
    change_pct: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    quality_score: Mapped[int | None] = mapped_column(SmallInteger)
    selection: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    built_at: Mapped[datetime] = mapped_column(server_default=func.now())
