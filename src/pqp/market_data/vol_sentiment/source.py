"""Fetching through the cboe_stats adapter, loaded by name (business code never imports a vendor
adapter module statically). Daily statistics are one page per day, so requests are paced."""

from __future__ import annotations

import asyncio
import importlib
from collections.abc import Sequence
from datetime import date, timedelta
from typing import Any

ADAPTER = "pqp.market_data.providers.cboe_stats:CboeStatsProvider"
INDICES = ("VIX", "VIX9D", "VIX3M", "VVIX", "SKEW")


def make_provider(**kw: Any) -> Any:
    module, _, cls = ADAPTER.partition(":")
    return getattr(importlib.import_module(module), cls)(**kw)


async def fetch_indices(provider: Any, names: Sequence[str] = INDICES) -> dict[str, list[Any]]:
    results = await asyncio.gather(*(provider.index_history(n) for n in names))
    return dict(zip(names, results, strict=True))


async def fetch_stats(provider: Any, end: date, days: int, pause_s: float = 0.5) -> list[Any]:
    """Daily statistics for the `days` calendar days ending at `end` (weekends and holidays come
    back as None and are skipped). Oldest first."""
    out = []
    for i in range(days, -1, -1):
        d = end - timedelta(days=i)
        if d.weekday() >= 5:
            continue  # never a trading day: save the request
        s = await provider.daily_stats(d)
        if s is not None:
            out.append(s)
        if pause_s:
            await asyncio.sleep(pause_s)
    return out
