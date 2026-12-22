"""SYNTHETIC Cboe delayed-quote responses, shaped like the real
`cdn-api.cboe.com/api/global/delayed_quotes/options/{symbol}.json` payload (sample read
2026-12-19). Every contract code, price and size below is FABRICATED (ticker "ZZTEST") and must
never be mistaken for real market data or written to a production table."""

from __future__ import annotations

from typing import Any

ACCESS_DENIED_XML = '<?xml version="1.0" encoding="UTF-8"?>\n<Error><Code>AccessDenied</Code>' \
                    "<Message>Access Denied</Message></Error>"  # fmt: skip


def options_payload(symbol: str = "ZZTEST") -> dict[str, Any]:
    return {
        "timestamp": "2026-12-19 01:04:50",
        "symbol": symbol,
        "data": {
            "symbol": symbol,
            "security_type": "stock",
            "exchange_id": 2,
            "current_price": 100.0,
            "last_trade_time": "2026-12-18T16:00:00",
            "options": [
                {
                    "option": f"{symbol}261218C00100000",
                    "bid": 5.1,
                    "bid_size": 10.0,
                    "ask": 5.3,
                    "ask_size": 8.0,
                    "iv": 0.21,
                    "open_interest": 150.0,
                    "volume": 12.0,
                    "delta": 0.55,
                    "gamma": 0.02,
                    "vega": 0.1,
                    "theta": -0.05,
                    "rho": 0.01,
                    "last_trade_price": 5.2,
                    "last_trade_time": "2026-12-18T15:45:03",
                },
                {
                    "option": f"{symbol}261218P00100000",
                    "bid": 4.8,
                    "bid_size": 5.0,
                    "ask": 5.0,
                    "ask_size": 6.0,
                    "iv": 0.24,
                    "open_interest": 90.0,
                    "volume": 3.0,
                    "delta": -0.45,
                    "gamma": 0.02,
                    "vega": 0.1,
                    "theta": -0.04,
                    "rho": -0.01,
                    "last_trade_price": 4.9,
                    "last_trade_time": None,  # never traded today
                },
                {
                    # non-alphabetic root prefix (adjusted contract), like real "B1SPY..." codes
                    "option": f"B1{symbol}261218C00105000",
                    "bid": 0.0,
                    "bid_size": 0.0,
                    "ask": 0.01,
                    "ask_size": 2.0,
                    "iv": 0.0,
                    "open_interest": 0.0,
                    "volume": 0.0,
                    "last_trade_price": 0.0,
                    "last_trade_time": None,
                },
                {
                    # a later expiry, to exercise expirations_available / the expiry filter
                    "option": f"{symbol}270115C00100000",
                    "bid": 6.0,
                    "bid_size": 1.0,
                    "ask": 6.4,
                    "ask_size": 1.0,
                    "iv": 0.22,
                    "open_interest": 20.0,
                    "volume": 1.0,
                    "last_trade_price": 6.2,
                    "last_trade_time": "2026-12-18T14:00:00",
                },
            ],
        },
    }


def quotes_only_payload(symbol: str = "ZZTEST") -> dict[str, Any]:
    """`data.options` missing entirely - not the options endpoint's shape."""
    return {
        "timestamp": "2026-12-19 01:05:00",
        "symbol": symbol,
        "data": {"symbol": symbol, "security_type": "stock", "current_price": 100.0},
    }
