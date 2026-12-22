"""Yahoo Finance news via yfinance (`Ticker.news`) - no credential (2026-12-12).

UNOFFICIAL endpoint (yfinance reads Yahoo's public web API): availability, fields and limits are
not contractually documented; terms of use restrict redistribution. Stored / shown: headline,
short summary, publisher, link and times only - never the article body. `pubDate` is a UTC
timestamp ("...Z") -> PROVIDER_AWARE; a missing `pubDate` stays MISSING (never the fetch time).
`provider.displayName` is the publisher (e.g. "Reuters"), the API provider is `yahoo_news`.
Sentiment: Yahoo supplies none -> NOT_AVAILABLE."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

from pqp.market_data.news.models import (
    NewsArticle,
    NewsBatch,
    NewsCapabilities,
    NewsHealth,
    NewsProviderBase,
    NewsTimeBasis,
)
from pqp.market_data.providers.errors import DataFormatError, ProviderUnavailableError

CODE = "yahoo_news"
TickerFactory = Callable[[str], Any]


def _default_ticker(symbol: str) -> Any:
    import yfinance  # vendor SDK, lazy

    return yfinance.Ticker(symbol)


def _ts(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.astimezone(UTC) if dt.tzinfo is not None else None


def parse_item(item: Any, fetched_at: datetime) -> NewsArticle | None:
    if not isinstance(item, dict):
        return None
    c = item.get("content", item)
    if not isinstance(c, dict):
        return None
    aid = str(c.get("id") or item.get("id") or "")
    title = str(c.get("title") or "").strip()
    if not aid or not title:
        return None
    published = _ts(c.get("pubDate"))
    url = (c.get("canonicalUrl") or {}).get("url") or (c.get("clickThroughUrl") or {}).get("url")
    tagged = (c.get("finance") or {}).get("stockTickers") or []
    tickers = tuple(str(t["symbol"]) for t in tagged if isinstance(t, dict) and t.get("symbol"))
    display = _ts(c.get("displayTime"))
    return NewsArticle(
        provider=CODE, provider_article_id=aid, headline=title,
        summary=(c.get("summary") or c.get("description") or None), article_url=url,
        source_name=(c.get("provider") or {}).get("displayName"), author=None,
        published_at=published, updated_at=display if display and display != published else None,
        fetched_at=fetched_at, related_symbols=tickers,
        time_basis=NewsTimeBasis.PROVIDER_AWARE if published else NewsTimeBasis.MISSING,
        raw_metadata={"contentType": c.get("contentType"), "isHosted": c.get("isHosted")},
    )  # fmt: skip


class YahooNewsProvider(NewsProviderBase):
    code = CODE
    capabilities = NewsCapabilities(
        provider=CODE, official_api=False, symbol_filter=True, topic_filter=False,
        market_wide=False, historical=False, summary=True, full_text=False, sentiment=False,
        publication_time="PROVIDER_AWARE", max_symbols_per_request=1,
        basis="LIVE_OBSERVED", notes="unofficial (yfinance); per-symbol latest items only; "
        "terms restrict redistribution - headline, summary and link only")  # fmt: skip

    def __init__(self, *, ticker_factory: TickerFactory = _default_ticker,
                 clock: Callable[[], datetime] | None = None) -> None:  # fmt: skip
        self._ticker = ticker_factory
        self._clock = clock or (lambda: datetime.now(UTC))

    def _news_of(self, symbol: str) -> Any:
        return self._ticker(symbol).news

    async def fetch_news(self, symbols: Sequence[str], limit: int = 50) -> NewsBatch:
        fetched_at = self._clock()
        out: list[NewsArticle] = []
        errors: list[str] = []
        for sym in symbols:
            try:
                items = await asyncio.to_thread(self._news_of, sym)
            except Exception as exc:  # network / format errors of the unofficial endpoint
                errors.append(f"{sym}: {type(exc).__name__}")
                continue
            if not isinstance(items, list):
                errors.append(f"{sym}: unexpected response")
                continue
            out += [a for a in (parse_item(i, fetched_at) for i in items[:limit]) if a]
        if symbols and not out and len(errors) == len(symbols):
            if all("unexpected" in e for e in errors):
                raise DataFormatError(CODE, "; ".join(errors)[:300])
            raise ProviderUnavailableError(CODE, "; ".join(errors)[:300])
        return NewsBatch(CODE, tuple(out), fetched_at, {"symbols": list(symbols)}, tuple(errors))

    async def verify(self) -> NewsHealth:
        now = self._clock()
        try:
            batch = await self.fetch_news(["AAPL"], 5)
        except Exception as exc:
            return NewsHealth(CODE, "BLOCKED_NETWORK", now, f"{type(exc).__name__}")
        if not batch.articles:
            return NewsHealth(CODE, "ERROR", now, "no articles returned")
        a = batch.articles[0]
        fields = tuple(k for k in ("headline", "summary", "article_url", "source_name",
                                   "published_at", "related_symbols") if getattr(a, k))  # fmt: skip
        return NewsHealth(CODE, "LIVE_VERIFIED", now, "Ticker.news (unofficial endpoint)",
                          fields, len(batch.articles))  # fmt: skip
