"""SEC EDGAR filings as first-hand news - free, needs only SEC_USER_AGENT (design:
options-edge-and-one-page-research-design.md section 5; verified live 2026-12-20).

* Market-wide, newest first: `browse-edgar?action=getcurrent&type=<form>&count=<n>&output=atom`
  (8-K by default; 4 = insider transactions; SC 13D / SC 13G = large holders). Titles look like
  `8-K - COPART INC (0000900075) (Filer)`; the CIK is mapped to a ticker only through an
  injected CIK -> ticker map (the SEC ticker map, loaded elsewhere), never guessed.
* One company: `browse-edgar?action=getcompany&CIK=<ticker or CIK>&type=&count=<10..100>&
  output=atom` (count must be one of 10, 20, ..., 100, 500).

Publication time = the feed's <updated> (acceptance time, with offset -> PROVIDER_AWARE). SEC
fair access: at most 10 requests / second with a declared User-Agent; this adapter limits
itself to 5 / second. Poll the market-wide feed every 60 seconds at most."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, ClassVar

import httpx

from pqp.core.config import Settings
from pqp.core.errors import MissingCredentialsError
from pqp.market_data.http_client import JsonHttpClient
from pqp.market_data.news import feed_xml
from pqp.market_data.news.feed_xml import ATOM, FeedFormatError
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

CODE = "sec_latest"
URL = "https://www.sec.gov/cgi-bin/browse-edgar"
LIMITS = (RateLimit(calls=5, per_seconds=1),)
RETRY = RetryPolicy(max_attempts=3)
COUNTS = (10, 20, 30, 40, 50, 60, 70, 80, 90, 100)
DEFAULT_FORMS = ("8-K",)
_TITLE = re.compile(
    r"^(?P<form>.+?)\s+-\s+(?P<name>.+?)\s+\((?P<cik>\d{10})\)\s+\((?P<role>[^)]+)\)"
)
_ITEMS = re.compile(r"Item\s+\d+\.\d+:.*?(?=\s*Item\s+\d+\.\d+:|$)")


def _count(n: int) -> int:
    return next((c for c in COUNTS if c >= n), COUNTS[-1])


def parse_feed(text: str, fetched_at: datetime, cik_to_ticker: Mapping[str, str] | None = None,
               symbol: str | None = None) -> list[NewsArticle]:  # fmt: skip
    """Atom -> articles. `symbol` = the company asked for (company feed); otherwise the CIK in
    the title is looked up in `cik_to_ticker` (no match -> no related symbol)."""
    try:
        root = feed_xml.parse(text)
    except FeedFormatError as exc:
        raise DataFormatError(CODE, str(exc)) from None
    company = root.find(f"{ATOM}company-info")
    company_name = None
    if company is not None:
        company_name = (company.findtext(f"{ATOM}conformed-name") or "").strip() or None
    out = []
    for e in root.findall(f"{ATOM}entry"):
        title = (e.findtext(f"{ATOM}title") or "").strip()
        link = e.find(f"{ATOM}link")
        url = link.get("href") if link is not None else None
        acc = (e.findtext(f"{ATOM}id") or url or title).strip()
        cat = e.find(f"{ATOM}category")
        form = cat.get("term") if cat is not None else None
        summary_html = e.findtext(f"{ATOM}summary") or ""
        items = _ITEMS.findall(feed_xml.text_of(summary_html) or "")
        m = _TITLE.match(title)
        cik = m.group("cik") if m else None
        name = m.group("name") if m else company_name
        form = form or (m.group("form") if m else None)
        if symbol:
            syms: tuple[str, ...] = (symbol.upper(),)
        elif cik and cik_to_ticker and cik.lstrip("0") in cik_to_ticker:
            syms = (cik_to_ticker[cik.lstrip("0")].upper(),)
        elif cik and cik_to_ticker and cik in cik_to_ticker:
            syms = (cik_to_ticker[cik].upper(),)
        else:
            syms = ()
        published = feed_xml.iso(e.findtext(f"{ATOM}updated"))
        headline = f"{form or 'Filing'} - {name}" if name else title
        if items:
            headline += ": " + "; ".join(i.strip() for i in items[:3])
        out.append(NewsArticle(
            provider=CODE, provider_article_id=hashlib.sha256(acc.encode()).hexdigest()[:32],
            headline=headline[:500], summary=feed_xml.text_of(summary_html), article_url=url,
            source_name="SEC EDGAR", author=None, published_at=published, updated_at=None,
            fetched_at=fetched_at, related_symbols=syms,
            related_companies=(name,) if name else (),
            related_topics=(f"FORM_{form}",) if form else (),
            time_basis=NewsTimeBasis.PROVIDER_AWARE if published else NewsTimeBasis.MISSING,
            raw_metadata={"form": form, "cik": cik, "accession": acc},
            categories=("REGULATORY_FILING",),
            associations={s: AssociationBasis.PROVIDER_TAGGED for s in syms},
        ))  # fmt: skip
    return out


FIELDS = ("headline", "summary", "article_url", "published_at")


class SecLatestFilingsProvider(NewsProviderBase):
    code = CODE
    capabilities: ClassVar[NewsCapabilities] = NewsCapabilities(
        provider=CODE, official_api=True, symbol_filter=True, topic_filter=False,
        market_wide=True, historical=False, summary=True, full_text=False, sentiment=False,
        publication_time="PROVIDER_AWARE", max_symbols_per_request=1, basis="LIVE_OBSERVED",
        notes="SEC filings (8-K, Form 4, 13D/G); minutes after acceptance")  # fmt: skip

    def __init__(self, settings: Settings | None = None, *, user_agent: str | None = None,
                 cik_to_ticker: Mapping[str, str] | None = None,
                 forms: Sequence[str] = DEFAULT_FORMS,
                 transport: httpx.AsyncBaseTransport | None = None,
                 clock: Any = None) -> None:  # fmt: skip
        agent = user_agent or (settings.sec_user_agent if settings is not None else None)
        self._agent = agent or ""
        self._map = dict(cik_to_ticker or {})
        self._forms = tuple(forms)
        self._clock = clock or (lambda: datetime.now(UTC))
        self._http = JsonHttpClient(
            CODE, transport=transport, retry=RETRY, limits=LIMITS,
            headers={"User-Agent": self._agent, "Accept": "application/atom+xml"},
        )  # fmt: skip

    def set_ticker_map(self, cik_to_ticker: Mapping[str, str]) -> None:
        self._map = dict(cik_to_ticker)

    def _check(self) -> None:
        if not self._agent:
            raise MissingCredentialsError("SEC EDGAR", ["SEC_USER_AGENT"])

    async def _get(self, params: dict[str, Any], endpoint: str) -> str:
        text, _ = await self._http.get_text(URL, endpoint, params)
        return text

    async def latest(self, form: str = "8-K", count: int = 40) -> list[NewsArticle]:
        self._check()
        params = {"action": "getcurrent", "type": form, "count": _count(count), "output": "atom"}
        return parse_feed(await self._get(params, "getcurrent"), self._clock(), self._map)

    async def company(self, symbol: str, count: int = 20, form: str = "") -> list[NewsArticle]:
        self._check()
        params = {"action": "getcompany", "CIK": symbol.upper(), "type": form,
                  "owner": "include", "count": _count(count), "output": "atom"}  # fmt: skip
        return parse_feed(await self._get(params, "getcompany"), self._clock(), self._map, symbol)

    async def fetch_news(self, symbols: Sequence[str], limit: int = 50) -> NewsBatch:
        now = self._clock()
        arts: list[NewsArticle] = []
        errors: list[str] = []
        if symbols:
            for s in symbols[:5]:
                try:
                    arts += await self.company(s, limit)
                except ProviderError as exc:
                    errors.append(f"{s}: {type(exc).__name__}")
        else:
            for f in self._forms:
                arts += await self.latest(f, limit)
        arts.sort(key=lambda a: a.published_at or datetime.min.replace(tzinfo=UTC), reverse=True)
        return NewsBatch(CODE, tuple(arts[:limit]), now,
                         {"symbols": list(symbols[:5]), "forms": list(self._forms)},
                         tuple(errors))  # fmt: skip

    async def verify(self) -> NewsHealth:
        now = self._clock()
        try:
            arts = await self.latest("8-K", 10)
        except MissingCredentialsError:
            return NewsHealth(CODE, "BLOCKED_CREDENTIALS", now, "SEC_USER_AGENT is empty")
        except ProviderError as exc:
            return NewsHealth(CODE, "ERROR", now, f"{type(exc).__name__}: {str(exc)[:160]}")
        return NewsHealth(CODE, "LIVE_VERIFIED", now, "getcurrent 8-K",
                          FIELDS, len(arts))  # fmt: skip
