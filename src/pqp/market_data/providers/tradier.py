"""Tradier market data (2026-12-19, from the docs; not yet LIVE_VERIFIED).

Free access: a developer sandbox token (https://sandbox.tradier.com/v1, quotes delayed 15 min) or a
brokerage account token (https://api.tradier.com/v1). Auth header "Authorization: Bearer <token>",
"Accept: application/json"; the token never appears in a URL or raw envelope.
Documented: GET /markets/quotes?symbols=  -> {"quotes": {"quote": {...} | [...]}}
            GET /markets/history?symbol=&interval=daily&start=&end= -> {"history": {"day": [...]}}
A single row comes back as an object instead of a list; "history": null means no rows. The
adjustment basis of /markets/history is not stated in the docs, so bars are labelled "unknown".
Without TRADIER_TOKEN nothing is sent."""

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
from pqp.market_data.providers.errors import DataFormatError, SymbolNotFoundError

CODE = "tradier"
BASES = {"sandbox": "https://sandbox.tradier.com/v1", "production": "https://api.tradier.com/v1"}
RETRY = RetryPolicy(max_attempts=3)
LIMITS = (RateLimit(calls=60, per_seconds=60),)  # sandbox market data: 60 / minute (docs)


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


def _rows(v: Any) -> list[dict[str, Any]]:
    if v is None:
        return []
    if isinstance(v, dict):
        return [v]
    if isinstance(v, list):
        return [r for r in v if isinstance(r, dict)]
    raise DataFormatError(CODE, "row container is neither an object nor a list")


def parse_history(symbol: str, payload: Any, received_at: datetime) -> list[DailyBar]:
    if not isinstance(payload, dict) or "history" not in payload:
        raise DataFormatError(CODE, f"{symbol}: no 'history' key")
    history = payload["history"]
    days = _rows(history.get("day") if isinstance(history, dict) else history)
    out = []
    for r in days:
        try:
            d = date.fromisoformat(str(r["date"]))
        except (KeyError, ValueError):
            raise DataFormatError(CODE, f"{symbol}: day without a date") from None
        out.append(DailyBar(CODE, symbol, d, _d(r.get("open")), _d(r.get("high")),
                            _d(r.get("low")), _d(r.get("close")), _d(r.get("volume")),
                            "unknown", "consolidated", received_at))  # fmt: skip
    return out


def parse_quotes(payload: Any, received_at: datetime, delayed: bool) -> list[Quote]:
    if not isinstance(payload, dict) or not isinstance(payload.get("quotes"), dict):
        raise DataFormatError(CODE, "no 'quotes' object")
    quotes = payload["quotes"]
    out = []
    for r in _rows(quotes.get("quote")):
        ms = r.get("trade_date")
        as_of = datetime.fromtimestamp(int(ms) / 1000, UTC) if ms else None
        out.append(Quote(CODE, str(r.get("symbol")), _d(r.get("last")), as_of, delayed,
                         received_at))  # fmt: skip
    if not out and quotes.get("unmatched_symbols"):
        raise SymbolNotFoundError(CODE, f"unmatched: {quotes['unmatched_symbols']}")
    return out


class TradierProvider:
    code = CODE

    def __init__(self, settings: Settings, *,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:  # fmt: skip
        self.settings = settings
        self._transport = transport
        self._http: JsonHttpClient | None = None

    @property
    def base(self) -> str:
        return BASES[self.settings.tradier_env]

    def _client(self) -> JsonHttpClient:
        k = self.settings.tradier_token
        if k is None or not k.get_secret_value():
            raise MissingCredentialsError("Tradier", ["TRADIER_TOKEN"])
        if self._http is None:
            self._http = JsonHttpClient(
                CODE, transport=self._transport, retry=RETRY, limits=LIMITS,
                headers={"Authorization": f"Bearer {k.get_secret_value()}",
                         "Accept": "application/json"},
            )  # fmt: skip
        return self._http

    async def daily_bars(self, symbol: str, start: date, end: date) -> list[DailyBar]:
        payload, raw = await self._client().get_json(
            f"{self.base}/markets/history", "markets/history",
            {"symbol": symbol, "interval": "daily", "start": start.isoformat(),
             "end": end.isoformat()})  # fmt: skip
        return parse_history(symbol, payload, raw.received_at)

    async def quote(self, symbol: str) -> Quote | None:
        payload, raw = await self._client().get_json(
            f"{self.base}/markets/quotes", "markets/quotes", {"symbols": symbol}
        )
        rows = parse_quotes(payload, raw.received_at, self.settings.tradier_env == "sandbox")
        return rows[0] if rows else None
