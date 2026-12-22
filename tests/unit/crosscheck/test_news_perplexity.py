"""Perplexity Search API news adapter (2026-12-19). TEST DATA ONLY (httpx.MockTransport)."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, date, datetime
from typing import Any

import httpx
import pytest

from pqp.core.config import Settings
from pqp.core.errors import MissingCredentialsError
from pqp.market_data.news.models import NewsTimeBasis
from pqp.market_data.providers import news_perplexity as pplx
from pqp.market_data.providers.errors import (
    AuthenticationError,
    DataFormatError,
    NotSupportedError,
)

SECRET = "zz-test-secret-value-0003"
NOW = datetime(2026, 12, 19, 16, tzinfo=UTC)


def provider(handler: Any, seen: list[httpx.Request], **kw: Any) -> pplx.PerplexityNewsProvider:
    def h(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        status, body = handler(json.loads(req.content))
        return httpx.Response(status, json=body)

    s = Settings(_env_file=None, perplexity_api_key=SECRET)  # type: ignore[call-arg]
    return pplx.PerplexityNewsProvider(s, transport=httpx.MockTransport(h), clock=lambda: NOW, **kw)


def page(url: str, day: str | None = "2026-12-19") -> dict[str, Any]:
    return {"title": f"T {url}", "url": url, "snippet": "s", "date": day, "last_updated": day}


def test_news_per_symbol_request_and_body() -> None:
    seen: list[httpx.Request] = []

    def handler(body: dict[str, Any]) -> tuple[int, Any]:
        sym = body["query"].split()[0]
        return 200, {
            "id": "x",
            "results": [
                page(f"https://www.reuters.com/{sym}"),
                page("https://example.com/both", None),
            ],
        }

    batch = asyncio.run(provider(handler, seen).fetch_news(["aapl", "nvda"], 10))
    bodies = [json.loads(r.content) for r in seen]
    assert [b["query"] for b in bodies] == ["AAPL stock news", "NVDA stock news"]
    assert all(b["search_recency_filter"] == "day" and b["country"] == "US" for b in bodies)
    assert seen[0].headers["Authorization"] == f"Bearer {SECRET}"
    assert all(SECRET not in str(r.url) and SECRET.encode() not in r.content for r in seen)
    by_url = {a.article_url: a for a in batch.articles}
    assert by_url["https://www.reuters.com/AAPL"].related_symbols == ("AAPL",)
    assert by_url["https://www.reuters.com/AAPL"].source_name == "reuters.com"
    both = by_url["https://example.com/both"]
    assert both.related_symbols == ("AAPL", "NVDA") and both.time_basis is NewsTimeBasis.MISSING
    dated = by_url["https://www.reuters.com/NVDA"]
    assert dated.published_at == datetime(2026, 12, 19, tzinfo=UTC)
    assert dated.raw_metadata["date_precision"] == "day"


def test_historical_uses_date_window_not_recency() -> None:
    seen: list[httpx.Request] = []
    p = provider(lambda b: (200, {"results": []}), seen)
    asyncio.run(
        p.fetch_historical(
            ["MU"], datetime(2026, 12, 1, tzinfo=UTC), datetime(2026, 12, 5, tzinfo=UTC)
        )
    )
    body = json.loads(seen[0].content)
    assert body["search_after_date_filter"] == "12/01/2026"
    assert body["search_before_date_filter"] == "12/05/2026"
    assert "search_recency_filter" not in body


def test_search_rejects_recency_with_window_and_bad_recency() -> None:
    p = provider(lambda b: (200, {"results": []}), [])
    with pytest.raises(ValueError):
        asyncio.run(p.search("x", recency="day", after=date(2026, 12, 1)))
    with pytest.raises(NotSupportedError):
        asyncio.run(p.search("x", recency="minute"))


def test_errors_and_missing_key() -> None:
    p = provider(
        lambda b: (401, {"error": {"message": "bad", "type": "invalid_api_key", "code": 401}}), []
    )
    with pytest.raises(AuthenticationError):
        asyncio.run(p.fetch_news(["AAPL"]))
    with pytest.raises(DataFormatError):
        pplx.parse_results({"id": "x"})
    seen: list[httpx.Request] = []
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    q = pplx.PerplexityNewsProvider(
        s, transport=httpx.MockTransport(lambda r: seen.append(r) or httpx.Response(200, json={}))
    )  # type: ignore[func-returns-value]
    with pytest.raises(MissingCredentialsError):
        asyncio.run(q.fetch_news(["AAPL"]))
    assert seen == []
    assert asyncio.run(q.verify()).status == "BLOCKED_CREDENTIALS"
