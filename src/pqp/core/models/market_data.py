"""Normalized market data: Quote, Trade, Bar, OrderBook, CorporateAction.

Every field a vendor may omit is optional. Models validate structure (types, timezones),
not plausibility: a negative price or crossed book is kept and flagged by the quality
module rather than rejected here.
"""

from datetime import date
from decimal import Decimal
from typing import Any

from pydantic import Field

from pqp.core.enums import CorporateActionType, Interval, MarketSession, PriceAdjustment
from pqp.core.models.base import DomainModel, SourcedRecord, UtcDatetime


class Quote(SourcedRecord):
    """Top-of-book / last-price snapshot. For indices, prices are index points and the
    traded fields (bid/ask/volume) are normally absent."""

    session: MarketSession | None = None
    last_price: Decimal | None = None
    open: Decimal | None = None
    high: Decimal | None = None
    low: Decimal | None = None
    prev_close: Decimal | None = None
    bid: Decimal | None = None
    bid_size: Decimal | None = None
    ask: Decimal | None = None
    ask_size: Decimal | None = None
    volume: Decimal | None = None  # cumulative for the session
    turnover: Decimal | None = None
    change: Decimal | None = None
    change_pct: Decimal | None = None

    @property
    def spread(self) -> Decimal | None:
        if self.bid is None or self.ask is None:
            return None
        return self.ask - self.bid

    @property
    def mid(self) -> Decimal | None:
        if self.bid is None or self.ask is None:
            return None
        return (self.bid + self.ask) / 2


class Trade(SourcedRecord):
    """A single print. `source_ts` is the execution time reported by the source."""

    price: Decimal
    size: Decimal | None = None
    session: MarketSession | None = None
    vendor_trade_id: str | None = Field(default=None, max_length=64)
    venue: str | None = Field(default=None, max_length=10)  # MIC where reported
    conditions: tuple[str, ...] = ()


class Bar(SourcedRecord):
    """OHLCV bar labelled by `bar_start_ts` (pqp.calendar convention); `source_ts` keeps the
    vendor's own label. Prices are as delivered; `adjustment` records how."""

    interval: Interval
    bar_start_ts: UtcDatetime
    adjustment: PriceAdjustment = PriceAdjustment.NONE
    session: MarketSession | None = None
    open: Decimal | None = None
    high: Decimal | None = None
    low: Decimal | None = None
    close: Decimal | None = None
    volume: Decimal | None = None
    turnover: Decimal | None = None
    vwap: Decimal | None = None
    trade_count: int | None = None
    is_final: bool = True


class BookLevel(DomainModel):
    price: Decimal
    size: Decimal | None = None
    order_count: int | None = None


class OrderBook(SourcedRecord):
    """Depth snapshot. Levels are ordered best first: bids descending, asks ascending."""

    bids: tuple[BookLevel, ...] = ()
    asks: tuple[BookLevel, ...] = ()

    @property
    def depth(self) -> int:
        return max(len(self.bids), len(self.asks))

    @property
    def best_bid(self) -> BookLevel | None:
        return self.bids[0] if self.bids else None

    @property
    def best_ask(self) -> BookLevel | None:
        return self.asks[0] if self.asks else None

    @property
    def spread(self) -> Decimal | None:
        if self.best_bid is None or self.best_ask is None:
            return None
        return self.best_ask.price - self.best_bid.price

    @property
    def is_crossed(self) -> bool:
        spread = self.spread
        return spread is not None and spread < 0


class CorporateAction(SourcedRecord):
    """Split / dividend / spin-off etc. Bars stay unadjusted; adjustments derive from these.
    `source_ts` is the vendor's announcement or record timestamp."""

    action_type: CorporateActionType
    ex_date: date
    record_date: date | None = None
    pay_date: date | None = None
    announced_on: date | None = None
    split_ratio: Decimal | None = None  # new shares per old share
    cash_amount: Decimal | None = None
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    details: dict[str, Any] = Field(default_factory=dict)
