"""Runtime loader for the Fama-French factors (factor-risk-ff-v1): the French Data Library
adapter, loaded by name (business code never imports a vendor adapter statically)."""

from __future__ import annotations

import importlib
from collections.abc import Awaitable, Callable, Mapping
from datetime import date
from typing import Any

ADAPTER = "pqp.market_data.providers.french:FrenchLibraryProvider"

FFLoader = Callable[[], Awaitable[tuple[Mapping[date, Mapping[str, float]], str]]]


def ff_loader(hub: Any) -> FFLoader | None:
    """Only with a hub (a running data layer); the library needs no key."""
    if hub is None:
        return None
    module, _, cls = ADAPTER.partition(":")
    provider = getattr(importlib.import_module(module), cls)()

    async def load() -> tuple[Mapping[date, Mapping[str, float]], str]:
        data, meta = await provider.daily_factors()
        return data, f"Kenneth R. French Data Library (daily, through {meta['last']})"

    return load


__all__ = ["ff_loader"]
