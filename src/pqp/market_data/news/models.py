"""Vendor-neutral news article + the provider contract."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any, ClassVar, Protocol

from pqp.core.enums import QualityStatus
from pqp.market_data.providers.errors import NotSupportedError


class NewsTimeBasis(StrEnum):
    PROVIDER_AWARE = "PROVIDER_AWARE"  # provider gave a time with an explicit zone / UTC
    PROVIDER_NAIVE_ASSUMED = "PROVIDER_NAIVE_ASSUMED"  # zone-less vendor time, zone assumed
    MISSING = "MISSING"  # no publication time: NEVER replaced by the collection time


class AssociationBasis(StrEnum):
    PROVIDER_TAGGED = "PROVIDER_TAGGED"  # the provider listed the symbol
    TEXT_MATCH = "TEXT_MATCH"  # symbol / company name found in the headline (weaker)


SENTIMENT_NOT_AVAILABLE = "NOT_AVAILABLE"


@dataclass(frozen=True)
class NewsArticle:
    provider: str
    provider_article_id: str
    headline: str
    summary: str | None
    article_url: str | None
    source_name: str | None  # the publisher (may differ from the API provider)
    author: str | None
    published_at: datetime | None
    updated_at: datetime | None
    fetched_at: datetime
    related_symbols: tuple[str, ...] = ()
    related_companies: tuple[str, ...] = ()
    related_sectors: tuple[str, ...] = ()
    related_topics: tuple[str, ...] = ()
    language: str | None = None
    sentiment: float | None = None  # only as supplied by the provider
    sentiment_label: str = SENTIMENT_NOT_AVAILABLE
    sentiment_provider: str | None = None
    time_basis: NewsTimeBasis = NewsTimeBasis.PROVIDER_AWARE
    raw_metadata: Mapping[str, Any] = field(default_factory=dict, repr=False)
    # filled by normalisation / the store
    content_hash: str = ""
    categories: tuple[str, ...] = ()
    associations: Mapping[str, AssociationBasis] = field(default_factory=dict)
    quality: QualityStatus = QualityStatus.UNCHECKED
    quality_flags: tuple[str, ...] = ()
    first_seen_at: datetime | None = None
    cluster_id: str | None = None  # same story from several providers / reprints
    is_primary: bool = True

    @property
    def key(self) -> tuple[str, str]:
        return (self.provider, self.provider_article_id)

    def freshness_seconds(self, now: datetime) -> float | None:
        """Age since PUBLICATION (None when the publication time is unknown)."""
        return None if self.published_at is None else (now - self.published_at).total_seconds()


class NewsProvider(Protocol):
    code: str

    async def fetch_news(self, symbols: Sequence[str], limit: int = 50) -> NewsBatch: ...

    async def verify(self) -> NewsHealth: ...


@dataclass(frozen=True)
class NewsCapabilities:
    """What a news adapter can do. `basis` says where each claim comes from: DOCUMENTED (vendor
    documentation, not yet observed), LIVE_OBSERVED (seen in a real call). A capability that is
    not declared is refused with NotSupportedError - never approximated."""

    provider: str
    official_api: bool
    symbol_filter: bool
    topic_filter: bool
    market_wide: bool
    historical: bool
    summary: bool
    full_text: bool
    sentiment: bool
    publication_time: str  # PROVIDER_AWARE / PROVIDER_NAIVE_ASSUMED
    max_symbols_per_request: int
    basis: str
    notes: str = ""

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


class NewsProviderBase:
    """The unified NewsProvider interface on top of each adapter's `fetch_news` / `verify`."""

    code: str
    capabilities: ClassVar[NewsCapabilities]

    async def fetch_news(self, symbols: Sequence[str], limit: int = 50) -> NewsBatch:
        raise NotImplementedError

    async def verify(self) -> NewsHealth:
        raise NotImplementedError

    def get_capabilities(self) -> NewsCapabilities:
        return self.capabilities

    async def health_check(self) -> NewsHealth:
        return await self.verify()

    async def fetch_by_symbols(self, symbols: Sequence[str], limit: int = 50) -> NewsBatch:
        if not self.capabilities.symbol_filter:
            raise NotSupportedError(self.code, "no symbol filter")
        return await self.fetch_news(symbols, limit)

    async def fetch_latest(self, limit: int = 50) -> NewsBatch:
        if not self.capabilities.market_wide:
            raise NotSupportedError(self.code, "no market-wide news endpoint")
        return await self.fetch_news((), limit)

    async def fetch_by_topics(self, topics: Sequence[str], limit: int = 50) -> NewsBatch:
        raise NotSupportedError(self.code, "no topic filter")

    async def fetch_historical(self, symbols: Sequence[str], start: datetime, end: datetime,
                               limit: int = 50) -> NewsBatch:  # fmt: skip
        raise NotSupportedError(self.code, "no historical news query")


@dataclass(frozen=True)
class NewsBatch:
    provider: str
    articles: tuple[NewsArticle, ...]
    fetched_at: datetime
    request: Mapping[str, Any] = field(default_factory=dict)  # never contains a credential
    errors: tuple[str, ...] = ()


@dataclass(frozen=True)
class NewsHealth:
    provider: str
    status: (
        str  # LIVE_VERIFIED / BLOCKED_CREDENTIALS / BLOCKED_PERMISSION / BLOCKED_NETWORK / ERROR
    )
    checked_at: datetime
    detail: str = ""
    fields: tuple[str, ...] = ()
    items: int = 0


_WS = re.compile(r"\s+")
_PUNCT = re.compile(r"[^\w\s]")


def normalize_headline(text: str) -> str:
    """For duplicate detection only: NFKC, casefold, punctuation and spacing removed."""
    t = unicodedata.normalize("NFKC", text).casefold()
    return _WS.sub(" ", _PUNCT.sub(" ", t)).strip()


def canonical_url(url: str | None) -> str | None:
    """Scheme / host case and tracking query parameters removed (utm_*, guccounter...)."""
    if not url:
        return None
    m = re.match(r"(?i)^(https?)://([^/?#]+)([^?#]*)(\?[^#]*)?", url.strip())
    if not m:
        return url.strip()
    scheme, host, path, query = m.group(1).lower(), m.group(2).lower(), m.group(3), m.group(4)
    keep = []
    if query:
        for part in query[1:].split("&"):
            name = part.split("=", 1)[0].lower()
            if part and not name.startswith("utm_") and name not in {"guccounter", "ncid", "yptr"}:
                keep.append(part)
    host = host.removeprefix("www.")
    return f"{scheme}://{host}{path.rstrip('/') or '/'}" + (f"?{'&'.join(keep)}" if keep else "")


def content_hash(headline: str, summary: str | None) -> str:
    text = normalize_headline(headline) + "\n" + normalize_headline(summary or "")
    return hashlib.sha256(text.encode()).hexdigest()
