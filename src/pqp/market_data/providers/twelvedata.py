"""Twelve Data (2026-12-19, from the docs; not yet LIVE_VERIFIED).

Free Basic plan: 800 API credits / day, 8 / minute. Auth header "Authorization: apikey <key>"
(never in a URL). Documented:
  GET https://api.twelvedata.com/time_series?symbol=&interval=1day&start_date=&end_date=
      &order=ASC&adjust=splits -> {"meta": {...}, "values": [{"datetime", "open", "high", "low",
      "close", "volume"}], "status": "ok"}  (all values are strings)
  GET /quote?symbol= -> {"symbol", "close", "timestamp" (epoch s of the latest bar), ...}
Errors come as {"status": "error", "code": 400|401|403|404|429, "message": ...}, sometimes with
HTTP 200. Without TWELVEDATA_API_KEY nothing is sent."""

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
    AuthenticationError,
    DataFormatError,
    PermissionDeniedError,
    RateLimitedError,
    SymbolNotFoundError,
)

CODE = "twelvedata"
BASE = "https://api.twelvedata.com"
RETRY = RetryPolicy(max_attempts=2)
LIMITS = (RateLimit(calls=8, per_seconds=60),)


@dataclass(frozen=True)
class DailyBar:
    source: str
    symbol: str
    session_date: date
    open: Decimal | None
    high: Decimal | None
    low: Decimal | None
    close: Decimal | None
    volume: Decimal | None
    adjustment: str
    volume_basis: str
    received_at: datetime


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
        return Decimal(str(v)) if v not in (None, "") else None
    except InvalidOperation:
        return None


def check_errors(payload: Any) -> None:
    if not isinstance(payload, dict):
        raise DataFormatError(CODE, "response is not a JSON object")
    if payload.get("status") != "error":
        return
    code, msg = payload.get("code"), str(payload.get("message", ""))[:200]
    if code == 429:
        raise RateLimitedError(CODE, msg)
    if code == 401:
        raise AuthenticationError(CODE, msg)
    if code == 403:
        raise PermissionDeniedError(CODE, msg)
    if code in (400, 404):
        raise SymbolNotFoundError(CODE, msg)
    raise DataFormatError(CODE, f"error {code}: {msg}")


def parse_series(symbol: str, payload: Any, received_at: datetime) -> list[DailyBar]:
    check_errors(payload)
    values = payload.get("values")
    if not isinstance(values, list):
        raise DataFormatError(CODE, f"{symbol}: no 'values' list")
    out = []
    for r in values:
        try:
            d = date.fromisoformat(str(r["datetime"])[:10])
        except (KeyError, ValueError):
            raise DataFormatError(CODE, f"{symbol}: value without a datetime") from None
        out.append(DailyBar(CODE, symbol, d, _d(r.get("open")), _d(r.get("high")),
                            _d(r.get("low")), _d(r.get("close")), _d(r.get("volume")),
                            "split", "consolidated", received_at))  # fmt: skip
    return sorted(out, key=lambda b: b.session_date)


def parse_quote(symbol: str, payload: Any, received_at: datetime) -> Quote | None:
    check_errors(payload)
    ts = payload.get("timestamp")
    as_of = datetime.fromtimestamp(int(ts), UTC) if ts else None
    return Quote(CODE, str(payload.get("symbol", symbol)), _d(payload.get("close")), as_of, True,
                 received_at)  # fmt: skip


class TwelveDataProvider:
    code = CODE

    def __init__(self, settings: Settings, *,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:  # fmt: skip
        self.settings = settings
        self._transport = transport
        self._http: JsonHttpClient | None = None

    def _client(self) -> JsonHttpClient:
        k = self.settings.twelvedata_api_key
        if k is None or not k.get_secret_value():
            raise MissingCredentialsError("Twelve Data", ["TWELVEDATA_API_KEY"])
        if self._http is None:
            self._http = JsonHttpClient(
                CODE,
                transport=self._transport,
                retry=RETRY,
                limits=LIMITS,
                headers={"Authorization": f"apikey {k.get_secret_value()}"},
            )
        return self._http

    async def daily_bars(self, symbol: str, start: date, end: date) -> list[DailyBar]:
        payload, raw = await self._client().get_json(f"{BASE}/time_series", "time_series", {
            "symbol": symbol, "interval": "1day", "start_date": start.isoformat(),
            "end_date": end.isoformat(), "order": "ASC", "adjust": "splits"})  # fmt: skip
        # end_date is exclusive on Twelve Data; the filter keeps the same [start, end] contract
        return [b for b in parse_series(symbol, payload, raw.received_at)
                if start <= b.session_date <= end]  # fmt: skip

    async def quote(self, symbol: str) -> Quote | None:
        payload, raw = await self._client().get_json(f"{BASE}/quote", "quote", {"symbol": symbol})
        return parse_quote(symbol, payload, raw.received_at)
