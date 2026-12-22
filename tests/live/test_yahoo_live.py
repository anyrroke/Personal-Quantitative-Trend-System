"""Real Yahoo Finance calls (network). Run explicitly: `uv run pytest tests/live --live`.

Read-only: nothing is written to any database. Values are checked for structure and for
the documented price-basis behaviour, never against hard-coded prices.
"""

import asyncio
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from pqp.calendar import get_calendar
from pqp.core.config import Settings
from pqp.core.enums import (
    AssetType,
    CorporateActionType,
    Interval,
    PriceAdjustment,
    ProviderState,
    VerificationStatus,
)
from pqp.market_data.providers.base import BarsRequest, CorporateActionsRequest, SymbolRef
from pqp.market_data.providers.yahoo import YahooFinanceProvider
from tests.contracts.provider_contract import assert_bars_contract, assert_health_contract

pytestmark = pytest.mark.live


@pytest.fixture(scope="module")
def yahoo() -> YahooFinanceProvider:
    return YahooFinanceProvider(Settings(_env_file=None))  # type: ignore[call-arg]


def ref(symbol: str, asset_type: AssetType) -> SymbolRef:
    return SymbolRef(
        instrument_id=1,
        vendor_symbol=symbol,
        asset_type=asset_type,
        verification=VerificationStatus.VERIFIED,
    )


def test_verify(yahoo: YahooFinanceProvider) -> None:
    health = asyncio.run(yahoo.verify())
    assert health.state is ProviderState.OK, health.message
    assert_health_contract(yahoo, health)


def test_nvda_split_basis(yahoo: YahooFinanceProvider) -> None:
    """NVDA 10:1 split on 2024-06-10: Yahoo's close before the split must already be
    split-adjusted (~120, not ~1200), proving OHLCV is SPLIT basis, not raw."""
    req = BarsRequest(
        symbol=ref("NVDA", AssetType.STOCK),
        interval=Interval.D1,
        start=datetime(2024, 6, 3, tzinfo=UTC),
        end=datetime(2024, 6, 15, tzinfo=UTC),
        adjustment=PriceAdjustment.SPLIT,
        also_adjustments=(PriceAdjustment.SPLIT_DIVIDEND,),
    )
    result = asyncio.run(yahoo.fetch_bars(req))
    assert_bars_contract(yahoo, req, result, get_calendar())
    split = {
        b.bar_start_ts.date(): b for b in result.records if b.adjustment is PriceAdjustment.SPLIT
    }
    adj = {
        b.bar_start_ts.date(): b
        for b in result.records
        if b.adjustment is PriceAdjustment.SPLIT_DIVIDEND
    }
    before, after = split[date(2024, 6, 7)], split[date(2024, 6, 10)]
    assert before.close is not None and after.close is not None
    assert Decimal(50) < before.close < Decimal(300)  # split-adjusted level
    assert abs(after.close / before.close - 1) < Decimal("0.2")  # no 10x jump
    assert adj[date(2024, 6, 7)].close <= before.close  # type: ignore[operator]
    actions = asyncio.run(
        yahoo.fetch_corporate_actions(
            CorporateActionsRequest(
                symbol=ref("NVDA", AssetType.STOCK), start=date(2024, 6, 1), end=date(2024, 6, 30)
            )
        )
    ).records
    assert any(a.action_type is CorporateActionType.SPLIT and a.split_ratio == 10 for a in actions)


def test_index_daily_and_intraday(yahoo: YahooFinanceProvider) -> None:
    now = datetime.now(UTC)
    for interval, days in ((Interval.D1, 30), (Interval.H1, 10), (Interval.M5, 5)):
        req = BarsRequest(
            symbol=ref("^GSPC", AssetType.INDEX),
            interval=interval,
            start=now - timedelta(days=days),
            end=now,
            adjustment=PriceAdjustment.NONE,
        )
        result = asyncio.run(yahoo.fetch_bars(req))
        assert result.records, f"{interval}: no bars"
        assert_bars_contract(yahoo, req, result, get_calendar())


def test_unknown_symbol_maps_to_symbol_not_found(yahoo: YahooFinanceProvider) -> None:
    from pqp.market_data.providers.errors import SymbolNotFoundError

    req = BarsRequest(
        symbol=ref("ZZZZNOTREAL", AssetType.STOCK),
        interval=Interval.D1,
        start=datetime(2026, 1, 1, tzinfo=UTC),
        end=datetime(2026, 2, 1, tzinfo=UTC),
        adjustment=PriceAdjustment.SPLIT,
    )
    with pytest.raises(SymbolNotFoundError):
        asyncio.run(yahoo.fetch_bars(req))
