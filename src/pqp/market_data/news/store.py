"""News store with cross-provider de-duplication (in memory; the persistent variant implements
the same `NewsRepository` protocol in pqp.persistence).

De-duplication levels:
1. same (provider, provider_article_id): the SAME record - kept once; a newer `updated_at`
   replaces the stored version (counted as an update), an identical re-fetch is a duplicate.
2. same story elsewhere (reprint / other provider): canonical URL equal, OR content hash equal,
   OR normalised headline equal within REPRINT_WINDOW -> the record is KEPT and linked to the
   first one's cluster (`cluster_id`, `is_primary=False`). Nothing is deleted.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Protocol

from pqp.market_data.news.models import NewsArticle, canonical_url, normalize_headline

REPRINT_WINDOW = timedelta(hours=12)


@dataclass(frozen=True)
class AddResult:
    added: int = 0
    updated: int = 0
    duplicates: int = 0  # identical re-fetch of a stored record
    linked: int = 0  # new record linked to an existing story cluster


class NewsRepository(Protocol):
    durable: bool

    def add_many(self, articles: Iterable[NewsArticle]) -> AddResult: ...

    def latest(self, *, symbol: str | None = None, category: str | None = None,
               limit: int = 50, primary_only: bool = True) -> list[NewsArticle]: ...  # fmt: skip

    def cluster(self, cluster_id: str) -> list[NewsArticle]: ...


class InMemoryNewsStore:
    durable = False

    def __init__(self, capacity: int = 20_000) -> None:
        self._lock = threading.Lock()
        self._by_key: dict[tuple[str, str], NewsArticle] = {}
        self._order: list[tuple[str, str]] = []
        self._by_url: dict[str, str] = {}
        self._by_hash: dict[str, str] = {}
        self._by_title: dict[str, list[tuple[datetime | None, str]]] = {}
        self.capacity = capacity

    def _cluster_for(self, a: NewsArticle) -> str | None:
        url = canonical_url(a.article_url)
        if url and url in self._by_url:
            return self._by_url[url]
        if a.content_hash and a.content_hash in self._by_hash:
            return self._by_hash[a.content_hash]
        for when, cid in self._by_title.get(normalize_headline(a.headline), []):
            if (
                when is None
                or a.published_at is None
                or abs(when - a.published_at) <= REPRINT_WINDOW
            ):
                return cid
        return None

    def _index(self, a: NewsArticle, cid: str) -> None:
        url = canonical_url(a.article_url)
        if url:
            self._by_url.setdefault(url, cid)
        if a.content_hash:
            self._by_hash.setdefault(a.content_hash, cid)
        self._by_title.setdefault(normalize_headline(a.headline), []).append((a.published_at, cid))

    def add_many(self, articles: Iterable[NewsArticle]) -> AddResult:
        added = updated = dup = linked = 0
        with self._lock:
            for a in articles:
                old = self._by_key.get(a.key)
                if old is not None:
                    newer = a.updated_at is not None and (
                        old.updated_at is None or a.updated_at > old.updated_at
                    )
                    if newer:
                        self._by_key[a.key] = replace(a, cluster_id=old.cluster_id,
                                                      is_primary=old.is_primary,
                                                      first_seen_at=old.first_seen_at)  # fmt: skip
                        updated += 1
                    else:
                        dup += 1
                    continue
                cid = self._cluster_for(a)
                if cid is None:
                    cid, primary = f"{a.provider}:{a.provider_article_id}", True
                    added += 1
                else:
                    primary = False
                    linked += 1
                stored = replace(a, cluster_id=cid, is_primary=primary)
                self._by_key[a.key] = stored
                self._order.append(a.key)
                self._index(stored, cid)
            while len(self._order) > self.capacity:
                self._by_key.pop(self._order.pop(0), None)
        return AddResult(added, updated, dup, linked)

    def latest(self, *, symbol: str | None = None, category: str | None = None,
               limit: int = 50, primary_only: bool = True) -> list[NewsArticle]:  # fmt: skip
        with self._lock:
            items = list(self._by_key.values())
        if primary_only:
            items = [a for a in items if a.is_primary]
        if symbol:
            items = [a for a in items if symbol.upper() in a.associations]
        if category:
            items = [a for a in items if category in a.categories]
        items.sort(key=lambda a: (a.published_at is not None, a.published_at or a.fetched_at),
                   reverse=True)  # fmt: skip
        return items[:limit]

    def cluster(self, cluster_id: str) -> list[NewsArticle]:
        with self._lock:
            return [a for a in self._by_key.values() if a.cluster_id == cluster_id]

    def __len__(self) -> int:
        return len(self._by_key)


def reprints(store: InMemoryNewsStore, article: NewsArticle) -> Sequence[NewsArticle]:
    return [a for a in store.cluster(article.cluster_id or "") if a.key != article.key]
