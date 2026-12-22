"""Finnhub (2026-12-19, from the docs; not yet LIVE_VERIFIED).

Free plan: 60 calls / minute, US real-time quote. Daily candles (/stock/candle) are a paid
endpoint, so daily_bars() raises NotSupportedError without sending anything. Auth header
"X-Finnhub-Token: <key>" (never in a URL).
  GET https://finnhub.io/api/v1/quote?symbol= -> {"c" current, "h", "l", "o", "pc" previous close,
      "t" epoch s, "d", "dp"}. An unknown symbol returns all zeros with t = 0.
Without FINNHUB_API_KEY nothing is sent."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from pqp.core.config import Settings
from pqp.core.errors import MissingCredentialsError
from pqp.market_data.http_client import JsonHttpClient
from pqp.market_data.providers.config import RateLimit, RetryPolicy
from pqp.market_data.providers.errors import (
    DataFormatError,
    NotSupportedError,
    SymbolNotFoundError,
)

CODE = "finnhub"
BASE = "https://finnhub.io/api/v1"
RETRY = RetryPolicy(max_attempts=3)
LIMITS = (RateLimit(calls=60, per_seconds=60),)


@dataclass(frozen=True)
class Quote:
    source: str
    symbol: str
    price: Decimal | None
    as_of: datetime | None
    delayed: bool
    received_at: datetime


def _d(v: Any) -> Decimal | None:
    try:
        return Decimal(str(v)) if v is not None else None
    except InvalidOperation:
        return None


def parse_quote(symbol: str, payload: Any, received_at: datetime) -> Quote:
    if not isinstance(payload, dict) or "c" not in payload:
        raise DataFormatError(CODE, f"{symbol}: quote without 'c'")
    if not payload.get("t"):
        raise SymbolNotFoundError(CODE, f"{symbol}: empty quote (unknown symbol)")
    return Quote(CODE, symbol, _d(payload["c"]), datetime.fromtimestamp(int(payload["t"]), UTC),
                 False, received_at)  # fmt: skip


class FinnhubProvider:
    code = CODE

    def __init__(self, settings: Settings, *,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:  # fmt: skip
        self.settings = settings
        self._transport = transport
        self._http: JsonHttpClient | None = None

    def _client(self) -> JsonHttpClient:
        k = self.settings.finnhub_api_key
        if k is None or not k.get_secret_value():
            raise MissingCredentialsError("Finnhub", ["FINNHUB_API_KEY"])
        if self._http is None:
            self._http = JsonHttpClient(
                CODE,
                transport=self._transport,
                retry=RETRY,
                limits=LIMITS,
                headers={"X-Finnhub-Token": k.get_secret_value()},
            )
        return self._http

    async def daily_bars(self, symbol: str, start: date, end: date) -> list[Any]:
        raise NotSupportedError(CODE, "daily candles are not in the free plan")

    async def quote(self, symbol: str) -> Quote | None:
        payload, raw = await self._client().get_json(f"{BASE}/quote", "quote", {"symbol": symbol})
        return parse_quote(symbol, payload, raw.received_at)
