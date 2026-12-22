"""Tiingo end-of-day (free Starter plan: 500 symbols / month, 50 requests / hour, 1,000 / day,
internal use only; 2026-12-19). Documented: https://api.tiingo.com/tiingo/daily/<ticker>/prices?
startDate=&endDate=, metadata /tiingo/daily/<ticker>; auth header "Authorization: Token <key>"
(the key never appears in a URL or raw envelope). Fields: date, open, high, low, close, volume,
adjOpen..adjClose, adjVolume, divCash, splitFactor. EOD only (published ~17:30 ET, corrected until
20:00 ET) - never real time. Without TIINGO_API_KEY nothing is sent."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from pqp.core.config import Settings
from pqp.core.errors import MissingCredentialsError
from pqp.market_data.http_client import JsonHttpClient
from pqp.market_data.providers.config import RetryPolicy
from pqp.market_data.providers.errors import DataFormatError

RETRY = RetryPolicy(max_attempts=3)  # backoff between attempts; 429 honours Retry-After
CODE = "tiingo"
BASE = "https://api.tiingo.com/tiingo/daily"


@dataclass(frozen=True)
class EodBar:
    symbol: str
    session_date: date
    open: Decimal | None
    high: Decimal | None
    low: Decimal | None
    close: Decimal | None
    volume: Decimal | None
    adj_close: Decimal | None
    div_cash: Decimal | None
    split_factor: Decimal | None
    received_at: datetime


def _d(v: Any) -> Decimal | None:
    try:
        return Decimal(str(v)) if v is not None else None
    except InvalidOperation:
        return None


def parse(symbol: str, payload: Any, received_at: datetime) -> list[EodBar]:
    if not isinstance(payload, list):
        raise DataFormatError(CODE, f"{symbol}: expected a list of daily rows")
    out = []
    for r in payload:
        try:
            d = date.fromisoformat(str(r["date"])[:10])
        except (KeyError, ValueError):
            raise DataFormatError(CODE, f"{symbol}: row without a date") from None
        out.append(EodBar(symbol, d, _d(r.get("open")), _d(r.get("high")), _d(r.get("low")),
                          _d(r.get("close")), _d(r.get("volume")), _d(r.get("adjClose")),
                          _d(r.get("divCash")), _d(r.get("splitFactor")), received_at))  # fmt: skip
    return out


class TiingoProvider:
    code = CODE

    def __init__(self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None,
                 clock: Callable[[], datetime] | None = None) -> None:  # fmt: skip
        self.settings = settings
        self._clock = clock or (lambda: datetime.now(UTC))
        self._transport = transport
        self._http: JsonHttpClient | None = None

    def _client(self) -> JsonHttpClient:
        k = self.settings.tiingo_api_key
        if k is None or not k.get_secret_value():
            raise MissingCredentialsError("Tiingo", ["TIINGO_API_KEY"])
        if self._http is None:
            self._http = JsonHttpClient(
                CODE,
                transport=self._transport,
                retry=RETRY,
                headers={
                    "Authorization": f"Token {k.get_secret_value()}",
                    "Content-Type": "application/json",
                },
            )
        return self._http

    async def eod(self, symbol: str, start: date, end: date) -> list[EodBar]:
        payload, raw = await self._client().get_json(
            f"{BASE}/{symbol}/prices", "daily/prices",
            {"startDate": start.isoformat(), "endDate": end.isoformat()})  # fmt: skip
        return parse(symbol, payload, raw.received_at)
