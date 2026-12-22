"""Test doubles for the provider contract. NOT market data: values are fixed fakes used only
to exercise interfaces, registry and contract checks. Never imported by src/."""

from datetime import UTC, datetime
from decimal import Decimal

from pqp.calendar import get_calendar
from pqp.core.enums import AssetType, Interval, ProviderState
from pqp.core.models import Bar
from pqp.market_data.providers.base import (
    BarsRequest,
    Capability,
    CapabilitySpec,
    FetchResult,
    HistoricalBarsProvider,
    ProviderDescriptor,
    ProviderHealth,
    RawBatch,
    RawEnvelope,
)

FAKE_TS = datetime(2026, 11, 5, tzinfo=UTC)


class FakeBarsProvider(HistoricalBarsProvider):
    descriptor = ProviderDescriptor(
        code="internal",
        display_name="Fake bars (tests)",
        capabilities=(
            CapabilitySpec(
                Capability.HISTORICAL_BARS,
                asset_types=frozenset({AssetType.STOCK, AssetType.ETF}),
                intervals=frozenset({Interval.D1, Interval.M1}),
            ),
        ),
    )

    async def verify(self) -> ProviderHealth:
        return ProviderHealth(
            source=self.code, checked_at=FAKE_TS, state=ProviderState.OK, latency_ms=1,
            capabilities={Capability.HISTORICAL_BARS: ProviderState.OK},
        )  # fmt: skip

    async def fetch_bars(self, request: BarsRequest) -> FetchResult[Bar]:
        starts = get_calendar().expected_bar_starts(request.interval, request.start, request.end)
        raw = RawEnvelope(
            source=self.code, endpoint="fake/bars", received_at=FAKE_TS,
            payload_json={"fake": True, "count": len(starts)},
        )  # fmt: skip
        bars = tuple(
            Bar(
                instrument_id=request.symbol.instrument_id,
                source=self.code,
                source_ts=ts.to_pydatetime(),
                received_at=FAKE_TS,
                interval=request.interval,
                bar_start_ts=ts.to_pydatetime(),
                close=Decimal(1),
            )
            for ts in starts
        )
        return FetchResult(batches=(RawBatch(raw=raw, records=bars),))


class CredentialedFakeProvider(FakeBarsProvider):
    descriptor = ProviderDescriptor(
        code="fmp",
        display_name="Fake with credentials (tests)",
        capabilities=FakeBarsProvider.descriptor.capabilities,
        credentials=("fmp_api_key",),
    )


class MissingSdkFakeProvider(FakeBarsProvider):
    descriptor = ProviderDescriptor(
        code="ibkr",
        display_name="Fake with missing SDK (tests)",
        capabilities=FakeBarsProvider.descriptor.capabilities,
        sdk_module="zz_definitely_not_installed_sdk",
    )
