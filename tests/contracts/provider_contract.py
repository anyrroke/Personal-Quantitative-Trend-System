"""Reusable contract checks every real adapter must pass (Phase 3B-3D).

Usage in an adapter's integration test (real API, skipped without credentials):

    result = await provider.fetch_bars(request)
    assert_bars_contract(provider, request, result, get_calendar())
"""

from pqp.calendar import ExchangeCalendar
from pqp.core.enums import ProviderState
from pqp.core.models import Bar, SourcedData
from pqp.market_data.providers.base import (
    BarsRequest,
    FetchResult,
    Provider,
    ProviderHealth,
    implemented_capabilities,
)


def assert_lineage(provider: Provider, result: FetchResult[SourcedData]) -> None:
    for batch in result.batches:
        assert batch.raw.source == provider.code, "raw payload must name its source"
        for record in batch.records:
            assert record.source == provider.code
            assert record.raw_ref_id is None, "raw_ref_id is assigned by ingestion, not adapters"
            assert record.received_at == batch.raw.received_at, (
                "received_at comes from the response"
            )


def assert_bars_contract(
    provider: Provider, request: BarsRequest, result: FetchResult[Bar], calendar: ExchangeCalendar
) -> None:
    assert_lineage(provider, result)  # type: ignore[arg-type]
    bars = result.records
    keys = [(b.bar_start_ts, b.adjustment) for b in bars]
    assert len(keys) == len(set(keys)), "duplicate bars in one response"
    assert keys == sorted(keys), "bars must be ordered by bar_start_ts"
    expected = set(
        calendar.expected_bar_starts(
            request.interval, request.start, request.end, extended=request.extended_hours
        ).to_pydatetime()
    )
    for b in bars:
        assert b.instrument_id == request.symbol.instrument_id
        assert b.interval is request.interval and b.adjustment in request.adjustments
        assert request.start <= b.bar_start_ts < request.end, "bar outside requested window"
        assert b.bar_start_ts in expected, f"{b.bar_start_ts} not on the calendar bar grid"


def assert_health_contract(provider: Provider, health: ProviderHealth) -> None:
    assert health.source == provider.code
    assert set(health.capabilities) <= implemented_capabilities(type(provider))
    if health.state is ProviderState.OK:
        assert health.latency_ms is not None, "OK requires a measured real call"
        assert all(s is ProviderState.OK for s in health.capabilities.values()) or health.details
