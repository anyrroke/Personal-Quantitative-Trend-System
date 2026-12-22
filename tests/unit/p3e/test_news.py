"""News line (2026-12-12): parsing, time semantics, de-duplication (reprints linked, never
deleted), classification, association, quality, provider error mapping and credential refusal.
SYNTHETIC payloads shaped like the documented / observed responses; no network."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from pqp.core.config import Settings
from pqp.core.enums import QualityStatus
from pqp.core.errors import MissingCredentialsError
from pqp.market_data.news.collector import NewsCollector
from pqp.market_data.news.models import (
    AssociationBasis,
    NewsArticle,
    NewsTimeBasis,
    canonical_url,
)
from pqp.market_data.news.normalize import classify, normalize
from pqp.market_data.news.store import InMemoryNewsStore, reprints
from pqp.market_data.providers import fmp as fmp_mod
from pqp.market_data.providers.errors import PermissionDeniedError, RateLimitedError
from pqp.market_data.providers.news_alphavantage import AlphaVantageNewsProvider, parse_feed
from pqp.market_data.providers.news_yahoo import YahooNewsProvider, parse_item

NOW = datetime(2026, 12, 12, 16, 0, tzinfo=UTC)


def art(provider: str = "p", aid: str = "1", headline: str = "Nvidia unveils new AI chip",
        url: str | None = "https://example.com/a?utm_source=x", published: datetime | None = NOW,
        **kw: Any) -> NewsArticle:  # fmt: skip
    a = NewsArticle(provider, aid, headline, kw.pop("summary", "summary"), url,
                    kw.pop("source_name", "Reuters"), None, published, kw.pop("updated", None),
                    kw.pop("fetched", NOW + timedelta(minutes=1)), **kw)  # fmt: skip
    return normalize(a, NOW + timedelta(minutes=1), {"NVDA": "Nvidia"})


def yahoo_item(aid: str = "u1", pub: str | None = "2026-12-12T13:00:00Z") -> dict[str, Any]:
    c: dict[str, Any] = {"id": aid, "title": "Fed holds rates as inflation cools", "summary": "s",
                         "provider": {"displayName": "Reuters"},
                         "canonicalUrl": {"url": "https://finance.yahoo.com/n/1.html"},
                         "finance": {"stockTickers": [{"symbol": "SPY"}]}}  # fmt: skip
    if pub:
        c["pubDate"] = pub
    return {"id": aid, "content": c}


# ---- time semantics ------------------------------------------------------------------------


def test_yahoo_published_time_is_never_the_fetch_time() -> None:
    a = parse_item(yahoo_item(), NOW)
    assert a is not None and a.published_at == datetime(2026, 12, 12, 13, tzinfo=UTC)
    assert a.fetched_at == NOW and a.time_basis is NewsTimeBasis.PROVIDER_AWARE
    b = parse_item(yahoo_item(pub=None), NOW)
    assert b is not None and b.published_at is None and b.time_basis is NewsTimeBasis.MISSING
    nb = normalize(b, NOW)
    assert nb.quality is QualityStatus.SUSPECT and "PUBLISHED_TIME_MISSING" in nb.quality_flags
    assert nb.freshness_seconds(NOW) is None and nb.first_seen_at == NOW


def test_future_publication_is_invalid_and_zone_less_times_are_flagged() -> None:
    assert art(published=NOW + timedelta(hours=2)).quality is QualityStatus.INVALID
    naive = art(time_basis=NewsTimeBasis.PROVIDER_NAIVE_ASSUMED)
    assert naive.quality is QualityStatus.SUSPECT and "TIME_ZONE_ASSUMED" in naive.quality_flags


# ---- de-duplication --------------------------------------------------------------------------


def test_same_record_is_kept_once_and_a_newer_version_updates_it() -> None:
    s = InMemoryNewsStore()
    assert s.add_many([art()]).added == 1
    assert s.add_many([art()]).duplicates == 1
    r = s.add_many([art(updated=NOW + timedelta(hours=1))])
    assert r.updated == 1 and len(s) == 1


def test_reprints_from_other_providers_are_linked_not_deleted() -> None:
    s = InMemoryNewsStore()
    s.add_many([art("yahoo", "1")])
    r = s.add_many([
        art("fmp", "9", url="https://www.example.com/a/?utm_medium=y"),  # same canonical URL
        art("av", "7", url="https://other.com/x", headline="NVIDIA unveils new AI chip!"),  # title
        art("bz", "3", url="https://third.com/z", headline="Something else entirely",
            summary="summary"),  # unrelated
    ])  # fmt: skip
    assert (r.added, r.linked) == (1, 2) and len(s) == 4
    first = s.latest(primary_only=False, limit=10)
    primary = next(a for a in first if a.provider == "yahoo")
    assert {a.provider for a in reprints(s, primary)} == {"fmp", "av"}
    assert [a.provider for a in s.latest()].count("yahoo") == 1  # primary view: one per story


def test_same_headline_far_apart_in_time_is_a_different_story() -> None:
    s = InMemoryNewsStore()
    s.add_many([art("a", "1", url="https://a.com/1")])
    r = s.add_many([art("b", "2", url="https://b.com/2", summary="other text",
                        published=NOW - timedelta(days=3))])  # fmt: skip
    assert r.added == 1 and r.linked == 0


def test_canonical_url_drops_tracking_only() -> None:
    assert canonical_url("HTTPS://WWW.Example.com/p/?utm_source=a&id=5&guccounter=1") == (
        "https://example.com/p?id=5"
    )


# ---- classification / association / sentiment ------------------------------------------------


@pytest.mark.parametrize(("headline", "cat"), [
    ("Apple beats Q4 earnings estimates", "EARNINGS"),
    ("Company files 8-K on CEO change", "SEC_FILINGS"),
    ("Morgan Stanley upgrades Nvidia, raises price target", "ANALYST_RATINGS"),
    ("Microsoft to acquire gaming studio in $2bn deal", "M_AND_A"),
    ("TSMC expands foundry capacity for AI chips", "SEMICONDUCTOR_AI"),
    ("Powell signals rate cut after CPI cools", "MACRO_FED"),
    ("S&P 500 closes at record as stocks rally", "MARKET_WIDE"),
    ("New tariff on China imports announced", "GEOPOLITICAL_POLICY"),
    ("Local bakery opens", "COMPANY_NEWS"),
])  # fmt: skip
def test_rule_based_categories(headline: str, cat: str) -> None:
    assert cat in classify(headline, None)


def test_association_distinguishes_provider_tags_from_text_matches() -> None:
    a = art(related_symbols=("AMD",))
    assert a.associations == {"AMD": AssociationBasis.PROVIDER_TAGGED,
                              "NVDA": AssociationBasis.TEXT_MATCH}  # fmt: skip


def test_sentiment_is_not_invented() -> None:
    a = parse_item(yahoo_item(), NOW)
    assert a is not None and a.sentiment is None and a.sentiment_label == "NOT_AVAILABLE"


# ---- Alpha Vantage / FMP parsing and errors ---------------------------------------------------


def av_payload() -> dict[str, Any]:
    return {"feed": [{"title": "Apple shares rise", "url": "https://x.com/a",
                      "time_published": "20261212T130500", "authors": ["A"], "summary": "s",
                      "source": "Benzinga", "topics": [{"topic": "Earnings"}],
                      "overall_sentiment_score": 0.21,
                      "overall_sentiment_label": "Somewhat-Bullish",
                      "ticker_sentiment": [{"ticker": "AAPL"}]}]}  # fmt: skip


def test_alpha_vantage_feed_keeps_provider_sentiment_and_flags_the_zone() -> None:
    (a,) = parse_feed(av_payload(), NOW)
    assert a.sentiment == 0.21 and a.sentiment_provider == "alphavantage_news"
    assert a.time_basis is NewsTimeBasis.PROVIDER_NAIVE_ASSUMED and a.related_symbols == ("AAPL",)


@pytest.mark.parametrize(("payload", "error"), [
    ({"Note": "Thank you for using Alpha Vantage! Our standard API rate limit is ..."},
     RateLimitedError),
    ({"Information": "rate limit"}, RateLimitedError),
    ({"Error Message": "Invalid API call"}, PermissionDeniedError),
])  # fmt: skip
def test_alpha_vantage_error_answers(payload: dict[str, Any], error: type[Exception]) -> None:
    with pytest.raises(error):
        parse_feed(payload, NOW)


def test_keyed_providers_send_nothing_without_a_key() -> None:
    sent: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        sent.append(req)
        return httpx.Response(200, json=av_payload())

    t = httpx.MockTransport(handler)
    empty = Settings(_env_file=None, alphavantage_api_key="", fmp_api_key="")  # type: ignore[call-arg]
    av = AlphaVantageNewsProvider(empty, transport=t)
    with pytest.raises(MissingCredentialsError):
        asyncio.run(av.fetch_news(["AAPL"]))
    assert asyncio.run(av.verify()).status == "BLOCKED_CREDENTIALS"
    fmp = fmp_mod.FmpProvider(empty, transport=t)
    assert set(asyncio.run(fmp.verify()).values()) == {"BLOCKED_CREDENTIALS"}
    assert asyncio.run(fmp_mod.FmpNewsProvider(fmp).verify()).status == "BLOCKED_CREDENTIALS"
    assert sent == []


def test_key_never_appears_in_raw_envelopes_and_401_is_credentials() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/profile"):
            return httpx.Response(401, json={"Error Message": "Invalid API KEY."})
        row = {"symbol": "AAPL", "date": "2025-09-27", "filingDate": "2025-10-31",
               "acceptedDate": "2025-10-31 06:01:36", "period": "FY",
               "revenue": 416161000000, "netIncome": 112010000000}  # SYNTHETIC  # fmt: skip
        return httpx.Response(200, json=[row])

    s = Settings(_env_file=None, fmp_api_key="SYNTHETIC-KEY-123456")  # type: ignore[call-arg]
    fmp = fmp_mod.FmpProvider(s, transport=httpx.MockTransport(handler))
    (rec,) = asyncio.run(fmp.statements("AAPL", "income"))
    assert rec.raw is not None and "SYNTHETIC-KEY" not in rec.raw.model_dump_json()
    assert rec.values["revenue"] == 416161000000 and rec.accepted_at_naive == "2025-10-31 06:01:36"
    assert "ZONE_UNSPECIFIED" in rec.flags and rec.filing_date is not None
    assert asyncio.run(fmp.verify())["profile"] == "BLOCKED_CREDENTIALS"


# ---- collector -------------------------------------------------------------------------------


class Broken:
    code = "broken"

    async def fetch_news(self, symbols: Any, limit: int = 50) -> Any:
        raise MissingCredentialsError("X", ["X_KEY"])


class Ticker:
    def __init__(self, items: list[dict[str, Any]]) -> None:
        self.news = items


def test_collector_isolates_provider_failures_and_reports_status() -> None:
    yahoo = YahooNewsProvider(ticker_factory=lambda s: Ticker([yahoo_item(f"id-{s}")]),
                              clock=lambda: NOW)  # fmt: skip
    store = InMemoryNewsStore()
    col = NewsCollector([Broken(), yahoo], store, lambda: ["SPY", "QQQ"], clock=lambda: NOW)
    res = asyncio.run(col.collect())
    assert res["yahoo_news"].added + res["yahoo_news"].linked == 2
    snap = col.snapshot()["providers"]
    assert snap["broken"]["status"] == "BLOCKED_CREDENTIALS"
    assert snap["yahoo_news"]["status"] == "LIVE" and col.snapshot()["store"].startswith(
        "in-memory"
    )
