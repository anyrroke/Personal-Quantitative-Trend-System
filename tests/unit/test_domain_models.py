"""Vendor-neutral market data models. All values below are hand-made test inputs."""

from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError
from sqlalchemy import Table

from pqp.core.enums import CorporateActionType, Interval, MarketSession, PriceAdjustment
from pqp.core.models import (
    Bar,
    BookLevel,
    CorporateAction,
    OrderBook,
    Quote,
    Trade,
    TradingSession,
)
from pqp.storage.models import Base

T0 = datetime(2026, 11, 5, 14, 30, tzinfo=UTC)
BASE = {"instrument_id": 1, "source": "internal", "source_ts": T0, "received_at": T0}


def test_quote_minimal_and_optional_fields() -> None:
    q = Quote(**BASE)
    assert q.last_price is None and q.bid is None and q.volume is None
    assert q.spread is None and q.mid is None
    assert q.latency == timedelta(0)


def test_quote_index_style_without_bid_ask() -> None:
    # Index levels: points only, no bid/ask/volume.
    q = Quote(**BASE, last_price=Decimal("6012.35"), prev_close=Decimal("5990.10"))
    assert q.bid is None and q.ask is None and q.volume is None


def test_quote_spread_mid_and_latency() -> None:
    q = Quote(
        **{**BASE, "received_at": T0 + timedelta(milliseconds=250)},
        bid=Decimal("10.00"),
        ask=Decimal("10.02"),
    )
    assert q.spread == Decimal("0.02")
    assert q.mid == Decimal("10.01")
    assert q.latency == timedelta(milliseconds=250)


def test_timestamps_must_be_aware_and_become_utc() -> None:
    with pytest.raises(ValidationError):
        Quote(**{**BASE, "source_ts": datetime(2026, 11, 5, 9, 30)})  # noqa: DTZ001
    dubai = datetime(2026, 11, 5, 18, 30, tzinfo=timezone(timedelta(hours=4)))
    q = Quote(**{**BASE, "source_ts": dubai})
    assert q.source_ts == T0 and q.source_ts.tzinfo == UTC


def test_models_are_frozen_and_strict_about_unknown_fields() -> None:
    q = Quote(**BASE)
    with pytest.raises(ValidationError):
        q.last_price = Decimal(1)  # type: ignore[misc]
    with pytest.raises(ValidationError):
        Quote(**BASE, pe_ratio=Decimal(20))  # type: ignore[call-arg]


@pytest.mark.parametrize("source", ["", "Longbridge", "has space", "x" * 33])
def test_source_code_format(source: str) -> None:
    with pytest.raises(ValidationError):
        Quote(**{**BASE, "source": source})


def test_decimal_parsing_keeps_precision() -> None:
    q = Quote(**BASE, last_price="123.456789")  # type: ignore[arg-type]
    assert q.last_price == Decimal("123.456789")


def test_trade() -> None:
    t = Trade(**BASE, price=Decimal("101.5"), size=Decimal(200), conditions=("@", "F"))
    assert t.vendor_trade_id is None and t.conditions == ("@", "F")
    with pytest.raises(ValidationError):
        Trade(**BASE)  # type: ignore[call-arg]  # price is required


def test_bar_defaults() -> None:
    b = Bar(**BASE, interval=Interval.M1, bar_start_ts=T0, close=Decimal(10))
    assert b.adjustment is PriceAdjustment.NONE and b.is_final
    assert b.open is None and b.volume is None


def test_order_book_derived_values() -> None:
    book = OrderBook(
        **BASE,
        bids=(
            BookLevel(price=Decimal("9.99"), size=Decimal(100)),
            BookLevel(price=Decimal("9.98")),
        ),
        asks=(BookLevel(price=Decimal("10.01"), size=Decimal(50), order_count=3),),
    )
    assert book.depth == 2
    assert book.best_bid is not None and book.best_bid.price == Decimal("9.99")
    assert book.spread == Decimal("0.02")
    assert not book.is_crossed


def test_crossed_book_is_kept_not_rejected() -> None:
    book = OrderBook(
        **BASE, bids=(BookLevel(price=Decimal(11)),), asks=(BookLevel(price=Decimal(10)),)
    )
    assert book.is_crossed


def test_empty_order_book() -> None:
    book = OrderBook(**BASE)
    assert book.depth == 0 and book.spread is None and not book.is_crossed


def test_corporate_action() -> None:
    split = CorporateAction(
        **BASE,
        action_type=CorporateActionType.SPLIT,
        ex_date=date(2026, 6, 10),
        split_ratio=Decimal(10),
    )
    assert split.cash_amount is None and split.details == {}
    with pytest.raises(ValidationError):
        CorporateAction(
            **BASE, action_type=CorporateActionType.CASH_DIVIDEND, ex_date=date(2026, 6, 10),
            currency="US",
        )  # fmt: skip


def test_trading_session_extended_bounds() -> None:
    s = TradingSession(
        date(2026, 11, 5), None, T0, T0 + timedelta(hours=6, minutes=30), None, False
    )
    assert s.extended_open == s.regular_open and s.extended_close == s.regular_close


@pytest.mark.parametrize(
    ("model", "table", "renamed"),
    [
        (Quote, "md.quotes", {}),
        (Trade, "md.trades", {}),
        (Bar, "md.bars", {}),
        (OrderBook, "md.order_book_snapshots", {}),
        (CorporateAction, "ref.corporate_actions", {}),
    ],
)
def test_model_fields_have_columns(model: type, table: str, renamed: dict[str, str]) -> None:
    """Domain model fields map 1:1 onto normalized-layer columns."""
    columns = set(Base.metadata.tables[table].c.keys())
    for name in model.model_fields:  # type: ignore[attr-defined]
        assert renamed.get(name, name) in columns, (
            f"{model.__name__}.{name} has no column in {table}"
        )


def test_domain_tables_are_registered() -> None:
    assert isinstance(Base.metadata.tables["md.trades"], Table)
    assert MarketSession.OVERNIGHT.value == "OVERNIGHT"
