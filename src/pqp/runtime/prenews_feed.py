"""MI-5B runtime feed (read-only, memory only): for every configured cluster, the open Kalshi
markets of its series and their recent 1-minute candles (mid of YES bid / ask). Kept per market
ticker; no order / account endpoint exists in the adapter."""

from __future__ import annotations

import importlib
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

CLUSTERS = Path(__file__).resolve().parents[3] / "config" / "prenews_clusters.yaml"
LOOKBACK = timedelta(days=3)  # 4,320 one-minute candles <= 5,000 per request
MAX_MARKETS_PER_SERIES = 5  # the most traded open markets of each series


def load_clusters(path: Path = CLUSTERS) -> list[dict[str, Any]]:
    import yaml

    return list((yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("clusters", []))


class PreNewsFeed:
    def __init__(self, clusters: list[dict[str, Any]], *, kalshi: Any = None,
                 clock: Callable[[], datetime] | None = None) -> None:  # fmt: skip
        self.clusters = clusters
        self.clock = clock or (lambda: datetime.now(UTC))
        if kalshi is None:
            mod = importlib.import_module("pqp.market_data.providers.kalshi")
            kalshi = mod.KalshiProvider(clock=self.clock)
        self._kalshi = kalshi
        self.markets: dict[str, dict[str, Any]] = {}  # ticker -> {cluster, title, points, vols}
        self.errors: dict[str, str] = {}
        self.checked_at: datetime | None = None

    async def collect(self) -> None:
        now = self.clock()
        for cl in self.clusters:
            for series in cl.get("kalshi_series", []):
                try:
                    mkts, _ = await self._kalshi.markets(status="open", series_ticker=series,
                                                         limit=200)  # fmt: skip
                except Exception as exc:  # per series, recorded
                    self.errors[f"markets:{series}"] = type(exc).__name__
                    continue
                top = sorted(mkts, key=lambda m: float(m.volume or 0), reverse=True)
                for m in top[:MAX_MARKETS_PER_SERIES]:
                    try:
                        pts = await self._kalshi.candlesticks(series, m.ticker, now - LOOKBACK, now)
                    except Exception as exc:
                        self.errors[f"candles:{m.ticker}"] = type(exc).__name__
                        continue
                    self.markets[m.ticker] = {
                        "cluster": cl["event_key"], "series": series, "title": m.title,
                        "outcome": m.yes_sub_title, "points": [(t, p) for t, p, _ in pts],
                        "volumes": [v for _, _, v in pts], "received_at": now}  # fmt: skip
                    self.errors.pop(f"candles:{m.ticker}", None)
        self.checked_at = now


class PreNewsRuntime:
    """Glue: collect (feed) -> evaluate (service). `next_interval_s` follows the alert level
    (boosted at Level >= 2), never below Kalshi's own minimum used here."""

    def __init__(self, feed: PreNewsFeed, service: Any) -> None:
        self.feed, self.service = feed, service
        self.next_interval_s = 300.0

    async def tick(self) -> None:
        await self.feed.collect()
        view = self.service.evaluate()
        self.next_interval_s = float(view["monitoring_interval_s"].get("kalshi", 300.0))

    def view(self) -> dict[str, Any]:
        out: dict[str, Any] = self.service.last or self.service.evaluate()
        return out
