"""Alpha Vantage NEWS_SENTIMENT (official REST API, key required) - 2026-12-12.

Documented: https://www.alphavantage.co/documentation/#news-sentiment . Fields used: title, url,
time_published ("YYYYMMDDTHHMMSS", documented as UTC? - NOT stated in the docs, so the time is
marked PROVIDER_NAIVE_ASSUMED and flagged), authors, summary, source, topics, ticker_sentiment,
overall_sentiment_score / _label (PROVIDER-supplied sentiment, shown as such, never a signal).
Free plan: small daily quota -> rate-limit answers ("Note" / "Information") are RateLimitedError.
Without ALPHAVANTAGE_API_KEY nothing is sent (MissingCredentialsError / BLOCKED_CREDENTIALS)."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

import httpx

from pqp.core.config import Settings
from pqp.core.errors import MissingCredentialsError
from pqp.market_data.http_client import JsonHttpClient
from pqp.market_data.news.models import (
    NewsArticle,
    NewsBatch,
    NewsCapabilities,
    NewsHealth,
    NewsProviderBase,
    NewsTimeBasis,
)
from pqp.market_data.providers.errors import (
    DataFormatError,
    NotSupportedError,
    PermissionDeniedError,
    ProviderError,
    RateLimitedError,
)

CODE = "alphavantage_news"
URL = "https://www.alphavantage.co/query"
# documented `topics` values of NEWS_SENTIMENT
TOPICS = frozenset({"blockchain", "earnings", "ipo", "mergers_and_acquisitions",
                    "financial_markets", "economy_fiscal", "economy_monetary", "economy_macro",
                    "energy_transportation", "finance", "life_sciences", "manufacturing",
                    "real_estate", "retail_wholesale", "technology"})  # fmt: skip


def _ts(value: Any) -> datetime | None:
    try:
        return datetime.strptime(str(value), "%Y%m%dT%H%M%S").replace(tzinfo=UTC)
    except ValueError:
        return None


def parse_feed(payload: Any, fetched_at: datetime) -> list[NewsArticle]:
    if not isinstance(payload, dict):
        raise DataFormatError(CODE, "response is not an object")
    for key in ("Note", "Information"):
        if key in payload and "feed" not in payload:
            raise RateLimitedError(CODE, f"{key}: {str(payload[key])[:160]}")
    if "Error Message" in payload:
        raise PermissionDeniedError(CODE, str(payload["Error Message"])[:200])
    feed = payload.get("feed")
    if not isinstance(feed, list):
        raise DataFormatError(CODE, "no 'feed' list in the response")
    out = []
    for item in feed:
        if not isinstance(item, dict) or not item.get("title"):
            continue
        url = item.get("url")
        aid = hashlib.sha256(str(url or item["title"]).encode()).hexdigest()[:32]  # no id field
        score = item.get("overall_sentiment_score")
        out.append(NewsArticle(
            provider=CODE, provider_article_id=aid, headline=str(item["title"]).strip(),
            summary=item.get("summary"), article_url=url, source_name=item.get("source"),
            author=", ".join(item.get("authors") or []) or None,
            published_at=_ts(item.get("time_published")), updated_at=None, fetched_at=fetched_at,
            related_symbols=_names(item.get("ticker_sentiment"), "ticker"),
            related_topics=_names(item.get("topics"), "topic"),
            sentiment=_score(score),
            sentiment_label=str(item.get("overall_sentiment_label") or "NOT_AVAILABLE"),
            sentiment_provider=CODE if score is not None else None,
            time_basis=(NewsTimeBasis.PROVIDER_NAIVE_ASSUMED if _ts(item.get("time_published"))
                        else NewsTimeBasis.MISSING),
            raw_metadata={"category_within_source": item.get("category_within_source")},
        ))  # fmt: skip
    return out


def _names(rows: Any, key: str) -> tuple[str, ...]:
    return tuple(str(r[key]) for r in rows or [] if isinstance(r, dict) and r.get(key))


def _score(v: Any) -> float | None:
    return float(v) if _num(v) else None


def _num(v: Any) -> bool:
    if v is None or isinstance(v, bool):
        return False
    try:
        float(v)
    except (TypeError, ValueError):
        return False
    return True


class AlphaVantageNewsProvider(NewsProviderBase):
    code = CODE
    capabilities = NewsCapabilities(
        provider=CODE, official_api=True, symbol_filter=True, topic_filter=True,
        market_wide=True, historical=True, summary=True, full_text=False, sentiment=True,
        publication_time="PROVIDER_NAIVE_ASSUMED", max_symbols_per_request=20,
        basis="DOCUMENTED", notes="free plan: small daily quota")  # fmt: skip

    def __init__(self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None,
                 clock: Callable[[], datetime] | None = None) -> None:  # fmt: skip
        self.settings = settings
        self._clock = clock or (lambda: datetime.now(UTC))
        self._http = JsonHttpClient(CODE, transport=transport, secret_params=("apikey",))

    def _key(self) -> str:
        k = self.settings.alphavantage_api_key
        if k is None or not k.get_secret_value():
            raise MissingCredentialsError("Alpha Vantage", ["ALPHAVANTAGE_API_KEY"])
        return k.get_secret_value()

    async def _query(self, request: dict[str, Any], limit: int) -> NewsBatch:
        key = self._key()  # before any request
        fetched_at = self._clock()
        params = {"function": "NEWS_SENTIMENT", "limit": min(max(limit, 1), 1000), **request,
                  "apikey": key}  # fmt: skip
        payload, _ = await self._http.get_json(URL, "NEWS_SENTIMENT", params)
        return NewsBatch(CODE, tuple(parse_feed(payload, fetched_at)), fetched_at, request)

    async def fetch_news(self, symbols: Sequence[str], limit: int = 50) -> NewsBatch:
        return await self._query({"tickers": ",".join(symbols[:20])} if symbols else {}, limit)

    async def fetch_by_topics(self, topics: Sequence[str], limit: int = 50) -> NewsBatch:
        unknown = sorted(set(topics) - TOPICS)
        if unknown or not topics:
            raise NotSupportedError(CODE, f"topics must be documented values; got {unknown}")
        return await self._query({"topics": ",".join(topics)}, limit)

    async def fetch_historical(self, symbols: Sequence[str], start: datetime, end: datetime,
                               limit: int = 50) -> NewsBatch:  # fmt: skip
        if start.tzinfo is None or end.tzinfo is None or start >= end:
            raise ValueError("historical window must be aware datetimes with start < end")
        fmt = "%Y%m%dT%H%M"
        request = {"time_from": start.astimezone(UTC).strftime(fmt),
                   "time_to": end.astimezone(UTC).strftime(fmt), "sort": "EARLIEST"}  # fmt: skip
        if symbols:
            request["tickers"] = ",".join(symbols[:20])
        return await self._query(request, limit)

    async def verify(self) -> NewsHealth:
        now = self._clock()
        try:
            batch = await self.fetch_news(["AAPL"], 5)
        except MissingCredentialsError:
            return NewsHealth(CODE, "BLOCKED_CREDENTIALS", now, "ALPHAVANTAGE_API_KEY is empty")
        except PermissionDeniedError as exc:
            return NewsHealth(CODE, "BLOCKED_PERMISSION", now, str(exc)[:200])
        except ProviderError as exc:
            return NewsHealth(CODE, "ERROR", now, f"{type(exc).__name__}: {str(exc)[:160]}")
        return NewsHealth(CODE, "LIVE_VERIFIED", now, "NEWS_SENTIMENT",
                          ("headline", "summary", "article_url", "published_at", "sentiment"),
                          len(batch.articles))  # fmt: skip
