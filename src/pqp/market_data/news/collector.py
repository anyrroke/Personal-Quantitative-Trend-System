"""Incremental news collection across providers (runs as a Job on the EXISTING JobScheduler).

Roles (2026-12-12): the configured providers form a FAILOVER CHAIN (PRIMARY, then SECONDARY,
...) plus ADDITIONAL providers that are always collected in parallel. On every run the chain
uses the highest-priority provider that is not cooling down; if it times out, is rate limited
or fails, the next one takes over in the same run (FAILOVER). A failed provider cools down
(5 min, doubling up to 1 h); after that it is tried again and, if it answers, collection
switches back to it (FAILBACK). Every switch is an audit event. One provider failing never
stops the others. Each provider's last result is kept as a status (LIVE / BLOCKED_CREDENTIALS
/ BLOCKED_PERMISSION / BLOCKED_NETWORK / RATE_LIMITED / TIMEOUT / ERROR).

Mode reported to the user: NO_DATA_SOURCE_CONFIGURED (none), SINGLE_PROVIDER_MODE (one),
FAILOVER_NOT_VERIFIED (several; a real failover + failback has not been verified - test doubles
prove the logic only)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from pqp.market_data.news.models import NewsProvider
from pqp.market_data.news.normalize import RULE_VERSION, normalize
from pqp.market_data.news.store import AddResult, NewsRepository
from pqp.market_data.realtime.tasks import ErrorClass, classify, error_code

STATUS_FOR_CLASS = {
    ErrorClass.AUTH: "BLOCKED_CREDENTIALS",
    ErrorClass.PERMISSION: "BLOCKED_PERMISSION",
    ErrorClass.TRANSIENT: "BLOCKED_NETWORK",
    ErrorClass.RATE_LIMIT: "RATE_LIMITED",
    ErrorClass.FORMAT: "ERROR",
    ErrorClass.PERMANENT: "ERROR",
}


COOLDOWN = timedelta(minutes=5)
MAX_COOLDOWN = timedelta(hours=1)


@dataclass(frozen=True)
class FailoverEvent:
    at: datetime
    kind: str  # FAILOVER / FAILBACK / ALL_FAILED
    from_provider: str | None
    to_provider: str | None
    reason: str


@dataclass
class ProviderNewsStatus:
    provider: str
    role: str = "ADDITIONAL"
    status: str = "NEVER_RUN"
    failures_in_row: int = 0
    cooldown_until: datetime | None = None
    last_attempt: datetime | None = None
    last_success: datetime | None = None
    last_error: str | None = None
    fetched: int = 0
    added: int = 0
    duplicates: int = 0
    linked: int = 0
    updated: int = 0


@dataclass
class NewsCollector:
    providers: Sequence[NewsProvider]
    store: NewsRepository
    symbols: Callable[[], Sequence[str]]  # the watch list, read on every run
    companies: Callable[[], Mapping[str, str]] = dict  # symbol -> company name
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    limit: int = 50
    status: dict[str, ProviderNewsStatus] = field(default_factory=dict)
    # codes in failover order (PRIMARY first); providers not listed are ADDITIONAL
    chain: Sequence[str] = ()
    timeout_s: float = 60.0
    events: list[FailoverEvent] = field(default_factory=list)
    active: str | None = None
    max_events: int = 500
    # audit sinks for failover events (e.g. the Phase 3D-P watchdog event table); a failing
    # sink propagates - an audit record is never silently dropped
    listeners: list[Callable[[FailoverEvent], None]] = field(default_factory=list)

    def __post_init__(self) -> None:
        codes = [p.code for p in self.providers]
        unknown = [c for c in self.chain if c not in codes]
        if unknown or len(set(self.chain)) != len(self.chain):
            raise ValueError(f"failover chain {list(self.chain)} must list distinct configured "
                             f"providers {codes}")  # fmt: skip
        for p in self.providers:
            role = ("PRIMARY" if self.chain and self.chain[0] == p.code
                    else "SECONDARY" if p.code in self.chain else "ADDITIONAL")  # fmt: skip
            self.status.setdefault(p.code, ProviderNewsStatus(p.code)).role = role

    @property
    def mode(self) -> str:
        n = len(self.providers)
        return ("NO_DATA_SOURCE_CONFIGURED" if n == 0 else "SINGLE_PROVIDER_MODE" if n == 1
                else "FAILOVER_NOT_VERIFIED")  # fmt: skip

    async def collect(self) -> dict[str, AddResult]:
        results: dict[str, AddResult] = {}
        symbols = list(self.symbols())
        watch = dict(self.companies())
        by_code = {p.code: p for p in self.providers}
        extra = [p for p in self.providers if p.code not in self.chain]
        await asyncio.gather(self._run_chain([by_code[c] for c in self.chain], symbols, watch,
                                             results),
                             *(self._run(p, symbols, watch, results) for p in extra))  # fmt: skip
        return results

    async def _run_chain(self, chain: Sequence[NewsProvider], symbols: list[str],
                         watch: dict[str, str], results: dict[str, AddResult]) -> None:  # fmt: skip
        if not chain:
            return
        now = self.clock()
        ready = [p for p in chain if not self._cooling(p.code, now)]
        tried: list[str] = []
        for p in ready:
            tried.append(p.code)
            if await self._run(p, symbols, watch, results):
                self._switch(p.code, chain)
                return
        if tried:
            self._event(
                "ALL_FAILED",
                self.active,
                None,
                f"no provider of the chain answered (tried {', '.join(tried)})",
            )
        self.active = None

    def _switch(self, code: str, chain: Sequence[NewsProvider]) -> None:
        order = [p.code for p in chain]
        prev = self.active
        if prev != code and prev is not None:
            back = order.index(code) < order.index(prev)
            reason = (f"{code} answered again (higher priority)" if back else
                      f"{prev}: {self.status[prev].status} {self.status[prev].last_error or ''}"
                      .strip())  # fmt: skip
            self._event("FAILBACK" if back else "FAILOVER", prev, code, reason)
        elif prev is None and code != order[0]:
            st = self.status[order[0]]
            self._event("FAILOVER", order[0], code, f"{order[0]}: {st.status} "
                        f"{st.last_error or ''}".strip())  # fmt: skip
        self.active = code

    def _cooling(self, code: str, now: datetime) -> bool:
        until = self.status[code].cooldown_until
        return until is not None and now < until

    def _event(self, kind: str, src: str | None, dst: str | None, reason: str) -> None:
        event = FailoverEvent(self.clock(), kind, src, dst, reason[:200])
        self.events.append(event)
        del self.events[: max(0, len(self.events) - self.max_events)]
        for listener in self.listeners:
            listener(event)

    async def _run(self, p: NewsProvider, symbols: list[str], watch: dict[str, str],
                   results: dict[str, AddResult]) -> bool:  # fmt: skip
        st = self.status.setdefault(p.code, ProviderNewsStatus(p.code))
        st.last_attempt = self.clock()
        try:
            batch = await asyncio.wait_for(p.fetch_news(symbols, self.limit), self.timeout_s)
        except TimeoutError:
            self._failed(st, "TIMEOUT", "timeout")
            return False
        except Exception as exc:  # classified, recorded, never stops the other providers
            self._failed(st, STATUS_FOR_CLASS[classify(exc)], error_code(exc))
            return False
        now = self.clock()
        normalized = [normalize(a, now, watch) for a in batch.articles]
        res = self.store.add_many(normalized)
        results[p.code] = res
        st.status, st.last_success, st.last_error = "LIVE", now, None
        st.failures_in_row, st.cooldown_until = 0, None
        st.fetched += len(normalized)
        st.added += res.added
        st.duplicates += res.duplicates
        st.linked += res.linked
        st.updated += res.updated
        return True

    def _failed(self, st: ProviderNewsStatus, status: str, error: str) -> None:
        st.status, st.last_error = status, error
        st.failures_in_row += 1
        wait = min(COOLDOWN * 2 ** (st.failures_in_row - 1), MAX_COOLDOWN)
        st.cooldown_until = self.clock() + wait

    def snapshot(self) -> dict[str, Any]:
        return {
            "rule_version": RULE_VERSION,
            "store": "durable" if self.store.durable else "in-memory (not persisted)",
            "mode": self.mode,
            "chain": list(self.chain),
            "active": self.active,
            "failover_events": [{"at": e.at.isoformat(), "kind": e.kind, "from": e.from_provider,
                                 "to": e.to_provider, "reason": e.reason}
                                for e in self.events[-50:]],
            "providers": {c: {"role": s.role, "status": s.status,
                              "cooldown_until": _iso(s.cooldown_until),
                              "last_attempt": _iso(s.last_attempt),
                              "last_success": _iso(s.last_success), "last_error": s.last_error,
                              "fetched": s.fetched, "added": s.added, "duplicates": s.duplicates,
                              "linked_reprints": s.linked, "updated": s.updated}
                          for c, s in sorted(self.status.items())},
        }  # fmt: skip


def _iso(v: datetime | None) -> str | None:
    return v.isoformat() if v else None
