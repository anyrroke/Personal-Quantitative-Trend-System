"""Alpaca market data v2 (2026-12-19, from the docs; not yet LIVE_VERIFIED). Data only: no
trading endpoint is ever called.

Free Basic plan: real-time IEX; SIP (consolidated) history only when the request ends more than
15 minutes ago. Auth headers "APCA-API-KEY-ID" / "APCA-API-SECRET-KEY" (never in a URL).
  GET https://data.alpaca.markets/v2/stocks/{sym}/bars?timeframe=1Day&start=&end=&adjustment=split
      &feed=sip|iex&limit=&page_token= -> {"bars": [{"t" RFC 3339, "o", "h", "l", "c", "v", "n",
      "vw"}], "next_page_token"}
  GET /v2/stocks/{sym}/trades/latest?feed=iex -> {"trade": {"t", "p", "s", ...}}
Daily bars ask for SIP first and fall back to IEX when the plan refuses (HTTP 403); IEX volume is
only the IEX share, so those bars are labelled volume_basis="iex".
Without ALPACA_API_KEY_ID / ALPACA_API_SECRET nothing is sent."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from pqp.core.config import Settings
from pqp.core.errors import MissingCredentialsError
from pqp.market_data.http_client import JsonHttpClient
from pqp.market_data.providers.config import RateLimit, RetryPolicy
from pqp.market_data.providers.errors import DataFormatError, PermissionDeniedError

CODE = "alpaca"
BASE = "https://data.alpaca.markets/v2/stocks"
RETRY = RetryPolicy(max_attempts=3)
LIMITS = (RateLimit(calls=200, per_seconds=60),)
NY = ZoneInfo("America/New_York")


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
        return Decimal(str(v)) if v is not None else None
    except InvalidOperation:
        return None


def _ts(v: Any) -> datetime:
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        raise DataFormatError(CODE, f"bad timestamp {v!r}") from None


def parse_bars(symbol: str, payload: Any, feed: str, received_at: datetime) -> list[DailyBar]:
    if not isinstance(payload, dict):
        raise DataFormatError(CODE, f"{symbol}: response is not an object")
    out = []
    for r in payload.get("bars") or []:
        d = _ts(r.get("t")).astimezone(NY).date()
        out.append(DailyBar(CODE, symbol, d, _d(r.get("o")), _d(r.get("h")), _d(r.get("l")),
                            _d(r.get("c")), _d(r.get("v")), "split",
                            "consolidated" if feed == "sip" else "iex", received_at))  # fmt: skip
    return out


class AlpacaProvider:
    code = CODE

    def __init__(self, settings: Settings, *,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:  # fmt: skip
        self.settings = settings
        self._transport = transport
        self._http: JsonHttpClient | None = None

    def _client(self) -> JsonHttpClient:
        if missing := self.settings.missing("alpaca_api_key_id", "alpaca_api_secret"):
            raise MissingCredentialsError("Alpaca", missing)
        if self._http is None:
            kid, sec = self.settings.alpaca_api_key_id, self.settings.alpaca_api_secret
            assert kid is not None and sec is not None
            self._http = JsonHttpClient(
                CODE, transport=self._transport, retry=RETRY, limits=LIMITS,
                headers={"APCA-API-KEY-ID": kid.get_secret_value(),
                         "APCA-API-SECRET-KEY": sec.get_secret_value()},
            )  # fmt: skip
        return self._http

    async def _bars(self, symbol: str, start: date, end: date, feed: str) -> list[DailyBar]:
        out: list[DailyBar] = []
        token: str | None = None
        while True:
            params: dict[str, Any] = {"timeframe": "1Day", "start": start.isoformat(),
                                      "end": end.isoformat(), "adjustment": "split",
                                      "feed": feed, "limit": 10000}  # fmt: skip
            if token:
                params["page_token"] = token
            payload, raw = await self._client().get_json(f"{BASE}/{symbol}/bars", "bars", params)
            out += parse_bars(symbol, payload, feed, raw.received_at)
            token = payload.get("next_page_token") if isinstance(payload, dict) else None
            if not token:
                return out

    async def daily_bars(self, symbol: str, start: date, end: date) -> list[DailyBar]:
        try:
            return await self._bars(symbol, start, end, "sip")
        except PermissionDeniedError:  # the plan refuses recent SIP data
            return await self._bars(symbol, start, end, "iex")

    async def quote(self, symbol: str) -> Quote | None:
        payload, raw = await self._client().get_json(
            f"{BASE}/{symbol}/trades/latest", "trades/latest", {"feed": "iex"}
        )
        trade = payload.get("trade") if isinstance(payload, dict) else None
        if not isinstance(trade, dict):
            return None
        return Quote(CODE, symbol, _d(trade.get("p")), _ts(trade.get("t")), False, raw.received_at)
