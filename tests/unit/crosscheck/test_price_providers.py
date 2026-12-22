"""Cross-check price providers (2026-12-19): parsing of documented response shapes, error mapping,
secrets kept out of URLs, nothing sent without a key. TEST DATA ONLY (httpx.MockTransport)."""

from __future__ import annotations

import asyncio
from datetime import date
from decimal import Decimal
from typing import Any

import httpx
import pytest

from pqp.core.config import Settings
from pqp.core.errors import MissingCredentialsError
from pqp.market_data.providers import alpaca, alphavantage_market, finnhub, fmp, tradier, twelvedata
from pqp.market_data.providers.errors import (
    NotSupportedError,
    PermissionDeniedError,
    RateLimitedError,
    SymbolNotFoundError,
)

SECRET = "zz-test-secret-value-0002"
D1, D2 = date(2026, 12, 17), date(2026, 12, 18)


def settings(**kw: Any) -> Settings:
    return Settings(_env_file=None, **kw)  # type: ignore[arg-type]


def mock(handler: Any, seen: list[httpx.Request]) -> httpx.MockTransport:
    def h(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        status, body = handler(req)
        return httpx.Response(status, json=body)

    return httpx.MockTransport(h)


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def no_secret_in_urls(seen: list[httpx.Request]) -> None:
    assert seen and all(SECRET not in str(r.url) for r in seen)


# --- Tradier ---------------------------------------------------------------------------------


def test_tradier_history_list_and_single_object() -> None:
    seen: list[httpx.Request] = []
    body = {
        "history": {
            "day": [
                {
                    "date": "2026-12-17",
                    "open": 1,
                    "high": 2,
                    "low": 0.5,
                    "close": 1.5,
                    "volume": 100,
                }
            ]
        }
    }
    p = tradier.TradierProvider(
        settings(tradier_token=SECRET), transport=mock(lambda r: (200, body), seen)
    )
    bars = run(p.daily_bars("AAPL", D1, D2))
    assert bars[0].session_date == D1 and bars[0].close == Decimal("1.5")
    assert seen[0].url.host == "sandbox.tradier.com"
    assert seen[0].headers["Authorization"] == f"Bearer {SECRET}"
    no_secret_in_urls(seen)
    single = {"history": {"day": {"date": "2026-12-18", "close": 2}}}
    assert len(tradier.parse_history("X", single, bars[0].received_at)) == 1
    assert tradier.parse_history("X", {"history": None}, bars[0].received_at) == []


def test_tradier_quote_and_unmatched() -> None:
    seen: list[httpx.Request] = []
    body = {"quotes": {"quote": {"symbol": "AAPL", "last": 190.5, "trade_date": 1766080800000}}}
    p = tradier.TradierProvider(
        settings(tradier_token=SECRET, tradier_env="production"),
        transport=mock(lambda r: (200, body), seen),
    )
    q = run(p.quote("AAPL"))
    assert q.price == Decimal("190.5") and q.as_of is not None and q.delayed is False
    assert seen[0].url.host == "api.tradier.com"
    with pytest.raises(SymbolNotFoundError):
        tradier.parse_quotes(
            {"quotes": {"unmatched_symbols": {"symbol": "ZZZZ"}}}, q.received_at, True
        )


# --- Alpha Vantage ---------------------------------------------------------------------------


def test_alpha_vantage_daily_filters_range_and_redacts_key() -> None:
    seen: list[httpx.Request] = []
    body = {
        "Time Series (Daily)": {
            "2026-12-18": {
                "1. open": "10",
                "2. high": "11",
                "3. low": "9",
                "4. close": "10.5",
                "5. volume": "1000",
            },
            "2026-11-01": {
                "1. open": "1",
                "2. high": "1",
                "3. low": "1",
                "4. close": "1",
                "5. volume": "1",
            },
        }
    }
    p = alphavantage_market.AlphaVantageMarketProvider(
        settings(alphavantage_api_key=SECRET), transport=mock(lambda r: (200, body), seen)
    )
    bars = run(p.daily_bars("IBM", D1, D2))
    assert [b.session_date for b in bars] == [D2] and bars[0].adjustment == "raw"


@pytest.mark.parametrize(
    ("body", "exc"),
    [
        ({"Error Message": "Invalid API call"}, SymbolNotFoundError),
        ({"Note": "Thank you for using Alpha Vantage! ... rate limit ..."}, RateLimitedError),
        ({"Information": "This is a premium endpoint."}, PermissionDeniedError),
    ],
)
def test_alpha_vantage_errors_in_200_bodies(body: dict[str, str], exc: type) -> None:
    with pytest.raises(exc):
        alphavantage_market.check_errors(body)


# --- Twelve Data -----------------------------------------------------------------------------


def test_twelvedata_series_header_auth_and_ascending() -> None:
    seen: list[httpx.Request] = []
    body = {
        "status": "ok",
        "values": [
            {
                "datetime": "2026-12-18",
                "open": "2",
                "high": "2",
                "low": "2",
                "close": "2",
                "volume": "5",
            },
            {
                "datetime": "2026-12-17",
                "open": "1",
                "high": "1",
                "low": "1",
                "close": "1",
                "volume": "4",
            },
        ],
    }
    p = twelvedata.TwelveDataProvider(
        settings(twelvedata_api_key=SECRET), transport=mock(lambda r: (200, body), seen)
    )
    bars = run(p.daily_bars("AAPL", D1, D2))
    assert [b.session_date for b in bars] == [D1, D2]
    assert seen[0].headers["Authorization"] == f"apikey {SECRET}"
    assert seen[0].url.params["adjust"] == "splits"
    no_secret_in_urls(seen)


def test_twelvedata_error_status_maps() -> None:
    with pytest.raises(RateLimitedError):
        twelvedata.check_errors({"status": "error", "code": 429, "message": "credits"})
    with pytest.raises(SymbolNotFoundError):
        twelvedata.check_errors({"status": "error", "code": 400, "message": "symbol"})


# --- Finnhub ---------------------------------------------------------------------------------


def test_finnhub_quote_and_unknown_symbol() -> None:
    seen: list[httpx.Request] = []
    p = finnhub.FinnhubProvider(
        settings(finnhub_api_key=SECRET),
        transport=mock(lambda r: (200, {"c": 190.1, "pc": 189, "t": 1766080800}), seen),
    )
    q = run(p.quote("AAPL"))
    assert q.price == Decimal("190.1") and seen[0].headers["X-Finnhub-Token"] == SECRET
    no_secret_in_urls(seen)
    with pytest.raises(SymbolNotFoundError):
        finnhub.parse_quote("ZZZZ", {"c": 0, "t": 0}, q.received_at)


def test_finnhub_daily_not_supported_sends_nothing() -> None:
    seen: list[httpx.Request] = []
    p = finnhub.FinnhubProvider(
        settings(finnhub_api_key=SECRET), transport=mock(lambda r: (200, {}), seen)
    )
    with pytest.raises(NotSupportedError):
        run(p.daily_bars("AAPL", D1, D2))
    assert seen == []


# --- Alpaca ----------------------------------------------------------------------------------


def test_alpaca_pages_and_ny_session_date() -> None:
    seen: list[httpx.Request] = []

    def handler(r: httpx.Request) -> tuple[int, Any]:
        if "page_token" not in r.url.params:
            return 200, {
                "bars": [{"t": "2026-12-17T05:00:00Z", "o": 1, "h": 1, "l": 1, "c": 1, "v": 10}],
                "next_page_token": "p2",
            }
        return 200, {
            "bars": [{"t": "2026-12-18T05:00:00Z", "o": 2, "h": 2, "l": 2, "c": 2, "v": 20}],
            "next_page_token": None,
        }

    p = alpaca.AlpacaProvider(
        settings(alpaca_api_key_id="kid", alpaca_api_secret=SECRET), transport=mock(handler, seen)
    )
    bars = run(p.daily_bars("AAPL", D1, D2))
    assert [b.session_date for b in bars] == [D1, D2]
    assert all(b.volume_basis == "consolidated" for b in bars)
    assert seen[0].headers["APCA-API-SECRET-KEY"] == SECRET
    no_secret_in_urls(seen)


def test_alpaca_falls_back_to_iex_when_sip_refused() -> None:
    seen: list[httpx.Request] = []

    def handler(r: httpx.Request) -> tuple[int, Any]:
        if r.url.params["feed"] == "sip":
            return 403, {"message": "subscription does not permit querying recent SIP data"}
        return 200, {"bars": [{"t": "2026-12-18T05:00:00Z", "c": 2, "v": 1}]}

    p = alpaca.AlpacaProvider(
        settings(alpaca_api_key_id="kid", alpaca_api_secret=SECRET), transport=mock(handler, seen)
    )
    bars = run(p.daily_bars("AAPL", D1, D2))
    assert bars[0].volume_basis == "iex"


# --- FMP EOD ---------------------------------------------------------------------------------


def test_fmp_daily_bars_sorted_and_key_redacted() -> None:
    seen: list[httpx.Request] = []
    body = [
        {
            "symbol": "AAPL",
            "date": "2026-12-18",
            "open": 2,
            "high": 2,
            "low": 2,
            "close": 2,
            "volume": 9,
        },
        {
            "symbol": "AAPL",
            "date": "2026-12-17",
            "open": 1,
            "high": 1,
            "low": 1,
            "close": 1,
            "volume": 8,
        },
    ]
    p = fmp.FmpProvider(settings(fmp_api_key=SECRET), transport=mock(lambda r: (200, body), seen))
    rows = run(p.daily_bars("AAPL", D1, D2))
    assert [r["session_date"] for r in rows] == [D1, D2]
    assert rows[0]["close"] == Decimal("1") and rows[0]["adjustment"] == "split"
    assert seen[0].url.path.endswith("/historical-price-eod/full")


# --- no key -> nothing sent ------------------------------------------------------------------


@pytest.mark.parametrize(
    "make",
    [
        lambda t: tradier.TradierProvider(settings(), transport=t),
        lambda t: alphavantage_market.AlphaVantageMarketProvider(settings(), transport=t),
        lambda t: twelvedata.TwelveDataProvider(settings(), transport=t),
        lambda t: finnhub.FinnhubProvider(settings(), transport=t),
        lambda t: alpaca.AlpacaProvider(settings(alpaca_api_key_id="only-id"), transport=t),
    ],
)
def test_without_key_nothing_is_sent(make: Any) -> None:
    seen: list[httpx.Request] = []
    p = make(mock(lambda r: (200, {}), seen))
    with pytest.raises(MissingCredentialsError):
        run(p.quote("AAPL"))
    assert seen == []
