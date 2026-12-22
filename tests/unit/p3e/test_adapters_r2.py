"""Phase 3C-R2 adapters without network (2026-12-12): Yahoo quote snapshots never pose the
receipt time as an event time; Kalshi probabilities are price-implied and refused on a crossed
book; option-chain trade times without a zone are never guessed. SYNTHETIC payloads."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, ClassVar

import pandas as pd
from pydantic import SecretStr

from pqp.core.config import Settings
from pqp.core.enums import AssetType, VerificationStatus
from pqp.market_data.providers.base import FeedType, SymbolRef, TimestampBasis
from pqp.market_data.providers.kalshi import parse_market
from pqp.market_data.providers.yahoo import YahooMarketSource

NOW = datetime(2026, 12, 12, 16, tzinfo=UTC)


class FakeTicker:
    fast_info: ClassVar[dict[str, Any]] = {
        "lastPrice": 190.5, "open": 189.0, "dayHigh": 191.0, "dayLow": 188.5,
                 "lastVolume": 1000, "previousClose": 189.2, "currency": "USD",
                 "exchange": "NMS"}  # fmt: skip
    options = ("2026-12-19",)

    def option_chain(self, expiry: str) -> Any:
        aware = pd.Timestamp("2026-12-12 15:59:00", tz="UTC")
        naive = pd.Timestamp("2026-12-12 15:58:00")
        frame = pd.DataFrame([{"contractSymbol": "X C", "strike": 190.0, "lastPrice": 2.0,
                               "bid": 1.9, "ask": 2.1, "volume": 5, "openInterest": 10,
                               "impliedVolatility": 0.2, "lastTradeDate": aware,
                               "currency": "USD"},
                              {"contractSymbol": "X C2", "strike": 195.0, "lastPrice": None,
                               "bid": None, "ask": None, "volume": None, "openInterest": None,
                               "impliedVolatility": None, "lastTradeDate": naive,
                               "currency": "USD"}])  # fmt: skip

        class Chain:
            calls, puts = frame, frame.iloc[0:0]

        return Chain()


def src() -> YahooMarketSource:
    s = Settings(_env_file=None, fmp_api_key=SecretStr(""))  # type: ignore[call-arg]
    return YahooMarketSource(s, ticker_factory=lambda sym: FakeTicker(), clock=lambda: NOW)


def test_yahoo_quotes_carry_receipt_time_only_and_unknown_feed() -> None:
    ref = SymbolRef(instrument_id=1, vendor_symbol="AAPL", asset_type=AssetType.STOCK,
                    verification=VerificationStatus.UNVERIFIED)  # fmt: skip
    (obs,) = asyncio.run(src().get_quotes((ref,))).observations
    assert obs.timestamp_basis is TimestampBasis.RECEIVED and obs.feed is FeedType.UNKNOWN
    assert obs.latency is None and obs.quote.last_price == Decimal("190.5")


def test_option_chain_keeps_missing_values_and_never_guesses_a_zone() -> None:
    chain = asyncio.run(src().get_option_chain("AAPL"))
    a, b = chain.contracts
    assert a.last_trade_at == datetime(2026, 12, 12, 15, 59, tzinfo=UTC)
    assert b.last_trade_at is None and b.bid is None and b.implied_volatility is None


def test_kalshi_probability_is_price_implied_and_refused_on_a_crossed_book() -> None:
    m = parse_market({"ticker": "K", "yes_bid_dollars": "0.41", "yes_ask_dollars": "0.43",
                      "updated_time": "2026-12-12T15:58:00Z"}, NOW)  # fmt: skip
    assert m.implied_probability == Decimal("0.42") and "PRICE_IMPLIED_NOT_FORECAST" in m.flags
    crossed = parse_market({"ticker": "K2", "yes_bid_dollars": "0.60", "yes_ask_dollars": "0.40"},
                           NOW)  # fmt: skip
    assert crossed.implied_probability is None
    assert {"CROSSED_BOOK", "EVENT_TIME_UNKNOWN"} <= set(crossed.flags)


def test_kalshi_adapter_has_no_trading_or_account_paths() -> None:
    import inspect

    from pqp.market_data.providers import kalshi

    text = inspect.getsource(kalshi).lower()
    text = text.replace("no order, portfolio, balance or account method", "")  # the docstring
    for word in ("portfolio", "/orders", "balance", "create_order", "cancel_order", "amend"):
        assert word not in text, word
    allowed = {
        "events",
        "markets",
        "markets/{ticker}",
        "markets/{ticker}/orderbook",
        "series/{series}/markets/{ticker}/candlesticks",
    }  # MI-5B: read-only history
    assert allowed == kalshi.READ_ONLY_PATHS
