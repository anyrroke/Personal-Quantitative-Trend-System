"""Kalshi prediction-market data - PUBLIC read-only REST endpoints, no credential (Phase 3E,
2026-12-12). https://docs.kalshi.com (trade-api v2, market data endpoints).

Only the market-data paths in READ_ONLY_PATHS are ever requested (static test); this adapter
has no order, portfolio, balance or account method. Prices are contract prices in US dollars
(a YES contract pays $1 at settlement). `implied_probability` = mid(yes_bid, yes_ask) is a
PRICE-implied quantity, flagged PRICE_IMPLIED_NOT_FORECAST: it is not a forecast, not a
certainty and never a stock price; prediction-market data is kept apart from md.bars.
Volume / open interest are reported only when Kalshi returns them (`*_fp` fixed-point strings)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from pqp.market_data.http_client import JsonHttpClient
from pqp.market_data.providers.base import RawEnvelope
from pqp.market_data.providers.errors import DataFormatError, ProviderError

CODE = "kalshi"
BASE = "https://api.elections.kalshi.com/trade-api/v2"
READ_ONLY_PATHS = frozenset({"events", "markets", "markets/{ticker}", "markets/{ticker}/orderbook",
                             "series/{series}/markets/{ticker}/candlesticks"})  # fmt: skip


def _dec(v: Any) -> Decimal | None:
    if v is None or isinstance(v, bool) or v == "":
        return None
    try:
        d = Decimal(str(v))
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() else None


def _ts(v: Any) -> datetime | None:
    if not isinstance(v, str) or not v:
        return None
    try:
        dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.astimezone(UTC) if dt.tzinfo else None


@dataclass(frozen=True)
class PredictionMarket:
    ticker: str
    event_ticker: str | None
    title: str | None
    yes_sub_title: str | None
    status: str | None
    open_time: datetime | None
    close_time: datetime | None
    updated_time: datetime | None  # event time of the latest change (vendor)
    received_at: datetime
    yes_bid: Decimal | None  # USD per contract
    yes_ask: Decimal | None
    no_bid: Decimal | None
    no_ask: Decimal | None
    last_price: Decimal | None
    volume: Decimal | None
    volume_24h: Decimal | None
    open_interest: Decimal | None
    result: str | None
    rules_primary: str | None
    flags: tuple[str, ...] = ()
    raw_fields: tuple[str, ...] = field(default=(), repr=False)

    @property
    def implied_probability(self) -> Decimal | None:
        """Mid of the YES bid / ask (USD, contract pays $1) - PRICE_IMPLIED_NOT_FORECAST."""
        if self.yes_bid is None or self.yes_ask is None or self.yes_ask < self.yes_bid:
            return None
        return (self.yes_bid + self.yes_ask) / 2


def parse_market(m: Mapping[str, Any], received_at: datetime) -> PredictionMarket:
    bid, ask = _dec(m.get("yes_bid_dollars")), _dec(m.get("yes_ask_dollars"))
    flags = ["PRICE_IMPLIED_NOT_FORECAST"]
    if bid is not None and ask is not None and ask < bid:
        flags.append("CROSSED_BOOK")
    if _ts(m.get("updated_time")) is None:
        flags.append("EVENT_TIME_UNKNOWN")
    return PredictionMarket(
        ticker=str(m.get("ticker")), event_ticker=m.get("event_ticker"), title=m.get("title"),
        yes_sub_title=m.get("yes_sub_title"), status=m.get("status"),
        open_time=_ts(m.get("open_time")), close_time=_ts(m.get("close_time")),
        updated_time=_ts(m.get("updated_time")), received_at=received_at, yes_bid=bid,
        yes_ask=ask, no_bid=_dec(m.get("no_bid_dollars")), no_ask=_dec(m.get("no_ask_dollars")),
        last_price=_dec(m.get("last_price_dollars")), volume=_dec(m.get("volume_fp")),
        volume_24h=_dec(m.get("volume_24h_fp")), open_interest=_dec(m.get("open_interest_fp")),
        result=m.get("result") or None, rules_primary=m.get("rules_primary"), flags=tuple(flags),
        raw_fields=tuple(sorted(m)),
    )  # fmt: skip


MarketsPage = tuple[list[PredictionMarket], RawEnvelope]


class KalshiProvider:
    code = CODE

    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None,
                 clock: Callable[[], datetime] | None = None) -> None:  # fmt: skip
        self._clock = clock or (lambda: datetime.now(UTC))
        self._http = JsonHttpClient(CODE, transport=transport)

    async def markets(self, *, status: str = "open", limit: int = 100,
                      event_ticker: str | None = None,
                      series_ticker: str | None = None) -> MarketsPage:  # fmt: skip
        params: dict[str, Any] = {"status": status, "limit": min(max(limit, 1), 1000)}
        if event_ticker:
            params["event_ticker"] = event_ticker
        if series_ticker:
            params["series_ticker"] = series_ticker
        payload, raw = await self._http.get_json(f"{BASE}/markets", "markets", params)
        if not isinstance(payload, dict) or not isinstance(payload.get("markets"), list):
            raise DataFormatError(CODE, "markets: unexpected response")
        now = self._clock()
        return [parse_market(m, now) for m in payload["markets"] if isinstance(m, dict)], raw

    async def events(self, limit: int = 50) -> list[dict[str, Any]]:
        payload, _ = await self._http.get_json(f"{BASE}/events", "events", {"limit": limit})
        if not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
            raise DataFormatError(CODE, "events: unexpected response")
        return [e for e in payload["events"] if isinstance(e, dict)]

    async def candlesticks(
        self, series: str, ticker: str, start: datetime, end: datetime, period_minutes: int = 1,
    ) -> list[tuple[datetime, float, float]]:  # fmt: skip
        """MI-5B: (candle END time UTC, YES mid in USD, volume) - documented endpoint
        /series/{series}/markets/{ticker}/candlesticks (start_ts / end_ts in SECONDS, period
        1 / 60 / 1440, <= 5,000 periods per request). Candles without a two-sided quote are
        skipped (never filled)."""
        if period_minutes not in (1, 60, 1440):
            raise ValueError("period_minutes must be 1, 60 or 1440")
        payload, _ = await self._http.get_json(
            f"{BASE}/series/{series}/markets/{ticker}/candlesticks", "candlesticks",
            {"start_ts": int(start.timestamp()), "end_ts": int(end.timestamp()),
             "period_interval": period_minutes})  # fmt: skip
        if not isinstance(payload, dict) or not isinstance(payload.get("candlesticks"), list):
            raise DataFormatError(CODE, "candlesticks: unexpected response")
        out = []
        for c in payload["candlesticks"]:
            bid = _dec((c.get("yes_bid") or {}).get("close_dollars"))
            ask = _dec((c.get("yes_ask") or {}).get("close_dollars"))
            t = c.get("end_period_ts")
            if bid is None or ask is None or ask < bid or not isinstance(t, int):
                continue
            out.append((datetime.fromtimestamp(t, UTC), float((bid + ask) / 2),
                        float(_dec(c.get("volume_fp")) or 0)))  # fmt: skip
        return out

    async def verify(self) -> dict[str, Any]:
        now = self._clock()
        try:
            markets, _ = await self.markets(limit=5)
        except ProviderError as exc:
            return {"status": "BLOCKED_NETWORK" if exc.retryable else "ERROR",
                    "checked_at": now.isoformat(), "detail": type(exc).__name__}  # fmt: skip
        fields = list(markets[0].raw_fields) if markets else []
        return {"status": "LIVE_VERIFIED", "checked_at": now.isoformat(),
                "markets": len(markets), "fields": fields}  # fmt: skip
