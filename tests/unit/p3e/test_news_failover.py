"""News failover and the unified NewsProvider interface (2026-12-12).

Controlled test doubles prove the switching logic (PRIMARY -> SECONDARY on timeout / rate limit
/ error, cooldown, FAILBACK when the primary answers again, ADDITIONAL providers always
collected, cross-provider reprints linked). This is NOT a real failover: with real providers it
stays FAILOVER_NOT_VERIFIED. SYNTHETIC payloads; no network."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from pqp.core.config import Settings
from pqp.market_data.news.collector import COOLDOWN, MAX_COOLDOWN, NewsCollector
from pqp.market_data.news.models import NewsArticle, NewsBatch, NewsTimeBasis
from pqp.market_data.news.store import InMemoryNewsStore
from pqp.market_data.providers import fmp as fmp_mod
from pqp.market_data.providers.errors import (
    NotSupportedError,
    ProviderUnavailableError,
    RateLimitedError,
)
from pqp.market_data.providers.news_alphavantage import AlphaVantageNewsProvider
from pqp.market_data.providers.news_yahoo import YahooNewsProvider

T0 = datetime(2026, 12, 12, 16, 0, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now


class Scripted:
    """A news provider double: each call pops the next outcome ("ok", "slow", or an exception);
    when the script is empty it keeps answering "ok"."""

    def __init__(self, code: str, script: Sequence[Any] = (), headline: str | None = None) -> None:
        self.code, self.script, self.calls = code, list(script), 0
        self.headline = headline or f"{code} exclusive: chip maker raises guidance"

    async def fetch_news(self, symbols: Sequence[str], limit: int = 50) -> NewsBatch:
        self.calls += 1
        outcome = self.script.pop(0) if self.script else "ok"
        if outcome == "slow":
            await asyncio.sleep(1.0)
        elif isinstance(outcome, BaseException):
            raise outcome
        a = NewsArticle(self.code, f"{self.code}-{self.calls}", self.headline, "s",
                        f"https://news.example.com/{self.code}/{self.calls}", "Wire", None,
                        T0 - timedelta(minutes=5), None, T0,
                        time_basis=NewsTimeBasis.PROVIDER_AWARE)  # fmt: skip
        return NewsBatch(self.code, (a,), T0)

    async def verify(self) -> Any:
        raise NotImplementedError


def collector(*providers: Scripted, chain: Sequence[str], clock: Clock) -> NewsCollector:
    return NewsCollector(list(providers), InMemoryNewsStore(), lambda: ["NVDA"],  # type: ignore[arg-type]
                         clock=clock, chain=chain, timeout_s=0.05)  # fmt: skip


def run(c: NewsCollector) -> dict[str, Any]:
    return asyncio.run(c.collect())


def test_primary_answers_no_switch_and_roles_are_reported() -> None:
    clock = Clock()
    p, s, y = Scripted("primary"), Scripted("secondary"), Scripted("extra")
    c = collector(p, s, y, chain=["primary", "secondary"], clock=clock)
    res = run(c)
    assert set(res) == {"primary", "extra"} and s.calls == 0 and c.active == "primary"
    assert c.events == [] and c.mode == "FAILOVER_NOT_VERIFIED"
    roles = {k: v["role"] for k, v in c.snapshot()["providers"].items()}
    assert roles == {"primary": "PRIMARY", "secondary": "SECONDARY", "extra": "ADDITIONAL"}


@pytest.mark.parametrize("failure", [RateLimitedError("primary", "quota"), "slow",
                                     ProviderUnavailableError("primary", "503")])  # fmt: skip
def test_primary_failure_fails_over_in_the_same_run(failure: Any) -> None:
    clock = Clock()
    p, s = Scripted("primary", [failure]), Scripted("secondary")
    c = collector(p, s, chain=["primary", "secondary"], clock=clock)
    res = run(c)
    assert set(res) == {"secondary"} and c.active == "secondary"
    (e,) = c.events
    assert (e.kind, e.from_provider, e.to_provider) == ("FAILOVER", "primary", "secondary")
    expected = {"slow": "TIMEOUT"}.get(failure) if isinstance(failure, str) else None
    status = c.status["primary"].status
    assert status == (expected or ("RATE_LIMITED" if isinstance(failure, RateLimitedError)
                                   else "BLOCKED_NETWORK"))  # fmt: skip


def test_cooldown_then_failback_when_the_primary_answers_again() -> None:
    clock = Clock()
    p, s = Scripted("primary", [RateLimitedError("primary", "quota")]), Scripted("secondary")
    c = collector(p, s, chain=["primary", "secondary"], clock=clock)
    run(c)
    clock.now += COOLDOWN / 2  # primary still cooling down: not even tried
    run(c)
    assert p.calls == 1 and s.calls == 2 and len(c.events) == 1
    clock.now += COOLDOWN  # cooldown over: primary tried first and answers
    res = run(c)
    assert "primary" in res and c.active == "primary" and s.calls == 2
    assert [e.kind for e in c.events] == ["FAILOVER", "FAILBACK"]
    assert c.events[1].from_provider == "secondary" and c.events[1].to_provider == "primary"
    snap = c.snapshot()["providers"]["primary"]  # recovered: no stale cooldown is shown
    assert snap["status"] == "LIVE" and snap["cooldown_until"] is None


def test_a_primary_that_keeps_failing_backs_off_exponentially_up_to_the_cap() -> None:
    clock = Clock()
    p = Scripted("primary", [RateLimitedError("primary", "q")] * 10)
    c = collector(p, Scripted("secondary"), chain=["primary", "secondary"], clock=clock)
    waits = []
    for _ in range(6):
        run(c)
        until = c.status["primary"].cooldown_until
        assert until is not None
        waits.append(until - clock.now)
        clock.now = until
    assert waits[:3] == [COOLDOWN, 2 * COOLDOWN, 4 * COOLDOWN] and waits[-1] == MAX_COOLDOWN
    assert [e.kind for e in c.events] == ["FAILOVER"]  # one switch, not one per retry


def test_whole_chain_down_is_recorded_and_additional_sources_still_collect() -> None:
    clock = Clock()
    p = Scripted("primary", [ProviderUnavailableError("primary", "down")])
    s = Scripted("secondary", [ProviderUnavailableError("secondary", "down")])
    y = Scripted("extra")
    c = collector(p, s, y, chain=["primary", "secondary"], clock=clock)
    res = run(c)
    assert set(res) == {"extra"} and c.active is None
    assert [e.kind for e in c.events] == ["ALL_FAILED"]


def test_reprints_across_providers_share_one_canonical_id_and_keep_both_sources() -> None:
    clock = Clock()
    same = "Chip maker raises guidance on AI demand"
    a, b = Scripted("primary", headline=same), Scripted("extra", headline=same)
    c = collector(a, b, chain=["primary"], clock=clock)
    run(c)
    (shown,) = c.store.latest(limit=10)  # the main view shows the story once
    members = sorted(c.store.cluster(shown.cluster_id or ""), key=lambda x: x.provider)
    assert [m.provider for m in members] == ["extra", "primary"]  # both kept, nothing deleted
    assert sum(m.is_primary for m in members) == 1


def test_chain_must_name_distinct_configured_providers_and_modes_are_honest() -> None:
    with pytest.raises(ValueError):
        collector(Scripted("a"), chain=["b"], clock=Clock())
    with pytest.raises(ValueError):
        collector(Scripted("a"), Scripted("b"), chain=["a", "a"], clock=Clock())
    assert collector(Scripted("a"), chain=[], clock=Clock()).mode == "SINGLE_PROVIDER_MODE"
    empty = NewsCollector([], InMemoryNewsStore(), lambda: [])
    assert empty.mode == "NO_DATA_SOURCE_CONFIGURED"


# ---- unified interface ----------------------------------------------------------------------


def settings(**kw: str) -> Settings:
    return Settings(_env_file=None, **kw)  # type: ignore[arg-type]


def test_capabilities_are_declared_and_undeclared_queries_are_refused() -> None:
    yahoo = YahooNewsProvider()
    caps = yahoo.get_capabilities()
    assert caps.official_api is False and caps.market_wide is False
    for call in (yahoo.fetch_latest(5), yahoo.fetch_by_topics(["earnings"], 5),
                 yahoo.fetch_historical(["AAPL"], T0 - timedelta(days=1), T0)):  # fmt: skip
        with pytest.raises(NotSupportedError):
            asyncio.run(call)
    av = AlphaVantageNewsProvider(settings(alphavantage_api_key="SYNTHETIC-KEY"))
    assert av.get_capabilities().sentiment and av.get_capabilities().basis == "DOCUMENTED"
    with pytest.raises(NotSupportedError):  # only documented topic values
        asyncio.run(av.fetch_by_topics(["semiconductors"], 5))


def test_alpha_vantage_topics_and_historical_window_are_sent_as_documented() -> None:
    seen: list[dict[str, str]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(dict(req.url.params))
        return httpx.Response(200, json={"feed": []})

    av = AlphaVantageNewsProvider(settings(alphavantage_api_key="SYNTHETIC-KEY"),
                                  transport=httpx.MockTransport(handler))  # fmt: skip
    asyncio.run(av.fetch_by_topics(["earnings", "technology"], 10))
    asyncio.run(av.fetch_historical(["NVDA"], datetime(2026, 11, 1, tzinfo=UTC),
                                    datetime(2026, 11, 2, 12, 30, tzinfo=UTC), 10))  # fmt: skip
    assert seen[0]["topics"] == "earnings,technology"
    assert (seen[1]["time_from"], seen[1]["time_to"]) == ("20261101T0000", "20261102T1230")
    assert seen[1]["tickers"] == "NVDA"
    with pytest.raises(ValueError):  # naive or inverted windows are refused
        asyncio.run(av.fetch_historical([], datetime(2026, 11, 2), datetime(2026, 11, 3)))  # noqa: DTZ001


def test_fmp_latest_and_historical_news_use_the_documented_endpoints() -> None:
    seen: list[tuple[str, dict[str, str]]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((req.url.path, dict(req.url.params)))
        return httpx.Response(200, json=[])

    news = fmp_mod.FmpNewsProvider(fmp_mod.FmpProvider(settings(fmp_api_key="SYNTHETIC-KEY"),
                                   transport=httpx.MockTransport(handler)))  # fmt: skip
    asyncio.run(news.fetch_latest(5))
    asyncio.run(news.fetch_historical(["AAPL"], datetime(2026, 11, 1, tzinfo=UTC),
                                      datetime(2026, 11, 30, tzinfo=UTC), 5))  # fmt: skip
    assert seen[0][0].endswith("/news/general-latest")
    assert seen[1][0].endswith("/news/stock")
    assert (seen[1][1]["from"], seen[1][1]["to"], seen[1][1]["symbols"]) == (
        "2026-11-01",
        "2026-11-30",
        "AAPL",
    )
    with pytest.raises(NotSupportedError):
        asyncio.run(news.fetch_by_topics(["earnings"], 5))
