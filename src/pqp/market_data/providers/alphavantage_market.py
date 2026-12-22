"""Alpha Vantage prices (2026-12-19, from the docs; not yet LIVE_VERIFIED). News stays in
news_alphavantage.py.

Free key: 25 requests / day. https://www.alphavantage.co/query?function=...&apikey= (the key is
redacted from the raw envelope and errors).
  TIME_SERIES_DAILY (outputsize=compact = last 100 sessions; "full" is a premium option)
    -> {"Time Series (Daily)": {"YYYY-MM-DD": {"1. open", "2. high", "3. low", "4. close",
       "5. volume"}}}  - as traded, not adjusted.
  GLOBAL_QUOTE -> {"Global Quote": {"05. price", "07. latest trading day", ...}} (end of day on
    the free plan).
  INCOME_STATEMENT -> {"annualReports": [{"fiscalDateEnding", "totalRevenue", "netIncome", ...}]}
    (2026-12-22: verified read-only for MU; used only to cross-check SEC figures, crosscheck-v1).
Errors arrive as HTTP 200: "Error Message" (bad symbol / call), "Note" or "Information" (rate
limit, or a premium-only option). Without ALPHAVANTAGE_API_KEY nothing is sent."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from pqp.core.config import Settings
from pqp.core.errors import MissingCredentialsError
from pqp.market_data.http_client import JsonHttpClient
from pqp.market_data.providers.config import RateLimit, RetryPolicy
from pqp.market_data.providers.errors import (
    DataFormatError,
    PermissionDeniedError,
    RateLimitedError,
    SymbolNotFoundError,
)

CODE = "alpha_vantage"
URL = "https://www.alphavantage.co/query"
RETRY = RetryPolicy(max_attempts=2)
LIMITS = (RateLimit(calls=1, per_seconds=1.2),)  # free plan: bursts above ~1/s are refused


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
    if "Error Message" in payload:
        raise SymbolNotFoundError(CODE, str(payload["Error Message"])[:200])
    msg = str(payload.get("Note") or payload.get("Information") or "")
    if msg:
        if "premium" in msg.lower() and "rate limit" not in msg.lower():
            raise PermissionDeniedError(CODE, msg[:200])
        raise RateLimitedError(CODE, msg[:200])


def parse_daily(symbol: str, payload: Any, received_at: datetime) -> list[DailyBar]:
    check_errors(payload)
    series = payload.get("Time Series (Daily)")
    if not isinstance(series, dict):
        raise DataFormatError(CODE, f"{symbol}: no 'Time Series (Daily)'")
    out = []
    for day, r in sorted(series.items()):
        try:
            d = date.fromisoformat(day)
        except ValueError:
            raise DataFormatError(CODE, f"{symbol}: bad date {day!r}") from None
        out.append(DailyBar(CODE, symbol, d, _d(r.get("1. open")), _d(r.get("2. high")),
                            _d(r.get("3. low")), _d(r.get("4. close")), _d(r.get("5. volume")),
                            "raw", "consolidated", received_at))  # fmt: skip
    return out


@dataclass(frozen=True)
class AnnualIncome:
    source: str
    symbol: str
    fiscal_date_ending: date
    revenue: Decimal | None
    net_income: Decimal | None
    received_at: datetime


def parse_income(symbol: str, payload: Any, received_at: datetime) -> list[AnnualIncome]:
    check_errors(payload)
    rows = payload.get("annualReports")
    if not isinstance(rows, list):
        raise DataFormatError(CODE, f"{symbol}: no 'annualReports'")
    out = []
    for r in rows:
        try:
            end = date.fromisoformat(str(r.get("fiscalDateEnding")))
        except ValueError:
            continue
        out.append(AnnualIncome(CODE, symbol, end, _d(r.get("totalRevenue")),
                                _d(r.get("netIncome")), received_at))  # fmt: skip
    return out


def parse_quote(symbol: str, payload: Any, received_at: datetime) -> Quote | None:
    check_errors(payload)
    q = payload.get("Global Quote")
    if not isinstance(q, dict) or not q:
        return None
    day = q.get("07. latest trading day")
    as_of = datetime.combine(date.fromisoformat(day), time(21), UTC) if day else None  # ~close
    return Quote(CODE, str(q.get("01. symbol", symbol)), _d(q.get("05. price")), as_of, True,
                 received_at)  # fmt: skip


class AlphaVantageMarketProvider:
    code = CODE

    def __init__(self, settings: Settings, *,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:  # fmt: skip
        self.settings = settings
        self._http = JsonHttpClient(CODE, transport=transport, retry=RETRY, limits=LIMITS,
                                    secret_params=("apikey",))  # fmt: skip

    def _key(self) -> str:
        k = self.settings.alphavantage_api_key
        if k is None or not k.get_secret_value():
            raise MissingCredentialsError("Alpha Vantage", ["ALPHAVANTAGE_API_KEY"])
        return k.get_secret_value()

    async def daily_bars(self, symbol: str, start: date, end: date) -> list[DailyBar]:
        payload, raw = await self._http.get_json(URL, "TIME_SERIES_DAILY", {
            "function": "TIME_SERIES_DAILY", "symbol": symbol, "outputsize": "compact",
            "apikey": self._key()})  # fmt: skip
        return [b for b in parse_daily(symbol, payload, raw.received_at)
                if start <= b.session_date <= end]  # fmt: skip

    async def quote(self, symbol: str) -> Quote | None:
        payload, raw = await self._http.get_json(
            URL,
            "GLOBAL_QUOTE",
            {"function": "GLOBAL_QUOTE", "symbol": symbol, "apikey": self._key()},
        )
        return parse_quote(symbol, payload, raw.received_at)

    async def income_statement(self, symbol: str) -> list[AnnualIncome]:
        """Annual revenue and net income (cross-check only; 1 request)."""
        payload, raw = await self._http.get_json(
            URL,
            "INCOME_STATEMENT",
            {"function": "INCOME_STATEMENT", "symbol": symbol, "apikey": self._key()},
        )
        return parse_income(symbol, payload, raw.received_at)
