"""Rule-based classification, symbol association and quality of news articles (`news-rules-v1`).

Classification is keyword based and labelled as such (`RULE_BASED`): it is a routing aid for the
Dashboard, not an analysis result. Association: symbols the provider tagged are PROVIDER_TAGGED;
watch-list symbols / company names found in the headline are TEXT_MATCH (weaker)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime, timedelta

from pqp.core.enums import QualityStatus
from pqp.market_data.news.models import (
    AssociationBasis,
    NewsArticle,
    NewsTimeBasis,
    content_hash,
)

RULE_VERSION = "news-rules-v1"
FUTURE_TOLERANCE = timedelta(minutes=5)

CATEGORY_RULES: Mapping[str, tuple[str, ...]] = {
    "EARNINGS": (
        "earnings",
        "quarterly results",
        "eps",
        "revenue beat",
        "revenue miss",
        "guidance",
        "q1 ",
        "q2 ",
        "q3 ",
        "q4 ",
        "fiscal quarter",
    ),
    "SEC_FILINGS": ("10-k", "10-q", "8-k", "s-1", "13f", "sec filing", "form 4", "proxy statement"),
    "ANALYST_RATINGS": (
        "upgrade",
        "downgrade",
        "price target",
        "analyst",
        "initiates coverage",
        "overweight",
        "underweight",
        "outperform",
    ),
    "M_AND_A": ("acquire", "acquisition", "merger", "buyout", "takeover", "to buy ", "deal to"),
    "PRODUCT_TECHNOLOGY": (
        "launch",
        "unveil",
        "product",
        "chip",
        "software",
        "platform",
        "release",
    ),
    "SEMICONDUCTOR_AI": (
        "semiconductor",
        "chipmaker",
        "gpu",
        " ai ",
        "artificial intelligence",
        "nvidia",
        "tsmc",
        "foundry",
        "data center",
    ),
    "MACRO_FED": (
        "federal reserve",
        "fed ",
        "powell",
        "rate cut",
        "rate hike",
        "inflation",
        "cpi",
        "pce",
        "jobs report",
        "payrolls",
        "unemployment",
        "gdp",
        "treasury yield",
    ),
    "MARKET_WIDE": (
        "stock market",
        "s&p 500",
        "nasdaq",
        "dow jones",
        "wall street",
        "stocks",
        "market rally",
        "selloff",
        "sell-off",
    ),
    "GEOPOLITICAL_POLICY": (
        "tariff",
        "sanction",
        "export control",
        "election",
        "war",
        "china",
        "regulation",
        "antitrust",
        "congress",
        "white house",
    ),
}


def classify(headline: str, summary: str | None) -> tuple[str, ...]:
    text = f" {headline} {summary or ''} ".lower()
    cats = [c for c, words in CATEGORY_RULES.items() if any(w in text for w in words)]
    return tuple(cats) or ("COMPANY_NEWS",)


Associations = dict[str, AssociationBasis]


def associate(article: NewsArticle, watchlist: Mapping[str, str] | None = None) -> Associations:
    """`watchlist`: symbol -> company name. Provider tags win over text matches."""
    out = {s.upper(): AssociationBasis.PROVIDER_TAGGED for s in article.related_symbols}
    head = f" {article.headline} "
    for sym, name in (watchlist or {}).items():
        if sym.upper() in out:
            continue
        if re.search(rf"(?<![A-Za-z0-9]){re.escape(sym)}(?![A-Za-z0-9])", head) or (
                name and len(name) >= 4 and name.lower() in head.lower()):  # fmt: skip
            out[sym.upper()] = AssociationBasis.TEXT_MATCH
    return out


def assess(article: NewsArticle) -> tuple[QualityStatus, tuple[str, ...]]:
    flags: list[str] = []
    status = QualityStatus.VALID
    if not article.headline.strip():
        return QualityStatus.INVALID, ("HEADLINE_MISSING",)
    if article.published_at is None or article.time_basis is NewsTimeBasis.MISSING:
        flags.append("PUBLISHED_TIME_MISSING")
        status = QualityStatus.SUSPECT
    elif article.published_at > article.fetched_at + FUTURE_TOLERANCE:
        return QualityStatus.INVALID, ("PUBLISHED_IN_THE_FUTURE",)
    if article.time_basis is NewsTimeBasis.PROVIDER_NAIVE_ASSUMED:
        flags.append("TIME_ZONE_ASSUMED")
        status = QualityStatus.SUSPECT
    if not article.article_url:
        flags.append("URL_MISSING")
        status = QualityStatus.SUSPECT
    if not article.source_name:
        flags.append("SOURCE_MISSING")
    return status, tuple(flags)


def normalize(article: NewsArticle, now: datetime,
              watchlist: Mapping[str, str] | None = None) -> NewsArticle:  # fmt: skip
    quality, flags = assess(article)
    return replace(article,
                   content_hash=content_hash(article.headline, article.summary),
                   categories=classify(article.headline, article.summary),
                   associations=associate(article, watchlist), quality=quality,
                   quality_flags=flags, first_seen_at=article.first_seen_at or now)  # fmt: skip
