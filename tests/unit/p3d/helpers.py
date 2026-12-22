"""Shared helpers for Phase 3D tests (SYNTHETIC)."""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from pqp.core.enums import AssetType, VerificationStatus
from pqp.core.models import Quote
from pqp.market_data.providers.base import (
    Entitlement,
    FeedType,
    QuoteObservation,
    SymbolRef,
    TimestampBasis,
)
from pqp.market_data.realtime.queue import EventType, IngestEvent

T0 = datetime(2026, 11, 20, 15, 0, tzinfo=UTC)


def ref(symbol: str, iid: int = 1) -> SymbolRef:
    return SymbolRef(instrument_id=iid, vendor_symbol=symbol, asset_type=AssetType.STOCK,
                     verification=VerificationStatus.UNVERIFIED)  # fmt: skip


def quote_event(provider: str, symbol: str, t: datetime, price: str = "100",
                kind: EventType = EventType.QUOTE_STREAM, iid: int = 1) -> IngestEvent:  # fmt: skip
    q = Quote(source=provider, source_ts=t, received_at=t, instrument_id=iid,
              last_price=Decimal(price))  # fmt: skip
    obs = QuoteObservation(q, symbol, "USD", None, FeedType.REALTIME, Entitlement.UNKNOWN,
                           TimestampBasis.VENDOR_AWARE, {"p": price})  # fmt: skip
    return IngestEvent(provider, symbol, iid, kind, t, t, {"p": price}, obs)


async def until(predicate: Callable[[], Any], timeout: float = 3.0) -> None:
    """Wait (real time) until predicate() is truthy; fail loudly on timeout."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.005)
