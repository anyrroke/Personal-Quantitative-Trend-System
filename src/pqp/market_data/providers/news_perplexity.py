"""Perplexity Search API - real-time web search for news and current information (2026-12-19,
from https://docs.perplexity.ai/api-reference/search-post.md; not yet LIVE_VERIFIED).

POST https://api.perplexity.ai/search, header "Authorization: Bearer <key>" (never in a URL or
the raw envelope). Body: query (string, or up to 5 strings), max_results (1-20), country,
search_recency_filter (hour/day/week/month/year), search_domain_filter (up to 200; "-domain"
excludes), search_after_date_filter / search_before_date_filter (MM/DD/YYYY; cannot be combined
with the recency filter). Response: {"id", "results": [{"title", "url", "snippet", "date"
(YYYY-MM-DD or null), "last_updated"}]}. Errors: {"error": {"message", "type", "code"}} with the
HTTP status (401 bad key, 429 rate limit - not billed).

Paid per request ($5 / 1,000 searches; no free tier found, only a sign-up credit). Results are
ranked web pages, not an LLM answer: snippets are quoted page text. Perplexity only gives a
publication DATE, so published_at is that day at 00:00 UTC, marked PROVIDER_NAIVE_ASSUMED with
raw_metadata["date_precision"] = "day". Prices found in snippets are never used as a price source
(the cross-source price check does not include this provider).
Without PERPLEXITY_API_KEY nothing is sent."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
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
from pqp.market_data.providers.config import RateLimit, RetryPolicy
from pqp.market_data.providers.errors import (
    DataFormatError,
    NotSupportedError,
    PermissionDeniedError,
    ProviderError,
)

CODE = "perplexity_news"
URL = "https://api.perplexity.ai/search"
RETRY = RetryPolicy(max_attempts=3)  # 429 is not billed; Retry-After honoured
LIMITS = (RateLimit(calls=30, per_seconds=60),)  # self-imposed: limit not stated in the docs read
RECENCY = frozenset({"hour", "day", "week", "month", "year"})
MAX_RESULTS = 20
Query = tuple[str, tuple[str, ...], tuple[str, ...]]  # (query, symbols, topics)
MAX_SYMBOLS = 5  # one paid request per symbol, so the related symbol is known for sure


@dataclass(frozen=True)
class SearchResult:
    title: str
    url: str
    snippet: str
    day: date | None  # the vendor's "date" field
    last_updated: date | None


def _day(v: Any) -> date | None:
    try:
        return date.fromisoformat(str(v)[:10]) if v else None
    except ValueError:
        return None


def parse_results(payload: Any) -> list[SearchResult]:
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        raise DataFormatError(CODE, "no 'results' list in the response")
    out = []
    for r in payload["results"]:
        if not isinstance(r, dict) or not r.get("url") or not r.get("title"):
            continue
        out.append(SearchResult(str(r["title"]).strip(), str(r["url"]), str(r.get("snippet") or ""),
                                _day(r.get("date")), _day(r.get("last_updated"))))  # fmt: skip
    return out


def to_article(r: SearchResult, fetched_at: datetime, symbols: tuple[str, ...] = (),
               topics: tuple[str, ...] = ()) -> NewsArticle:  # fmt: skip
    published = datetime.combine(r.day, time(0), UTC) if r.day else None
    return NewsArticle(
        provider=CODE, provider_article_id=hashlib.sha256(r.url.encode()).hexdigest()[:32],
        headline=r.title, summary=r.snippet or None, article_url=r.url,
        source_name=httpx.URL(r.url).host.removeprefix("www.") or None, author=None,
        published_at=published, updated_at=None, fetched_at=fetched_at,
        related_symbols=symbols, related_topics=topics,
        time_basis=NewsTimeBasis.PROVIDER_NAIVE_ASSUMED if published else NewsTimeBasis.MISSING,
        raw_metadata={"date_precision": "day" if published else None,
                      "last_updated": r.last_updated.isoformat() if r.last_updated else None},
    )  # fmt: skip


class PerplexityNewsProvider(NewsProviderBase):
    code = CODE
    capabilities = NewsCapabilities(
        provider=CODE, official_api=True, symbol_filter=True, topic_filter=True,
        market_wide=True, historical=True, summary=True, full_text=False, sentiment=False,
        publication_time="PROVIDER_NAIVE_ASSUMED", max_symbols_per_request=1,
        basis="DOCUMENTED",
        notes="web search, date-only publication time; paid per request ($0.005)")  # fmt: skip

    def __init__(self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None,
                 clock: Callable[[], datetime] | None = None,
                 domains: Sequence[str] = ()) -> None:  # fmt: skip
        self.settings = settings
        self._clock = clock or (lambda: datetime.now(UTC))
        self._transport = transport
        self._domains = tuple(domains)  # optional allow / "-deny" list for every query
        self._http: JsonHttpClient | None = None

    def _client(self) -> JsonHttpClient:
        k = self.settings.perplexity_api_key
        if k is None or not k.get_secret_value():
            raise MissingCredentialsError("Perplexity", ["PERPLEXITY_API_KEY"])
        if self._http is None:
            self._http = JsonHttpClient(
                CODE, transport=self._transport, retry=RETRY, limits=LIMITS,
                headers={"Authorization": f"Bearer {k.get_secret_value()}"},
            )  # fmt: skip
        return self._http

    async def search(self, query: str, *, max_results: int = 10, recency: str | None = "day",
                     after: date | None = None, before: date | None = None,
                     domains: Sequence[str] = (), country: str | None = "US"
                     ) -> list[SearchResult]:  # fmt: skip
        """One paid web search. `recency` and a date window cannot be combined."""
        if recency is not None and recency not in RECENCY:
            raise NotSupportedError(CODE, f"recency must be one of {sorted(RECENCY)}")
        if recency is not None and (after or before):
            raise ValueError("use either recency or after/before, not both")
        body: dict[str, Any] = {"query": query, "max_results": min(max(max_results, 1),
                                                                   MAX_RESULTS)}  # fmt: skip
        if recency:
            body["search_recency_filter"] = recency
        if after:
            body["search_after_date_filter"] = after.strftime("%m/%d/%Y")
        if before:
            body["search_before_date_filter"] = before.strftime("%m/%d/%Y")
        if dom := tuple(domains) or self._domains:
            body["search_domain_filter"] = list(dom)
        if country:
            body["country"] = country
        payload, _ = await self._client().post_json(URL, "search", body)
        return parse_results(payload)

    async def _batch(self, queries: Sequence[Query],
                     limit: int, request: dict[str, Any], **kw: Any) -> NewsBatch:  # fmt: skip
        fetched_at = self._clock()
        per = max(1, min(MAX_RESULTS, -(-limit // max(len(queries), 1))))
        seen: dict[str, NewsArticle] = {}
        for q, syms, topics in queries:
            for r in await self.search(q, max_results=per, **kw):
                art = to_article(r, fetched_at, syms, topics)
                prev = seen.get(art.provider_article_id)
                if prev is not None:  # same page for two symbols: keep one row, both symbols
                    syms_all = tuple(dict.fromkeys(prev.related_symbols + syms))
                    art = to_article(r, fetched_at, syms_all, prev.related_topics + topics)
                seen[art.provider_article_id] = art
        return NewsBatch(CODE, tuple(list(seen.values())[:limit]), fetched_at, request)

    async def fetch_news(self, symbols: Sequence[str], limit: int = 20) -> NewsBatch:
        syms = [s.upper() for s in symbols[:MAX_SYMBOLS]]
        queries: list[Query] = ([(f"{s} stock news", (s,), ()) for s in syms]
                   or [("stock market news today", (), ())])  # fmt: skip
        return await self._batch(queries, limit, {"symbols": syms, "recency": "day"})

    async def fetch_by_topics(self, topics: Sequence[str], limit: int = 20) -> NewsBatch:
        if not topics:
            raise NotSupportedError(CODE, "at least one topic is required")
        tops = list(topics[:MAX_SYMBOLS])
        return await self._batch([(f"{t} market news", (), (t,)) for t in tops], limit,
                                 {"topics": tops, "recency": "day"})  # fmt: skip

    async def fetch_historical(self, symbols: Sequence[str], start: datetime, end: datetime,
                               limit: int = 20) -> NewsBatch:  # fmt: skip
        if start.tzinfo is None or end.tzinfo is None or start >= end:
            raise ValueError("historical window must be aware datetimes with start < end")
        syms = [s.upper() for s in symbols[:MAX_SYMBOLS]]
        queries: list[Query] = ([(f"{s} stock news", (s,), ()) for s in syms]
                   or [("stock market news", (), ())])  # fmt: skip
        a, b = start.astimezone(UTC).date(), end.astimezone(UTC).date()
        return await self._batch(queries, limit, {"symbols": syms, "after": str(a),
                                                  "before": str(b)},
                                 recency=None, after=a, before=b)  # fmt: skip

    async def verify(self) -> NewsHealth:
        now = self._clock()
        try:
            batch = await self.fetch_news(["AAPL"], 5)
        except MissingCredentialsError:
            return NewsHealth(CODE, "BLOCKED_CREDENTIALS", now, "PERPLEXITY_API_KEY is empty")
        except PermissionDeniedError as exc:
            return NewsHealth(CODE, "BLOCKED_PERMISSION", now, str(exc)[:200])
        except ProviderError as exc:
            return NewsHealth(CODE, "ERROR", now, f"{type(exc).__name__}: {str(exc)[:160]}")
        return NewsHealth(CODE, "LIVE_VERIFIED", now, "search",
                          ("headline", "summary", "article_url", "published_at"),
                          len(batch.articles))  # fmt: skip
