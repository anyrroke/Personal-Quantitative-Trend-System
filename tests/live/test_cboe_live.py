"""Real Cboe delayed-quote calls (network). Run explicitly: `uv run pytest tests/live --live`.

Read-only: nothing is written to any database. Checked for structure and for the documented
unofficial behaviour (feed = DELAYED, event times tz-aware), never against hard-coded prices.
"""

from __future__ import annotations

import asyncio
from datetime import UTC

import pytest

from pqp.core.config import Settings
from pqp.market_data.providers.base import FeedType
from pqp.market_data.providers.cboe import CboeProvider
from pqp.market_data.providers.errors import SymbolNotFoundError

pytestmark = pytest.mark.live


@pytest.fixture(scope="module")
def cboe() -> CboeProvider:
    return CboeProvider(Settings(_env_file=None))  # type: ignore[call-arg]


def test_verify(cboe: CboeProvider) -> None:
    health = asyncio.run(cboe.verify())
    assert health["status"] == "LIVE_VERIFIED", health


def test_spy_option_chain_is_delayed_and_tz_aware(cboe: CboeProvider) -> None:
    chain = asyncio.run(cboe.get_option_chain("SPY"))
    assert chain.contracts and chain.expirations_available
    assert all(c.feed is FeedType.DELAYED for c in chain.contracts)
    assert chain.received_at.tzinfo is not None and chain.received_at.tzinfo is UTC
    traded = [c for c in chain.contracts if c.last_trade_at is not None]
    assert traded, "expected at least one traded SPY contract"
    assert all(c.last_trade_at.tzinfo is not None for c in traded)


def test_spx_index_chain_uses_the_underscore_prefixed_symbol(cboe: CboeProvider) -> None:
    chain = asyncio.run(cboe.get_option_chain("_SPX"))
    assert chain.contracts and chain.underlying == "_SPX"


def test_unknown_symbol_maps_to_symbol_not_found(cboe: CboeProvider) -> None:
    with pytest.raises(SymbolNotFoundError):
        asyncio.run(cboe.get_option_chain("ZZZZNOTREAL"))
