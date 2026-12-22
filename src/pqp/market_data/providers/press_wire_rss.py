"""Company press releases from PR Newswire's public RSS - free, no key (design:
options-edge-and-one-page-research-design.md section 5; verified live 2026-12-20).

`https://www.prnewswire.com/rss/news-releases-list.rss` = the newest ~20 releases, market-wide
(poll every 60 seconds at most, so nothing is missed). Tickers are read only from the
release's own exchange tag, e.g. "(NASDAQ: XRX)" / "(NYSE: IBM)" -> AssociationBasis
TEXT_MATCH. Checked 2026-12-20 and NOT used: GlobeNewswire RSS answers 403 to programs (not
worked around); the Business Wire home RSS has been deactivated."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, ClassVar

import httpx

from pqp.market_data.http_client import JsonHttpClient
from pqp.market_data.news import feed_xml
from pqp.market_data.news.feed_xml import FeedFormatError
from pqp.market_data.news.models import (
    AssociationBasis,
    NewsArticle,
    NewsBatch,
    NewsCapabilities,
    NewsHealth,
    NewsProviderBase,
    NewsTimeBasis,
)
from pqp.market_data.providers.config import RateLimit, RetryPolicy
from pqp.market_data.providers.errors import DataFormatError, ProviderError

CODE = "prnewswire_rss"
URL = "https://www.prnewswire.com/rss/news-releases-list.rss"
USER_AGENT = "PersonalQuantPlatform/1.0 (research; read-only)"
LIMITS = (RateLimit(calls=1, per_seconds=1),)
RETRY = RetryPolicy(max_attempts=3)
DC = "{http://purl.org/dc/elements/1.1/}"
_TICKER = re.compile(
    r"\((?:NYSE(?:\s+American)?|NASDAQ|Nasdaq|NYSE\s+Arca|Cboe\s+BZX|OTCQX|OTCQB)\s*:\s*"
    r"([A-Z][A-Z0-9.]{0,6})\)"
)


def tickers_in(text: str | None) -> tuple[str, ...]:
    return tuple(dict.fromkeys(_TICKER.findall(text or "")))


def parse_feed(text: str, fetched_at: datetime) -> list[NewsArticle]:
    try:
        root = feed_xml.parse(text)
    except FeedFormatError as exc:
        raise DataFormatError(CODE, str(exc)) from None
    channel = root.find("channel")
    if channel is None:
        raise DataFormatError(CODE, "RSS without <channel>")
    out = []
    for it in channel.findall("item"):
        title = feed_xml.text_of(it.findtext("title")) or ""
        link = (it.findtext("link") or "").strip() or None
        guid = (it.findtext("guid") or link or title).strip()
        desc = feed_xml.text_of(it.findtext("description"))
        syms = tickers_in(f"{title} {desc or ''}")
        published = feed_xml.rfc822(it.findtext("pubDate"))
        company = (it.findtext(f"{DC}contributor") or "").strip() or None
        out.append(NewsArticle(
            provider=CODE, provider_article_id=hashlib.sha256(guid.encode()).hexdigest()[:32],
            headline=title[:500], summary=(desc or "")[:1000] or None, article_url=link,
            source_name="PR Newswire", author=None, published_at=published, updated_at=None,
            fetched_at=fetched_at, related_symbols=syms,
            related_companies=(company,) if company else (),
            time_basis=NewsTimeBasis.PROVIDER_AWARE if published else NewsTimeBasis.MISSING,
            raw_metadata={"guid": guid}, categories=("PRESS_RELEASE",),
            associations={s: AssociationBasis.TEXT_MATCH for s in syms},
        ))  # fmt: skip
    return out


FIELDS = ("headline", "summary", "article_url", "published_at")


class PrNewswireRssProvider(NewsProviderBase):
    code = CODE
    capabilities: ClassVar[NewsCapabilities] = NewsCapabilities(
        provider=CODE, official_api=False, symbol_filter=True, topic_filter=False,
        market_wide=True, historical=False, summary=True, full_text=False, sentiment=False,
        publication_time="PROVIDER_AWARE", max_symbols_per_request=50, basis="LIVE_OBSERVED",
        notes="newest ~20 releases only; symbol filter = exchange tag in the text")  # fmt: skip

    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None,
                 clock: Any = None) -> None:  # fmt: skip
        self._clock = clock or (lambda: datetime.now(UTC))
        self._http = JsonHttpClient(CODE, transport=transport, retry=RETRY, limits=LIMITS,
                                    headers={"User-Agent": USER_AGENT})  # fmt: skip

    async def latest(self) -> list[NewsArticle]:
        text, _ = await self._http.get_text(URL, "news-releases-list")
        return parse_feed(text, self._clock())

    async def fetch_news(self, symbols: Sequence[str], limit: int = 50) -> NewsBatch:
        now = self._clock()
        arts = await self.latest()
        if symbols:
            want = {s.upper() for s in symbols}
            arts = [a for a in arts if want.intersection(a.related_symbols)]
        return NewsBatch(CODE, tuple(arts[:limit]), now, {"symbols": list(symbols)})

    async def verify(self) -> NewsHealth:
        now = self._clock()
        try:
            arts = await self.latest()
        except ProviderError as exc:
            return NewsHealth(CODE, "ERROR", now, f"{type(exc).__name__}: {str(exc)[:160]}")
        return NewsHealth(CODE, "LIVE_VERIFIED", now, "news-releases-list",
                          FIELDS, len(arts))  # fmt: skip
