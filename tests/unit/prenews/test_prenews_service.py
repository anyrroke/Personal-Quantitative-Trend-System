"""MI-5B service + runtime glue with FAKE feed / hub (SIMULATED data, labelled as such)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from pqp.intelligence.prenews.alerts import DISCLAIMER
from pqp.runtime.prenews_feed import PreNewsFeed, PreNewsRuntime, load_clusters
from pqp.services.prenews import PreNewsService

NOW = datetime(2026, 11, 23, 13, 0, tzinfo=UTC)


@dataclass
class M:
    ticker: str
    title: str = "Who will be the next CEO?"
    yes_sub_title: str = "ZZ Candidate"
    volume: float = 1000.0


@dataclass
class FakeKalshi:
    jump: bool = True
    calls: list[str] = field(default_factory=list)

    async def markets(self, **kw: Any) -> tuple[list[M], None]:
        self.calls.append(kw["series_ticker"])
        return (
            [M(f"{kw['series_ticker']}-ZZ")] if kw["series_ticker"] == "KXNVDACEO" else []
        ), None

    async def candlesticks(self, series: str, ticker: str, start: datetime, end: datetime
                           ) -> list[tuple[datetime, float, float]]:  # fmt: skip
        pts = [
            (end - timedelta(minutes=200 - i), 0.10 + (0.0005 if i % 2 else 0.0), 50.0)
            for i in range(180)
        ]  # SIMULATED quiet market
        if self.jump:
            pts += [(end - timedelta(minutes=20 - i), 0.10 + 0.01 * i, 500.0) for i in range(20)]
        return pts


@dataclass
class FakeHub:
    intraday_cache: dict[Any, Any] = field(default_factory=dict)
    news_store: Any = None
    clock: Any = lambda: NOW


def run(jump: bool) -> dict[str, Any]:
    clusters = load_clusters()
    kal = FakeKalshi(jump)
    feed = PreNewsFeed(clusters, kalshi=kal, clock=lambda: NOW)
    rt = PreNewsRuntime(feed, PreNewsService(FakeHub(), feed, clusters))
    asyncio.run(rt.tick())
    assert set(kal.calls) == set(clusters[0]["kalshi_series"])
    return rt.view() | {"_interval": rt.next_interval_s}


def test_prediction_market_jump_alone_is_level1_and_reported() -> None:
    v = run(True)
    c = v["clusters"][0]
    assert c["level"] == 1 and c["families"] == ["PREDICTION_MARKET"]
    assert any("single family" in r for r in c["reasons"]) and c["alert"] is None
    assert c["kalshi"][0]["mid"] > 0.2 and v["disclaimer"] == DISCLAIMER
    assert any("no 15m bars" in n for n in c["notes"])
    assert v["_interval"] == 300.0  # not boosted below Level 2


def test_quiet_market_is_level0() -> None:
    assert run(False)["clusters"][0]["level"] == 0
