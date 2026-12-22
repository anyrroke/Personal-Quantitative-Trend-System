"""Massive (formerly Polygon.io) stocks REST (free Basic plan: END-OF-DAY data, 2 years of history;
calls / minute not stated in the docs read; 2026-12-19). Documented: https://api.massive.com
/v2/aggs/ticker/{t}/range/{multiplier}/{timespan}/{from}/{to}?adjusted=&sort=&limit= -> results[]
o,h,l,c,v,vw,n,t (Unix ms bar start); /v3/reference/tickers/{t}; /v1/marketstatus/now. Auth header
"Authorization: Bearer <key>" (never in a URL). Basic-plan bars are EOD / delayed - never labelled
real time. Without MASSIVE_API_KEY nothing is sent."""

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
from pqp.market_data.providers.errors import DataFormatError, PermissionDeniedError

RETRY = RetryPolicy(max_attempts=3)  # backoff between attempts; 429 honours Retry-After
CODE = "massive"
BASE = "https://api.massive.com"


@dataclass(frozen=True)
class AggBar:
    symbol: str
    start: datetime  # bar start (Unix ms from the vendor, UTC)
    open: Decimal | None
    high: Decimal | None
    low: Decimal | None
    close: Decimal | None
    volume: Decimal | None
    vwap: Decimal | None
    trades: int | None
    received_at: datetime


def _d(v: Any) -> Decimal | None:
    try:
        return Decimal(str(v)) if v is not None else None
    except InvalidOperation:
        return None


def parse_aggs(symbol: str, payload: Any, received_at: datetime) -> list[AggBar]:
    if not isinstance(payload, dict):
        raise DataFormatError(CODE, "response is not a JSON object")
    status = str(payload.get("status", ""))
    if status in ("ERROR", "NOT_AUTHORIZED"):
        raise PermissionDeniedError(CODE, f"{status}: {str(payload.get('message', ''))[:160]}")
    out = []
    for r in payload.get("results") or []:
        t = r.get("t")
        if not isinstance(t, (int, float)):
            raise DataFormatError(CODE, f"{symbol}: bar without a millisecond timestamp")
        out.append(AggBar(symbol, datetime.fromtimestamp(t / 1000, UTC), _d(r.get("o")),
                          _d(r.get("h")), _d(r.get("l")), _d(r.get("c")), _d(r.get("v")),
                          _d(r.get("vw")), r.get("n"), received_at))  # fmt: skip
    return out


class MassiveProvider:
    code = CODE

    def __init__(self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None,
                 clock: Callable[[], datetime] | None = None) -> None:  # fmt: skip
        self.settings = settings
        self._clock = clock or (lambda: datetime.now(UTC))
        self._transport = transport
        self._http: JsonHttpClient | None = None

    def _client(self) -> JsonHttpClient:
        k = self.settings.massive_api_key
        if k is None or not k.get_secret_value():
            raise MissingCredentialsError("Massive", ["MASSIVE_API_KEY"])
        if self._http is None:
            self._http = JsonHttpClient(
                CODE,
                transport=self._transport,
                retry=RETRY,
                headers={"Authorization": f"Bearer {k.get_secret_value()}"},
            )
        return self._http

    async def daily(self, symbol: str, start: date, end: date) -> list[AggBar]:
        payload, raw = await self._client().get_json(
            f"{BASE}/v2/aggs/ticker/{symbol}/range/1/day/{start}/{end}", "v2/aggs",
            {"adjusted": "true", "sort": "asc", "limit": 5000})  # fmt: skip
        return parse_aggs(symbol, payload, raw.received_at)

    async def market_status(self) -> dict[str, Any]:
        payload, _ = await self._client().get_json(f"{BASE}/v1/marketstatus/now", "marketstatus")
        if not isinstance(payload, dict):
            raise DataFormatError(CODE, "market status is not an object")
        return payload
