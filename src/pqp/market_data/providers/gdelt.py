"""GDELT DOC 2.0 news search (public, no key; 2026-12-19). Documented: https://api.gdeltproject.org/
api/v2/doc/doc?query=&mode=ArtList&format=json&maxrecords=(<=250)&timespan=&sort=DateDesc. Article
fields are taken from the real response (url, title, seendate, domain, language, sourcecountry).
`seendate` is when GDELT FIRST SAW the article - NOT its publication time: published_at stays
unknown (NewsTimeBasis.MISSING) and the seen time is kept in raw_metadata. No sentiment in
ArtList."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

import httpx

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
from pqp.market_data.providers.errors import DataFormatError, ProviderError

RETRY = RetryPolicy(max_attempts=3)  # backoff between attempts; 429 honours Retry-After
CODE = "gdelt"
URL = "https://api.gdeltproject.org/api/v2/doc/doc"


def _seen(v: Any) -> datetime | None:
    try:
        return datetime.strptime(str(v), "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    except ValueError:
        return None


def parse(payload: Any, fetched_at: datetime) -> list[NewsArticle]:
    if not isinstance(payload, dict):
        raise DataFormatError(CODE, "response is not a JSON object")
    arts = payload.get("articles", [])
    if not isinstance(arts, list):
        raise DataFormatError(CODE, "articles is not a list")
    out = []
    for a in arts:
        if not isinstance(a, dict) or not a.get("title") or not a.get("url"):
            continue
        out.append(NewsArticle(
            provider=CODE,
            provider_article_id=hashlib.sha256(str(a["url"]).encode()).hexdigest()[:32],
            headline=str(a["title"]).strip(), summary=None, article_url=str(a["url"]),
            source_name=a.get("domain"), author=None, published_at=None, updated_at=None,
            fetched_at=fetched_at, language=a.get("language"), time_basis=NewsTimeBasis.MISSING,
            raw_metadata={"seendate": a.get("seendate"),
                          "seen_at": (s.isoformat() if (s := _seen(a.get("seendate"))) else None),
                          "sourcecountry": a.get("sourcecountry")}))  # fmt: skip
    return out


class GdeltNewsProvider(NewsProviderBase):
    code = CODE
    capabilities = NewsCapabilities(
        provider=CODE, official_api=True, symbol_filter=False, topic_filter=True,
        market_wide=True, historical=True, summary=False, full_text=False, sentiment=False,
        publication_time="MISSING (seendate = first seen by GDELT)", max_symbols_per_request=0,
        basis="DOCUMENTED + LIVE_OBSERVED",
        notes="queries by company NAME; last 3 months only")  # fmt: skip

    def __init__(self, names: Callable[[], Mapping[str, str]] = dict, *,
                 transport: httpx.AsyncBaseTransport | None = None,
                 clock: Callable[[], datetime] | None = None, batch: int = 5) -> None:  # fmt: skip
        self._names, self._batch = names, batch
        self._clock = clock or (lambda: datetime.now(UTC))
        self._http = JsonHttpClient(
            CODE, transport=transport, retry=RETRY, limits=(RateLimit(calls=1, per_seconds=6.0),)
        )

    async def _query(self, query: str, limit: int, timespan: str = "1d") -> list[NewsArticle]:
        now = self._clock()
        payload, _ = await self._http.get_json(
            URL,
            "doc/ArtList",
            {
                "query": query,
                "mode": "ArtList",
                "format": "json",
                "maxrecords": min(max(limit, 1), 250),
                "timespan": timespan,
                "sort": "DateDesc",
            },
        )
        return parse(payload, now)

    async def fetch_news(self, symbols: Sequence[str], limit: int = 50) -> NewsBatch:
        now = self._clock()
        names = self._names()
        wanted = [names[s] for s in symbols if names.get(s)]
        out: list[NewsArticle] = []
        for i in range(0, len(wanted), self._batch):
            terms = " OR ".join(f'"{n}"' for n in wanted[i : i + self._batch])
            out += await self._query(f"({terms}) sourcelang:english", limit)
        return NewsBatch(CODE, tuple(out), now, {"companies": wanted})

    async def fetch_latest(self, limit: int = 50) -> NewsBatch:
        now = self._clock()
        arts = await self._query('"stock market" sourcelang:english', limit)
        return NewsBatch(CODE, tuple(arts), now, {"query": "stock market"})

    async def verify(self) -> NewsHealth:
        now = self._clock()
        try:
            batch = await self.fetch_latest(5)
        except ProviderError as exc:
            return NewsHealth(CODE, "ERROR", now, f"{type(exc).__name__}: {str(exc)[:160]}")
        return NewsHealth(CODE, "LIVE_VERIFIED" if batch.articles else "NO_ROWS", now,
                          "doc ArtList", ("headline", "article_url", "source_name", "seen_at"),
                          len(batch.articles))  # fmt: skip
